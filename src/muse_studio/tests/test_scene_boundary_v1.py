"""NEXT-9 scene_boundary_v1: director_pass, blocking, take_chaining and scene_row_review read ONE scene boundary
(``studio_face.scene_boundary``). Default OFF; flag off = the old per-stage rules, byte for byte."""
from __future__ import annotations

import copy
import hashlib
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
    assert all(s["scene_card_overlay_authored"] is None for s in on.values())
    # G07 checks cross-scene jumps independently of the optional scene-boundary overlay.
    assert {k: s["scene_id"] for k, s in off.items()} == {"B1": "SC01", "B2": "SC01", "B3": "SC01"}
    boundary_fields = ("time_jump", "director_pass", "scene_transition_in", "scene_card_overlay_authored")
    for k in boundary_fields:
        assert all(k not in s for s in off.values()), k
    # everything else is identical
    strip = lambda s: {k: v for k, v in s.items() if k not in boundary_fields}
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


@pytest.mark.parametrize("jump", [{"continuity": {"time_jump": True}}, {"action_summary": JUMP}])
@pytest.mark.parametrize("flashback", [False, True])
def test_opening_fill_anchor_and_next_beat_agree_in_all_consumers(jump, flashback):
    bible = _bible(blocking_v1=True)
    beats = [_beat(i, scene="SC1", framing="Medium Close-up", is_flashback=flashback,
                   **(jump if i == 3 else {})) for i in (1, 2, 3, 4)]
    cfg = DP.DirectorPassConfig(adjust_framing=False, max_fill_ratio=1)
    out = DP.run_director_pass(beats, bible, cfg)["beats"]
    expected = [b["scene_id"] for b in out]
    assert len(out) == 6  # both scenes get an opening wide
    assert expected == ["SC1"] * 3 + ["SC1~2"] * 3
    assert B.scene_keys(out, bible) == expected
    again = DP.run_director_pass(out, bible, cfg)["beats"]
    assert [(b["beat_id"], b["scene_id"]) for b in again] == [(b["beat_id"], b["scene_id"]) for b in out]
    shots = _compile(bible, out)
    assert sb.scene_ids(shots) == expected
    rows = SR.scene_rows({"shots": shots}, bible)
    assert [key for key, _ in rows] == ["SC1", "SC1~2"]
    assert [len(row) for _, row in rows] == [3, 3]
    states = tc.continuity_states(bible, out, shots)
    assert [states[s["shot_id"]]["scene_key"][2] for s in shots] == [1, 1, 1, 2, 2, 2]


def test_scene_ids_with_tildes_keep_distinct_rows_and_authored_blocking():
    bible = _bible(blocking_v1=True)
    bible["scene_blocking"] = {"SC~1": {"present": ["CHAR_ANNA", "CHAR_IVAN"]},
                               "SC": {"present": ["CHAR_ANNA"]}}
    beats = [_beat(1, scene="SC~1"), _beat(2, scene="SC~1", continuity={"time_jump": True})]
    resolved = B.resolve(bible, beats)
    assert resolved[1]["scene"] == "SC~1~2"
    assert set(resolved[1]["present"]) == {"CHAR_ANNA", "CHAR_IVAN"}
    beats = [_beat(1, scene="S"), _beat(2, scene="X"), _beat(3, scene="S"), _beat(4, scene="S~2")]
    shots = _compile(bible, beats)
    rows = SR.scene_rows({"shots": shots}, bible)
    assert [key for key, _ in rows] == ["S", "X", "S~3", "S~2"]
    assert SR.cut_shot_ids({"shots": shots}, {"S~2": {"status": "CUT"}}, bible) == [shots[3]["shot_id"]]


def test_flashback_default_dissolves_keep_one_review_row_but_authored_dissolve_splits():
    beats = [_beat(i, scene="S", is_flashback=True) for i in (1, 2, 3)]
    shots = _compile(_bible(), beats)
    assert all(s["transition_in"] == "dissolve" and s["scene_transition_in"] == "cut" for s in shots)
    assert len(SR.scene_rows({"shots": shots}, _bible())) == 1
    beats[2]["transition_in"] = "dissolve"
    shots = _compile(_bible(), beats)
    assert shots[2]["scene_transition_in"] == "dissolve"
    assert [len(row) for _, row in SR.scene_rows({"shots": shots}, _bible())] == [2, 1]


def test_director_jump_cut_check_and_adjustment_stop_at_scene_boundary():
    beats = [_beat(1, scene="S", framing="Close-up"),
             _beat(2, scene="S", framing="Close-up", continuity={"time_jump": True})]
    assert not [f for f in DP.validate(beats, _bible()) if f["code"] == "JUMP_CUT"]
    assert [f for f in DP.validate(beats, _bible(on=None)) if f["code"] == "JUMP_CUT"]
    report = DP.run_director_pass(beats, _bible(), DP.DirectorPassConfig(fill_gaps=False))
    assert [b["framing"] for b in report["beats"]] == ["Close-up", "Close-up"]


