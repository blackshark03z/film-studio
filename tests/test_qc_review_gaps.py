"""QC/review gaps of the 2026-11-26 pipeline review: meaning guard (M2), per-speaker lip check and keyframe identity
(finding 6), story-fact carrier audit (finding 1). Pure tests: no face models, no ASR, no clips."""
from __future__ import annotations

import numpy as np
import pytest

from film_pipeline.agentic import kf_check as KC
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core import story_fact_audit as SFA
from studio_face import speaker_lip as SL


# ---------------------------------------------------------------------------------------------- meaning guard (M2)
@pytest.mark.parametrize("expected, heard, reason", [
    ("I will not sell this farm.", "I will sell this farm.", "NEGATION_MISMATCH"),
    ("You can't stay here.", "You can stay here.", "NEGATION_MISMATCH"),
    ("We have thirty days.", "We have three days.", "NUMBER_MISMATCH"),
    ("Deborah, listen to me.", "Debra listen to me.", None),
])
def test_meaning_guard_flags_meaning_changes(expected, heard, reason):
    res = FilmQCEngine.meaning_guard(expected, heard)
    if reason is None:
        assert res["passed"], res
    else:
        assert not res["passed"] and any(r.startswith(reason) for r in res["reasons"]), res


def test_meaning_guard_accepts_digits_for_number_words():
    assert FilmQCEngine.meaning_guard("We have thirty days.", "We have 30 days.")["passed"]


# ---------------------------------------------------------------------------------------------- speaker lip
CHARS = [{"id": "CHAR_DEBORAH", "name": "Deborah Quinn"}, {"id": "CHAR_ANDRE", "name": "Andre Quinn"},
         {"id": "CHAR_DOG", "name": "Rex", "species": "dog"}]


def _shot(**kw):
    base = {"shot_id": "S1", "dialogue": "Hi.", "audio_mode": "NATIVE_DIALOGUE",
            "characters_present": ["CHAR_DEBORAH", "CHAR_ANDRE"]}
    return {**base, **kw}


@pytest.mark.parametrize("shot, want", [
    (_shot(speaker_id="CHAR_ANDRE"), ("CHAR_ANDRE", "speaker_id")),
    (_shot(speaker="Deborah Quinn"), ("CHAR_DEBORAH", "speaker_name")),
    (_shot(speaker="Andre"), ("CHAR_ANDRE", "speaker_name_partial")),
    (_shot(speaker="Quinn"), (None, "SPEAKER_UNRESOLVED")),
    (_shot(primary_character_id="CHAR_DEBORAH"), ("CHAR_DEBORAH", "primary_character_id")),
    (_shot(speaker="Andre Quinn", characters_present=["CHAR_DEBORAH"]), (None, "SPEAKER_OFFSCREEN")),
    (_shot(audio_mode="SILENT_ACTION", primary_character_id="CHAR_DEBORAH"), (None, "NO_SPEAKER")),
])
def test_shot_speaker(shot, want):
    assert SL.shot_speaker(shot, CHARS) == want


def test_chars_from_ctx_resolves_full_speaker_label_by_id_word():
    ctx = {"anchors": {"CHAR_DEBORAH": [["a.png", "x"]], "CHAR_ANDRE": [["b.png", "y"]]}}
    chars = SL.chars_from_ctx(_shot(), ctx)
    assert {c["name"] for c in chars} == {"deborah", "andre"}
    assert SL.shot_speaker(_shot(speaker="Deborah Quinn"), chars) == ("CHAR_DEBORAH", "speaker_name_within")
    assert SL.shot_speaker(_shot(speaker="Quinn"), chars)[0] is None


def _crop(rng, mouth_amp):
    """Gray crop: sensor noise, a busier nose box (head/landmark jitter), the mouth box moving by ``mouth_amp``."""
    c = np.full((112, 112), 120.0, np.float32) + rng.normal(0, 4, (112, 112)).astype(np.float32)
    y0, y1, x0, x1 = SL.NOSE_BOX
    c[y0:y1, x0:x1] += rng.normal(0, 8, (y1 - y0, x1 - x0)).astype(np.float32)
    y0, y1, x0, x1 = SL.MOUTH_BOX
    c[y0:y1, x0:x1] += rng.normal(0, mouth_amp, (y1 - y0, x1 - x0)).astype(np.float32)
    return c


def _faces_fn(talker: str | None, n_frames: int = 12):
    """Two faces, embeddings one-hot per character; ``talker``'s mouth box changes a lot between frames."""
    rng = np.random.default_rng(7)
    embs = {"CHAR_DEBORAH": [1.0, 0.0], "CHAR_ANDRE": [0.0, 1.0]}
    frames = [(i / 12, i) for i in range(n_frames)]

    def faces(_frame):
        return [{"emb": e, "crop": _crop(rng, 60.0 if cid == talker else 0.0), "box": (0, 0, 100.0), "score": 0.9}
                for cid, e in embs.items()]
    refs = {cid: [e] for cid, e in embs.items()}
    return refs, (lambda *_a, **_k: frames), faces


