"""WP G2 (gap_g2_v1): strand-scoped blocking (Q06), group fill for 3+ people (S11), size-reversal finding (C08) and the
dialogue lead_face rule. Every fix has a flag-on test that fails without it; flag OFF is byte-identical to the base
(GOLDEN_OFF was taken by running ``_snapshot`` against the pre-change source, ``git archive 7e5bfa18``)."""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from muse_studio.core import blocking as blk, director_pass as dp, framing_gate as FG, scene_row_review as SR
from muse_studio.core.film_qc_engine import FilmQCEngine

ANA, BOB, CAL = "CHAR_ANA", "CHAR_BOB", "CHAR_CAL"
CHARS = [{"id": ANA, "name": "Ana"}, {"id": BOB, "name": "Bob"}, {"id": CAL, "name": "Cal"}]
LOCS = [{"id": "L1", "name": "the yard"}, {"id": "L2", "name": "the shed"}]
GOLDEN_OFF = "c262a391bbfdfc0239b5c5aa9497fc79b8ee1bff0a02c835a68ddc76735acb9a"


def bible(on=True, blocking=True, **rules):
    wr = dict(rules)
    if blocking:
        wr["blocking_v1"] = True
    if on is not None:
        wr["gap_g2_v1"] = on
    return {"world_rules": wr, "characters": copy.deepcopy(CHARS), "locations": copy.deepcopy(LOCS)}


def beat(i, framing, chars, **kw):
    d = {"beat_id": f"B{i}", "shot_id": f"S{i}", "scene_id": "SC1", "chapter_id": "CH1", "location": "L1",
         "framing": framing, "characters_present": list(chars), "action_summary": kw.pop("action", "They stand."),
         "speaker": None, "dialogue": None, "camera_motion": "static", "source_start_s": i * 5.0,
         "source_end_s": i * 5.0 + 4, "duration_s": 5}
    d.update(kw)
    return d


CFG = dp.DirectorPassConfig(max_fill_ratio=1.0)


def added(result, cls):
    return [a for a in result["added"] if a["class"] == cls]


# ---------------------------------------------------------------------------------------------------- Q06 strands
def intercut():
    return [beat(1, "Medium Shot", [ANA], location="L1"), beat(2, "Medium Shot", [BOB], location="L2"),
            beat(3, "Medium Shot", [CAL], location="L1"), beat(4, "Medium Shot", [BOB], location="L2"),
            beat(5, "Medium Shot", [ANA], location="L1")]


def test_q06_off_merges_intercut_into_one_state():
    states = blk.resolve(bible(on=None), intercut())
    assert states[3]["present"] == [ANA, BOB, CAL]   # A's and C's cast shows in B's frames: a false 3-person group
    assert {st["scene"] for st in states} == {"SC1"}


def test_q06_on_scopes_presence_per_strand():
    states = blk.resolve(bible(), intercut())
    assert [st["scene"] for st in states] == ["SC1", "SC1@L2", "SC1", "SC1@L2", "SC1"]
    assert states[1]["present"] == [BOB] and states[3]["present"] == [BOB]
    assert states[2]["present"] == [ANA, CAL]
    assert states[1]["strand"] == "L2" and states[0]["strand"] == "L1"


def test_q06_strand_state_survives_a_revisit():
    states = blk.resolve(bible(), intercut())
    assert states[4]["present"] == [ANA, CAL]   # back on strand 1: its cast and marks are still there
    assert states[4]["marks"][ANA] == states[2]["marks"][ANA]
    assert states[3]["marks"][BOB] == states[1]["marks"][BOB]


def test_q06_authored_strand_splits_one_room():
    beats = [beat(1, "Medium Shot", [ANA], strand="porch"), beat(2, "Medium Shot", [BOB], strand="gate"),
             beat(3, "Medium Shot", [CAL], strand="porch")]
    assert [s["present"] for s in blk.resolve(bible(), beats)] == [[ANA], [BOB], [ANA, CAL]]
    assert blk.resolve(bible(on=None), beats)[1]["present"] == [ANA, BOB]


def test_q06_single_strand_scene_is_unchanged():
    beats = [beat(1, "Wide Shot", [ANA, BOB]), beat(2, "Medium Shot", [BOB]), beat(3, "Medium Shot", [CAL])]
    on, off = blk.resolve(bible(), beats), blk.resolve(bible(on=None), beats)
    assert json.dumps(on, sort_keys=True) == json.dumps(off, sort_keys=True)
    assert blk.strand_keys(beats, bible()) == blk.scene_keys(beats, bible())


