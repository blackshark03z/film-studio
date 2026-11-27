"""NEXT-9 scene_boundary_v1: director_pass, blocking, take_chaining and scene_row_review read ONE scene boundary
(``studio_face.scene_boundary``). Default OFF; flag off = the old per-stage rules, byte for byte."""
from __future__ import annotations

import copy
import json

import pytest

from muse_studio.core import blocking as B
from muse_studio.core import director_pass as DP
from muse_studio.core import scene_row_review as SR
from muse_studio.core import take_chaining as tc
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from studio_face import scene_boundary as sb

FLAG = "scene_boundary_v1"
JUMP = "Three hours later, Anna is still at the desk."


def _bible(on=True, **rules):
    r = dict(rules)
    if on is not None:
        r[FLAG] = on
    return {
        "characters": [
            {"id": "CHAR_ANNA", "name": "Anna", "look_verbatim": "Anna wears a navy uniform.", "axis_gaze": "looking screen-left"},
            {"id": "CHAR_IVAN", "name": "Ivan", "look_verbatim": "Ivan wears a gray jacket.", "axis_gaze": "looking screen-right"},
        ],
        "locations": [
            {"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "A small office with a walnut desk."},
            {"id": "LOC_HALL", "name": "Hallway", "look_verbatim": "A long empty corridor."},
        ],
        "props_ledger": [],
        "world_rules": r,
    }


def _beat(i, action="Anna works.", *, loc="LOC_OFFICE", scene=None, chars=("CHAR_ANNA",), framing="Wide Shot", **extra):
    b = {
        "beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": "CH01", "location": loc,
        "characters_present": list(chars), "speaker": None, "dialogue": None, "framing": framing, "lens_mm": 50,
        "action_summary": action, "source_start_s": float(i), "source_end_s": float(i) + 1,
    }
    if scene:
        b["scene_id"] = scene
    b.update(extra)
    return b


def _shot(i, beat=None, loc="LOC_OFFICE", **kw):
    s = {"shot_id": f"S{i}", "order": i, "beat_id": beat or f"B{i}", "chapter_id": "CH01", "location": loc,
         "characters_present": ["CHAR_ANNA"], "transition_in": "cut", "is_flashback": False, "scene_card_overlay": None,
         "action_summary": "Anna works.", "shot_role": "reaction_or_action", "duration_s": 8, "compiled_prompt": "p"}
    s.update(kw)
    return s


# =====================================================================================================================
# the shared helper (also tested in the AFP suite, tests/test_scene_boundary.py)
# =====================================================================================================================
def test_helper_rule_in_the_muse_suite():
    assert sb.enabled({"world_rules": {FLAG: True}}) and not sb.enabled({"world_rules": {FLAG: "true"}})
    beats = [_beat(1), _beat(2), _beat(3, JUMP), _beat(4)]
    assert sb.runs(beats) == [(0, 2), (2, 4)]
    assert sb.runs([_beat(1), _beat(2, scene_card_overlay="NIGHT")]) == [(0, 1), (1, 2)]
    assert sb.runs([_beat(1), _beat(2), _beat(3)]) == [(0, 3)]


# =====================================================================================================================
# stage 1: director_pass
# =====================================================================================================================
def _scene_ids_of(report):
    return [b["scene_id"] for b in report["beats"] if "__dp_" not in b["beat_id"]]


def test_director_pass_return_after_a_time_jump_is_a_new_scene():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01"), _beat(3, JUMP, scene="SC01"), _beat(4, scene="SC01")]
    original = copy.deepcopy(beats)
    report = DP.run_director_pass(beats, _bible())
    assert beats == original, "input must not be mutated"
    assert _scene_ids_of(report) == ["SC01", "SC01", "SC01~2", "SC01~2"]
    # no authored ids at all: the shared boundary still splits at the jump
    plain = DP.run_director_pass([_beat(i, JUMP if i == 3 else "Anna works.") for i in (1, 2, 3, 4)], _bible())
    ids = _scene_ids_of(plain)
    assert ids[0] == ids[1] != ids[2] == ids[3]


def test_director_pass_same_location_in_continuous_time_stays_one_scene():
    beats = [_beat(i, scene="SC01") for i in (1, 2, 3, 4)]
    assert set(_scene_ids_of(DP.run_director_pass(beats, _bible()))) == {"SC01"}
    assert len(set(_scene_ids_of(DP.run_director_pass([_beat(i) for i in (1, 2, 3)], _bible())))) == 1


def test_director_pass_scene_card_overlay_starts_a_scene():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01"), _beat(3, scene="SC01", scene_card_overlay="NIGHT"),
             _beat(4, scene="SC01", scene_card_overlay="NIGHT")]
    assert _scene_ids_of(DP.run_director_pass(beats, _bible())) == ["SC01", "SC01", "SC01~2", "SC01~2"]


