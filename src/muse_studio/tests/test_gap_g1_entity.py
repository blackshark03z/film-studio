"""gap_g1_v1 S22: vehicles and animals carry kind / look / state in the props ledger and keep one look across scenes."""

import json

import causal_fixture as cf
from muse_studio.core import gap_g1 as g1
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_preprod_fast import _bible
from muse_studio.tests.test_preprod_review import _beat_mini, _bible_mini
from muse_studio.tests.test_wp_mf_preprod_director import _finished, _state

LOOK = "a dented red 1987 pickup with a white tailgate, waist-high bed"
TRUCK = {"id": "PROP_TRUCK", "name": "farm truck", "description": "a truck", "keywords": ["truck"]}


def _vehicle_prop():
    return {"id": "PROP_TRUCK", "name": "farm truck", "description": "a truck", "keywords": ["truck"],
            "kind": "vehicle", "look": LOOK, "state": "parked, engine off"}


def _mini(ledger, on=True):
    bible = _bible_mini()
    bible["world_rules"] = {"gap_g1_v1": on}
    bible["props_ledger"] = ledger
    return bible


def _rows(bible, beats):
    return [f for f in rv._g1_rows(bible, beats) if f["class"] in (g1.ENTITY_FIELDS, g1.ENTITY_NOT_IN_LEDGER)]


def test_bible_answer_must_give_a_vehicle_its_look_and_state():
    ans = _bible()
    ans["props"] += [{**TRUCK, "kind": "vehicle"}, {"id": "PROP_DOG", "name": "dog", "description": "d",
                                                    "keywords": ["dog"]},
                     {"id": "PROP_X", "name": "x", "description": "d", "keywords": ["x"], "kind": "beast"}]
    assert not any("PROP_TRUCK" in e or "PROP_DOG" in e for e in pp.validate_bible(ans, [])[0])
    ans["world_rules"]["gap_g1_v1"] = True
    errs = " | ".join(pp.validate_bible(ans, [])[0])
    assert "PROP_TRUCK (vehicle) needs look" in errs and "PROP_TRUCK (vehicle) needs state" in errs
    assert "PROP_DOG is a vehicle or an animal" in errs and "PROP_X kind must be one of" in errs


def test_object_kind_opts_out():
    ans = _bible()
    ans["world_rules"]["gap_g1_v1"] = True
    ans["props"].append({"id": "PROP_HORSE", "name": "wooden horse toy", "description": "toy", "keywords": ["horse"],
                         "kind": "object"})
    assert not any("PROP_HORSE" in e for e in pp.validate_bible(ans, [])[0])


def test_schema_and_build_keep_the_fields_only_with_the_flag():
    assert "kind" not in pp.bible_schema()["properties"]["props"]["items"]["properties"]
    assert "kind" in pp.bible_schema(g1=True)["properties"]["props"]["items"]["properties"]
    ans = _bible()
    ans["props"].append(_vehicle_prop())
    off = pp.build_story_bible(ans, "s.srt")["props_ledger"][-1]
    assert not {"kind", "look", "state"} & set(off) and off["description"] == "a truck"
    ans["world_rules"]["gap_g1_v1"] = True
    on = pp.build_story_bible(ans, "s.srt")["props_ledger"][-1]
    assert on["kind"] == "vehicle" and on["state"] == "parked, engine off"
    assert on["look"] == LOOK and on["description"] == LOOK


def test_review_is_hard_for_missing_fields_and_unledgered_entities():
    beats = [_beat_mini("B01", action_summary='Andre says "my horse" by the truck.'),
             _beat_mini("B02", action_summary="A dog runs past the truck."),
             _beat_mini("B03", action_summary="The dog barks.")]
    found = _rows(_mini([{**TRUCK, "kind": "vehicle"}]), beats)
    assert [(f["class"], f["beat_id"], f["fact_ref"]) for f in found] == [
        (g1.ENTITY_FIELDS, None, "PROP_TRUCK"), (g1.ENTITY_NOT_IN_LEDGER, "B02", "dog")]
    assert {f["severity"] for f in found} == {"HARD"}
    assert _rows(_mini([TRUCK]), beats[:1])[0]["class"] == g1.ENTITY_FIELDS     # a vehicle word without a kind
    assert _rows(_mini([_vehicle_prop()]), beats[:1]) == []
    assert _rows(_mini([{**TRUCK, "kind": "vehicle"}], on=False), beats) == []


def test_idioms_are_no_animals():
    beats = [_beat_mini("B01", action_summary="Andre eats a hot dog with a cat-like grin.")]
    assert _rows(_mini([]), beats) == []


def test_dog_tags_are_no_animal_and_the_remedy_names_the_real_gap():
    tags = {"id": "PROP_DOG_TAGS", "name": "Military dog tags", "description": "Military dog tags inside the trunk.",
            "keywords": ["dog tags"], "locations": ["LOC_2"]}
    assert g1._words("He grips the dog tags and the dogs tag.") == []
    assert g1._words("The dog watches him pass.") == ["dog"]
    beats = [_beat_mini("B01", location="LOC_1", action_summary="The dog watches him pass.")]
    found = _rows(_mini([tags]), beats)
    assert [(f["class"], f["beat_id"], f["fact_ref"]) for f in found] == [(g1.ENTITY_NOT_IN_LEDGER, "B01", "dog")]
    assert "PROP_DOG_TAGS" not in found[0]["finding"] and "op add_prop" in found[0]["finding"]


