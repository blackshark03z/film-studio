"""Still-only scope, including a pre-change prompt/ref golden with the flag OFF."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

import ref_pack_fixture as rf
from muse_studio.core import causal_state as cs, ref_pack, still_scope
from muse_studio.core.keyframe_composer import KeyframeComposer as KC

# Captured from HEAD 46dada6's unmodified composer and ref_pack sources.
GOLDEN_OFF = "ea0f890be89a8bba36381e0bbd1e69a5a2a6ad270c4dfbefc1b74068dcb77305"


def fixture(tmp_path):
    project = rf.make_project(tmp_path, rules={"ref_pack_v2": True, "causal_state_v1": True})
    bible = json.loads((project / "story_bible.json").read_text(encoding="utf-8"))
    bible["characters"] += [{"id": "CHAR_D", "name": "Deborah Quinn", "aliases": ["Debbie"]},
                            {"id": "CHAR_J", "name": "Jaylen Holden"}]
    bible["locations"][0].update(name="Holden Combat Academy at Quinn Farm", set_facts=[
        "Deborah sits screen-left of Andre; Jaylen stands behind her", "Andre enters from there and walks screen-left",
        "the barn and shed are beyond the porch"])
    bible["props_ledger"] = [
        {"id": "PROP_TRUCK", "name": "truck", "description": "Andre's pickup truck", "keywords": ["truck"],
         "state_tracking": {"CH01": "Andre driving; leaving the yard"}},
        {"id": "PROP_PHONE", "name": "phone", "description": "black phone", "keywords": ["phone"],
         "state_tracking": {"CH01": "in Bryce's hand; screen dark"}}]
    for prop in bible["props_ledger"]:
        rf.png(project / "assets" / "setups" / f"{prop['id']}__sheet.png")
    shots = [rf._shot("S019", "B19", "LOC_ARENA", ["CHAR_ANDRE"], "CHAR_ANDRE", "Medium Shot",
                      opening_state="Andre faces the doors.", action_summary="He waits."),
             rf._shot("S027", "B27", "LOC_ARENA", ["CHAR_ANDRE", "CHAR_BRYCE"], "CHAR_ANDRE", "Two-Shot",
                      opening_state="The two men face each other.", action_summary="They talk.")]
    for shot in shots:
        shot["state_in"] = {"PROP_TRUCK": "Andre driving; leaving the yard",
                            "PROP_PHONE": "in Bryce's hand; screen dark", "CHAR_ANDRE": "dusty; tired"}
        text = cs.keyframe_state_text({"state_in": shot["state_in"]}, list(shot["state_in"]), bible)
        shot["kf_context"] = cs.keyframe_context(text, shot["action_summary"], "", False)[0]
    return project, bible, {"shots": shots}


def plan(project, bible, manifest):
    return KC.plan_missing_scene_keyframes(bible, copy.deepcopy(manifest), project)


def digest(items, project):
    data = [{"prompt": i.prompt, "refs": [Path(p).relative_to(project).as_posix() for p in i.reference_images]}
            for i in items]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize("flag", [None, False, "true", 1, "yes"])
def test_flag_off_byte_identical_to_pre_change(tmp_path, flag):
    project, bible, manifest = fixture(tmp_path)
    if flag is not None:
        bible["world_rules"]["still_scope_v1"] = flag
    items = plan(project, bible, manifest)
    assert digest(items, project) == GOLDEN_OFF
    assert "Deborah sits screen-left of Andre" in items[0].prompt
    assert "Andre driving; leaving the yard" in items[0].prompt
    assert "PROP_TRUCK__sheet.png" in [p.name for p in items[0].reference_images]


def test_s019_layout_and_off_frame_truck(tmp_path):
    project, bible, manifest = fixture(tmp_path)
    original = copy.deepcopy(manifest)
    bible["world_rules"]["still_scope_v1"] = True
    item = plan(project, bible, manifest)[0]
    assert "Layout: the barn and shed are beyond the porch." in item.prompt
    for text in ("Deborah", "Jaylen", "Andre enters", "pickup truck", "leaving the yard", "black phone"):
        assert text not in item.prompt
    assert "Andre: dusty; tired." in item.prompt
    assert not [p for p in item.reference_images if p.name.endswith("__sheet.png")]
    assert manifest == original


def test_s027_location_name_exemption_crowds_and_held_phone(tmp_path):
    project, bible, manifest = fixture(tmp_path)
    bible["world_rules"]["still_scope_v1"] = True
    bible["locations"][0]["set_facts"] = ["Andre waits; Bryce sits on a weight bench at screen-left",
        "Holden Combat Academy has chrome doors", "Students stand along the wall", "DEBBIE waits outside"]
    item = plan(project, bible, manifest)[1]
    assert "Layout: Holden Combat Academy has chrome doors; Students stand along the wall." in item.prompt
    assert "Bryce sits on a weight bench" not in item.prompt and "DEBBIE" not in item.prompt
    assert "black phone: in Bryce's hand; screen dark" in item.prompt
    assert "Andre's pickup truck:" not in item.prompt
    assert "PROP_PHONE__sheet.png" in [p.name for p in item.reference_images]
    assert "PROP_TRUCK__sheet.png" not in [p.name for p in item.reference_images]


@pytest.mark.parametrize("fallback", [False, True])
def test_final_blocking_layout_is_filtered_including_fallback(tmp_path, fallback):
    project, bible, manifest = fixture(tmp_path)
    bible["world_rules"].update(still_scope_v1=True, blocking_v1=True)
    shot = manifest["shots"][0]
    manifest["shots"] = [shot]
    shot["blocking"] = {"plate": "reverse" if fallback else "master", "fallback_plate": "master",
                        "tier": "close", "set_facts": ["Andre waits", "a wall of mirrors"]}
    item = plan(project, bible, manifest)[0]
    expected = "the barn and shed are beyond the porch" if fallback else "a wall of mirrors"
    assert f"Layout: {expected}." in item.prompt
    assert "Andre waits" not in item.prompt and "Jaylen" not in item.prompt


def test_character_attributes_and_internal_semicolons_are_untouched(tmp_path):
    _, bible, manifest = fixture(tmp_path)
    shot = manifest["shots"][0]
    text = (still_scope.START + "Andre (injury): bruised; left cheek swollen; Andre's pickup truck: "
            "parked outside; engine off; Bryce: tired; shoulders slumped.")
    assert still_scope.context(text, bible, shot) == (
        still_scope.START + "Andre (injury): bruised; left cheek swollen; Bryce: tired; shoulders slumped.")


def test_empty_start_sentence_removed_but_other_context_untouched(tmp_path):
    _, bible, manifest = fixture(tmp_path)
    shot = manifest["shots"][0]
    text = cs.keyframe_context("Andre's pickup truck: parked outside the chrome doors; engine off", "He waits.", "", False)[0]
    assert still_scope.context(text, bible, shot) == "Scene context: He waits."
    assert still_scope.context(text.partition(". Scene context:")[0] + ".", bible, shot) == ""
    assert still_scope.layout("Layout: Andre waits; Jaylen waits.", bible) == ""
    assert still_scope.layout("Layout: Andretti track; a shed.", bible) == "Layout: Andretti track; a shed."


@pytest.mark.parametrize("state", ["in Bryce's hand", "Bryce holds it", "Bryce holding it", "held by Bryce",
                                   "in Bryce's grip", "carried by Bryce", "on Bryce's shoulder"])
def test_held_by_present_character_only(tmp_path, state):
    _, bible, manifest = fixture(tmp_path)
    prop = bible["props_ledger"][1]
    shot = manifest["shots"][1]
    shot.pop("kf_context")
    shot["state_in"]["PROP_PHONE"] = state
    assert still_scope.prop_in_scope(bible, shot, prop)
    shot["characters_present"] = ["CHAR_ANDRE"]
    assert not still_scope.prop_in_scope(bible, shot, prop)


def test_absent_holder_drops_unplaced_state_keeps(tmp_path):
    _, bible, manifest = fixture(tmp_path)
    shot = manifest["shots"][1]
    shot["characters_present"] = ["CHAR_BRYCE"]
    prop = bible["props_ledger"][1]
    shot["state_in"]["PROP_PHONE"] = "held by Andre; Bryce watches"
    assert not still_scope.prop_in_scope(bible, shot, prop)
    for state in ("not held by Bryce", "on the bench beside Bryce's hand", "lying on the porch bench, untouched"):
        shot["state_in"]["PROP_PHONE"] = state
        assert still_scope.prop_in_scope(bible, shot, prop), state
    for state in ("parked outside the chrome doors", "Andre driving; leaving the yard"):
        shot["state_in"]["PROP_PHONE"] = state
        assert not still_scope.prop_in_scope(bible, shot, prop), state


def test_worn_by_present_character_is_kept(tmp_path):
    # farmer25_s3 barn shots: "worn on Andre's hands" must stay in the still
    _, bible, manifest = fixture(tmp_path)
    shot = manifest["shots"][1]
    shot["characters_present"] = ["CHAR_ANDRE"]
    shot["state_in"]["PROP_PHONE"] = "worn on Andre's hands, fist closing"
    assert still_scope.prop_in_scope(bible, shot, bible["props_ledger"][1])
    shot["state_in"]["PROP_PHONE"] = "on Andre's hands"
    assert still_scope.prop_in_scope(bible, shot, bible["props_ledger"][1])


def test_structured_current_holder_keeps_prop_state_and_sheet(tmp_path):
    project, bible, manifest = fixture(tmp_path)
    bible["world_rules"].update(still_scope_v1=True, prop_holder_v1=True)
    shot = manifest["shots"][1]
    manifest["shots"] = [shot]
    shot["state_in"].update(PROP_PHONE="screen dark", **{"PROP_PHONE.holder": "CHAR_BRYCE"})
    text = cs.keyframe_state_text({"state_in": shot["state_in"], "present": shot["characters_present"]},
                                  list(shot["state_in"]), bible)
    shot["kf_context"] = cs.keyframe_context(text, "They talk.", "", False)[0]
    item = plan(project, bible, manifest)[0]
    assert "black phone: screen dark" in item.prompt
    assert "PROP_PHONE__sheet.png" in [p.name for p in item.reference_images]


@pytest.mark.parametrize("key", ["opening_state", "action_summary"])
def test_explicit_prop_mention_keeps_state_and_ref(tmp_path, key):
    project, bible, manifest = fixture(tmp_path)
    bible["world_rules"]["still_scope_v1"] = True
    manifest["shots"][0][key] = "The truck is visible through the doors."
    item = plan(project, bible, manifest)[0]
    assert "Andre's pickup truck: Andre driving; leaving the yard" in item.prompt
    assert "PROP_TRUCK__sheet.png" in [p.name for p in item.reference_images]


@pytest.mark.parametrize("kind", ["prop_insert", "state_insert", "source_action", "rest_insert", "authored_insert"])
def test_insert_paths_unchanged(tmp_path, kind):
    project, bible, manifest = fixture(tmp_path)
    shot = manifest["shots"][0]
    manifest["shots"] = [shot]
    if kind == "authored_insert":
        bible["world_rules"]["insert_still_v1"] = True
        shot["framing"] = "Insert"
    else:
        shot["cutaway_type"] = "prop_insert"
        if kind in ("state_insert", "source_action"):
            shot["staging"] = {"kind": kind, "prop_description": "truck", "state": "parked", "before_state": "parked"}
        if kind == "rest_insert":
            bible["world_rules"]["blocking_v1"] = True
            shot["blocking"] = {"plate": "master", "set_facts": ["Andre waits"], "tier": "close"}
            shot["prop_at_rest"] = True
    before = digest(plan(project, bible, manifest), project)
    bible["world_rules"]["still_scope_v1"] = True
    assert digest(plan(project, bible, manifest), project) == before


def test_prop_refs_direct_call_uses_same_scope(tmp_path):
    project, bible, manifest = fixture(tmp_path)
    bible["world_rules"]["still_scope_v1"] = True
    _, match = KC._pack_callables()
    refs = ref_pack._prop_refs(bible, manifest["shots"][1], project / "assets/setups", lambda p: True, match)
    assert [r.path.name for r in refs] == ["PROP_PHONE__sheet.png"]


def test_owner_name_does_not_name_the_prop_but_head_noun_does():
    # farmer25_s3: "Andre's truck" is not named by a line that only names Andre (S023); "pickup" names it (S022b)
    bible = {"characters": [{"id": "CHAR_ANDRE", "name": "Andre Quinn"}],
             "props_ledger": [{"id": "PROP_TRUCK", "name": "Andre's truck", "keywords": ["truck"],
                               "description": "Old faded pickup truck Andre drives to the gym and back."}]}
    prop = bible["props_ledger"][0]
    s023 = {"opening_state": "Andre in faded grey work shirt stands on the threshold", "characters_present": ["CHAR_ANDRE"],
            "state_in": {"PROP_TRUCK": "Andre driving; leaving the yard"}}
    s022b = dict(s023, opening_state="Andre's old faded pickup at the screen-left edge of the lot")
    assert not still_scope.prop_in_scope(bible, s023, prop)
    assert still_scope.prop_in_scope(bible, s022b, prop)


def test_nobody_holder_falls_through_to_the_state(tmp_path):
    # Codex review r1 P1: holder "none" is truthy; a prop lying in frame lost its state and sheet
    project, bible, manifest = fixture(tmp_path)
    bible["world_rules"].update(still_scope_v1=True, prop_holder_v1=True)
    shot = manifest["shots"][1]
    manifest["shots"] = [shot]
    shot["state_in"].update(PROP_PHONE="lying on the bench beside Andre, fully visible",
                            **{"PROP_PHONE.holder": "none"})
    text = cs.keyframe_state_text({"state_in": shot["state_in"], "present": shot["characters_present"]},
                                  list(shot["state_in"]), bible)
    shot["kf_context"] = cs.keyframe_context(text, "They talk.", "", False)[0]
    item = plan(project, bible, manifest)[0]
    assert "black phone: lying on the bench beside Andre, fully visible" in item.prompt
    assert "PROP_PHONE__sheet.png" in [p.name for p in item.reference_images]
    shot["state_in"]["PROP_PHONE"] = "left behind at home"
    assert not still_scope.prop_in_scope(bible, shot, bible["props_ledger"][1])


def test_off_set_word_with_in_frame_cue_is_kept(tmp_path):
    # Codex review r1 P1: "parked" alone dropped a truck that the state places in frame
    _, bible, manifest = fixture(tmp_path)
    shot = manifest["shots"][0]
    shot.pop("kf_context")
    truck = bible["props_ledger"][0]
    for state in ("parked beside Andre at screen-left, fully visible", "parked beside Andre",
                  "parked in the background", "driving away, visible through the window"):
        shot["state_in"]["PROP_TRUCK"] = state
        assert still_scope.prop_in_scope(bible, shot, truck), state
    for state in ("parked outside the gym", "parked beside Bryce", "Andre driving; leaving the yard"):
        shot["state_in"]["PROP_TRUCK"] = state
        assert not still_scope.prop_in_scope(bible, shot, truck), state


def test_name_shared_with_location_is_still_a_person():
    # Codex review r1 P2: "Holden" (Jaylen Holden) also names "Holden Combat Academy"
    bible = {"characters": [{"id": "CHAR_J", "name": "Jaylen Holden"}, {"id": "CHAR_A", "name": "Andre Quinn"}],
             "locations": [{"name": "Holden Combat Academy"}, {"name": "Quinn barn"}]}
    assert still_scope.layout("Layout: Holden waits screen-right; a shed.", bible) == "Layout: a shed."
    assert still_scope.layout("Layout: Holden Combat Academy sign; the academy doors; Quinn barn roof.", bible) == (
        "Layout: Holden Combat Academy sign; the academy doors; Quinn barn roof.")
    assert still_scope.layout("Layout: the Quinn barn door; Andre Quinn waits.", bible) == "Layout: the Quinn barn door."


def test_layout_without_final_period_keeps_last_character():
    # Codex review r1 minor: the slice always dropped the last character
    bible = {"characters": [{"id": "CHAR_A", "name": "Andre Quinn"}], "locations": []}
    assert still_scope.layout("Layout: a shed; Andre", bible) == "Layout: a shed."
    assert still_scope.layout("Layout: a shed; a barn", bible) == "Layout: a shed; a barn."