def test_q06_group_gap_not_raised_by_two_strands_of_two():
    b = [beat(1, "Medium Shot", [ANA, BOB], location="L1"), beat(2, "Medium Shot", [CAL], location="L2")]
    assert blk.group_gaps(bible(), b) == []   # merged state would say 3 present in one scene
    assert [w["code"] for w in blk.lint(bible(on=None), b)] == ["GROUP_SHOT_MISSING"]


def authored_strands():
    return [beat(1, "Medium Shot", [ANA], strand="porch"), beat(2, "Medium Shot", [BOB], strand="gate"),
            beat(3, "Medium Shot", [CAL], strand="porch", action="Cal arrives."),
            beat(4, "Medium Shot", [BOB], strand="gate")]


def test_q06_inserted_shots_stay_on_their_anchors_strand():
    r = dp.run_director_pass(authored_strands(), bible(), CFG)
    by_id = {b["beat_id"]: b for b in r["beats"]}
    fills = [b for b in r["beats"] if b.get("director_pass", {}).get("inserted")]
    assert fills and all(f["strand"] == by_id[f["director_pass"]["anchor_beat_id"]]["strand"] for f in fills)
    for b, st in zip(r["beats"], blk.resolve(bible(), r["beats"])):
        assert set(st["present"]) <= ({ANA, CAL} if b["strand"] == "porch" else {BOB})   # no strand is polluted


def test_q06_inserted_shots_get_no_strand_with_the_flag_off():
    r = dp.run_director_pass(authored_strands(), bible(on=None), CFG)
    fills = [b for b in r["beats"] if b.get("director_pass", {}).get("inserted")]
    assert fills and not any("strand" in f for f in fills)


def test_q06_a_strand_return_does_not_bring_back_who_left():
    # Review r1 finding 4: the scene's authored cast came on again at every return to the main strand.
    bb = bible()
    bb["scene_blocking"] = {"SC1": {"present": [ANA, CAL]}}
    beats = [beat(1, "Medium Shot", [ANA, CAL], blocking={"exits": [CAL]}), beat(2, "Medium Shot", [ANA]),
             beat(3, "Medium Shot", [BOB], location="L2"), beat(4, "Medium Shot", [ANA])]
    states = blk.resolve(bb, beats)
    assert [s["scene"] for s in states] == ["SC1", "SC1", "SC1@L2", "SC1"]
    assert states[1]["present"] == [ANA]
    assert states[3]["present"] == [ANA]   # Cal walked out in beat 1 and stays gone
    assert blk.resolve(bible(on=None), beats)[3]["present"] == [ANA, BOB]   # flag OFF keeps its old merged state


# ------------------------------------------------------------------------------------------------- S11 group fill
def three_people(extra=()):
    return [beat(1, "Wide Establishing Shot", [ANA]), beat(2, "Medium Shot", [ANA, BOB]),
            beat(3, "Medium Shot", [BOB], action="Bob walks in."),
            beat(4, "Medium Shot", [CAL], action="Cal arrives."), beat(5, "Medium Close-up", [ANA]),
            beat(6, "Medium Close-up", [BOB]), *extra]


def test_s11_off_plans_no_group_fill():
    r = dp.run_director_pass(three_people(), bible(on=None), CFG)
    assert added(r, "group") == []


def test_s11_on_inserts_one_group_fill_after_the_third_arrival():
    r = dp.run_director_pass(three_people(), bible(), CFG)
    g = added(r, "group")
    assert len(g) == 1 and g[0]["anchor_beat_id"] == "B4" and g[0]["framing"] == "Wide Group Shot"
    ids = [b["beat_id"] for b in r["beats"]]
    assert ids.index("B4__dp_group1") == ids.index("B4") + 1
    fill = r["beats"][ids.index("B4__dp_group1")]
    assert fill["characters_present"] == [ANA, BOB, CAL] and fill["lead_face_required"] is False
    assert fill["generability"]["level"] == "GREEN" and fill["director_pass"]["class"] == "group"


def test_s11_no_fill_when_a_wide_follows_the_third_arrival():
    beats = three_people()
    beats[4] = beat(5, "Wide Shot", [ANA, BOB, CAL])
    assert added(dp.run_director_pass(beats, bible(), CFG), "group") == []


