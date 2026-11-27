"""insert_still_v1 (default OFF): an authored insert still is drawn on the insert path, not as the location wide (D22, KF_S002).

Flag off: the plan of every shot is unchanged (the flag-off assertions below pin the old wording)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import ref_pack_fixture as rf
from muse_studio.core.keyframe_composer import KeyframeComposer as KC

OPENING_LETTER = "Extreme close-up filling the whole frame: the single white letter lying flat on the bench, nothing else visible."


def _manifest():
    m = rf.manifest()
    m["shots"] += [
        rf._shot("S9", "B9", "LOC_ARENA", [], None, "Insert", opening_state=OPENING_LETTER,
                 action_summary="A letter lies on the bench."),
        rf._shot("S10", "B10", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Close-up insert",
                 opening_state="Overhead view into the open trunk: tags lie on the notebooks; no hand in frame yet.",
                 action_summary="Inside the open trunk the tags lie still."),
        rf._shot("S11", "B11", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Close-up insert",
                 opening_state="Andre's hand rests flat on the notebooks inside the open trunk.",
                 action_summary="His hand rests beside the tags."),
    ]
    return m


def _plan(tmp_path, *, flag, pack, detail=False):
    rules = {}
    if flag:
        rules["insert_still_v1"] = True
    if pack:
        rules["ref_pack_v2"] = True
    proj = rf.make_project(tmp_path, rules=rules)
    if detail:
        rf.png(proj / "assets" / "setups" / "LOC_ARENA__detail_plate.png", seed=99)
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    items = {i.kf_id: i for i in KC.plan_missing_scene_keyframes(bible, copy.deepcopy(_manifest()), proj)}
    return items, proj


def _names(item):
    return [Path(r).name for r in item.reference_images]


@pytest.mark.parametrize("pack", [False, True])
def test_flag_off_authored_insert_keeps_the_old_path(tmp_path, pack):
    items, _ = _plan(tmp_path, flag=False, pack=pack)
    p9 = items["KEY_S9"].prompt
    assert "Layout: a blue mat in the centre" in p9 and "An empty scene" in p9 and "Setting: a converted barn arena." in p9
    assert "LOC_ARENA__master_plate.png" in _names(items["KEY_S9"])
    assert "Pose & gaze" in items["KEY_S10"].prompt


@pytest.mark.parametrize("value", ["true", 1, "yes"])
def test_only_json_true_turns_the_flag_on(tmp_path, value):
    proj = rf.make_project(tmp_path, rules={"insert_still_v1": value})
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    items = {i.kf_id: i for i in KC.plan_missing_scene_keyframes(bible, _manifest(), proj)}
    assert "An empty scene" in items["KEY_S9"].prompt


@pytest.mark.parametrize("pack", [False, True])
def test_characterless_insert_has_no_layout_no_wide_plate_no_face_cue(tmp_path, pack):
    items, _ = _plan(tmp_path, flag=True, pack=pack)
    it = items["KEY_S9"]
    assert "Layout:" not in it.prompt and "An empty scene" not in it.prompt and "Pose & gaze" not in it.prompt
    assert "Extreme close-up insert" in it.prompt and "no hands, no faces" in it.prompt
    assert OPENING_LETTER.rstrip(".") in it.prompt
    assert "never the wider set" in it.prompt
    assert not [n for n in _names(it) if n.endswith("master_plate.png")]   # the wide would be copied back
    assert not [n for n in _names(it) if n.startswith("CHAR_")]            # no portrait drives a face


def test_detail_plate_is_the_only_location_ref(tmp_path):
    for pack in (False, True):
        items, _ = _plan(tmp_path / str(pack), flag=True, pack=pack, detail=True)
        assert "LOC_ARENA__detail_plate.png" in _names(items["KEY_S9"])
        assert not [n for n in _names(items["KEY_S9"]) if n.endswith("master_plate.png")]


@pytest.mark.parametrize("pack", [False, True])
def test_insert_with_a_character_and_no_hand_gets_no_portrait_and_no_gaze(tmp_path, pack):
    items, _ = _plan(tmp_path, flag=True, pack=pack)
    it = items["KEY_S10"]
    assert "Pose & gaze" not in it.prompt and "Single character" not in it.prompt
    assert "no hands, no faces" in it.prompt
    assert not [n for n in _names(it) if n.startswith("CHAR_")]


@pytest.mark.parametrize("pack", [False, True])
def test_insert_that_shows_a_hand_keeps_the_hand_ref_but_no_face(tmp_path, pack):
    items, _ = _plan(tmp_path, flag=True, pack=pack)
    it = items["KEY_S11"]
    assert "single hand and its sleeve" in it.prompt and "all faces, heads and eyes stay out of frame" in it.prompt
    assert "Pose & gaze" not in it.prompt
    assert "CHAR_ANDRE.png" in _names(it)


def test_other_shots_are_unchanged_by_the_flag(tmp_path):
    off, _ = _plan(tmp_path / "off", flag=False, pack=True)
    on, _ = _plan(tmp_path / "on", flag=True, pack=True)
    for key in ("KEY_S1", "KEY_S2", "KEY_S3", "KEY_S4", "KEY_S5", "KEY_S6", "KEY_S7", "KEY_S8"):
        assert off[key].prompt == on[key].prompt, key
        assert _names(off[key]) == _names(on[key]), key
