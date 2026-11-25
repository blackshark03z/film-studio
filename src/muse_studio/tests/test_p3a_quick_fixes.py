"""Phase 3A quick logic fixes (docs/production/THROUGHPUT_PLAN.md): short spoken lines, one word budget, dropped
characters in the keyframe/video refs."""

import pytest

from muse_studio.core.film_qc_engine import FilmQCEngine


# ------------------------------------------------------------------------------------------------ 3A item 2: short lines
@pytest.mark.parametrize("text, spoken", [
    ("No.", True), ("Go!", True), ("Hi", True), ("7", True), ("  Go!  ", True), ("Không.", True),
    ("", False), ("   ", False), (None, False), ("...", False), ("—", False), ("?!", False), ("....", False),
])
def test_is_spoken_line_strips_punctuation_and_whitespace(text, spoken):
    assert FilmQCEngine.is_spoken_line(text) is spoken


@pytest.mark.parametrize("line, asr_runs", [("No.", True), ("Go!", True), ("", False), ("...", False)])
def test_short_lines_take_the_asr_dialogue_path(tmp_path, monkeypatch, line, asr_runs):
    from muse_studio.core.video_processor import VideoProcessor

    clip = tmp_path / "c.mp4"
    VideoProcessor.create_synthetic_test_clip(clip, duration_s=3.0, text="QC")
    calls = []

    def fake_asr(cls, clip_path, expected):
        calls.append(expected)
        return {"passed": True, "wer": 0.0, "words": [], "pauses": [], "speech_start_s": 0.5, "speech_end_s": 1.0}

    monkeypatch.setattr(FilmQCEngine, "verify_native_dialogue", classmethod(fake_asr))
    res = FilmQCEngine.evaluate_generated_clip(clip, {"id": "S1", "dialogue": line}, min_duration_s=2.0)
    assert bool(calls) is asr_runs
    assert ("dialogue_qc" in res["metrics"]) is asr_runs


def test_qc_engine_version_was_bumped_for_short_lines():
    from muse_studio.core.film_qc_engine import QC_ENGINE_VERSION
    assert QC_ENGINE_VERSION >= "2026-11-25.6"


# ------------------------------------------------------------------------------------------------ 3A item 3: one word budget
def _line(n_words, sentences=1):
    """n_words one-word-each tokens (digit-free) split over `sentences` sentences."""
    per, extra = divmod(n_words, sentences)
    out = []
    for i in range(sentences):
        k = per + (1 if i < extra else 0)
        out.append(" ".join(["word"] * k) + ".")
    return " ".join(out)


def test_budget_is_derived_from_the_compiler_capacity_of_a_10s_clip():
    from muse_studio.core import dialogue_budget as db
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc

    assert db.DIALOGUE_MAX_WORDS == 20 and db.max_words(sentences=2) == 19
    assert (sc.SPEECH_WORDS_PER_S, sc.SENTENCE_PAUSE_S, sc.SPEECH_START_S, sc.SPEECH_TAIL_S) == (
        db.SPEECH_WORDS_PER_S, db.SENTENCE_PAUSE_S, db.SPEECH_START_S, db.SPEECH_TAIL_S)
    est = sc.estimate_dialogue_timing
    for sentences in (1, 2, 3):
        n = db.max_words(sentences=sentences)
        assert est(_line(n, sentences))["status"] == "FITS", (sentences, n)
        assert est(_line(n + 1, sentences))["status"] == "OVER_CAPACITY", (sentences, n)
    assert est(_line(26))["status"] == "OVER_CAPACITY"          # the old ingestor limit overran the clip


def test_all_three_users_share_the_budget():
    from muse_studio.core import preprod as pp
    from muse_studio.core.script_ingestor import ScriptIngestor

    assert pp.SYNTH_WORDS_PER_S == 2.4
    assert "at most 20 words" in pp._CHUNK_RULES.format(
        framings="x", chunk="c1", dlg_words=20, dlg_words_2=19) and "about 20 words" not in pp._CHUNK_RULES
    import inspect
    assert "clip_s" in inspect.signature(ScriptIngestor._split_long_dialogue).parameters   # no private count