def test_director_pass_an_intercut_location_change_stays_in_its_authored_scene():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01", loc="LOC_HALL", transition_in="intercut")]
    assert _scene_ids_of(DP.run_director_pass(beats, _bible())) == ["SC01", "SC01"]


def test_director_pass_fills_inherit_the_stamped_scene_and_validate_does_not_mutate():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01"), _beat(3, JUMP, scene="SC01", framing="Medium Close-up")]
    report = DP.run_director_pass(beats, _bible())
    fill = next(b for b in report["beats"] if "__dp_time" in b["beat_id"])
    anchor = next(b for b in report["beats"] if b["beat_id"] == "B3")
    assert fill["scene_id"] == anchor["scene_id"] == "SC01~2"
    before = copy.deepcopy(beats)
    DP.validate(beats, _bible())
    assert beats == before


def _digest(report):
    return json.dumps(report, sort_keys=True, default=str)


@pytest.mark.parametrize("off", [None, False, "true", 1, 0])
def test_director_pass_flag_off_is_the_old_output(off):
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01"), _beat(3, JUMP, scene="SC01"), _beat(4, scene="SC01"),
             _beat(5, scene="SC01", loc="LOC_HALL")]
    base = _digest(DP.run_director_pass(beats, _bible(on=None)))
    assert _digest(DP.run_director_pass(beats, _bible(on=off))) == base
    assert _digest(DP.validate(beats, _bible(on=off))) == _digest(DP.validate(beats, _bible(on=None)))
    assert all(b["scene_id"] in ("SC01",) for b in json.loads(base)["beats"]), "flag off never restamps scene ids"


# =====================================================================================================================
# stage 2: blocking
# =====================================================================================================================
def test_blocking_return_after_a_time_jump_is_a_new_scene_with_fresh_presence():
    beats = [_beat(1, chars=("CHAR_ANNA", "CHAR_IVAN")), _beat(2, chars=("CHAR_ANNA",)),
             _beat(3, JUMP, chars=("CHAR_ANNA",)), _beat(4, chars=("CHAR_ANNA",))]
    on = B.resolve(_bible(blocking_v1=True), beats)
    off = B.resolve(_bible(on=None, blocking_v1=True), beats)
    assert [e["scene"] for e in on][2] != [e["scene"] for e in on][1]
    assert [e["scene"] for e in on][0] == [e["scene"] for e in on][1] == "B1"
    assert [e["scene"] for e in on][2] == [e["scene"] for e in on][3]
    assert "CHAR_IVAN" in on[1]["present"] or "CHAR_IVAN" in on[1]["marks"]   # still the first scene: Ivan stays on
    assert "CHAR_IVAN" not in on[2]["present"]                                  # fresh scene: only who it names
    assert len({e["scene"] for e in off}) == 1                                 # flag off: one run (old rule)


def test_blocking_same_location_continuous_time_keeps_presence_and_marks():
    beats = [_beat(1, chars=("CHAR_ANNA", "CHAR_IVAN")), _beat(2, chars=("CHAR_ANNA",)), _beat(3, chars=("CHAR_ANNA",))]
    on = B.resolve(_bible(blocking_v1=True), beats)
    assert len({e["scene"] for e in on}) == 1
    assert [e["present"] for e in on] == [e["present"] for e in B.resolve(_bible(on=None, blocking_v1=True), beats)]


def test_blocking_scene_card_overlay_starts_a_scene():
    beats = [_beat(1), _beat(2), _beat(3, scene_card_overlay="NIGHT")]
    assert B.scene_keys(beats, _bible()) == ["B1", "B1", "B3"]
    assert B.scene_keys(beats, _bible(on=None)) == ["B1", "B1", "B1"]


def test_blocking_scene_keys_without_a_bible_or_flag_are_the_old_keys():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01"), _beat(3, JUMP, scene="SC01")]
    old = B.scene_keys(beats)
    assert old == B.scene_keys(beats, _bible(on=None)) == B.scene_keys(beats, _bible(on="true"))
    assert B.scene_keys(beats, _bible()) == ["SC01", "SC01", "SC01~2"]


