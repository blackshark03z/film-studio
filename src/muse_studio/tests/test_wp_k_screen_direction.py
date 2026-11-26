"""WP-K entrances + screen direction (S10, H07): with blocking_v1 on, an exit carries a screen side from the blocking
marks and the next entrance of that person keeps the travel direction across the cut (exit screen-left -> enter
screen-right). location_graph_v1, when on, gives the direction instead. Flag off: nothing is added."""
from __future__ import annotations

import copy
from typing import Any, Dict, List

import blocking_fixture as fx
from muse_studio.core import blocking
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

A, B, D, K = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_DEB", "CHAR_KID"


def _beat(bid: str, loc: str, chars: List[str], action: str = "He stands there.", framing: str = "Medium Shot",
          **bk: Any) -> Dict[str, Any]:
    b: Dict[str, Any] = {"beat_id": bid, "chapter_id": "CH01", "location": loc, "characters_present": chars,
                         "framing": framing, "action_summary": action}
    if bk:
        b["blocking"] = bk
    return b


def _compile(beats, *, flag=True, extra_rules=None) -> Dict[str, Dict[str, Any]]:
    bible = fx.bible(blocking=flag, extra_rules=extra_rules)
    m = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(beats), strict_bible=False)
    return {s["beat_id"]: s for s in m["shots"]}


# Bryce's bible gaze is screen-right, so he stands on screen-left; Andre (gaze screen-left) stands on screen-right.
CUT = [_beat("A1", "LOC_YARD", [B], "Bryce walks out of the yard.", exits=[B]),
       _beat("A2", "LOC_GYM", [B], "Bryce stares at his phone.")]


def test_exit_screen_left_means_the_next_entrance_is_screen_right():
    st = blocking.resolve(fx.bible(blocking=True), CUT)
    assert st[0]["exit_side"] == {B: "left"}
    assert st[1]["enter_side"] == {B: "right"}
    assert "enter_side" not in st[0] and "exit_side" not in st[1]


def test_the_shot_block_and_the_video_prompt_carry_both_sides():
    shots = _compile(CUT)
    assert shots["A1"]["blocking"]["exit_side"] == {B: "left"}
    assert shots["A2"]["blocking"]["enter_side"] == {B: "right"}
    assert "Bryce exits the frame toward screen-left." in shots["A1"]["compiled_prompt"]
    assert "Bryce enters the frame from screen-right." in shots["A2"]["compiled_prompt"]


def test_exit_side_is_the_mark_the_beat_ends_on():
    beats = [_beat("M1", "LOC_YARD", [B], "Bryce crosses and leaves.", moves={B: {"side": "right", "depth": "front"}},
                   exits=[B]),
             _beat("M2", "LOC_GYM", [B])]
    st = blocking.resolve(fx.bible(blocking=True), beats)
    assert st[0]["exit_side"] == {B: "right"} and st[1]["enter_side"] == {B: "left"}


def test_return_to_the_same_place_uses_the_door_they_left_by():
    beats = [_beat("R1", "LOC_YARD", [B, A], exits=[B]), _beat("R2", "LOC_YARD", [A]),
             _beat("R3", "LOC_YARD", [A], enters=[B])]
    st = blocking.resolve(fx.bible(blocking=True), beats)
    assert st[0]["exit_side"] == {B: "left"} and st[2]["enter_side"] == {B: "left"}


def test_a_new_arrival_with_no_history_enters_from_its_own_mark_side():
    beats = [_beat("N1", "LOC_YARD", [A]), _beat("N2", "LOC_YARD", [A], enters=[B])]
    st = blocking.resolve(fx.bible(blocking=True), beats)
    assert st[1]["enter_side"] == {B: "left"}
    assert "enter_side" not in st[0]   # the opening cast is not an entrance