@pytest.mark.parametrize("text", [_line(26), _line(26, 2), _line(40, 3), _line(25, 1), _line(38, 2)])
def test_ingestor_splits_lines_that_overrun_the_clip(text):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc
    from muse_studio.core.script_ingestor import ScriptIngestor

    parts = ScriptIngestor._split_long_dialogue(text)
    assert len(parts) >= 2
    assert all(sc.estimate_dialogue_timing(p)["status"] == "FITS" for p in parts), parts
    assert " ".join(parts).split() == text.split()              # verbatim, nothing lost


@pytest.mark.parametrize("text", [_line(20), _line(19, 2), "Go now.", "No.", _line(1)])
def test_ingestor_keeps_lines_that_fit_whole(text):
    from muse_studio.core.script_ingestor import ScriptIngestor

    assert ScriptIngestor._split_long_dialogue(text) == [text]


# --- 3A-5: a still draws at most two characters, and dropping a third is never silent ---

def _three_person_bible():
    return {
        "characters": [
            {"id": cid, "name": cid, "look_verbatim": f"{cid} wears a grey coat.", "anchor_image": f"{cid}.png"}
            for cid in ("A", "B", "C")
        ],
        "locations": [{"id": "HALL", "look_verbatim": "A hallway."}],
    }


def _plan(tmp_path, present, caplog):
    import logging
    from PIL import Image
    from muse_studio.core.keyframe_composer import KeyframeComposer
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    anchors = tmp_path / "assets" / "anchors"
    anchors.mkdir(parents=True, exist_ok=True)
    for cid in ("A", "B", "C"):
        Image.new("RGB", (640, 360), (90, 90, 90)).save(anchors / f"{cid}.png")
    beats = [{
        "beat_id": "B1", "shot_id": "S1", "chapter_id": "CH01", "location": "HALL",
        "dialogue": "We are late.", "speaker": "A", "characters_present": present,
    }]
    compiled = ScreenplayCompiler.compile_shots(_three_person_bible(), beats)
    with caplog.at_level(logging.WARNING, logger="muse_studio.core.keyframe_composer"):
        planned = KeyframeComposer.plan_missing_scene_keyframes(_three_person_bible(), compiled, tmp_path)
    return KeyframeComposer, planned


def test_third_present_character_is_reported_not_silently_dropped(tmp_path, caplog):
    composer, planned = _plan(tmp_path, ["A", "B", "C"], caplog)
    (warning,) = composer.last_plan_warnings
    assert warning["code"] == "REF_CHARACTER_DROPPED"
    assert warning["shot_id"] == "S1"
    assert warning["kept"] == ["A", "B"]
    assert warning["dropped"] == ["C"]
    assert warning["limit"] == 2
    assert any("REF_CHARACTER_DROPPED" in r.getMessage() and '"C"' in r.getMessage() for r in caplog.records)
    # the limit itself is unchanged: two character refs at most (C.png never reaches the batch)
    ref_names = {p.name for item in planned for p in item.reference_images}
    assert "C.png" not in ref_names and {"A.png", "B.png"} <= ref_names


def test_two_present_characters_raise_no_warning(tmp_path, caplog):
    composer, _ = _plan(tmp_path, ["A", "B"], caplog)
    assert composer.last_plan_warnings == []
    assert not [r for r in caplog.records if "REF_CHARACTER_DROPPED" in r.getMessage()]


# --- 3A-3 (Codex H3): the ingestor splits by the compiler's own estimate, not by a separate word count ---

def test_hyphenated_words_count_like_the_compiler_does():
    """"mother-in-law" is three tokens to the compiler tokenizer; a split() count calls it one word."""
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc
    from muse_studio.core.script_ingestor import ScriptIngestor

    text = "The " + " ".join(["mother-in-law"] * 7) + " arrived."      # 9 split() tokens, 22 compiler words
    assert len(text.split()) <= 20 and sc.estimate_dialogue_timing(text)["status"] == "OVER_CAPACITY"
    parts = ScriptIngestor._split_long_dialogue(text)
    assert len(parts) >= 2
    assert all(sc.estimate_dialogue_timing(p)["status"] == "FITS" for p in parts), parts
    assert " ".join(parts).split() == text.split()