def test_speaker_lip_pass_idle_and_wrong_mouth():
    shot = _shot(speaker="Deborah Quinn")
    refs, frames_fn, faces_fn = _faces_fn("CHAR_DEBORAH")
    res = SL.speaker_lip_check("x.mp4", shot, CHARS, None, 0.0, 1.0, refs=refs, frames_fn=frames_fn, faces_fn=faces_fn)
    assert res["status"] == SL.PASS, res
    refs, frames_fn, faces_fn = _faces_fn("CHAR_ANDRE")
    res = SL.speaker_lip_check("x.mp4", shot, CHARS, None, 0.0, 1.0, refs=refs, frames_fn=frames_fn, faces_fn=faces_fn)
    assert res["status"] == SL.WRONG and res["moving"] == ["CHAR_ANDRE"], res
    assert SL.warning_message(res).startswith("WRONG_MOUTH_MOVING")
    refs, frames_fn, faces_fn = _faces_fn(None)
    res = SL.speaker_lip_check("x.mp4", shot, CHARS, None, 0.0, 1.0, refs=refs, frames_fn=frames_fn, faces_fn=faces_fn)
    assert res["status"] == SL.IDLE, res
    assert SL.warning_message(res).startswith("SPEAKER_MOUTH_IDLE")


def test_speaker_lip_not_run_reasons():
    shot = _shot(speaker="Deborah Quinn")
    assert SL.speaker_lip_check("x.mp4", shot, CHARS, None, 1.0, 1.2)["reason"] == "NO_SPEECH_WINDOW"
    assert SL.speaker_lip_check("x.mp4", shot, CHARS, {"anchors": {}}, 0.0, 2.0)["reason"] == "NO_SPEAKER_ANCHOR"
    assert SL.speaker_lip_check("x.mp4", _shot(speaker="Quinn"), CHARS, None, 0.0, 2.0)["reason"] == "SPEAKER_UNRESOLVED"
    refs, frames_fn, _ = _faces_fn("CHAR_DEBORAH", n_frames=3)   # 2 pairs < MIN_PAIRS
    res = SL.speaker_lip_check("x.mp4", shot, CHARS, None, 0.0, 1.0, refs=refs, frames_fn=frames_fn,
                               faces_fn=lambda _f: [])
    assert res["status"] == SL.NOT_RUN and res["reason"] == "SPEAKER_FACE_NOT_SEEN"
    assert SL.warning_message(res) is None


# ---------------------------------------------------------------------------------------------- kf_check identity
KF_CHARS = [{"id": "CHAR_DEBORAH", "name": "Deborah Quinn"}, {"id": "CHAR_ANDRE", "name": "Andre Quinn"}]


def _face(cx, cid):
    other = "CHAR_ANDRE" if cid == "CHAR_DEBORAH" else "CHAR_DEBORAH"
    return {"cx": cx, "hr": 0.3, "score": 0.9, "cos": {cid: 0.7, other: 0.2}}


def _unknown(cx):
    return {"cx": cx, "hr": 0.3, "score": 0.9, "cos": {"CHAR_DEBORAH": 0.2, "CHAR_ANDRE": 0.2}}


def test_kf_identity_partial_is_not_pass():
    shot = {"shot_id": "S1", "characters_present": ["CHAR_DEBORAH", "CHAR_ANDRE"]}
    res = KC.judge_kf(shot, KF_CHARS, [_face(0.3, "CHAR_DEBORAH"), _unknown(0.7)])
    ident = res["items"]["identity"]
    assert ident["status"] == KC.NOT_RUN and ident["reasons"] == ["IDENTITY_PARTIAL:CHAR_ANDRE"]
    assert ident["confirmed"] == ["CHAR_DEBORAH"] and ident["missing"] == ["CHAR_ANDRE"]
    full = KC.judge_kf(shot, KF_CHARS, [_face(0.3, "CHAR_DEBORAH"), _face(0.7, "CHAR_ANDRE")])
    assert full["items"]["identity"]["status"] == KC.PASS


def test_kf_missing_speaker_blocks_pass():
    shot = {"shot_id": "S1", "characters_present": ["CHAR_DEBORAH", "CHAR_ANDRE"], "dialogue": "Hi.",
            "audio_mode": "NATIVE_DIALOGUE", "speaker": "Andre Quinn"}
    res = KC.judge_kf(shot, KF_CHARS, [_face(0.3, "CHAR_DEBORAH"), _unknown(0.7)])
    assert res["items"]["speaker"]["reasons"] == ["SPEAKER_NOT_SEEN:CHAR_ANDRE"]
    assert res["verdict"] == KC.NOT_RUN, res          # count PASS no longer covers the missing speaker
    ok = KC.judge_kf({**shot, "speaker": "Deborah Quinn"}, KF_CHARS, [_face(0.3, "CHAR_DEBORAH"), _unknown(0.7)])
    assert ok["items"]["speaker"]["status"] == KC.PASS and ok["verdict"] == KC.PASS