def test_s11_no_fill_for_two_people():
    beats = [beat(1, "Wide Establishing Shot", [ANA]), beat(2, "Medium Shot", [ANA, BOB]),
             beat(3, "Medium Close-up", [ANA]), beat(4, "Medium Close-up", [BOB])]
    assert added(dp.run_director_pass(beats, bible(), CFG), "group") == []


def test_s11_fill_cast_is_capped_at_four():
    # five people present by the blocking state (the scene's own presence list) while the beats frame fewer
    bb = bible()
    bb["characters"] = CHARS + [{"id": "CHAR_DEE", "name": "Dee"}, {"id": "CHAR_EVE", "name": "Eve"}]
    beats = [beat(1, "Medium Shot", [ANA]), beat(2, "Medium Shot", [BOB])]
    who = [ANA, BOB, CAL, "CHAR_DEE", "CHAR_EVE"]
    states = [{"scene": "SC1", "present": who, "marks": {}}, {"scene": "SC1", "present": who, "marks": {}}]
    calls = []

    class _F:
        beat = {}

    def add(cls, before, anchor, reason, **kw):
        calls.append((cls, before, kw))
        return _F()

    planned = dp._plan_groups(beats, states, bb, dp._Cast(bb), add)
    assert len(calls) == 1 and calls[0][0] == "group" and calls[0][1] == 1
    assert calls[0][2]["characters"] == who[:blk.GROUP_CAST_MAX] and len(calls[0][2]["characters"]) == 4
    assert planned == [(1, set(who[:4]))]


def test_s11_group_fill_obeys_the_fill_cap():
    r = dp.run_director_pass(three_people(), bible(), dp.DirectorPassConfig(max_fill_ratio=0.0))
    assert added(r, "group") == []   # cap 0 = no fills at all
    r = dp.run_director_pass(three_people(), bible(), dp.DirectorPassConfig(max_fill_ratio=0.17))   # cap = 1 fill
    assert [x["class"] for x in r["added"]] == ["arrival"]   # the older class keeps the one slot
    assert [(x["class"], x["reason"]) for x in r["rejected"]] == [("group", "fill cap reached")]


def test_s11_group_replaces_a_bridge_that_it_already_covers():
    # Ana (left) and Bob (right) trade single lines across the line while Cal also stands there: the group shot at the
    # third arrival already shows both, so no Medium Two-Shot bridge is added on top of it.
    beats = [beat(1, "Medium Shot", [ANA]), beat(2, "Medium Shot", [BOB]), beat(3, "Medium Shot", [CAL]),
             beat(4, "Medium Close-up", [ANA], speaker="Ana", dialogue="Well?"),
             beat(5, "Medium Close-up", [BOB], speaker="Bob", dialogue="No.")]
    bb = bible(on=None)
    off = dp.run_director_pass(copy.deepcopy(beats), bb, CFG)
    on = dp.run_director_pass(copy.deepcopy(beats), bible(), CFG)
    assert [x["beat_id"] for x in added(off, "bridge")] == ["B5__dp_bridge1"]   # the bridge exists without the flag
    assert len(added(on, "group")) == 1 and added(on, "bridge") == []


def test_s11_lint_and_hook_report_the_fill():
    beats = three_people()
    rows = blk.group_fill_findings(bible(), beats)
    assert [r["code"] for r in rows] == ["GROUP_SHOT_MISSING"] and rows[0]["fill"] == {"class": "group",
                                                                                      "after_beat_id": "B4"}
    assert blk.group_fill_findings(bible(on=None), beats) == []
    assert "fill" not in next(w for w in blk.lint(bible(on=None), beats) if w["code"] == "GROUP_SHOT_MISSING")
    assert next(w for w in blk.lint(bible(), beats) if w["code"] == "GROUP_SHOT_MISSING")["fill"]["class"] == "group"


def test_s11_three_in_frame_shot_counts_as_a_group_only_with_the_flag():
    beats = [beat(1, "Medium Shot", [ANA]), beat(2, "Medium Shot", [BOB]), beat(3, "Medium Shot", [CAL]),
             beat(4, "Medium Two-Shot", [ANA, BOB, CAL])]
    assert [w["code"] for w in blk.lint(bible(on=None), beats)] == ["GROUP_SHOT_MISSING"]
    assert blk.group_gaps(bible(), beats) == []


