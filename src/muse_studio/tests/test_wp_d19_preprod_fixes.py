"""WP-D19: pipeline defects D1-D3, D5-D9 of the farmer25_s3 phase-1 run (see the project defect ledger).
Offline: tmp_path only, no provider, no browser."""

import json
from pathlib import Path

import pytest

from muse_studio.core import preprod as pp
from muse_studio.core import preprod_review as rv
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_preprod_fast import _bible, _fake_answers, _good_beats, _prepared, _write
from muse_studio.tests.test_preprod_review import _beat_mini, _bible_mini, _classes, _finished, _load, _write_lens_answers


def _answers(tmp_path):
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    return P, man, segs


def _seed(P, rules):
    (P / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")


# ---------------------------------------------------------------------------------------------------- D1
def test_d1_plain_compile_after_finish_keeps_the_generability_ratings(tmp_path):
    P = _finished(tmp_path)
    before = {s["shot_id"]: s["generability"] for s in _load(P, "shots_manifest.json")["shots"]}
    assert before and all(before.values())
    ScreenplayCompiler.compile_project_dir(P, story_bible_path=P / "story_bible.json", beats_path=P / "beats.json")
    after = {s["shot_id"]: s.get("generability") for s in _load(P, "shots_manifest.json")["shots"]}
    assert after == before


def test_d1_compile_of_a_project_never_rated_stays_unrated(tmp_path):
    P = _finished(tmp_path)
    (P / "shots_manifest.json").unlink()
    ScreenplayCompiler.compile_project_dir(P, story_bible_path=P / "story_bible.json", beats_path=P / "beats.json")
    shots = [s for s in _load(P, "shots_manifest.json")["shots"] if "__" not in s["shot_id"]]  # fill shots self-rate
    assert shots and not any(s.get("generability") for s in shots)


# ---------------------------------------------------------------------------------------------------- D2 / D3
def test_d2_finish_carries_the_flags_of_a_seed_bible_without_force(tmp_path):
    P, man, segs = _answers(tmp_path)
    _seed(P, {"muse_request_10s": True, "director_pass": False, "take_chaining_v1": True})
    rules = pp.merge_answers(P, man, segs)[0]["world_rules"]
    assert rules["director_pass"] is False and rules["muse_request_10s"] is True
    assert rules["take_chaining_v1"] is True


def test_d3_a_seed_bible_that_holds_only_world_rules_does_not_trip_the_overwrite_guard(tmp_path):
    P, man, segs = _answers(tmp_path)
    _seed(P, {"muse_request_10s": True, "director_pass": True})
    code, rep = pp.finish(P)
    assert code == 0, rep.get("error")
    bible = _load(P, "story_bible.json")
    assert bible["world_rules"]["muse_request_10s"] is True and bible["world_rules"]["director_pass"] is True
    assert bible["characters"]


def test_d3_an_authored_bible_is_still_protected(tmp_path):
    P, man, segs = _answers(tmp_path)
    (P / "story_bible.json").write_text(json.dumps({"world_rules": {"x": 1}, "characters": [{"id": "C"}]}),
                                        encoding="utf-8")
    code, rep = pp.finish(P)
    assert code == 5 and "--force" in rep["error"]


def test_d2_cli_flag_overrides_beat_the_seed(tmp_path):
    P, man, segs = _answers(tmp_path)
    _seed(P, {"muse_request_10s": True, "director_pass": True})
    rules = pp.merge_answers(P, man, segs, {"director_pass": False, "muse_request_10s": None})[0]["world_rules"]
    assert rules["director_pass"] is False and rules["muse_request_10s"] is True


# ---------------------------------------------------------------------------------------------------- D5
def test_d5_chunk_and_bible_task_text_word_the_picture_and_the_listener(tmp_path):
    P, man, segs = _prepared(tmp_path)
    chunk = Path(man["chunks"][0]["task"]).read_text(encoding="utf-8")
    bible = Path(man["bible"]["task"]).read_text(encoding="utf-8")
    assert "the listener" in chunk and "off-screen" in chunk
    assert "axis_gaze" in chunk and "reverse shot" in chunk
    assert "narration and dialogue do not count" in chunk
    assert "Word each as the picture" in bible and "action_summary" in bible


# ---------------------------------------------------------------------------------------------------- D6
def test_d6_a_fact_carried_only_by_the_voice_is_a_warn_not_a_hard():
    bible = _bible_mini()
    bible["must_show"] = [{"what": "the deadline of 24800 dollars", "chapter_id": "CH01"}]
    beats = [_beat_mini("B01", narration=["The deadline of 24800 dollars."])]
    found = rv.code_checks(beats, bible)
    assert "MUST_SHOW_VOICE_ONLY" in _classes(found, "WARN")
    assert "MUST_SHOW_UNSHOWN" not in _classes(found)


def test_d6_a_fact_nobody_carries_stays_hard_and_a_picture_still_passes():
    bible = _bible_mini()
    bible["must_show"] = [{"what": "the deadline of 24800 dollars", "chapter_id": "CH01"}]
    assert "MUST_SHOW_UNSHOWN" in _classes(rv.code_checks([_beat_mini("B01")], bible), "HARD")
    shown = [_beat_mini("B01", action_summary="Andre reads the deadline of 24800 dollars on the notice.")]
    found = rv.code_checks(shown, bible)
    assert "MUST_SHOW_UNSHOWN" not in _classes(found) and "MUST_SHOW_VOICE_ONLY" not in _classes(found)


# ---------------------------------------------------------------------------------------------------- D7
_OVERLAP_SRT = """1
00:00:00,000 --> 00:00:05,000
Bryce was sitting on a weight bench,

2
00:00:01,000 --> 00:00:08,000
phone in hand. He looked up and grinned.

3
00:00:05,000 --> 00:00:10,000
Well, well, look who finally

4
00:00:08,000 --> 00:00:11,400
I'll take it. Three words.

5
00:00:10,000 --> 00:00:12,000
Quiet.

6
00:00:11,400 --> 00:00:14,000
Flat.

7
00:00:14,000 --> 00:00:18,000
Andre's father had worked the land

8
00:00:16,000 --> 00:00:21,000
Holden Combat Academy stood ahead.
"""


def test_d7_overlapping_cue_of_another_speaker_stays_a_separate_turn(tmp_path):
    segs, _ = pp.segment_srt(_write(tmp_path, _OVERLAP_SRT))
    texts = [s["text"] for s in segs]
    assert "Well, well, look who finally" in texts
    i = texts.index("I'll take it.")
    assert segs[i]["turn_start"] is True and segs[i]["overlap_split"] is True
    assert not any("finally I'll" in t for t in texts)


def test_d7_rolling_captions_and_proper_nouns_are_not_split(tmp_path):
    segs, _ = pp.segment_srt(_write(tmp_path, _OVERLAP_SRT))
    texts = [s["text"] for s in segs]
    assert "Bryce was sitting on a weight bench, phone in hand." in texts
    assert any("Andre's father had worked the land Holden Combat Academy" in t for t in texts)
    assert sum(1 for s in segs if s.get("overlap_split")) == 1


def test_d7_prepare_manifest_lists_the_split_segments(tmp_path):
    P = tmp_path / "proj"
    man = pp.prepare(P, _write(tmp_path, _OVERLAP_SRT))
    assert len(man["overlap_splits"]) == 1
    seg = next(s for s in json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
               if s["id"] == man["overlap_splits"][0])
    assert seg["text"] == "I'll take it."


# ---------------------------------------------------------------------------------------------------- D8
def test_d8_a_patch_is_applied_once_and_a_lead_edit_is_never_overwritten(tmp_path):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    first = _load(P, "beats.json")[0]
    patch_text = "Andre waits quietly by the ropes, hands at his sides."
    _write_lens_answers(P, {("continuity", first["chapter_id"]): [
        {"beat_id": first["beat_id"], "severity": "HARD", "class": "CUSTODY", "finding": "hands unclear",
         "patch": {"action_summary": patch_text}}]})
    code, rep = rv.review_gate(P)
    assert code == 0 and _load(P, "beats.json")[0]["action_summary"] == patch_text
    # the lead edits the beat afterwards; a second full review must keep the edit and not call the patch open
    beats = _load(P, "beats.json")
    beats[0]["action_summary"] = "Andre steps to the ropes, towel in his hands."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    code, rep = rv.review_gate(P)
    assert _load(P, "beats.json")[0]["action_summary"] == "Andre steps to the ropes, towel in his hands."
    row = next(f for f in rep["findings"] if f["class"] == "CUSTODY")
    assert row["status"] == "fixed" and rep["summary"]["hard_open"] == 0


# ---------------------------------------------------------------------------------------------------- D9
def test_d9_treatment_score_line_follows_audio_policy_and_claims_no_climax(tmp_path):
    bible = _bible()
    bible["world_rules"]["audio_policy"] = "Native clip audio carries dialogue and sound; no voice-over."
    bible["treatment"]["restraint_rules"] = ["Keep the porch quiet with minimal score", "Andre never boasts"]
    path = tmp_path / "treatment.md"
    pp._write_treatment(path, bible)
    text = path.read_text(encoding="utf-8")
    assert "Score: none" in text and "minimal score" not in text and "Andre never boasts" in text
    assert "climax_beats" not in text and "Climax" not in text


def test_d9_a_score_policy_keeps_its_wording(tmp_path):
    bible = _bible()
    bible["world_rules"]["audio_policy"] = "Sparse piano score under the dialogue."
    path = tmp_path / "treatment.md"
    pp._write_treatment(path, bible)
    assert "Score: as the audio policy states: Sparse piano score" in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------------------- review fixes
_STILL = {"shot_id": "S1", "action_summary": "Andre looks at the ropes.", "opening_state": "Andre stands still.",
          "characters_present": ["CHAR_A"]}


def _rated_once(tmp_path, *shots):
    (tmp_path / "shots_manifest.json").write_text(json.dumps({"shots": list(shots)}), encoding="utf-8")


def test_d1_the_rating_a_beat_carries_is_never_lowered(tmp_path):
    _rated_once(tmp_path, {**_STILL, "generability": pp.rate_shot(_STILL, {})})
    new = {"shots": [{**_STILL, "generability": {"level": "RED", "reason": "crowd", "source": "beat"}}]}
    assert pp.keep_ratings(tmp_path, new, {})
    kept = new["shots"][0]["generability"]
    assert kept["level"] == "RED" and kept["rated_by"] == pp.RULES_RATER and kept["reasons"]
    assert new["generability_summary"]["RED"] == 1


def test_d1_a_manual_rating_is_kept_only_while_the_rated_content_is_unchanged(tmp_path):
    manual = {"level": "GREEN", "rated_by": "lead"}
    other = {**_STILL, "shot_id": "S0"}
    _rated_once(tmp_path, {**other, "generability": pp.rate_shot(other, {})}, {**_STILL, "generability": manual})
    same = {"shots": [dict(_STILL)]}
    assert pp.keep_ratings(tmp_path, same, {}) and same["shots"][0]["generability"] == manual
    changed = {"shots": [{**_STILL, "action_summary": "He drops a coin."}]}
    assert pp.keep_ratings(tmp_path, changed, {}) and changed["shots"][0]["generability"]["level"] == "RED"


def test_d2_the_seed_wins_over_the_answer_and_survives_a_second_finish(tmp_path):
    P, man, segs = _answers(tmp_path)
    _seed(P, {"audio_policy": "Native clip audio only, seed wording.", "my_flag_v1": True})
    for _ in range(2):
        code, rep = pp.finish(P)
        assert code == 0, rep.get("error")
        rules = _load(P, "story_bible.json")["world_rules"]
        assert rules["audio_policy"] == "Native clip audio only, seed wording." and rules["my_flag_v1"] is True
    assert "Score: none" in (P / "treatment.md").read_text(encoding="utf-8")


def test_d7_a_dangling_word_or_honorific_continues_and_a_quote_still_opens_a_line():
    assert not pp._overlap_starts_new_speaker("The clerk handed the envelope to", "Mr. Holden.", 3.0)
    assert not pp._overlap_starts_new_speaker("The clerk handed it straight over", "Mr. Holden.", 3.0)
    assert pp._overlap_starts_new_speaker("Well, well, look who finally", '"I will take it."', 3.0)


def test_d9_a_no_voice_over_policy_that_allows_music_keeps_its_score():
    line = pp.score_line("Native audio; no VO, sparse music under dialogue.")
    assert line.startswith("Score: as the audio policy states")
    assert pp.score_line("Native clip audio only. No added music.").startswith("Score: none")


def _patched_review(tmp_path, patch):
    P = _finished(tmp_path)
    rv.review_prepare(P)
    first = _load(P, "beats.json")[0]

    def answer(p):
        _write_lens_answers(P, {("continuity", first["chapter_id"]): [
            {"beat_id": first["beat_id"], "severity": "HARD", "class": "CUSTODY", "finding": "hands unclear",
             "patch": p}]})

    answer(patch)
    return P, answer


def test_d8_a_patch_whose_beats_save_failed_is_applied_by_the_next_review(tmp_path, monkeypatch):
    text = "Andre waits quietly by the ropes, hands at his sides."
    P, _ = _patched_review(tmp_path, {"action_summary": text})
    real = pp._write_json

    def broken(path, obj):
        if Path(path).name == "beats.json":
            raise OSError("disk full")
        return real(path, obj)

    monkeypatch.setattr(pp, "_write_json", broken)
    with pytest.raises(OSError):
        rv.review_gate(P)
    monkeypatch.setattr(pp, "_write_json", real)
    rv.review_gate(P)
    assert _load(P, "beats.json")[0]["action_summary"] == text


def test_d8_a_lead_edit_is_recompiled_and_stays_protected_from_finish(tmp_path):
    P, _ = _patched_review(tmp_path, {"action_summary": "Andre waits quietly by the ropes, hands at his sides."})
    code, rep = rv.review_gate(P)
    assert code == 0 and rep["checks_version"] == rv.CHECKS_VERSION
    beats = _load(P, "beats.json")
    edit = "Andre steps to the ropes, a towel over his shoulder."
    beats[0]["action_summary"] = edit
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    rv.review_gate(P)
    shot = next(s for s in _load(P, "shots_manifest.json")["shots"] if s["beat_id"] == beats[0]["beat_id"])
    assert shot["action_summary"] == edit and _load(P, "beats.json")[0]["action_summary"] == edit
    code, rep = pp.finish(P)
    assert code == 5 and "--force" in rep["error"]


def test_d8_the_same_patch_in_other_casing_is_not_applied_again(tmp_path):
    P, answer = _patched_review(tmp_path, {"framing": "Wide Shot"})
    rv.review_gate(P)
    beats = _load(P, "beats.json")
    assert beats[0]["framing"] == "Wide Shot"
    beats[0]["framing"] = "Close-up"
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    answer({"framing": " wide shot "})
    rv.review_gate(P)
    assert _load(P, "beats.json")[0]["framing"] == "Close-up"