def test_blocking_a_repeated_authored_scene_keeps_its_authored_opening():
    bible = _bible(blocking_v1=True)
    bible["scene_blocking"] = {"SC01": {"present": ["CHAR_ANNA", "CHAR_IVAN"]}}
    beats = [_beat(1, scene="SC01", chars=("CHAR_ANNA",)), _beat(2, JUMP, scene="SC01", chars=("CHAR_ANNA",))]
    on = B.resolve(bible, beats)
    assert on[1]["scene"] == "SC01~2"
    assert set(on[1]["present"]) == {"CHAR_ANNA", "CHAR_IVAN"}   # the ~2 scene reads SC01's authored opening


# =====================================================================================================================
# stage 3: take_chaining
# =====================================================================================================================
TC_BIBLE = {"world_rules": {tc.FLAG: True, FLAG: True}, "characters": [{"id": "ANDRE", "name": "Andre"}],
            "locations": [{"id": "BARN", "name": "Barn"}], "props_ledger": []}
TC_OFF = {"world_rules": {tc.FLAG: True}, "characters": [{"id": "ANDRE", "name": "Andre"}],
          "locations": [{"id": "BARN", "name": "Barn"}], "props_ledger": []}


def _tshot(i, **kw):
    return _shot(i, loc="BARN", characters_present=["ANDRE"], **kw)


def _tbeats(shots, **by_beat):
    return [dict({"beat_id": s["beat_id"], "chapter_id": s["chapter_id"]}, **by_beat.get(s["beat_id"], {})) for s in shots]


def _scene_no(bible, shots, beats):
    st = tc.continuity_states(bible, beats, shots)
    return [st[s["shot_id"]]["scene_key"][2] for s in shots]


def test_take_chaining_return_after_a_time_jump_is_a_new_scene_and_breaks_the_chain():
    shots = [_tshot(i) for i in (1, 2, 3, 4)]
    beats = _tbeats(shots, B3={"action_summary": JUMP})
    # the cue is on the shot (the compiler carries action_summary)
    shots[2]["action_summary"] = JUMP
    on = _scene_no(TC_BIBLE, shots, beats)
    assert on[0] == on[1] != on[2] == on[3]
    assert len(set(_scene_no(TC_OFF, shots, beats))) == 1        # flag off: a time cue text never split it
    plan = tc.chain_plan(shots, tc.continuity_states(TC_BIBLE, beats, shots))
    assert plan["S3"]["decision"] == "NONE" and plan["S3"]["reason"] == "scene break"
    assert plan["S4"]["prev_shot_id"] == "S3"


def test_take_chaining_same_location_in_continuous_time_is_one_scene():
    shots = [_tshot(i) for i in (1, 2, 3)]
    assert len(set(_scene_no(TC_BIBLE, shots, _tbeats(shots)))) == 1


def test_take_chaining_scene_card_overlay_and_authored_scene_id_start_a_scene():
    shots = [_tshot(1), _tshot(2), _tshot(3, scene_card_overlay="NIGHT")]
    on = _scene_no(TC_BIBLE, shots, _tbeats(shots))
    assert on[0] == on[1] != on[2]
    shots = [_tshot(1), _tshot(2), _tshot(3)]
    by = {"B1": {"scene_id": "SC1"}, "B2": {"scene_id": "SC1"}, "B3": {"scene_id": "SC2"}}
    on = _scene_no(TC_BIBLE, shots, _tbeats(shots, **by))
    assert on[0] == on[1] != on[2]
    assert len(set(_scene_no(TC_OFF, shots, _tbeats(shots, **by)))) == 1     # flag off: scene_id is not read


def test_take_chaining_a_chain_never_crosses_a_place_change_even_in_one_authored_scene():
    shots = [_tshot(1), _shot(2, loc="YARD", characters_present=["ANDRE"])]
    by = {"B1": {"scene_id": "SC1"}, "B2": {"scene_id": "SC1", "transition_in": "intercut"}}
    on = _scene_no(TC_BIBLE, shots, _tbeats(shots, **by))
    assert on[0] != on[1]


@pytest.mark.parametrize("off", [None, False, "true", 1])
def test_take_chaining_flag_off_states_are_unchanged(off):
    shots = [_tshot(1), _tshot(2, scene_card_overlay="NIGHT"), _tshot(3, transition_in="dissolve"), _tshot(4)]
    beats = _tbeats(shots, B2={"scene_id": "SC1"}, B3={"continuity": {"time_jump": True}})
    bible = {"world_rules": {tc.FLAG: True, **({} if off is None else {FLAG: off})}, "characters": TC_OFF["characters"],
             "locations": TC_OFF["locations"], "props_ledger": []}
    assert tc.continuity_states(bible, beats, shots) == tc.continuity_states(TC_OFF, beats, shots)


# =====================================================================================================================
# stage 4: scene_row_review
# =====================================================================================================================
def _rows(manifest, bible=None):
    return [(k, [s["shot_id"] for s in v]) for k, v in SR.scene_rows(manifest, bible)]