def test_s11_no_fill_for_a_third_person_who_leaves_in_the_same_beat():
    # Review r1 finding 5: the fill used the state at the START of the beat, so it showed Cal, who has left by then.
    beats = three_people()
    beats[3] = beat(4, "Medium Shot", [CAL], action="Cal arrives.", blocking={"exits": [CAL]})
    assert blk.group_gaps(bible(), beats) == []
    assert added(dp.run_director_pass(beats, bible(), CFG), "group") == []


def test_s11_fill_uses_the_marks_the_beat_ends_on():
    beats = three_people()
    start = blk.resolve(bible(), beats)[3]["marks"][ANA]["side"]
    end = blk.opposite_side(start)
    beats[3] = beat(4, "Medium Shot", [CAL], action="Cal arrives.", blocking={"moves": {ANA: {"side": end}}})
    r = dp.run_director_pass(beats, bible(), CFG)
    fill = next(b for b in r["beats"] if b["beat_id"] == "B4__dp_group1")
    assert f"Ana on screen-{end}" in fill["action_summary"] and f"Ana on screen-{start}" not in fill["action_summary"]


def test_s11_a_wide_that_shows_nobody_does_not_satisfy_the_group():
    # Review r1 finding 6: an establishing wide with characters_present == [] has nobody in frame.
    beats = three_people()
    beats[4] = beat(5, "Wide Shot", [])
    assert len(blk.group_gaps(bible(), beats)) == 1
    assert len(added(dp.run_director_pass(beats, bible(), CFG), "group")) == 1
    beats[4] = beat(5, "Wide Shot", [ANA])   # one person listed: the wide puts the rest of the scene in frame
    assert blk.group_gaps(bible(), beats) == []


def test_s11_only_people_make_a_group():
    # Review r1 finding 7: an animal or an extra is not one of the 3 people.
    bb = bible()
    bb["characters"] = CHARS[:2] + [{"id": "CHAR_DOG", "name": "Rex", "kind": "animal"}]
    beats = [beat(1, "Medium Shot", [ANA]), beat(2, "Medium Shot", [BOB]),
             beat(3, "Medium Shot", ["CHAR_DOG"]), beat(4, "Medium Close-up", [ANA])]
    assert blk.group_gaps(bb, beats) == [] and blk.group_fill_findings(bb, beats) == []
    assert added(dp.run_director_pass(beats, bb, CFG), "group") == []
    assert [w for w in blk.lint(bb, beats) if w["code"] == "GROUP_SHOT_MISSING"] == []
    bb["characters"] = CHARS + [{"id": "CHAR_DOG", "name": "Rex", "kind": "animal"}]   # three people and the dog
    beats = three_people()
    beats[3] = beat(4, "Medium Shot", [CAL, "CHAR_DOG"], action="Cal arrives.")
    r = dp.run_director_pass(beats, bb, CFG)
    assert len(added(r, "group")) == 1
    fill = next(b for b in r["beats"] if b["beat_id"] == "B4__dp_group1")
    assert fill["characters_present"] == [ANA, BOB, CAL]


def test_s11_a_wide_that_lists_only_an_animal_still_shows_the_people_present():
    # Codex r2 Medium: Ana, Bob and Cal are in the scene; the next wide lists only Rex. The compiler puts the rest of
    # the scene in frame around a wide's listed subject, so the group is shown.
    bb = bible()
    bb["characters"] = CHARS + [{"id": "CHAR_DOG", "name": "Rex", "kind": "animal"}]
    beats = [beat(1, "Medium Shot", [ANA]), beat(2, "Medium Shot", [BOB]), beat(3, "Medium Shot", [CAL]),
             beat(4, "Wide Shot", ["CHAR_DOG"])]
    assert blk.group_gaps(bb, beats) == [] and blk.group_fill_findings(bb, beats) == []
    assert added(dp.run_director_pass(beats, bb, CFG), "group") == []
    beats[3] = beat(4, "Medium Shot", ["CHAR_DOG"])   # not a wide: the group is still unshown
    assert len(blk.group_gaps(bb, beats)) == 1


# ---------------------------------------------------------------------------------------------------- C08 size run
def sized(*framings, **per):
    return [beat(i + 1, f, [ANA], **per.get(f"B{i + 1}", {})) for i, f in enumerate(framings)]


def reversal_codes(beats, on=True):
    return [f for f in dp.validate(beats, bible(on=on if on else None)) if f["code"] == "SIZE_REVERSAL"]