def _legacy_stage_payloads(off=None):
    bible = _bible(on=off, blocking_v1=True, take_chaining_v1=True)
    beats = [_beat(1, scene="SC1", framing="Medium Close-up", chars=("CHAR_ANNA", "CHAR_IVAN")),
             _beat(2, scene="SC1", framing="Medium Close-up"),
             _beat(3, JUMP, scene="SC1", framing="Medium Close-up", continuity={"time_jump": True}),
             _beat(4, scene="SC1", scene_card_overlay="NIGHT"),
             _beat(5, scene="SC2", loc="LOC_HALL", is_flashback=True),
             _beat(6, scene="SC1", is_flashback=True, transition_in="dissolve")]
    cfg = DP.DirectorPassConfig(adjust_framing=False, max_fill_ratio=1)
    shots = _compile(bible, beats)
    return {
        "director_run": DP.run_director_pass(beats, bible, cfg),
        "director_validate": DP.validate(beats, bible, cfg),
        "blocking_keys": B.scene_keys(beats, bible),
        "blocking_resolve": B.resolve(bible, beats),
        "compiler_shots": shots,
        "take_chaining": tc.continuity_states(bible, beats, shots),
        "scene_rows": SR.scene_rows({"shots": shots}, bible),
    }


# Serialized legacy stage outputs from pre-WP base 4db19d82a1554bf8dc5c5d22c424b522be0a4bc8.
# Generated by loading that revision's unchanged core modules, not by accepting the candidate's output.
LEGACY_STAGE_SHA256 = {
    "director_run": "3256618b0f796d728925b386ed058c678d58fddeee37548fadc4ab7810755c48",
    "director_validate": "2633cb2c5c19aee2b40dde6fb66b00aa7ab9c09b189b6f13634e3c6456c920f7",
    "blocking_keys": "d2bec7168462ec78889a8e0d64bcc54818c802b6908f0fb84513fea5f88cbeef",
    "blocking_resolve": "1d0d161752d85c6362b005f37c9a8880ade9391516d8c08ed761bfaa36e13af0",
    "compiler_shots": "e1a4077286564568a0ee0a2d222da2128a6f92e9669a3406d6af7d344cd54896",
    "take_chaining": "fc92de68b6cfbf343d7168e457ab4a8ae8f2a3d05bd27973a6c9c2466180ff25",
    "scene_rows": "3870e3dee4a40c1f4428c0ff356d72315b9156af92e932e009b1ba873f75bab9",
}


@pytest.mark.parametrize("off", [None, False, "true", 1])
@pytest.mark.parametrize("stage", LEGACY_STAGE_SHA256)
def test_flag_off_stage_bytes_match_pre_wp_revision(stage, off):
    payload = _legacy_stage_payloads(off)[stage]
    if stage in ("compiler_shots", "scene_rows"):
        # G07 added the authored scene ID even when the boundary overlay is off.
        # Check it independently before comparing the entire pre-G07 record.
        shots = payload if stage == "compiler_shots" else [s for _, row in payload for s in row]
        assert [s.pop("scene_id") for s in shots] == ["SC1", "SC1", "SC1", "SC1", "SC2", "SC1"]
    data = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    assert hashlib.sha256(data).hexdigest() == LEGACY_STAGE_SHA256[stage]


def test_chapter_title_flashback_splits_at_the_same_beat_before_and_after_compiling():
    beats = [_beat(1, scene="S"), _beat(2, scene="S", chapter_title="FLASHBACK"),
             _beat(3, scene="S", chapter_title="FLASHBACK")]
    assert sb.runs(beats) == sb.runs(_compile(_bible(), beats)) == [(0, 1), (1, 3)]
    assert _scene_ids_of(DP.run_director_pass(beats, _bible())) == ["S", "S~2", "S~2"]


