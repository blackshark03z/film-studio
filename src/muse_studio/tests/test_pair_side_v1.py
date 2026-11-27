"""pair_side_v1 (S1 group 8): derived blocking marks never put a talking human pair on one side of the screen.

Without it, two people whose bible axis_gaze both point the same way get the same derived side, and the per-scene axis
gate fails the pair HARD (PAIR_FACES_AWAY). Flag off (and every flag but JSON true) keeps today's marks."""
from __future__ import annotations

import pytest

from muse_studio.core import blocking, preprod_axis

A, B, C, DOG = "CHAR_ANDRE", "CHAR_BRYCE", "CHAR_STUDENT", "CHAR_DOG"
RIGHT, LEFT = "looking screen-right", "looking screen-left"


def _bible(**rules):
    return {"characters": [{"id": A, "name": "Andre", "axis_gaze": LEFT},
                           {"id": B, "name": "Bryce", "axis_gaze": RIGHT},
                           {"id": C, "name": "Student", "axis_gaze": RIGHT},
                           {"id": DOG, "name": "Rex the dog", "axis_gaze": RIGHT}],
            "locations": [{"id": "L"}],
            "world_rules": {"blocking_v1": True, "scene_axis_v1": True, **rules}}


def _beat(i, present, **kw):
    return {"beat_id": f"B{i}", "location": "L", "chapter_id": "C", "characters_present": list(present),
            "framing": "Medium Two-shot", **kw}


def _sides(bible, beats, at=-1):
    return {c: m["side"] for c, m in blocking.resolve(bible, beats)[at]["marks"].items()}


def test_flag_off_keeps_the_derived_sides():
    beats = [_beat(1, [B, C])]
    assert _sides(_bible(), beats) == {B: "left", C: "left"}


def test_flag_on_assigns_the_partner_the_opposite_side():
    beats = [_beat(1, [B, C])]
    sides = _sides(_bible(pair_side_v1=True), beats)
    assert sides == {B: "left", C: "right"}
    ch = {c["id"]: c for c in _bible()["characters"]}
    marks = blocking.resolve(_bible(pair_side_v1=True), beats)[0]["marks"]
    _, _, away = preprod_axis.scene_pair_faces_away(ch[B], ch[C], marks)
    assert away is False
    _, _, away_off = preprod_axis.scene_pair_faces_away(
        ch[B], ch[C], blocking.resolve(_bible(), beats)[0]["marks"])
    assert away_off is True


def test_the_side_is_kept_for_the_whole_scene():
    beats = [_beat(1, [B]), _beat(2, [B, C]), _beat(3, [C])]
    st = blocking.resolve(_bible(pair_side_v1=True), beats)
    assert [s["marks"][C]["side"] for s in st[1:]] == ["right", "right"]
    assert st[0]["marks"][B]["side"] == "left"


def test_a_partner_named_later_in_the_scene_is_still_split_from_the_first():
    # Student is already in the cast of beat 1 only as a listener; the pair beat comes later
    beats = [_beat(1, [B, C], framing="Wide Shot"), _beat(2, [B, C])]
    assert _sides(_bible(pair_side_v1=True), beats) == {B: "left", C: "right"}


@pytest.mark.parametrize("value", ["true", 1, "yes", False, None])
def test_only_json_true_turns_the_flag_on(value):
    beats = [_beat(1, [B, C])]
    bible = _bible()
    bible["world_rules"]["pair_side_v1"] = value
    assert _sides(bible, beats) == {B: "left", C: "left"}


@pytest.mark.parametrize("missing", ["blocking_v1", "scene_axis_v1"])
def test_needs_blocking_and_scene_axis(missing):
    bible = _bible(pair_side_v1=True)
    bible["world_rules"].pop(missing)
    assert blocking.pair_side_enabled(bible) is False
    if missing == "scene_axis_v1":   # blocking still resolves, with today's sides
        assert _sides(bible, [_beat(1, [B, C])]) == {B: "left", C: "left"}


def test_authored_marks_are_never_moved():
    bible = _bible(pair_side_v1=True)
    bible["scene_blocking"] = {"B1": {"present": [B, C], "marks": {B: {"side": "left"}, C: {"side": "left"}}}}
    assert _sides(bible, [_beat(1, [B, C])]) == {B: "left", C: "left"}


def test_an_authored_partner_decides_the_derived_one():
    bible = _bible(pair_side_v1=True)
    bible["scene_blocking"] = {"B1": {"present": [B], "marks": {B: {"side": "right"}}}}
    # Student looks right so would stand left already; the authored Bryce on the right leaves it there
    assert _sides(bible, [_beat(1, [B, C])]) == {B: "right", C: "left"}
    bible["scene_blocking"] = {"B1": {"present": [B], "marks": {B: {"side": "left"}}}}
    assert _sides(bible, [_beat(1, [B, C])]) == {B: "left", C: "right"}


def test_an_animal_pair_is_not_split():
    beats = [_beat(1, [B, DOG])]
    assert _sides(_bible(pair_side_v1=True), beats) == {B: "left", DOG: "left"}


def test_a_character_with_partners_on_both_sides_is_left_alone():
    # Student pairs with Andre (right) and Bryce (left): any side breaks one pair, so the gaze side stays
    beats = [_beat(1, [B, A]), _beat(2, [C, A]), _beat(3, [C, B])]
    assert _sides(_bible(pair_side_v1=True), beats) == {B: "left", A: "right", C: "left"}


def test_marks_of_people_outside_a_pair_do_not_move():
    beats = [_beat(1, [A, B, C])]   # the gate checks the first two: Andre / Bryce, already opposite
    assert _sides(_bible(pair_side_v1=True), beats) == {A: "right", B: "left", C: "left"}


def test_depth_follows_the_side_actually_used():
    beats = [_beat(1, [B, C])]
    marks = blocking.resolve(_bible(pair_side_v1=True), beats)[0]["marks"]
    assert marks[B]["depth"] == "front" and marks[C]["depth"] == "front"   # one person on each side