def test_kf_offscreen_speaker_is_not_blocking():
    shot = {"shot_id": "S1", "characters_present": ["CHAR_DEBORAH"], "dialogue": "Hi.",
            "audio_mode": "NATIVE_DIALOGUE", "speaker": "Andre Quinn"}
    res = KC.judge_kf(shot, KF_CHARS, [_face(0.5, "CHAR_DEBORAH")])
    assert res["items"]["speaker"] == {"status": KC.NOT_RUN, "reasons": ["SPEAKER_OFFSCREEN"]}
    assert res["verdict"] == KC.PASS


# ---------------------------------------------------------------------------------------------- story facts
def test_story_fact_audit_lists_s502_like_missing_facts():
    shots = [
        {"shot_id": "S502", "narration": "The bank gives them 30 days to pay $24,800 before the auction.",
         "audio_mode": "SILENT_ACTION"},
        {"shot_id": "S503", "dialogue": "Thirty days. That's all we got.", "audio_mode": "NATIVE_DIALOGUE",
         "narration": "Andre reads the letter."},
    ]
    res = SFA.audit(shots)
    missing = {(f["kind"], f["text"]) for f in res["facts"] if f["status"] == "MISSING_CARRIER"}
    kinds = {k for k, _ in missing}
    assert "MONEY" in kinds and "STAKE" in kinds, missing
    carried = [f for f in res["facts"] if f["status"] == "CARRIED"]
    assert any(f["kind"] == "DEADLINE" and f["carriers"][0]["shot_id"] == "S503" for f in carried), res["facts"]
    assert res["missing_by_shot"]["S502"] and res["missing_high"] >= 2


def test_story_fact_waiver_and_scene_card_carrier():
    shots = [{"shot_id": "S1", "narration": "They owe $24,800.", "story_fact_waivers": {"$24,800": "told in S9"}},
             {"shot_id": "S2", "scene_card_overlay": "FORECLOSURE AUCTION - 30 DAYS", "duration_s": 3.5}]
    facts = SFA.audit(shots)["facts"]
    assert {f["status"] for f in facts if f["kind"] == "MONEY"} == {"WAIVED"}


def test_story_fact_srt_cue_without_narration_is_a_source(tmp_path):
    srt = tmp_path / "x.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nNarrator: The auction is in two weeks.\n", encoding="utf-8")
    res = SFA.audit([{"shot_id": "S1", "dialogue": "Hello.", "audio_mode": "NATIVE_DIALOGUE"}], [], SFA._srt_cues(srt))
    miss = [f for f in res["facts"] if f["status"] == "MISSING_CARRIER"]
    assert miss and all(f["shot_id"] is None and f["srt_cue"] == 1 for f in miss)


# ---------------------------------------------------------------------------------------------- Codex review 2026-11-26
@pytest.mark.parametrize("expected, heard, reason", [
    ("We need one hundred dollars by Friday.", "We need one thousand dollars by Friday.", "NUMBER_MISMATCH"),
    ("We have seven days to pay the bank before the auction.",
     "We have days to pay the bank before the auction.", "NUMBER_MISMATCH"),
    ("I do not want to sell the farm today.", "I do not not want to sell the farm today.", "NEGATION_MISMATCH"),
    ("Andre, we need to sell the tractor before tomorrow.",
     "we need to sell the tractor before tomorrow.", "NAME_MISSING"),
    ("The bill is 1500 dollars and the bank wants it now.",
     "The bill is one thousand five hundred dollars and the bank wants it now.", None),
    ("I won't sell this farm.", "I wont sell this farm.", None),
    ("Listen, the bank called.", "Listen, the bank called.", None),
    ("Well, I can't.", "Well, I can't. Well, I can't.", None),
    ("Code 781 904.", "Code seven eight one nine oh four.", None),
    ("Seven.", "Seven. Seven.", None),
])
def test_meaning_guard_codex_cases(expected, heard, reason):
    res = FilmQCEngine.meaning_guard(expected, heard)
    if reason is None:
        assert res["passed"], res
    else:
        assert not res["passed"] and any(r.startswith(reason) for r in res["reasons"]), res


def test_number_values_parse():
    v = FilmQCEngine._number_values
    assert v("one thousand five hundred") == [1500] and v("1,500") == [1500] and v("5 thousand") == [5000]
    assert v("twenty one") == [21] and v("seven eight") == [7, 8] and v("a hundred and twenty") == [120]


