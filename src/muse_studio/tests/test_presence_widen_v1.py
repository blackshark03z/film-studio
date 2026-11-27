"""presence_widen_v1 (S1 group 6): a Medium Close-up single that hides a present partner the neighbouring cuts show is
widened to a two-shot by the director pass (L001 / PRESENCE_CUT_HIDDEN). Needs blocking_v1. Offline.

Flag off (and every value but JSON true) keeps the report identical."""
import copy
import json

import pytest

from muse_studio.core.director_pass import DirectorPassConfig, presence_widen_enabled, run_director_pass

RIGHT, LEFT = "looking screen-right", "looking screen-left"


def _bible(anna=RIGHT, ivan=LEFT, **rules):
    return {"world_rules": {"blocking_v1": True, **rules},
            "characters": [{"id": "CHAR_ANNA", "name": "Anna", "axis_gaze": anna},
                           {"id": "CHAR_IVAN", "name": "Ivan", "axis_gaze": ivan}],
            "locations": [{"id": "LOC_GYM", "name": "Gym", "look_verbatim": "A bare gym."}], "props_ledger": []}


def _beat(i, framing, present, action, **kw):
    return {"beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "scene_id": "SC01",
            "location": "LOC_GYM", "characters_present": list(present), "speaker": None, "dialogue": None,
            "framing": framing, "lens_mm": 50, "action_summary": action, "source_start_s": float(i),
            "source_end_s": float(i) + 1, **kw}


BOTH = ("CHAR_ANNA", "CHAR_IVAN")
ANNA = ("CHAR_ANNA",)


def _scene(*, single="Medium Close-up", **kw):
    """wide (both) / Anna single / medium (both) / pad: the single hides Ivan, the wide beside it shows him."""
    return [_beat(1, "Wide Shot", BOTH, "Anna and Ivan face each other across the mat."),
            _beat(2, single, ANNA, "Anna lowers her eyes to the mat.", **kw),
            _beat(3, "Medium Shot", BOTH, "Anna and Ivan stand a pace apart."),
            *(_beat(i, "Medium Shot", BOTH, "They wait.") for i in range(4, 12))]


def _beat_out(rep, bid):
    return next(b for b in rep["beats"] if b["beat_id"] == bid)


def _widened(rep):
    return [a for a in rep["adjusted"] if a["field"] == "characters_present"]


def test_a_mcu_single_that_hides_a_shown_partner_becomes_a_two_shot():
    rep = run_director_pass(_scene(), _bible(presence_widen_v1=True))
    b = _beat_out(rep, "B2")
    assert b["framing"] == "Medium Two-Shot" and b["characters_present"] == ["CHAR_ANNA", "CHAR_IVAN"]
    assert b["lens_mm"] == 35
    assert [(a["beat_id"], a["before"], a["after"]) for a in _widened(rep)] == [
        ("B2", ["CHAR_ANNA"], ["CHAR_ANNA", "CHAR_IVAN"])]
    assert any(a["field"] == "framing" and a["before"] == "Medium Close-up" for a in rep["adjusted"])
    assert b["director_pass"]["adjusted"][-1]["field"] == "characters_present"


def test_the_subject_stays_first():
    rep = run_director_pass(_scene(), _bible(presence_widen_v1=True))
    assert _beat_out(rep, "B2")["characters_present"][0] == "CHAR_ANNA"


@pytest.mark.parametrize("value", [False, "true", 1, None])
def test_only_json_true_turns_it_on_and_off_is_identical(value):
    plain = run_director_pass(_scene(), _bible())
    other = run_director_pass(_scene(), _bible(presence_widen_v1=value))
    assert json.dumps(other, sort_keys=True) == json.dumps(plain, sort_keys=True)
    assert _beat_out(plain, "B2")["framing"] == "Medium Close-up"


def test_needs_blocking_v1():
    bible = _bible(presence_widen_v1=True)
    bible["world_rules"].pop("blocking_v1")
    assert presence_widen_enabled(bible) is False
    assert _beat_out(run_director_pass(_scene(), bible), "B2")["framing"] == "Medium Close-up"


@pytest.mark.parametrize("single", ["Close-up", "Extreme Close-up", "Medium Shot"])
def test_only_the_medium_close_up_is_widened(single):
    rep = run_director_pass(_scene(single=single), _bible(presence_widen_v1=True))
    assert _widened(rep) == [] and _beat_out(rep, "B2")["framing"] == single


def test_a_line_of_dialogue_keeps_its_close_up():
    beats = _scene(dialogue="You're late.", speaker="Anna")
    rep = run_director_pass(beats, _bible(presence_widen_v1=True))
    assert _widened(rep) == []


