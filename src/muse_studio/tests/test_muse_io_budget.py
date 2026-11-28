"""world_rules.muse_io_v1: content budget per shot type (numbers only; the director model plans the content)."""

import pytest

from muse_studio.core import muse_io_budget as mio
from muse_studio.core import preprod_review as rv


def _bible(flag=True, override=None):
    rules = {} if flag is None else {mio.FLAG: flag}
    if override is not None:
        rules[mio.OVERRIDE_KEY] = override
    return {"world_rules": rules}


def _beat(bid, framing, dialogue="", chapter="C1", location="LOC_A"):
    return {"beat_id": bid, "framing": framing, "dialogue": dialogue, "chapter_id": chapter, "location": location}


LONG_LINE = " ".join(["word"] * 25)


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_flag_off_gives_nothing(flag):
    bible = _bible(flag)
    beats = [_beat("B1", "Wide Shot"), _beat("B2", "Wide Shot"), _beat("B3", "Medium Close-up", LONG_LINE)]
    assert not mio.enabled(bible)
    assert mio.review_rows(beats, bible) == []
    assert rv._mio_rows(bible, beats) == []
    assert rv._checks_version(bible) == rv._checks_version({"world_rules": {}})


def test_words_over_budget_is_a_warn_with_numbers():
    rows = mio.review_rows([_beat("B1", "Medium Close-up", LONG_LINE)], _bible())
    assert [(r["class"], r["severity"], r["beat_id"]) for r in rows] == [(mio.WORDS_OVER, "WARN", "B1")]
    assert "25 words > 14" in rows[0]["text"]


def test_line_within_budget_is_clean():
    assert mio.review_rows([_beat("B1", "Medium Close-up", " ".join(["w"] * 14))], _bible()) == []


def test_merge_room_for_adjacent_silent_wides_of_one_scene():
    beats = [_beat("B1", "Wide Shot"), _beat("B2", "Wide Establishing Shot"), _beat("B3", "Medium Shot")]
    rows = mio.review_rows(beats, _bible())
    assert [(r["class"], r["beat_id"]) for r in rows] == [(mio.MERGE_ROOM, "B1")]
    assert "['B1', 'B2']" in rows[0]["text"] and "silent:wide" in rows[0]["text"]


def test_no_merge_room_across_location_chapter_or_dialogue():
    beats = [_beat("B1", "Wide Shot"), _beat("B2", "Wide Shot", location="LOC_B"),
             _beat("B3", "Wide Shot", chapter="C2"), _beat("B4", "Wide Shot", "Hello there.", chapter="C2")]
    assert [r for r in mio.review_rows(beats, _bible()) if r["class"] == mio.MERGE_ROOM] == []


def test_type_that_holds_one_beat_never_suggests_a_merge():
    beats = [_beat("B1", "Medium Shot"), _beat("B2", "Medium Shot")]
    assert mio.review_rows(beats, _bible()) == []


def test_override_changes_the_numbers_only_for_known_keys():
    bible = _bible(override={"silent:ms": {"hold_s": 7.5}, "silent:nope": {"hold_s": 9}, "dialogue:mcu": {"max_words": True}})
    b = mio.budgets(bible)
    assert b["silent:ms"]["hold_s"] == 7.5 and "silent:nope" not in b and b["dialogue:mcu"]["max_words"] == 14
    rows = mio.review_rows([_beat("B1", "Medium Shot"), _beat("B2", "Medium Shot")], bible)
    assert [r["class"] for r in rows] == [mio.MERGE_ROOM]


def test_review_rows_become_code_findings_with_fact_ref():
    rows = rv._mio_rows(_bible(), [_beat("B1", "Medium Close-up", LONG_LINE)])
    assert rows[0]["source"] == "code" and rows[0]["class"] == mio.WORDS_OVER and rows[0]["fact_ref"] == "dialogue:mcu"


def test_task_lines_list_every_budget_and_the_rules():
    lines = mio.task_lines(_bible())
    text = "\n".join(lines)
    assert all(k in text for k in mio.BUDGETS) and "MUSE_IO_MERGE_ROOM" in text and "Never change the words" in text


def test_unknown_framing_has_no_class():
    assert mio.shot_class({"framing": "Drone"}) is None
    assert mio.shot_class({"framing": "Medium Two-Shot", "dialogue": "Hi."}) == "dialogue:two"