def test_gate_5d_records_not_run_without_face_gate(tmp_path):
    from muse_studio.tests.test_v4_qc_engine import _make_panning_or_steady_clip
    clip, _ = _make_panning_or_steady_clip(tmp_path / "c.mp4", duration_s=3.0)
    res = FilmQCEngine.evaluate_generated_clip(
        clip, {"id": "S1", "dialogue": "We have thirty days.", "enforce_speaker_lip_qc": True}, min_duration_s=2.0)
    assert res["metrics"]["speaker_lip"] == {"status": "NOT_RUN", "reason": "NO_FACE_GATE_CONTEXT"}
    assert any(w.startswith("SPEAKER_LIP_NOT_RUN") for w in res["warnings"])


def test_story_fact_unit_must_match():
    shots = [{"shot_id": "S1", "narration": "The debt is 30 dollars."},
             {"shot_id": "S2", "dialogue": "I sold 30 cows.", "audio_mode": "NATIVE_DIALOGUE"}]
    money = [f for f in SFA.audit(shots)["facts"] if f["kind"] == "MONEY"]
    assert money and money[0]["status"] == "MISSING_CARRIER"


def test_story_fact_srt_fact_kept_when_narration_paraphrases(tmp_path):
    srt = tmp_path / "x.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nThe bank gives them 30 days before the auction.\n",
                   encoding="utf-8")
    shots = [{"shot_id": "S1", "narration": "The bank gives them a deadline before the auction."}]
    facts = SFA.audit(shots, [], SFA._srt_cues(srt))["facts"]
    assert any(f["kind"] == "DEADLINE" and f["srt_cue"] == 1 for f in facts), facts
    assert sum(f["kind"] == "STAKE" and f["stem"] == "auction" for f in facts) == 1      # deduped by fact


def test_story_fact_missing_srt_is_reported_not_raised(tmp_path):
    (tmp_path / "shots_manifest.json").write_text('{"shots": [{"shot_id": "S1", "narration": "They owe $5."}]}',
                                                  encoding="utf-8")
    res = SFA.audit_project(tmp_path, tmp_path / "nope.srt")
    assert res["srt_error"].startswith("FileNotFoundError") and res["facts_total"] >= 1


def test_story_fact_tool_refuses_out_inside_project(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "sfa_tool", Path(__file__).resolve().parents[1] / "tools" / "story_fact_audit.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    man = tmp_path / "shots_manifest.json"
    man.write_text('{"shots": []}', encoding="utf-8")
    with pytest.raises(SystemExit):
        tool.main([str(tmp_path), "--out", str(man)])
    assert man.read_text(encoding="utf-8") == '{"shots": []}'
    out = tmp_path.parent / f"{tmp_path.name}_facts.json"
    assert tool.main([str(tmp_path), "--out", str(out)]) == 0 and out.is_file()
    doc = __import__("json").loads(out.read_text(encoding="utf-8"))
    assert "srt_error" in doc
    assert tool.main([str(tmp_path), "--out", str(out), "--fail-on-missing-high"]) == 1


@pytest.mark.parametrize("expected, heard, reason", [
    ("Not now.", "Not not now now.", "NEGATION_MISMATCH"),
    ("1500 dollars.", "1,500 dollars. 1,500 dollars.", None),
    ("The rate is 1.5 percent.", "The rate is 15 percent.", "NUMBER_MISMATCH"),
    ("The rate is 1.5 percent.", "The rate is one point five percent.", None),
    ("It's 2024.", "It's twenty twenty four.", None),
    ("Back in 2005.", "Back in twenty oh five.", None),
])
def test_meaning_guard_r2_medium_repros(expected, heard, reason):
    res = FilmQCEngine.meaning_guard(expected, heard)
    if reason is None:
        assert res["passed"], res
    else:
        assert not res["passed"] and any(r.startswith(reason) for r in res["reasons"]), res


def test_story_fact_word_grand_and_mixed_digit_scale(tmp_path):
    r1 = SFA.audit([
        {"shot_id": "S1", "narration": "They owe twenty four grand."},
        {"shot_id": "S2", "dialogue": "We have 24000 days.", "audio_mode": "NATIVE_DIALOGUE"},
    ])
    money = [f for f in r1["facts"] if f["kind"] == "MONEY"]
    assert len(money) == 1 and money[0]["value"] == 24000 and money[0]["status"] == "MISSING_CARRIER", r1["facts"]

    r2 = SFA.audit([
        {"shot_id": "S1", "narration": "They owe $24000."},
        {"shot_id": "S2", "dialogue": "We owe 24 thousand dollars.", "audio_mode": "NATIVE_DIALOGUE"},
    ])
    m2 = [f for f in r2["facts"] if f["kind"] == "MONEY"]
    assert len(m2) == 1 and m2[0]["status"] == "CARRIED", r2["facts"]