@pytest.mark.parametrize("kw", [{"staging": {"kind": "state_insert"}}, {"camera_side": "reverse"},
                                {"cutaway_type": "reaction"}, {"blocking": {"moves": {"CHAR_ANNA": {"side": "left"}}}}])
def test_staged_reverse_cutaway_and_moving_beats_are_left(kw):
    rep = run_director_pass(_scene(**kw), _bible(presence_widen_v1=True))
    assert _widened(rep) == []


def test_no_adjust_keeps_the_framing():
    cfg = DirectorPassConfig(adjust_framing=False)
    rep = run_director_pass(_scene(), _bible(presence_widen_v1=True), cfg)
    assert _widened(rep) == [] and _beat_out(rep, "B2")["framing"] == "Medium Close-up"


def test_a_frozen_beat_is_left():
    cfg = DirectorPassConfig(frozen_beat_ids=frozenset({"B2"}))
    rep = run_director_pass(_scene(), _bible(presence_widen_v1=True), cfg)
    assert _widened(rep) == [] and _beat_out(rep, "B2")["framing"] == "Medium Close-up"


def test_nobody_shows_the_pair_together_nothing_to_widen():
    beats = [_beat(1, "Medium Shot", ANNA, "Anna waits."), _beat(2, "Medium Close-up", ANNA, "Anna lowers her eyes."),
             *(_beat(i, "Medium Shot", ANNA, "Anna waits.") for i in range(3, 12))]
    assert _widened(run_director_pass(beats, _bible(presence_widen_v1=True))) == []


def test_the_pair_must_show_together_within_two_cuts():
    beats = [_beat(1, "Wide Shot", BOTH, "They face each other."),
             _beat(2, "Medium Shot", ANNA, "Anna waits."), _beat(3, "Medium Shot", ANNA, "Anna waits."),
             _beat(4, "Medium Shot", ANNA, "Anna waits."),
             _beat(5, "Medium Close-up", ANNA, "Anna lowers her eyes."),
             *(_beat(i, "Medium Shot", ANNA, "Anna waits.") for i in range(6, 14))]
    rep = run_director_pass(beats, _bible(presence_widen_v1=True))
    assert [a["beat_id"] for a in _widened(rep)] == []    # B1 is four shots away


def test_a_wide_beside_it_counts_as_showing_everyone_present():
    beats = [_beat(1, "Wide Shot", BOTH, "They face each other."), _beat(2, "Medium Close-up", ANNA, "Anna waits."),
             *(_beat(i, "Medium Shot", ANNA, "Anna waits.") for i in range(3, 12))]
    assert [a["beat_id"] for a in _widened(run_director_pass(beats, _bible(presence_widen_v1=True)))] == ["B2"]


def test_a_partner_who_has_not_arrived_is_not_hidden():
    beats = [_beat(1, "Medium Shot", ANNA, "Anna waits."), _beat(2, "Medium Close-up", ANNA, "Anna lowers her eyes."),
             _beat(3, "Medium Two-Shot", BOTH, "Ivan walks in beside her."),
             *(_beat(i, "Medium Shot", BOTH, "They wait.") for i in range(4, 12))]
    assert _widened(run_director_pass(beats, _bible(presence_widen_v1=True))) == []


def test_a_two_shot_of_the_pair_right_beside_it_is_not_repeated():
    beats = [_beat(1, "Wide Shot", BOTH, "They face each other."), _beat(2, "Medium Two-Shot", BOTH, "They wait."),
             _beat(3, "Medium Close-up", ANNA, "Anna lowers her eyes."),
             *(_beat(i, "Medium Shot", ANNA, "Anna waits.") for i in range(4, 12))]
    assert _widened(run_director_pass(beats, _bible(presence_widen_v1=True))) == []


def test_a_pair_the_axis_would_put_back_to_back_is_not_written():
    bible = _bible(anna=RIGHT, ivan=RIGHT, presence_widen_v1=True)   # same gaze: no placement makes them face
    rep = run_director_pass(_scene(), bible)
    assert _widened(rep) == [] and _beat_out(rep, "B2")["framing"] == "Medium Close-up"
    assert [r for r in rep["rejected"] if r["class"] == "presence_widen"] == [
        {"class": "presence_widen", "anchor_beat_id": "B2",
         "reason": "CHAR_IVAN would stand on the same side as CHAR_ANNA: no two-shot written"}]


def test_never_tightens_and_does_not_touch_the_input():
    beats = _scene()
    before = copy.deepcopy(beats)
    run_director_pass(beats, _bible(presence_widen_v1=True))
    assert beats == before