def test_two_sentences_without_a_final_period_are_still_two_sentences():
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc
    from muse_studio.core.script_ingestor import ScriptIngestor

    text = " ".join(["word"] * 10) + ". " + " ".join(["word"] * 9) + " now"     # 20 words, 2 sentences, 8.63 s
    assert len(text.split()) == 20 and sc.estimate_dialogue_timing(text)["status"] == "OVER_CAPACITY"
    parts = ScriptIngestor._split_long_dialogue(text)
    assert len(parts) == 2
    assert all(sc.estimate_dialogue_timing(p)["status"] == "FITS" for p in parts), parts
    assert " ".join(parts).split() == text.split()


# --- 3A-1 (Codex H1/H2): the 10 s request is a project-level setting; legacy projects compile exactly as before ---

def _cbible(**world_rules):
    return {
        "world_rules": dict(world_rules),
        "characters": [{"id": "T", "name": "Todd", "look_verbatim": "Todd wears a pale blue shirt.",
                        "anchor_image": "t.png"}],
        "locations": [{"id": "GATE", "look_verbatim": "An airport gate lounge."}],
    }


def _cbeat(n, **extra):
    return {"beat_id": f"B{n}", "shot_id": f"S{n}", "chapter_id": "CH01", "location": "GATE",
            "characters_present": ["T"], "action_summary": f"Todd looks across the lounge ({n}).", **extra}


def _ccompile(beats, bible=None, **kw):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    return ScreenplayCompiler.compile_shots(bible or _cbible(), beats, strict_bible=False, **kw)


_SILENT = [_cbeat(1), _cbeat(2, shot_role="insert"), _cbeat(3, framing="Close-Up"), _cbeat(4, duration_s=5),
           _cbeat(5, target_trim_duration_s=3.0)]


def test_legacy_project_without_the_key_compiles_exactly_as_before():
    manifest = _ccompile(_SILENT)
    assert "muse_request_10s" not in manifest
    for s in manifest["shots"]:
        assert s["duration_s"] == 5.0 and "short_use" not in s
        assert "exactly 5 seconds" in s["compiled_prompt"] and "exactly 10 seconds" not in s["compiled_prompt"]
    assert [s["target_trim_duration_s"] for s in manifest["shots"]] == [3.5, 3.5, 3.5, 3.5, 3.0]


def test_legacy_project_keeps_fingerprint_and_resumes_pass_takes(tmp_path):
    import json
    from muse_studio.core.autoprod_orchestrator import _load_render_checkpoint, _render_fingerprint

    shots = {s["shot_id"]: s for s in _ccompile(_SILENT)["shots"]}
    shots_flag_off = {s["shot_id"]: s for s in _ccompile(_SILENT, request_10s=False)["shots"]}
    assert {k: _render_fingerprint(v, False) for k, v in shots.items()} == {
        k: _render_fingerprint(v, False) for k, v in shots_flag_off.items()}
    clip = tmp_path / "S1.mp4"
    clip.write_bytes(b"x")
    audit = tmp_path / "qc_audit_report.json"
    audit.write_text(json.dumps({
        "passed_clips": {"S1": str(clip)},
        "render_fingerprints": {"S1": _render_fingerprint(shots["S1"], False)},
    }), encoding="utf-8")
    assert _load_render_checkpoint(audit, shots, False)[0] == {"S1": str(clip)}      # PASS take survives a recompile
    # a project that opted in is a different render: its old 5 s takes are (correctly) stale
    new = {s["shot_id"]: s for s in _ccompile(_SILENT, request_10s=True)["shots"]}
    assert _render_fingerprint(new["S1"], False) != _render_fingerprint(shots["S1"], False)


