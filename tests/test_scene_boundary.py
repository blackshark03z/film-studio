"""NEXT-9: the one scene boundary (studio_face.scene_boundary, flag world_rules.scene_boundary_v1)."""
from __future__ import annotations

import ast
from pathlib import Path

from studio_face import scene_boundary as sb


def beat(i, loc="LOC_A", chapter="CH01", action="Anna waits.", **kw):
    b = {"beat_id": f"B{i}", "chapter_id": chapter, "location": loc, "action_summary": action}
    b.update(kw)
    return b


def ids(items, beat_of=None):
    return sb.scene_ids(items, beat_of)


# ---- required cases -------------------------------------------------------------------------------------------------
def test_a_return_to_the_same_location_after_a_time_jump_is_a_new_scene():
    items = [beat(1), beat(2), beat(3, action="Three hours later, Anna is still at the desk."), beat(4)]
    assert [sb.opens_scene(items, i) for i in range(4)] == [True, False, True, False]
    assert sb.runs(items) == [(0, 2), (2, 4)]
    # the same with an authored continuity.time_jump and no time words
    jump = [beat(1), beat(2), beat(3, continuity={"time_jump": True}), beat(4)]
    assert sb.runs(jump) == [(0, 2), (2, 4)]
    # ... and inside one authored scene_id
    authored = [beat(i, scene_id="SC01", **({"continuity": {"time_jump": True}} if i == 3 else {})) for i in (1, 2, 3, 4)]
    assert sb.runs(authored) == [(0, 2), (2, 4)]
    assert ids(authored) == ["SC01", "SC01", "SC01~2", "SC01~2"]


def test_the_same_location_in_continuous_time_is_one_scene():
    items = [beat(1), beat(2), beat(3), beat(4, action="She told Ivan once that she would stay later.")]
    assert sb.runs(items) == [(0, 4)]     # "later" deep in the sentence is not a time cue
    assert len(set(ids(items))) == 1
    authored = [beat(i, scene_id="SC01") for i in (1, 2, 3)]
    assert sb.runs(authored) == [(0, 3)]


def test_a_scene_card_overlay_starts_a_scene():
    items = [beat(1), beat(2, scene_card_overlay="NIGHT"), beat(3, scene_card_overlay="NIGHT"), beat(4)]
    assert [sb.opens_scene(items, i) for i in range(4)] == [True, True, False, False]


# ---- the rest of the rule --------------------------------------------------------------------------------------------
def test_place_and_authored_id():
    assert sb.runs([beat(1), beat(2, loc="LOC_B"), beat(3, loc="LOC_B")]) == [(0, 1), (1, 3)]
    assert sb.runs([beat(1), beat(2, chapter="CH02")]) == [(0, 1), (1, 2)]
    # an authored id wins over the location: an intercut location change stays in the scene
    assert sb.runs([beat(1, scene_id="S"), beat(2, loc="LOC_B", scene_id="S")]) == [(0, 2)]
    assert sb.runs([beat(1, scene_id="S"), beat(2, scene_id="T")]) == [(0, 1), (1, 2)]
    assert sb.runs([beat(1, scene_id="S"), beat(2)]) == [(0, 1), (1, 2)]    # one authored, one not


def test_transition_and_flashback_break_but_a_cut_or_intercut_does_not():
    assert sb.runs([beat(1), beat(2, transition_in="dissolve")]) == [(0, 1), (1, 2)]
    assert sb.runs([beat(1), beat(2, transition_in="cut")]) == [(0, 2)]
    assert sb.runs([beat(1), beat(2, transition_in="intercut")]) == [(0, 2)]
    assert sb.runs([beat(1), beat(2, is_flashback=True), beat(3, is_flashback=True)]) == [(0, 1), (1, 3)]


def test_shots_of_one_beat_are_one_scene_and_a_shot_reads_its_beat():
    shots = [{"shot_id": "S1", "beat_id": "B1", "location": "LOC_A", "action_summary": "Anna waits."},
             {"shot_id": "S2", "beat_id": "B1", "location": "LOC_A", "action_summary": "Three hours later, Anna sits."},
             {"shot_id": "S3", "beat_id": "B2", "location": "LOC_A", "action_summary": "Anna sits."}]
    assert sb.runs(shots) == [(0, 3)]      # same beat_id: never split
    beats = {"B1": {"scene_id": "SC1"}, "B2": {"scene_id": "SC2"}}
    assert sb.runs(shots, lambda s: beats.get(s["beat_id"])) == [(0, 2), (2, 3)]
    assert ids(shots, lambda s: beats.get(s["beat_id"])) == ["SC1", "SC1", "SC2"]


