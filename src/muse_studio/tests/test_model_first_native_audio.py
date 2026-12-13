"""Regression coverage for model-first native audio at the compile, QC and fact-audit boundaries."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import dailies_recut, model_first_contracts, story_fact_audit
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.spoken_line import source_key
from muse_studio.tests.test_model_first_studio_v1 import _platform_bible, _platform_scene_packages, _valid_two_shots
from studio_face import face_identity, speaker_lip

ARTHUR = "CHAR_ARTHUR"
ELENA = "CHAR_ELENA"
VO = "The balance was $24,800."


def _write_json(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_compile_model_first_audio_and_review_beats(tmp_path):
    bible = _platform_bible()
    first, second = _valid_two_shots()
    first["narration"] = "Source description only."
    second.pop("dialogue")
    second.pop("speaker_id")
    second["narration"] = VO
    second["prompt_authored"]["video_prompt"] = (
        "16:9 85mm slow physical dolly push-in on Arthur. His lips stay closed. "
        f'An offscreen narrator says in English, "{VO}"'
    )
    _write_json(tmp_path / "story_bible.json", bible)
    _write_json(tmp_path / "scene_packages.json", _platform_scene_packages())

    result = model_first_contracts.compile_authored_contracts(tmp_path, authored_doc=[first, second])
    assert result["ok"]
    dialogue, vo = json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    assert dialogue["audio_mode"] == "NATIVE_DIALOGUE"
    assert dialogue["lip_visibility"] == "on_camera"
    assert dialogue["speaker_in_frame"] is True
    assert dialogue["voice_character_id"] == ELENA != dialogue["primary_character_id"]
    assert dialogue["voiceover_text"] is None
    assert dialogue["narration"] == first["narration"]

    assert vo["audio_mode"] == "NATIVE_OFFSCREEN_VO"
    assert vo["dialogue"] is None and vo["voiceover_text"] == VO
    assert vo["lip_visibility"] == "none"
    assert FilmQCEngine.validate_shot_preflight({**vo, "first_frame_path": None}) == (True, [])

    beats = json.loads((tmp_path / "beats.json").read_text(encoding="utf-8"))["beats"]
    assert beats[0]["audio_mode"] == "NATIVE_DIALOGUE" and beats[0]["speaker_id"] == ELENA
    assert beats[1]["scene_turn"] is True and beats[1]["voiceover_text"] == VO
    assert beats[1]["audio_mode"] == "NATIVE_OFFSCREEN_VO"

    eval_shot = cli._qc_eval_shot(vo, tmp_path, {"world_rules": {"asr_currency_norm_v1": True}}, [], None, None, None, False)
    assert eval_shot["world_rules"]["asr_currency_norm_v1"] is True


def test_compile_dialogue_reaction_uses_the_visible_listener(tmp_path):
    bible = _platform_bible()
    first, second = _valid_two_shots()
    first["editorial_sound"]["off_lip_reaction"] = True
    second["speaker_id"] = ELENA
    _write_json(tmp_path / "story_bible.json", bible)
    _write_json(tmp_path / "scene_packages.json", _platform_scene_packages())
    assert model_first_contracts.compile_authored_contracts(tmp_path, authored_doc=[first, second])["ok"]
    shots = json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
    for shot, visibility, speaker_in_frame in zip(shots, ("back_of_speaker", "offscreen_speaker"), (True, False)):
        assert shot["lip_visibility"] == visibility
        assert shot["dialogue_lip_mode"] == "off_lip"
        assert shot["speaker_in_frame"] is speaker_in_frame
        assert shot["on_camera_listener"] == ARTHUR
        assert shot["speaker_id"] == shot["voice_character_id"] == ELENA


@pytest.fixture
def fake_clip_checks(monkeypatch):
    calls = {}

    def asr(_, text, **kwargs):
        calls["asr"] = text
        return {"passed": True, "wer": 0.0, "speech_start_s": 0.6, "speech_end_s": 3.6}

    def motion(*_, has_dialogue, **kwargs):
        calls["motion_checks_lips"] = has_dialogue
        return {}

    def audio(*_, has_dialogue, **kwargs):
        calls["audio_checks_lips"] = has_dialogue
        return {"rms_dbfs": -20.0, "mouth_motion_energy": 0.01 if has_dialogue else None}

    monkeypatch.setattr(FilmQCEngine, "probe_clip", lambda _: (
        {"duration": 5.0, "size_bytes": 200_000, "width": 1920, "height": 1080}, None,
    ))
    monkeypatch.setattr(FilmQCEngine, "verify_full_decode", lambda _: (True, ""))
    monkeypatch.setattr(FilmQCEngine, "analyze_temporal_motion_and_freeze", motion)
    monkeypatch.setattr(FilmQCEngine, "analyze_optical_flow", lambda _: {})
    monkeypatch.setattr(FilmQCEngine, "analyze_actor_visual_consistency", lambda *a, **kw: {})
    monkeypatch.setattr(FilmQCEngine, "verify_native_dialogue", asr)
    monkeypatch.setattr(FilmQCEngine, "analyze_audio_signal_and_lipsync", audio)
    monkeypatch.setattr(FilmQCEngine, "analyze_spatial_continuity", lambda *a, **kw: {})
    monkeypatch.setattr(FilmQCEngine, "detect_hard_cuts", lambda _: {"cuts": []})
    monkeypatch.setattr(FilmQCEngine, "detect_stray_speech", lambda *a, **kw: calls.setdefault("stray", {}))
    monkeypatch.setattr(face_identity, "run_gate", lambda *a, **kw: {"status": "PASS"})
    return calls


@pytest.mark.parametrize(("lip_visibility", "coverage", "speaker_visible"), [
    ("on_camera", "speaker", True),
    ("clear", "speaker", True),
    ("offscreen_speaker", "listener", False),
    ("none", "listener", False),
])
def test_qc_checks_the_correct_visible_role(monkeypatch, fake_clip_checks, lip_visibility, coverage, speaker_visible):
    def check_speaker(_, shot, chars, ctx, start, end):
        assert (start, end) == (0.6, 3.6)
        cid, _ = speaker_lip.shot_speaker(shot, chars)
        return {"status": "PASS", "speaker": cid}

    def check_listener(_, shot, ctx, start, end):
        assert (start, end) == (0.6, 3.6)
        return {"status": "PASS", "listener": shot.get("on_camera_listener")}

    monkeypatch.setattr(speaker_lip, "speaker_lip_check", check_speaker)
    monkeypatch.setattr(speaker_lip, "listener_silence_check", check_listener)
    shot = {
        "model_first_authored": True,
        "audio_mode": "DIALOGUE" if lip_visibility in ("clear", "none") else "NATIVE_DIALOGUE",
        "dialogue": "Close the gate.",
        "speaker_id": ELENA,
        "primary_character_id": ARTHUR,
        "characters_present": [ARTHUR, ELENA] if speaker_visible else [ARTHUR],
        "lip_visibility": lip_visibility,
        "enforce_lipsync_qc": True,
        "face_gate": {"anchors": {ARTHUR: [], ELENA: []}},
    }
    if lip_visibility == "offscreen_speaker":
        shot["on_camera_listener"] = ARTHUR
    result = FilmQCEngine.evaluate_generated_clip(Path("sample.mp4"), shot)
    assert result["metrics"]["speaker_lip"] == {"status": "PASS", coverage: ELENA if coverage == "speaker" else ARTHUR}
    assert fake_clip_checks == {
        "asr": "Close the gate.", "motion_checks_lips": speaker_visible, "audio_checks_lips": speaker_visible,
    }
    assert any("DEFECT_LIPSYNC_FROZEN_MOUTH" in d for d in result["defects"]) is speaker_visible


@pytest.mark.parametrize("mode", ["NATIVE_OFFSCREEN_VO", "VOICEOVER", "HYBRID_VO"])
def test_qc_native_vo_uses_its_own_text_and_hybrid_has_no_native_voiceover(fake_clip_checks, mode):
    shot = {
        "audio_mode": mode, "voiceover_text": VO, "narration": VO,
        "lip_visibility": "clear", "enforce_lipsync_qc": True,
    }
    if mode == "NATIVE_OFFSCREEN_VO":
        # A valid R2 clean-dialogue key must never override the independently authored VO.
        shot.update(dialogue="(Quietly) Close the gate.", spoken_line="Close the gate.")
        shot["spoken_line_src"] = source_key(shot["dialogue"])
    result = FilmQCEngine.evaluate_generated_clip(Path("sample.mp4"), shot)
    assert fake_clip_checks["motion_checks_lips"] is fake_clip_checks["audio_checks_lips"] is False
    assert not any("DEFECT_LIPSYNC_FROZEN_MOUTH" in d for d in result["defects"])
    if mode == "HYBRID_VO":
        assert "asr" not in fake_clip_checks and "stray" in fake_clip_checks
        assert "dialogue_qc" not in result["metrics"]
    else:
        assert fake_clip_checks["asr"] == VO and "stray" not in fake_clip_checks
        assert result["metrics"]["speaker_lip"] == {"status": "SKIPPED_BY_DESIGN", "reason": "NATIVE_OFFSCREEN_VO"}
        assert result["metrics"]["trim_window"]["trim_out_s"] >= 3.6


@pytest.mark.parametrize("mode", ["NATIVE_OFFSCREEN_VO", "VOICEOVER"])
def test_master_counts_only_the_native_vo_facts_that_survive_the_trim(tmp_path, mode):
    project = tmp_path
    source = project / "source_original.fountain"
    source.write_text("INT. ROOM - NIGHT\n\nNARRATOR\nThe balance was $24,800.\n", encoding="utf-8")
    _write_json(project / "story_bible.json", {"source_script_path": str(source)})
    _write_json(project / "shots_manifest.json", {"shots": [{
        "shot_id": "S1", "audio_mode": mode, "voiceover_text": VO, "narration": VO,
    }]})
    master = project / "master.mp4"
    master.write_bytes(b"master fixture")
    _write_json(project / "master_lock.json", {
        "master_mp4": master.name, "size_bytes": master.stat().st_size,
        "sha256": hashlib.sha256(master.read_bytes()).hexdigest(), "super_log": [],
        "shot_timeline": [{
            "shot_id": "S1", "start_s": 0.0, "end_s": 2.0, "duration_s": 2.0,
            "trim_in_s": 1.0, "trim_out_s": 3.0,
        }],
    })

    plan = story_fact_audit.audit_project(project, plan_only=True)
    assert plan["verification_status"] == "PASS"
    assert plan["facts"][0]["carriers"] == [{"shot_id": "S1", "field": "voiceover_text"}]

    no_asr = story_fact_audit.audit_project(project, master_path=master)
    assert no_asr["verification_status"] == "FAIL"
    assert no_asr["asr_unverified_shots"] == ["S1"]

    def audit_word(word, start_s, end_s):
        _write_json(project / "qc_audit_report.json", {"per_shot_qc": {"S1": {"metrics": {
            "dialogue_qc": {"words": [
                {"word": "balance", "start": 1.1, "end": 1.5},
                {"word": word, "start": start_s, "end": end_s},
            ]},
        }}}})
        return story_fact_audit.audit_project(project, master_path=master)

    cut = audit_word("$24,800", 3.1, 3.8)
    assert cut["verification_status"] == "FAIL" and cut["trimmed_out_shots"] == ["S1"]
    assert audit_word("$12,000", 1.5, 2.3)["verification_status"] == "FAIL"
    kept = audit_word("$24,800", 1.5, 2.3)
    assert kept["verification_status"] == "PASS"
    assert kept["facts"][0]["carriers"] == [{"shot_id": "S1", "field": "voiceover_text"}]



def test_dailies_recut_protects_native_vo_within_the_qc_window(tmp_path):
    _write_json(tmp_path / "shots_manifest.json", {"shots": [{
        "shot_id": "S1", "audio_mode": "NATIVE_OFFSCREEN_VO", "voiceover_text": VO,
    }]})
    _write_json(tmp_path / "qc_audit_report.json", {"per_shot_qc": {"S1": {"metrics": {
        "trim_window": {"trim_in_s": 0.0, "trim_out_s": 5.0},
        "dialogue_qc": {"speech_start_s": 0.6, "speech_end_s": 3.6},
    }}}})

    with pytest.raises(ValueError, match="RECUT_CLIPS_SPOKEN_DIALOGUE"):
        dailies_recut.apply_scene_recut(tmp_path, {
            "reviewer": "fixture", "selects": {"S1": {"in_s": 0.5, "out_s": 2.5}},
        })
    result = dailies_recut.apply_scene_recut(tmp_path, {
        "reviewer": "fixture", "selects": {"S1": {"in_s": 0.5, "out_s": 3.8}},
    })
    assert result["applied_count"] == 1


def test_hybrid_narration_lane_reports_overlap_with_native_vo(tmp_path):
    wav = tmp_path / "hybrid.wav"
    warnings = []
    lane = MasterAssembler._place_narration_lane(
        [{"shot_id": "S1", "shot_start_s": 0.0, "vo_dur_s": 4.0}],
        {"S1": (wav, 4.0)},
        [{"shot_id": "S1", "start_s": 0.0, "duration_s": 3.0},
         {"shot_id": "S2", "start_s": 3.0, "duration_s": 3.0}],
        [{"shot_id": "S1", "audio_mode": "HYBRID_VO"},
         {"shot_id": "S2", "audio_mode": "NATIVE_OFFSCREEN_VO", "voiceover_text": VO}],
        [], [], [], film_end_s=6.0, qc_warnings=warnings,
    )
    assert lane["dialogue_overlaps"] == ["S1->S2"]
    assert warnings == ["narration_overlaps_dialogue:S1->S2"]