def test_new_project_requests_10s_with_a_short_trim_and_marks_short_uses():
    for manifest in (_ccompile(_SILENT, request_10s=True), _ccompile(_SILENT, bible=_cbible(muse_request_10s=True))):
        assert manifest["muse_request_10s"] is True
        for s in manifest["shots"]:
            assert s["duration_s"] == 10.0 and "exactly 10 seconds" in s["compiled_prompt"]
            assert 0 < s["target_trim_duration_s"] <= 4.5 and s["short_use"] is True
    # the argument wins over the bible; the long default still needs long_shots
    assert _ccompile(_SILENT, bible=_cbible(muse_request_10s=True), request_10s=False)["shots"][0]["duration_s"] == 5.0
    long = _ccompile([_cbeat(1)], request_10s=True, long_shots=True)["shots"][0]
    assert (long["duration_s"], long["target_trim_duration_s"]) == (10.0, 8.0) and "short_use" not in long


def _source_action_manifest(**kw):
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    from muse_studio.tests import test_directing_staging as ds
    bible = ds._bible()
    bible["props_ledger"][0]["state_tracking"].update(B1="On the desk", B2="In Asha's hand")
    beats = ds._beats("Wait here.", "I will pick it up.")
    action = "Asha picks up the brass key."
    beats[1].update(
        speaker=None, dialogue=None, action_summary=action, location="OFFICE",
        staging={
            "kind": "source_action", "purpose": "Show Asha taking the key.", "prop_id": "KEY",
            "source_field": "action_summary", "source_excerpt": action, "character_id": "A",
            "before_state": "On the desk", "after_state": "In Asha's hand",
        },
    )
    shots = ScreenplayCompiler.compile_shots(bible, beats, cinematic_cutaways=True, **kw)["shots"]
    return next(s for s in shots if (s.get("staging") or {}).get("kind") == "source_action")


def test_source_action_hold_is_unchanged_by_the_10s_request():
    legacy, new = _source_action_manifest(), _source_action_manifest(request_10s=True)
    assert (legacy["duration_s"], legacy["target_trim_duration_s"]) == (5.0, 5.0)     # main
    assert (new["duration_s"], new["target_trim_duration_s"]) == (10.0, 5.0)          # request changes, hold does not


def test_qc_cuts_a_10s_source_action_take_to_its_hold_but_keeps_other_clips_whole(tmp_path):
    from muse_studio.core.video_processor import VideoProcessor

    def trim_out(clip_s, **extra):
        clip = tmp_path / f"c{clip_s}_{len(extra)}.mp4"
        VideoProcessor.create_synthetic_test_clip(clip, duration_s=clip_s, text="QC")
        spec = {"id": "S1", "dialogue": "", "staging": {"kind": "source_action"}, "audio_mode": "SILENT_ACTION",
                "duration_s": 10.0, "target_trim_duration_s": 5.0, **extra}
        res = FilmQCEngine.evaluate_generated_clip(clip, spec, min_duration_s=2.0)
        return res["metrics"]["trim_window"]["trim_out_s"]

    assert trim_out(8.0, short_use=True) == pytest.approx(5.0, abs=0.01)    # opted-in project: the 5 s hold
    assert trim_out(8.0) == pytest.approx(8.0, abs=0.2)                      # legacy shape: the whole clip, as before


def test_min_duration_relaxation_needs_the_short_use_marker():
    m = FilmQCEngine.min_duration_for_shot
    sil = {"audio_mode": "SILENT_ACTION", "duration_s": 10.0, "target_trim_duration_s": 3.5}
    assert m(sil) == 3.0                                  # legacy shape: unchanged
    assert m({**sil, "short_use": True}) == 2.5           # short use cut from a 10 s take


def test_new_bibles_carry_the_setting_and_a_rerun_never_flips_an_existing_one(tmp_path):
    import json
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as sc

    assert sc.request_10s_for_project(tmp_path) is True                       # no bible yet: a new project
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {}}), encoding="utf-8")
    assert sc.request_10s_for_project(tmp_path) is False                      # existing project without the key
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {"muse_request_10s": True}}), encoding="utf-8")
    assert sc.request_10s_for_project(tmp_path) is True
