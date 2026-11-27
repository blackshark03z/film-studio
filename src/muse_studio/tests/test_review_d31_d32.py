"""D31 / D32: two pipeline holes the farmer25_s3 review run found in the lens step. Offline: tmp_path only.

D31: a continuity-lens patch set a gaze against the bible axis (AXIS_MISMATCH, B032). Patches were applied without the
deterministic checks and the defect only showed in the next code pass. D32: the story_flow lens saw one chapter view and
called a must_show missing that a beat of another chapter already shows (B034).
"""

import json
from pathlib import Path

import pytest

from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_review import _finished, _load, _write_lens_answers
from muse_studio.tests.test_review_s1_v1 import _answer, _lens_rows, _project, _rules

PASTOR = "Pastor Moore watches Andre work the heavy bag from the barn door."
PASTOR_ITEM = "Pastor Moore watching Andre work the bag from the barn door"


def _beat(P, bid):
    return next(b for b in _load(P, "beats.json") if b["beat_id"] == bid)


def _gaze_row(gaze, bid="B006", cls="GAZE_DRIFT"):
    return {"beat_id": bid, "severity": "WARN", "class": cls, "finding": "eyes do not meet", "patch": {"gaze": gaze}}


def _task_text(P, lens="continuity", ch="CH01"):
    return (rv.review_dir(P) / f"review_{lens}_{ch}_task.md").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ D31
@pytest.mark.parametrize("flag", [None, True])
def test_a_patch_that_breaks_the_bible_axis_is_rejected_before_it_is_applied(tmp_path, flag):
    P = _project(tmp_path, flag=flag)
    before = _beat(P, "B006")["gaze"]
    assert before == "looking screen-right toward Bryce Holden"    # Andre's bible axis_gaze is screen-right
    _answer(P, _gaze_row("looking screen-left toward Bryce Holden"), lens="continuity")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_REJECTED, rep["summary"]
    errs = rep["lens_answers"]["rejected"]["review_continuity_CH01.json"]
    assert "patch rejected" in errs[0] and "AXIS_MISMATCH" in errs[0] and "B006" in errs[0]
    assert _beat(P, "B006")["gaze"] == before                       # never written
    assert not any(f.get("note") == "introduced by the fix round" for f in rep.get("findings", []))
    applied = rv.review_dir(P) / rv.APPLIED_FILE
    assert not applied.is_file() or not json.loads(applied.read_text(encoding="utf-8"))["applied"]


def test_the_rejection_goes_back_to_the_model_as_a_task_line_and_clears_on_a_good_answer(tmp_path):
    P = _project(tmp_path, flag=None)
    _answer(P, _gaze_row("looking screen-left toward Bryce Holden"), lens="continuity")
    rv.review_gate(P)
    task = _task_text(P)
    assert rv._FEEDBACK_MARK in task and "patch rejected" in task and "AXIS_MISMATCH" in task
    assert task.count(rv._FEEDBACK_MARK) == 1
    rv.review_gate(P)                                               # same answer again: one section, not two
    assert _task_text(P).count(rv._FEEDBACK_MARK) == 1
    good = "looking screen-right, jaw set, toward Bryce Holden"
    _answer(P, _gaze_row(good), lens="continuity")                  # the model answers again with a valid patch
    code, rep = rv.review_gate(P)
    assert code == 0, rep["summary"]
    assert _beat(P, "B006")["gaze"] == good
    assert rv._FEEDBACK_MARK not in _task_text(P)


def test_a_patch_that_names_a_character_outside_the_cast_is_rejected(tmp_path):
    P = _project(tmp_path, flag=None)
    row = {"beat_id": "B001", "severity": "WARN", "class": "STATE_NOTE", "finding": "pose",
           "patch": {"characters_present": ["CHAR_ANDRE"]}}        # Bryce leaves the cast but opening_state names him
    _answer(P, row, lens="generability")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_REJECTED
    assert "OPENING_STATE_UNLISTED_CHAR" in rep["lens_answers"]["rejected"]["review_generability_CH01.json"][0]
    assert _beat(P, "B001")["characters_present"] == ["CHAR_ANDRE", "CHAR_BRYCE"]


def test_a_patch_that_adds_no_hard_is_still_applied(tmp_path):
    P = _project(tmp_path, flag=None)
    new = "Andre and Bryce circle each other in the ring."
    row = {"beat_id": "B002", "severity": "WARN", "class": "FLATNESS", "finding": "static",
           "patch": {"action_summary": new}}
    _answer(P, row, lens="continuity")
    code, rep = rv.review_gate(P)
    assert code == 0 and _beat(P, "B002")["action_summary"] == new