def test_c08_tight_wide_tight_wide_is_one_finding():
    rows = reversal_codes(sized("Close-up", "Wide Shot", "Close-up", "Wide Shot"))
    assert len(rows) == 1 and rows[0]["beats"] == ["B1", "B2", "B3", "B4"] and rows[0]["severity"] == "WARN"
    assert blk.size_progression_findings(bible(), sized("Close-up", "Wide Shot", "Close-up", "Wide Shot"))[0]["code"] \
        == "SIZE_REVERSAL"


def test_c08_off_has_no_finding():
    beats = sized("Close-up", "Wide Shot", "Close-up", "Wide Shot")
    assert reversal_codes(beats, on=False) == [] and blk.size_progression(bible(on=None), beats) == []
    assert blk.size_progression(bible(on="true"), beats) == []   # the flag is JSON true only


@pytest.mark.parametrize("exc", [True, "match cut on the gun"])
def test_c08_author_exception_silences_the_run(exc):
    beats = sized("Close-up", "Wide Shot", "Close-up", "Wide Shot", B3={"size_exception": exc})
    assert reversal_codes(beats) == []


@pytest.mark.parametrize("exc", [False, "", "  ", 0])
def test_c08_empty_exception_is_not_an_exception(exc):
    beats = sized("Close-up", "Wide Shot", "Close-up", "Wide Shot", B3={"size_exception": exc})
    assert len(reversal_codes(beats)) == 1


def test_c08_monotone_push_in_is_fine():
    assert reversal_codes(sized("Wide Shot", "Medium Shot", "Medium Close-up", "Close-up")) == []


def test_c08_a_single_reversal_is_fine():
    assert reversal_codes(sized("Medium Shot", "Close-up", "Medium Shot")) == []


def test_c08_equal_sizes_are_shot_reverse_shot_not_a_reversal():
    beats = [beat(1, "Medium Close-up", [ANA]), beat(2, "Medium Close-up", [BOB]), beat(3, "Medium Close-up", [ANA]),
             beat(4, "Medium Close-up", [BOB]), beat(5, "Medium Close-up", [ANA])]
    assert reversal_codes(beats) == []


def test_c08_scene_turn_beat_is_a_motive():
    beats = sized("Close-up", "Wide Shot", "Close-up", "Wide Shot", B3={"director_pass": {"scene_turn": True}})
    assert reversal_codes(beats) == []


def test_c08_the_authors_scene_turn_is_a_motive_too():
    # Review r1 finding 8: only director_pass.scene_turn was honoured, not the beat's own scene_turn.
    beats = sized("Close-up", "Wide Shot", "Close-up", "Wide Shot", B3={"scene_turn": True})
    assert reversal_codes(beats) == []
    assert len(reversal_codes(sized("Close-up", "Wide Shot", "Close-up", "Wide Shot"))) == 1


def test_c08_runs_are_judged_per_strand():
    beats = [beat(1, "Close-up", [ANA], location="L1"), beat(2, "Wide Shot", [BOB], location="L2"),
             beat(3, "Close-up", [ANA], location="L1"), beat(4, "Wide Shot", [BOB], location="L2")]
    assert reversal_codes(beats) == []   # each strand holds one size: nothing reverses inside a strand


def test_c08_director_pass_reports_it_and_never_reframes():
    beats = sized("Close-up", "Wide Shot", "Close-up", "Wide Shot")
    r = dp.run_director_pass(copy.deepcopy(beats), bible(), CFG)
    assert [f["code"] for f in r["findings_after"] if f["code"] == "SIZE_REVERSAL"] == ["SIZE_REVERSAL"]
    off = dp.run_director_pass(copy.deepcopy(beats), bible(on=None), CFG)
    assert [b["framing"] for b in r["beats"]] == [b["framing"] for b in off["beats"]]   # same shots, only the finding


# ------------------------------------------------------------------------------------------------ lead_face (dialogue)
def talk(framing="Medium Shot", chars=(ANA,), speaker="Ana", **kw):
    return beat(1, framing, chars, speaker=speaker, dialogue="Where were you?", **kw)


def marked(b, on=True):
    bb = bible(on=on if on else None)
    rows = dp._mark_lead_face([b], bb, dp._Cast(bb))
    return b.get("lead_face_required", "unset"), rows


def test_lead_face_ots_over_the_speakers_own_shoulder():
    v, rows = marked(talk("Over-the-shoulder Medium Shot", (ANA, BOB), camera_angle="over Ana's shoulder, onto Bob"))
    assert v is False and rows[0]["beat_id"] == "B1" and "own shoulder" in rows[0]["reason"]