def test_a_shot_flashback_default_dissolve_is_not_an_authored_time_cut():
    shots = [{"shot_id": "S1", "beat_id": "B1", "location": "LOC_A", "is_flashback": True, "transition_in": "dissolve"},
             {"shot_id": "S2", "beat_id": "B2", "location": "LOC_A", "is_flashback": True, "transition_in": "dissolve"}]
    beats = {"B1": {}, "B2": {}}
    assert sb.runs(shots, lambda s: beats[s["beat_id"]]) == [(0, 2)]
    beats["B2"] = {"transition_in": "dissolve"}      # authored
    assert sb.runs(shots, lambda s: beats[s["beat_id"]]) == [(0, 1), (1, 2)]


def test_scene_ids_are_unique_per_scene_and_stable():
    items = [beat(1, scene_id="SC01"), beat(2, scene_id="SC02"), beat(3, scene_id="SC01"), beat(4, loc="X"), beat(5, loc="X")]
    assert ids(items) == ["SC01", "SC02", "SC01~2", "B4", "B4"]
    assert ids([]) == [] and sb.runs([]) == []
    assert ids([{"location": "L"}]) == ["#1"]


def test_flag_is_json_true_only():
    assert sb.enabled({"world_rules": {"scene_boundary_v1": True}}) is True
    for off in (None, {}, {"world_rules": None}, {"world_rules": {"scene_boundary_v1": "true"}},
                {"world_rules": {"scene_boundary_v1": 1}}, {"world_rules": {"scene_boundary_v1": False}}):
        assert sb.enabled(off) is False


def test_the_helper_is_a_neutral_leaf():
    tree = ast.parse(Path(sb.__file__).read_text(encoding="utf-8"))
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not [m for m in mods if m.split(".")[0] in ("film_pipeline", "muse_studio", "afp")]


def test_opening_wide_and_time_jump_anchor_are_one_scene():
    items = [beat(1, scene_id="S"),
             beat("2__dp_establish1", scene_id="S~2", director_pass={
                 "inserted": True, "class": "establish", "anchor_beat_id": "B2"}),
             beat(2, scene_id="S~2", continuity={"time_jump": True}), beat(3, scene_id="S~2")]
    assert sb.runs(items) == [(0, 1), (1, 4)]
    assert ids(items) == ["S", "S~2", "S~2", "S~2"]
    items[1]["director_pass"]["anchor_beat_id"] = "OTHER"
    assert sb.opens_scene(items, 2)  # an unrelated fill cannot hide a real jump


def test_generated_ids_do_not_collide_with_authored_ids_or_fallback_ids():
    items = [beat(1, scene_id="S"), beat(2, scene_id="X"), beat(3, scene_id="S"),
             beat(4, scene_id="S~2"), beat(5, scene_id="B6"), beat(6)]
    assert ids(items) == ["S", "X", "S~3", "S~2", "B6", "B6~2"]
    for item, sid in zip(items, ids(items)):
        item["scene_id"] = sid
    assert ids(items) == ["S", "X", "S~3", "S~2", "B6", "B6~2"]


def test_compiled_flashback_uses_authored_transition_in_without_beat_lookup():
    items = [dict(beat(i), is_flashback=True, transition_in="dissolve", scene_transition_in="cut")
             for i in (1, 2, 3)]
    assert sb.runs(items) == [(0, 3)]
    items[2]["scene_transition_in"] = "dissolve"
    assert sb.runs(items) == [(0, 2), (2, 3)]


def test_flashback_chapter_title_is_the_same_boundary_as_the_compiled_flag():
    items = [beat(1, scene_id="S"), beat(2, scene_id="S", chapter_title="FLASHBACK"),
             beat(3, scene_id="S", chapter_title="FLASHBACK")]
    assert sb.runs(items) == [(0, 1), (1, 3)]