def test_a_hard_the_beat_already_had_is_not_blamed_on_the_patch(tmp_path):
    P = _finished(tmp_path)
    beats = _load(P, "beats.json")
    beats[5]["gaze"] = "looking screen-left toward Andre Quinn"    # Andre (B006) is already wrong before any patch
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    rv.review_prepare(P)
    new = "Andre and Bryce circle each other in the ring."
    row = {"beat_id": "B006", "severity": "WARN", "class": "FLATNESS", "finding": "static",
           "patch": {"action_summary": new}}
    _answer(P, row, lens="continuity")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN                              # the old AXIS_MISMATCH still blocks...
    assert _beat(P, "B006")["action_summary"] == new                # ...but the harmless patch was not refused


# ------------------------------------------------------------------------------------------------ D32
def _pastor_project(tmp_path, flag=True):
    """CH01 = B001-B004, CH02 = B005-B007; the Pastor must_show belongs to CH02 and B005 shows it."""
    P = _finished(tmp_path)
    beats = _load(P, "beats.json")
    for b in beats[4:]:
        b["chapter_id"] = "CH02"
    beats[4]["action_summary"] = PASTOR
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    bible = _load(P, "story_bible.json")
    bible["must_show"].append({"what": PASTOR_ITEM, "chapter_id": "CH02"})
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    if flag:
        _rules(P, review_s1_v1=True)
    rv.review_prepare(P)
    return P


def _view(P, ch):
    return (rv.review_dir(P) / f"{ch}_view.md").read_text(encoding="utf-8")


def test_the_chapter_view_counts_must_show_film_wide_by_segment(tmp_path):
    P = _pastor_project(tmp_path)
    ch1, ch2 = _view(P, "CH01"), _view(P, "CH02")
    assert "NOT covered by any beat" not in ch1 and "NOT covered by any beat" not in ch2
    assert "must_show of other chapters" in ch1 and f"{PASTOR_ITEM} [covered by B005 (CH02, segments L0005)]" in ch1
    assert "covered by B001 (CH01, segments L0001)" in ch1          # its own item, with where it is shown
    own = [ln for ln in ch2.splitlines() if ln.startswith("must_show (")][0]
    assert PASTOR_ITEM in own and "covered by B005 (CH02, segments L0005)" in own


def test_a_must_show_met_in_another_chapter_is_not_a_hard_miss(tmp_path):
    P = _pastor_project(tmp_path)
    before = _beat(P, "B001")["action_summary"]
    row = {"beat_id": "B001", "severity": "HARD", "class": "MUST_SHOW_MISSING", "finding":
           "must_show 'Pastor Moore watching Andre work the bag from the barn door' is never shown in this chapter",
           "patch": {"action_summary": "Pastor Moore stands in the barn door."}}
    _answer(P, row, lens="story_flow")
    code, rep = rv.review_gate(P)
    assert code == 0, rep["summary"]
    (lens_row,) = _lens_rows(rep)
    assert lens_row["class"] == "COVERAGE_ELSEWHERE" and lens_row["severity"] == "WARN"
    assert "B005" in lens_row["finding"] and "CH02" in lens_row["finding"] and "L0005" in lens_row["finding"]
    assert _beat(P, "B001")["action_summary"] == before            # a false positive never rewrites a beat


def test_a_must_show_missing_from_its_own_chapter_still_blocks(tmp_path):
    P = _pastor_project(tmp_path)
    row = {"beat_id": "B001", "severity": "HARD", "class": "MUST_SHOW_MISSING", "finding":
           "must_show 'Andre and Bryce face each other in the ring' is not shown by this beat", "patch": None}
    _answer(P, row, lens="story_flow")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN                             # covered by B001 itself: the lens judgement stands
    assert _lens_rows(rep)[0]["class"] == "MUST_SHOW_MISSING"


def test_flag_off_a_must_show_false_positive_is_also_downgraded(tmp_path):
    P = _pastor_project(tmp_path, flag=False)
    row = {"beat_id": "B001", "severity": "HARD", "class": "MUST_SHOW_MISSING", "finding":
           "must_show 'Pastor Moore watching Andre work the bag from the barn door' is never shown", "patch": None}
    _answer(P, row, lens="story_flow")
    code, rep = rv.review_gate(P)
    assert code == 0 and _lens_rows(rep)[0]["class"] == "COVERAGE_ELSEWHERE"