def test_lead_face_ots_over_the_listener_keeps_the_speaker_face_required():
    v, rows = marked(talk("Over-the-shoulder Medium Shot", (ANA, BOB), camera_angle="over Bob's shoulder, onto Ana"))
    assert v == "unset" and rows == []


def test_lead_face_profile_camera_on_the_speaker():
    v, _ = marked(talk(camera_angle="side-on profile of Ana"))
    assert v is False


def test_lead_face_profile_with_another_named_character_stays_required():
    v, _ = marked(talk(chars=(ANA, BOB), camera_angle="side-on, Bob in the foreground"))
    assert v == "unset"


def test_lead_face_speaker_seen_from_behind():
    v, rows = marked(talk(action="Ana, seen from behind, faces the door and asks."))
    assert v is False and "behind" in rows[0]["reason"]


@pytest.mark.parametrize("framing", ["Close-up", "Medium Close-up", "Extreme Close-up"])
def test_lead_face_close_framings_are_never_marked(framing):
    v, _ = marked(talk(framing, camera_angle="side-on profile", action="Ana, seen from behind, asks."))
    assert v == "unset"


@pytest.mark.parametrize("authored", [True, False])
def test_lead_face_authored_value_is_respected(authored):
    b = talk(camera_angle="side-on profile of Ana", lead_face_required=authored)
    v, rows = marked(b)
    assert v is authored and rows == []


def test_lead_face_plain_dialogue_single_stays_required():
    assert marked(talk())[0] == "unset"


def test_lead_face_flag_off_never_marks_dialogue():
    assert marked(talk(camera_angle="side-on profile of Ana"), on=False)[0] == "unset"
    assert marked(talk(camera_angle="side-on profile of Ana"), on="true")[0] == "unset"
    assert dp._mark_lead_face([talk(camera_angle="side-on profile")]) == []   # old two-argument call: unchanged


def test_lead_face_non_dialogue_rule_is_unchanged():
    wide = beat(2, "Wide Shot", [ANA])
    v, rows = marked(wide)
    assert v is False and rows[0]["reason"].startswith("WS")


def test_lead_face_runs_through_the_director_pass():
    b = talk(camera_angle="side-on profile of Ana")
    r = dp.run_director_pass([b], bible(), CFG)
    assert next(x for x in r["beats"] if x["beat_id"] == "B1")["lead_face_required"] is False
    assert [x for x in r["adjusted"] if x["field"] == "lead_face_required" and x["beat_id"] == "B1"]
    off = dp.run_director_pass([talk(camera_angle="side-on profile of Ana")], bible(on=None), CFG)
    assert "lead_face_required" not in next(x for x in off["beats"] if x["beat_id"] == "B1")


RESTAGED_CAMERA = "front three-quarter at eye level, camera in front of Ana so the face is readable"


def test_lead_face_a_restaged_camera_keeps_the_face_gate_on():
    b = talk(camera_angle=RESTAGED_CAMERA, action="Ana, seen from behind, faces the door.")
    r = dp.run_director_pass([b], bible(), CFG)
    out = next(x for x in r["beats"] if x["beat_id"] == "B1")
    assert "lead_face_required" not in out
    assert FG.assess(out, ANA, CHARS)["verdict"] == FG.OK


def test_lead_face_a_beat_the_gate_will_restage_is_left_to_it():
    b = talk(speaker=ANA, camera_angle="side-on profile of Ana")
    assert FG.assess(b, ANA, CHARS)["verdict"] == FG.RESTAGE
    assert marked(b) == ("unset", [])


def lead_marked(b):
    bb = {**bible(), "lead": ANA}
    rows = dp._mark_lead_face([b], bb, dp._Cast(bb))
    return b.get("lead_face_required", "unset"), rows


def test_lead_face_ots_over_the_speakers_shoulder_onto_the_lead_keeps_the_gate_on():
    b = talk("Over-the-shoulder Medium Shot", (ANA, BOB), speaker="Bob", camera_angle="over Bob's shoulder, onto Ana")
    assert lead_marked(b) == ("unset", [])


def test_lead_face_ots_over_the_leads_shoulder_while_another_speaks():
    b = talk("Over-the-shoulder Medium Shot", (ANA, BOB), speaker="Bob", camera_angle="over Ana's shoulder, onto Bob")
    v, rows = lead_marked(b)
    assert v is False and "own shoulder" in rows[0]["reason"]