def test_scene_rows_return_after_a_time_jump_is_its_own_row():
    shots = [_shot(1), _shot(2), _shot(3, action_summary=JUMP), _shot(4)]
    assert _rows({"shots": shots}, _bible()) == [("B1", ["S1", "S2"]), ("B3", ["S3", "S4"])]
    # old rule: the same location is one row whatever the time
    assert _rows({"shots": shots}) == [("LOC_OFFICE", ["S1", "S2", "S3", "S4"])]


def test_scene_rows_continuous_same_location_is_one_row_and_ids_are_unique():
    shots = [_shot(i, scene_id="SC01") for i in (1, 2)] + [_shot(3, scene_id="SC02"), _shot(4, scene_id="SC01")]
    rows = _rows({"shots": shots}, _bible())
    assert rows == [("SC01", ["S1", "S2"]), ("SC02", ["S3"]), ("SC01~2", ["S4"])]
    assert len({k for k, _ in rows}) == len(rows)


def test_scene_rows_scene_card_overlay_starts_a_row():
    shots = [_shot(1), _shot(2, scene_card_overlay="NIGHT"), _shot(3, scene_card_overlay="NIGHT")]
    assert _rows({"shots": shots}, _bible()) == [("B1", ["S1"]), ("B2", ["S2", "S3"])]


def test_scene_rows_several_shots_of_a_beat_stay_together():
    shots = [_shot(1, beat="B1"), _shot(2, beat="B1", action_summary=JUMP), _shot(3, beat="B2")]
    assert _rows({"shots": shots}, _bible()) == [("B1", ["S1", "S2", "S3"])]


@pytest.mark.parametrize("off", [None, False, "true", 1])
def test_scene_rows_flag_off_is_the_old_grouping(off):
    shots = [_shot(1, scene_id="SC01"), _shot(2, action_summary=JUMP, scene_id="SC01"), _shot(3, loc="LOC_HALL", scene_id="SC02"),
             _shot(4, scene_id="SC01")]
    manifest = {"shots": shots}
    bible = _bible(on=off)
    assert _rows(manifest, bible) == _rows(manifest) == _rows(manifest, _bible(on=None))
    assert SR.cut_shot_ids(manifest, {"SC01": {"status": "CUT"}}, bible) == SR.cut_shot_ids(manifest, {"SC01": {"status": "CUT"}})


def test_cut_shot_ids_follow_the_shared_row_ids():
    shots = [_shot(1), _shot(2, action_summary=JUMP)]
    assert SR.cut_shot_ids({"shots": shots}, {"B2": {"status": "CUT"}}, _bible()) == ["S2"]
    assert SR.cut_shot_ids({"shots": shots}, {"B2": {"status": "CUT"}}) == []


# =====================================================================================================================
# compiler: the beat facts the shot-level stages need
# =====================================================================================================================
def _compile(bible, beats):
    return ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]


def test_compiler_carries_the_boundary_facts_onto_the_shot_only_when_the_flag_is_on():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01", continuity={"time_jump": True}),
             _beat(3, JUMP, scene="SC01", director_pass={"inserted": True, "class": "time", "story_event": False})]
    on = {s["beat_id"]: s for s in _compile(_bible(), beats)}
    off = {s["beat_id"]: s for s in _compile(_bible(on=None), beats)}
    assert on["B1"]["scene_id"] == "SC01" and "time_jump" not in on["B1"]
    assert on["B2"]["time_jump"] is True
    assert on["B3"]["director_pass"] == {"inserted": True, "class": "time"}
    for k in ("scene_id", "time_jump", "director_pass"):
        assert all(k not in s for s in off.values()), k
    # everything else is identical
    strip = lambda s: {k: v for k, v in s.items() if k not in ("scene_id", "time_jump", "director_pass")}
    assert [strip(s) for s in on.values()] == [strip(s) for s in off.values()]


def test_a_compiled_shot_list_splits_at_the_same_places_as_its_beats():
    beats = [_beat(1, scene="SC01"), _beat(2, scene="SC01", continuity={"time_jump": True}), _beat(3, scene="SC01"),
             _beat(4, scene="SC02")]
    shots = _compile(_bible(), beats)
    by_beat = {b["beat_id"]: b for b in beats}
    on_shots = sb.runs(shots, lambda s: by_beat.get(s["beat_id"]))
    on_beats = sb.runs(beats)
    assert on_shots == on_beats == [(0, 1), (1, 3), (3, 4)]
    # without the beat lookup, the shot-level facts alone give the same answer
    assert sb.runs(shots) == on_beats