def test_location_graph_direction_wins_over_the_marks():
    rules = {"location_graph_v1": True}
    bible = fx.bible(blocking=True, extra_rules=rules)
    bible["location_graph"] = {"locations": {"LOC_YARD": {"world_pos": [0, 0]}, "LOC_GYM": {"world_pos": [5, 0]}},
                               "edges": [{"from": "LOC_YARD", "to": "LOC_GYM", "mode": "walk"}]}
    from muse_studio.core import location_graph as lg
    st = blocking.resolve(bible, CUT, lg.load(bible))
    # the gym lies east of the yard: left-to-right travel leaves screen-right and arrives from screen-left
    assert st[0]["exit_side"] == {B: "right"} and st[1]["enter_side"] == {B: "left"}
    m = ScreenplayCompiler.compile_shots(bible, copy.deepcopy(CUT), strict_bible=False)
    by = {s["beat_id"]: s for s in m["shots"]}
    assert "Bryce exits the frame toward screen-right." in by["A1"]["compiled_prompt"]
    assert "Bryce enters the frame from screen-left." in by["A2"]["compiled_prompt"]
    # the same bible with the graph flag off falls back to the marks
    off_rules = _compile(CUT, extra_rules={"location_graph_v1": False})
    assert off_rules["A1"]["blocking"]["exit_side"] == {B: "left"}


def test_flag_off_adds_nothing():
    off = _compile(CUT, flag=False)
    assert all("blocking" not in s for s in off.values())
    assert all("Screen direction" not in s["compiled_prompt"] for s in off.values())


def test_beats_without_exits_or_entrances_are_unchanged():
    base = [_beat("Q1", "LOC_YARD", [A]), _beat("Q2", "LOC_YARD", [A, B])]
    shots = _compile(base)
    assert all("exit_side" not in s["blocking"] and "enter_side" not in s["blocking"] for s in shots.values())
    assert all("Screen direction" not in s["compiled_prompt"] for s in shots.values())


def test_an_intervening_scene_does_not_set_the_exit_direction():
    bible = fx.bible(blocking=True, extra_rules={"location_graph_v1": True})
    bible["location_graph"] = {"locations": {"LOC_YARD": {"world_pos": [0, 0]}, "LOC_WEST": {"world_pos": [-5, 0]},
                                             "LOC_GYM": {"world_pos": [5, 0]}},
                               "edges": [{"from": "LOC_YARD", "to": "LOC_GYM", "mode": "walk"}]}
    from muse_studio.core import location_graph as lg
    beats = [_beat("I1", "LOC_YARD", [B], exits=[B]), _beat("I2", "LOC_WEST", [A]), _beat("I3", "LOC_GYM", [B])]
    st = blocking.resolve(bible, beats, lg.load(bible))
    assert st[0]["exit_side"] == {B: "right"} and st[2]["enter_side"] == {B: "left"}


def test_a_scene_authored_presence_consumes_the_exit():
    for first_cast in ([B], [A]):   # listed on the beat, or only authored as present in the scene
        bible = fx.bible(blocking=True)
        bible["scene_blocking"] = {"P2": {"present": [B]}}
        beats = [_beat("P1", "LOC_YARD", [B], exits=[B]), _beat("P2", "LOC_GYM", first_cast),
                 _beat("P3", "LOC_BARN", [B])]
        st = blocking.resolve(bible, beats)
        assert st[1]["enter_side"] == {B: "right"}
        assert "enter_side" not in st[2]


def test_the_wide_lock_covers_only_the_people_who_do_not_walk():
    shots = _compile([_beat("W1", "LOC_YARD", [A, B], "Bryce leaves.", "Wide Shot", exits=[B])])
    p = shots["W1"]["compiled_prompt"]
    assert "Every one of them stays" not in p
    assert "Everyone else stays on their mark and in frame; nobody else enters." in p
    assert "Bryce exits the frame toward screen-" in p
    both = _compile([_beat("W2", "LOC_YARD", [A, B], "They leave.", "Wide Shot", exits=[A, B])])["W2"]
    assert "stays on their mark" not in both["compiled_prompt"] and "Nobody else enters." in both["compiled_prompt"]


def test_two_and_medium_locks_do_not_hold_a_walker():
    two = _compile([_beat("T1", "LOC_YARD", [A, B], "Bryce leaves.", "Medium Two-Shot", exits=[B])])["T1"]
    assert "Keep exact spatial positions" not in two["compiled_prompt"]
    assert "Anyone not named in the screen direction stays on their screen side." in two["compiled_prompt"]
    med = _compile([_beat("M1", "LOC_YARD", [A, B], "They wait.", "Wide Shot"),
                    _beat("M2", "LOC_YARD", [B], "Bryce leaves.", exits=[B])])["M2"]
    assert med["blocking"]["off_frame"] == [A]
    clause = med["blocking"]["cast_clause"]
    assert "stays on their mark" not in clause and "nobody else walks into frame." in clause