def test_food_is_no_animal():
    beats = [_beat_mini("B01", action_summary="Andre eats fried chicken from a plate."),
             _beat_mini("B02", action_summary="A bowl of chicken soup cools beside the pig roast.",
                        opening_state="The goat is served on the plate.")]
    assert _rows(_mini([]), beats) == []


def test_a_live_animal_beside_food_is_still_flagged():
    beats = [_beat_mini("B01", action_summary="A chicken scratches near the soup pot."),
             _beat_mini("B02", action_summary="Andre eats while the pig watches.")]
    assert [f["fact_ref"] for f in _rows(_mini([]), beats)] == ["chicken", "pig"]


def test_ledger_coverage_respects_the_props_locations():
    truck = {**_vehicle_prop(), "locations": ["LOC_2"]}
    beats = [_beat_mini("B01", location="LOC_2", action_summary="The truck idles."),
             _beat_mini("B02", location="LOC_1", action_summary="The truck rolls in.")]
    found = _rows(_mini([truck]), beats)
    assert [(f["class"], f["beat_id"], f["fact_ref"]) for f in found] == [(g1.ENTITY_NOT_IN_LEDGER, "B02", "truck")]
    assert "PROP_TRUCK" in found[0]["finding"] and "LOC_1" in found[0]["finding"]
    truck["locations"] = ["LOC_1", "LOC_2"]
    assert _rows(_mini([truck]), beats) == []


def test_a_later_window_does_not_stop_the_seed():
    bible = _mini([{**_vehicle_prop(), "keywords": ["car"], "state_tracking": {"B11": "running"}}])
    beats = [_beat_mini("B01", action_summary="Andre carries a sack."),
             _beat_mini("B02", action_summary="Bryce leans on the car."),
             _beat_mini("B11", action_summary="The car pulls away.")]
    g1.seed_entity_states(bible, beats)
    assert bible["props_ledger"][0]["state_tracking"] == {"B02": "parked, engine off", "B11": "running"}


def test_the_seed_goes_to_a_beat_in_the_props_location():
    bible = _mini([{**_vehicle_prop(), "keywords": ["car"], "locations": ["LOC_2"]}])
    beats = [_beat_mini("B01", location="LOC_1", action_summary="Andre talks about the car."),
             _beat_mini("B02", location="LOC_2", action_summary="Bryce leans on the car.")]
    g1.seed_entity_states(bible, beats)
    assert bible["props_ledger"][0]["state_tracking"] == {"B02": "parked, engine off"}


def test_prop_and_add_prop_ops_clear_the_findings(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    bible["props_ledger"].append(dict(TRUCK))
    beats[1]["action_summary"] = "A dog trots past the truck."
    assert len(_rows(bible, beats)) == 2
    nb, nbeats, rec, errs = pd.apply_ops(bible, beats, [
        {"op": "prop", "prop_id": "PROP_TRUCK", "kind": "vehicle", "look": LOOK, "state": "parked"},
        {"op": "add_prop", "id": "PROP_DOG", "name": "farm dog", "kind": "animal", "look": "a lean brown dog, knee high",
         "state": "alert", "keywords": ["dog"]}], segs, open_keys={})
    assert errs == [] and rec["applied"] == 2
    assert _rows(nb, nbeats) == []
    truck = next(p for p in nb["props_ledger"] if p["id"] == "PROP_TRUCK")
    assert truck["description"] == LOOK and truck["state"] == "parked"


def test_bad_entity_ops_are_rejected(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    good = {"op": "add_prop", "id": "PROP_DOG", "name": "dog", "kind": "animal", "look": "brown", "state": "alert",
            "keywords": ["dog"]}
    bad = [{**good, "id": "dog"}, {**good, "id": "PROP_TOWEL"}, {**good, "kind": "object"}, {**good, "look": ""},
           {**good, "keywords": []}, {"op": "prop", "prop_id": "PROP_TOWEL", "kind": "beast"},
           {"op": "prop", "prop_id": "PROP_TOWEL", "look": " "}]
    assert pd.apply_ops(bible, beats, [good], segs, open_keys={})[3] == []     # the base op itself is valid
    for op in bad:
        _, _, _, errs = pd.apply_ops(bible, beats, [op], segs, open_keys={})
        assert errs, op


def test_state_is_seeded_at_the_first_beat_that_names_the_entity():
    bible = _mini([{**_vehicle_prop(), "keywords": ["car"], "state_tracking": {}}])
    beats = [_beat_mini("B01", action_summary="Andre carries a sack."),
             _beat_mini("B02", action_summary="Bryce leans on the car.")]
    g1.seed_entity_states(bible, beats)
    assert bible["props_ledger"][0]["state_tracking"] == {"B02": "parked, engine off"}
    authored = _mini([{**_vehicle_prop(), "state_tracking": {"B01": "running"}}])
    g1.seed_entity_states(authored, beats)
    assert authored["props_ledger"][0]["state_tracking"] == {"B01": "running"}


def test_the_same_look_reaches_shots_of_two_scenes(tmp_path):
    beats = cf.beats()
    beats[0]["action_summary"] = "Andre stands by the pickup truck."
    beats[10]["action_summary"] = "Andre walks back to the truck."
    beats[10]["location"] = "LOC_GYM"
    p = cf.make_project(tmp_path / "p", extra_rules={"gap_g1_v1": True}, beats_doc=beats)
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    prop = {**TRUCK, **g1.prop_extra(_vehicle_prop()), "state_tracking": {}}
    bible["props_ledger"].append(prop)
    g1.seed_entity_states(bible, beats)
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    by = {s["beat_id"]: s for s in manifest["shots"]}
    assert LOOK in by["B1"]["compiled_prompt"] and LOOK in by["B11"]["compiled_prompt"]