# ------------------------------------------------------------------------------------------------------- flag OFF
def _fixture():
    beats = [
        beat(1, "Wide Establishing Shot", [ANA], location="L1"),
        beat(2, "Medium Shot", [BOB], location="L2"),
        beat(3, "Medium Shot", [ANA, CAL], location="L1", action="Cal walks in."),
        beat(4, "Close-up", [BOB], location="L2"),
        beat(5, "Wide Shot", [BOB], location="L2"),
        beat(6, "Close-up", [BOB], location="L2"),
        beat(7, "Wide Shot", [BOB], location="L2"),
        beat(8, "Over-the-shoulder Medium Shot", [ANA, CAL], location="L1", speaker="Ana", dialogue="Where?",
             camera_angle="over Ana's shoulder, onto Cal"),
        beat(9, "Medium Shot", [CAL], location="L1", speaker="Cal", dialogue="Here.", camera_angle="side-on profile"),
        beat(10, "Medium Shot", [ANA], location="L1", action="Ana, seen from behind, leaves."),
    ]
    return beats


def _snapshot(flag):
    bb = bible(on=flag)
    if flag is None:
        bb["world_rules"].pop("gap_g2_v1", None)
    beats = _fixture()
    out = {
        "resolve": blk.resolve(bb, copy.deepcopy(beats)),
        "lint": blk.lint(bb, copy.deepcopy(beats)),
        "validate": dp.validate(copy.deepcopy(beats), bb),
        "pass": dp.run_director_pass(copy.deepcopy(beats), bb, CFG),
    }
    return json.dumps(out, sort_keys=True, default=str)


@pytest.mark.parametrize("flag", [False, "true", 1, "on", None])
def test_flag_off_values_are_byte_identical_to_absent(flag):
    absent = _snapshot(None)
    assert _snapshot(flag) == absent


def test_flag_off_is_byte_identical_to_base():
    # taken by running _snapshot(None) against git archive 7e5bfa18 (the tree this branch started from)
    assert hashlib.sha256(_snapshot(None).encode()).hexdigest() == GOLDEN_OFF


def test_flag_on_really_differs_on_the_same_fixture():
    assert _snapshot(True) != _snapshot(None)


# ------------------------------------------------------------------------------------- film QC axis lock per strand
def axis_shot(n, scene, side, location):
    shot = {"shot_id": f"S{n}", "order": n, "chapter_id": "CH1", "location": location, "primary_character_id": ANA,
            "gaze": f"looking screen-{side}"}
    if scene:
        shot["blocking"] = {"scene": scene}
    return shot


def axis_errors(shots, on):
    _, findings = FilmQCEngine.validate_manifest_preflight({"shots": shots}, bible=bible(on=on))
    return [(f["shot_id"], f["error"]) for f in findings if "SCENE_AXIS_VIOLATION" in f["error"]]


def test_film_qc_axis_lock_is_per_strand():
    shots = [axis_shot(1, "SC1", "left", "L1"), axis_shot(2, "SC1@L2", "right", "L2"),
             axis_shot(3, "SC1", "left", "L1"), axis_shot(4, "SC1@L2", "right", "L2")]
    assert axis_errors(shots, on=True) == []
    off = axis_errors(shots, on=None)   # flag off: one lock per chapter, as before
    assert [sid for sid, _ in off] == ["S2", "S4"] and all("trong CH1 " in e for _, e in off)


def test_film_qc_axis_still_catches_a_flip_inside_one_strand():
    shots = [axis_shot(1, "SC1@L2", "left", "L2"), axis_shot(2, "SC1", "right", "L1"),
             axis_shot(3, "SC1@L2", "right", "L2")]
    errors = axis_errors(shots, on=True)
    assert [sid for sid, _ in errors] == ["S3"] and "trong SC1@L2 " in errors[0][1]


def test_film_qc_axis_falls_back_to_the_chapter_without_a_blocking_scene():
    shots = [axis_shot(1, None, "left", "L1"), axis_shot(2, None, "right", "L2")]
    assert [sid for sid, _ in axis_errors(shots, on=True)] == ["S2"]


