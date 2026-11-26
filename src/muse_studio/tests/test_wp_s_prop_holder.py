"""WP-S prop_holder_v1: who holds a tracked prop is carried like its state; a change of holder needs a beat that shows
it. Flag off = today's output."""
from __future__ import annotations


import causal_fixture as cf
import pytest

from core import causal_state as cs
from core import preprod_review as pr
from core.screenplay_compiler import ScreenplayCompiler

MATCH = ScreenplayCompiler._match_window_key
PAPER = {"id": "PROP_PAPER", "name": "folded paper", "description": "a palm-sized folded paper", "keywords": ["paper"]}


def _bible(holders=None, states=None, holder=True, causal=True):
    bible = cf.bible(causal=causal)
    prop = dict(PAPER, state_tracking=states or {})
    if holders is not None:
        prop["holder_tracking"] = holders
    bible["props_ledger"] = [prop]
    bible["world_rules"] = dict(bible.get("world_rules") or {})
    if holder:
        bible["world_rules"][cs.HOLDER_FLAG] = True
    return bible


def _beats(*actions, present=("CHAR_ANDRE", "CHAR_BRYCE")):
    return [{"beat_id": f"B{i}", "chapter_id": "CH01", "characters_present": list(present), "action_summary": a,
             "opening_state": ""} for i, a in enumerate(actions, start=1)]


def _codes(findings):
    return [f["class"] for f in findings]


def test_holder_is_carried_like_the_state():
    res = cs.resolve(_bible({"B1": "CHAR_ANDRE", "B3": "CHAR_BRYCE"}),
                     _beats("Andre waits.", "Bryce waits.", "Andre hands the paper to Bryce.", "Bryce waits."), MATCH)
    key = "PROP_PAPER.holder"
    assert [r["state_out"].get(key) for r in res] == ["CHAR_ANDRE", "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_BRYCE"]
    assert res[2]["state_in"][key] == "CHAR_ANDRE" and key in res[2]["changed"]


def test_flag_off_and_no_holder_change_nothing():
    beats = _beats("Andre waits.", "Andre reads the paper.")
    off = _bible({"B1": "CHAR_ANDRE"}, {"B1": "folded"}, holder=False)
    plain = _bible(None, {"B1": "folded"}, holder=False)
    on_without_holder = _bible(None, {"B1": "folded"})
    expected = cs.resolve(plain, beats, MATCH)
    assert cs.resolve(off, beats, MATCH) == expected == cs.resolve(on_without_holder, beats, MATCH)
    for bible in (off, on_without_holder):
        for res in expected:
            assert cs.keyframe_state_text(res, ["PROP_PAPER"], bible) == cs.keyframe_state_text(res, ["PROP_PAPER"], plain)
            assert cs.video_state_note("PROP_PAPER", res, bible) == cs.video_state_note("PROP_PAPER", res, plain)
        assert pr._prop_holder_findings(beats, bible) == []
    assert not cs.prop_holder_enabled(_bible({"B1": "CHAR_ANDRE"}, causal=False))


def test_prompts_name_a_holder_only_when_in_the_beat_and_the_opening_is_silent():
    bible = _bible({"B1": "CHAR_ANDRE"}, {"B1": "folded"})
    res = cs.resolve(bible, _beats("Andre waits.", "Bryce waits."), MATCH)
    assert "folded paper held by Andre" in cs.keyframe_state_text(res[1], ["PROP_PAPER"], bible)
    assert "Holder (folded paper): held by Andre." in cs.video_state_note("PROP_PAPER", res[1], bible)
    opening = "Bryce holds the paper."
    assert "held by Andre" not in cs.keyframe_state_text(res[1], ["PROP_PAPER"], bible, opening)
    away = cs.resolve(bible, _beats("Andre waits.", "Bryce waits.", present=("CHAR_BRYCE",)), MATCH)
    assert "Andre" not in cs.keyframe_state_text(away[1], ["PROP_PAPER"], bible)
    assert cs.keyframe_state_text(res[1], ["PROP_PAPER.holder"], bible) == ""
    assert cs.video_state_note("PROP_PAPER.holder", res[1], bible) == ""


def test_a_first_holder_made_by_the_action_is_not_drawn_in_the_still():
    bible = _bible({"B1": "CHAR_ANDRE"})
    res = cs.resolve(bible, _beats("Andre picks the paper up."), MATCH)[0]
    assert "PROP_PAPER.holder" not in res["state_in"]
    assert cs.state_changes(res)


def test_removed_then_held_again_without_a_handover_warns():
    beats = _beats("Andre reads the paper.", "Andre waits.", "Andre throws the paper away.", "Andre waits.",
                   "Andre waits.", "Andre holds the paper.")
    bible = _bible({"B1": "CHAR_ANDRE", "B6": "CHAR_ANDRE"}, {"B3": "thrown away"})
    found = pr._prop_holder_findings(beats, bible)
    assert [(f["class"], f["beat_id"], f["severity"]) for f in found] == [("PROP_HOLDER_NO_HANDOVER", "B6", "WARN")]
    beats[4]["action_summary"] = "Andre picks up the paper from the mud."
    late = pr._prop_holder_findings(beats, bible)
    assert [(f["class"], f["beat_id"]) for f in late] == [("PROP_HOLDER_ENTRY_LATE", "B6")]
    assert "B5" in late[0]["finding"]
    moved = _bible({"B1": "CHAR_ANDRE", "B5": "CHAR_ANDRE"}, {"B3": "thrown away"})
    assert pr._prop_holder_findings(beats, moved) == []
    assert cs.resolve(moved, beats, MATCH)[5]["state_in"]["PROP_PAPER.holder"] == "CHAR_ANDRE"