def test_chain_step_before_time_jump_anchor_stays_in_its_scene_in_all_consumers():
    bible = _bible(blocking_v1=True, take_chaining_v1=True)
    beats = [_beat(1, scene="S"),
             _beat(2, "Anna had dropped the book.", scene="S", continuity={"time_jump": True})]
    cfg = DP.DirectorPassConfig(adjust_framing=False, max_fill_ratio=1)
    out = DP.run_director_pass(beats, bible, cfg)["beats"]
    anchor = next(i for i, b in enumerate(out) if b["beat_id"] == "B2")
    assert out[anchor - 1]["director_pass"]["class"] == "chain_step"
    expected = [b["scene_id"] for b in out]
    assert expected[anchor - 1] == expected[anchor] == "S~2"
    assert B.scene_keys(out, bible) == expected
    resolved = B.resolve(bible, out)
    assert resolved[anchor - 1]["marks"] == resolved[anchor]["marks"]
    shots = _compile(bible, out)
    assert sb.scene_ids(shots) == expected
    assert [key for key, _ in SR.scene_rows({"shots": shots}, bible)] == ["S", "S~2"]
    plan = tc.chain_plan(shots, tc.continuity_states(bible, out, shots))
    assert plan[shots[anchor]["shot_id"]]["reason"] != "scene break"
    assert plan[shots[anchor]["shot_id"]]["prev_shot_id"] == shots[anchor - 1]["shot_id"]


def test_auto_location_cards_keep_intercuts_together_but_authored_cards_split():
    bible = _bible(blocking_v1=True)
    beats = [_beat(1, scene="S"), _beat(2, scene="S", loc="LOC_HALL", transition_in="intercut"),
             _beat(3, scene="S", transition_in="intercut")]
    assert B.scene_keys(beats, bible) == ["S"] * 3
    shots = _compile(bible, beats)
    assert [s["scene_card_overlay"] for s in shots] == ["OFFICE", "HALLWAY", "OFFICE"]
    assert sb.scene_ids(shots) == ["S"] * 3
    manifest = {"shots": shots}
    assert [(key, len(row)) for key, row in SR.scene_rows(manifest, bible)] == [("S", 3)]
    assert SR.cut_shot_ids(manifest, {"S": {"status": "CUT"}}, bible) == [s["shot_id"] for s in shots]
    # Even a card with the same text as the auto location card remains an authored hard break.
    beats[1]["scene_card_overlay"] = "HALLWAY"
    shots = _compile(bible, beats)
    assert sb.scene_ids(shots) == sb.scene_ids(beats) == ["S", "S~2", "S~2"]
    by_beat = {b["beat_id"]: b for b in beats}
    assert sb.scene_ids(shots, lambda s: by_beat[s["beat_id"]]) == ["S", "S~2", "S~2"]


@pytest.mark.parametrize("directed", [False, True])
def test_numeric_suffix_authored_scene_does_not_inherit_another_scenes_blocking(directed):
    bible = _bible(blocking_v1=True)
    bible["scene_blocking"] = {"S": {"present": ["CHAR_ANNA", "CHAR_IVAN"],
                                      "marks": {"CHAR_ANNA": {"side": "left", "depth": "back"}}}}
    beats = [_beat(1, scene="S"), _beat(2, scene="S~2"),
             _beat(3, scene="S~2", continuity={"time_jump": True}),
             _beat(4, scene="S", continuity={"time_jump": True})]
    if directed:
        beats = DP.run_director_pass(beats, bible, DP.DirectorPassConfig(fill_gaps=False))["beats"]
    resolved = B.resolve(bible, beats)
    assert set(resolved[0]["present"]) == set(resolved[3]["present"]) == {"CHAR_ANNA", "CHAR_IVAN"}
    for state in resolved[1:3]:
        assert state["present"] == ["CHAR_ANNA"]
        assert state["marks"] == {"CHAR_ANNA": {"side": "right", "depth": "front"}}
    assert resolved[0]["marks"]["CHAR_ANNA"] == resolved[3]["marks"]["CHAR_ANNA"] == {
        "side": "left", "depth": "back"}


def test_cutaway_without_authored_id_keeps_the_reused_scenes_blocking():
    bible = _bible(blocking_v1=True)
    bible["scene_blocking"] = {"S": {"present": ["CHAR_ANNA", "CHAR_IVAN"],
                                      "marks": {"CHAR_ANNA": {"side": "left", "depth": "back"}}}}
    beats = [_beat(1, scene="S"), _beat(2, scene="X", continuity={"time_jump": True}),
             _beat(3, scene="S", continuity={"time_jump": True})]
    beats = DP.run_director_pass(beats, bible, DP.DirectorPassConfig(fill_gaps=False))["beats"]
    reused = beats[2]["scene_id"]
    assert reused != "S" and beats[2]["authored_scene_id"] == "S"
    cutaway = {k: v for k, v in beats[2].items() if k not in ("authored_scene_id", "continuity")}
    cutaway["beat_id"] = "B099"   # a staging insert at the end of the scene carries only the stamped id
    resolved = B.resolve(bible, beats + [cutaway])
    for state in resolved[2:]:
        assert set(state["present"]) == {"CHAR_ANNA", "CHAR_IVAN"}
        assert state["marks"]["CHAR_ANNA"] == {"side": "left", "depth": "back"}