def test_film_qc_axis_a_shot_without_blocking_does_not_fail_another_strand():
    # Codex r2 High: S3 lacks blocking.scene; that must not turn S2 (strand SC1@L2, its own axis) into a HARD.
    shots = [axis_shot(1, "SC1", "left", "L1"), axis_shot(2, "SC1@L2", "right", "L2"), axis_shot(3, None, "left", "L1")]
    assert axis_errors(shots, on=True) == []
    shots[2] = axis_shot(3, "SC1", "left", "L1")   # the same shot with its metadata: also clean
    assert axis_errors(shots, on=True) == []
    flip = [axis_shot(1, "SC1", "left", "L1"), axis_shot(2, "SC1@L2", "right", "L2")]
    assert [sid for sid, _ in axis_errors(flip + [axis_shot(3, None, "left", "L1")], on=None)] == ["S2"]   # flag OFF as before


def test_film_qc_axis_a_shot_without_blocking_matching_no_strand_is_still_flagged():
    shots = [axis_shot(1, "SC1", "left", "L1"), axis_shot(2, None, "right", "L1")]
    assert [sid for sid, _ in axis_errors(shots, on=True)] == ["S2"]
    shots = [axis_shot(1, "SC1", "left", "L1"), axis_shot(2, None, "left", "L1"), axis_shot(3, None, "right", "L1")]
    assert [sid for sid, _ in axis_errors(shots, on=True)] == ["S3"]


# -------------------------------------------------------------------------------- scene review: an intercut is one row
def test_film_qc_axis_lock_does_not_split_when_a_shot_lacks_blocking():
    bob = {**axis_shot(2, "SC1", "right", "L1"), "primary_character_id": BOB}
    shots = [axis_shot(1, "SC1", "left", "L1"), bob, axis_shot(3, None, "right", "L1")]
    assert [sid for sid, _ in axis_errors(shots, on=None)] == ["S3"]
    assert [sid for sid, _ in axis_errors(shots, on=True)] == ["S3"]


def intercut_shots(doc):
    beats = intercut()[:4]
    shots = [{"shot_id": b["shot_id"], "order": i + 1, "location": b["location"], "blocking": {"scene": st["scene"]}}
             for i, (b, st) in enumerate(zip(beats, blk.resolve(doc, beats)))]
    if doc["world_rules"].get("scene_boundary_v1"):   # the compiler writes the shot scene_id under that flag only
        for shot, b in zip(shots, beats):
            shot["scene_id"] = b["scene_id"]
    assert [s["blocking"]["scene"] for s in shots] == ["SC1", "SC1@L2", "SC1", "SC1@L2"]
    return shots


@pytest.mark.parametrize("boundary", [False, True])
def test_intercut_is_one_review_row(tmp_path, boundary):
    doc = bible(scene_boundary_v1=boundary)
    manifest = {"shots": intercut_shots(doc)}
    rows = SR.scene_rows(manifest, doc)
    assert [(key, [s["shot_id"] for s in shots]) for key, shots in rows] == [("SC1", ["S1", "S2", "S3", "S4"])]
    data = SR.build(tmp_path, manifest, sheets=False, clips={}, bible=doc)
    assert list(data["scenes"]) == ["SC1"] and len(data["scenes"]["SC1"]["pairs"]) == 3
    assert list(SR.check(tmp_path, manifest, clips={}, bible=doc)) == ["SC1"]


def test_review_rows_unchanged_with_the_flag_off():
    manifest = {"shots": intercut_shots(bible())}
    rows = SR.scene_rows(manifest, bible(on=None))
    assert [key for key, _ in rows] == ["SC1", "SC1@L2", "SC1#2", "SC1@L2#2"]


# ------------------------------------------------------------------------- coordinator wiring (preprod hooks 1 and 3)
def test_wiring_preprod_review_reports_group_and_size_rows_only_with_the_flag():
    from muse_studio.core import preprod_review as PR
    for beats, code in ((three_people(), "GROUP_SHOT_MISSING"),
                        (sized("Close-up", "Wide Shot", "Close-up", "Wide Shot"), "SIZE_REVERSAL")):
        on = [f for f in PR.code_checks(beats, bible()) if f["class"] == code]
        assert len(on) == 1 and on[0]["severity"] == "WARN"
        assert not [f for f in PR.code_checks(beats, bible(on=None)) if f["class"] == code]


def test_wiring_director_scene_blocking_accepts_a_strand_key_only_with_the_flag():
    from muse_studio.core import preprod_director as PD
    beats = intercut()
    strand = next(k for k in blk.strand_keys(beats, bible()) if "@" in k)
    op = {"scene_id": strand, "present": [BOB], "marks": {}}
    PD._op_scene_blocking(bible(), beats, op)
    with pytest.raises(PD.PatchError):
        PD._op_scene_blocking(bible(on=None), beats, op)