def test_two_papers_with_two_holders_suggest_a_second_prop_id():
    beats = _beats("Andre reads the paper.", "Bryce reads the paper.")
    found = pr._prop_holder_findings(beats, _bible({"B1": "CHAR_ANDRE", "B2": "CHAR_BRYCE"}))
    assert _codes(found) == ["PROP_HOLDER_NO_HANDOVER"]
    assert "second prop id" in found[0]["finding"] and "PROP_PAPER_2" in found[0]["finding"]


def test_the_entry_belongs_on_the_beat_that_shows_the_handover():
    beats = _beats("Andre reads the paper.", "Andre passes the paper to Bryce.", "Bryce reads the paper.")
    assert pr._prop_holder_findings(beats, _bible({"B1": "CHAR_ANDRE", "B2": "CHAR_BRYCE"})) == []
    assert _codes(pr._prop_holder_findings(beats, _bible({"B1": "CHAR_ANDRE", "B3": "CHAR_BRYCE"}))) == [
        "PROP_HOLDER_ENTRY_LATE"]


def test_a_prop_back_after_removal_without_a_carrier_warns():
    beats = _beats("Andre waits.", "Andre throws the paper away.", "The paper lies on the table.")
    bible = _bible({"B1": "CHAR_ANDRE"}, {"B2": "thrown away", "B3": "on the table"})
    assert _codes(pr._prop_holder_findings(beats, bible)) == ["PROP_RETURN_NO_CARRIER"]
    res = cs.resolve(bible, beats, MATCH)
    assert res[2]["state_in"]["PROP_PAPER.holder"] == cs.NOBODY  # thrown away: Andre no longer holds it


def test_unknown_holder_and_missing_size_word_warn():
    bible = _bible({"B1": "CHAR_NOBODY_HERE"})
    bible["props_ledger"][0]["description"] = "a folded paper"
    found = _codes(pr._prop_holder_findings(_beats("Andre waits."), bible))
    assert "PROP_HOLDER_UNKNOWN" in found and "PROP_NO_SIZE_WORD" in found


def test_an_authored_nobody_and_a_let_go_state_out_clear_the_holder():
    bible = _bible({"B1": "CHAR_ANDRE"})
    beats = _beats("Andre waits.", "Andre throws the paper away.", "Andre waits.")
    beats[1]["state_out"] = {"PROP_PAPER": "thrown away"}
    res = cs.resolve(bible, beats, MATCH)
    assert res[2]["state_in"]["PROP_PAPER.holder"] == cs.NOBODY
    untracked = _bible(None)
    beats = _beats("Andre waits.")
    beats[0]["state_in"] = {"PROP_PAPER.holder": "nobody"}
    res = cs.resolve(untracked, beats, MATCH)[0]
    assert cs.keyframe_state_text(res, ["PROP_PAPER.holder", "PROP_PAPER"], untracked) == "folded paper held by nobody"


def test_a_shown_carrier_ends_the_removal_block():
    beats = _beats("Andre reads the paper.", "Andre waits.", "Andre throws the paper away.", "Andre waits.",
                   "Andre picks up the paper from the mud.", "Andre waits.")
    states = {"B3": "thrown away"}
    moved = _bible({"B1": "CHAR_ANDRE", "B5": "CHAR_ANDRE"}, states)
    assert pr._prop_after_removal(beats, moved) == []
    off = _bible({"B1": "CHAR_ANDRE", "B5": "CHAR_ANDRE"}, states, holder=False)
    assert _codes(pr._prop_after_removal(beats, off)) == ["PROP_AFTER_REMOVAL"]
    beats[4]["action_summary"] = "Andre holds the paper."
    assert _codes(pr._prop_after_removal(beats, moved)) == ["PROP_AFTER_REMOVAL"]


def test_beat_authored_holders_chapter_resets_and_near_drops():
    beats = _beats("Andre waits.", "Bryce waits.", "Bryce waits.")
    beats[0]["state_in"] = {"PROP_PAPER.holder": "CHAR_ANDRE"}
    beats[1]["state_out"] = {"PROP_PAPER.holder": "CHAR_BRYCE"}
    beats[2]["state_out"] = {"PROP_PAPER": "thrown away"}
    bible = _bible(None)
    assert cs.resolve(bible, beats, MATCH)[2]["state_out"]["PROP_PAPER.holder"] == cs.NOBODY
    assert "PROP_HOLDER_NO_HANDOVER" in _codes(pr._prop_holder_findings(beats, bible))
    chapters = _beats("Andre reads the paper.", "Bryce reads the paper.")
    chapters[1]["chapter_id"] = "CH02"
    found = pr._prop_holder_findings(chapters, _bible({"CH01": "CHAR_ANDRE", "CH02": "CHAR_BRYCE"}))
    assert _codes(found) == ["PROP_HOLDER_NO_HANDOVER"]
    near = _beats("Andre waits.", "Andre waits.")
    res = cs.resolve(_bible({"B1": "CHAR_ANDRE"}, {"B2": "almost dropped"}), near, MATCH)
    assert res[1]["state_out"]["PROP_PAPER.holder"] == "CHAR_ANDRE"


@pytest.mark.parametrize("on", [True, False])
def test_preprod_keeps_authored_holder_windows_only_with_the_flag(on):
    from core import preprod as P

    ans = {"world_rules": {"causal_state_v1": True, "prop_holder_v1": on},
           "characters": [], "locations": [], "props": [dict(PAPER, holder_tracking={"B001": "CHAR_ANDRE"})]}
    prop = P.build_story_bible(ans, "x.srt")["props_ledger"][0]
    assert ("holder_tracking" in prop) is on
