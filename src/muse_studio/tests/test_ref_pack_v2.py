"""WP-S2 reference pack v2 (world_rules.ref_pack_v2, default OFF).

Scratch data only (pytest tmp_path, noise PNGs). No Muse send, no model, no real project state.
"""
import copy
import json
from pathlib import Path

import pytest

from muse_studio.core import lane_plan as lp
from muse_studio.core import ref_pack as rp
from muse_studio.core.keyframe_composer import KeyframeComposer as KC
from muse_studio.tests import ref_pack_fixture as F
from studio_face import face_identity as fi

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "ref_pack_flag_off_golden.json").read_text(encoding="utf-8"))
ON = {"ref_pack_v2": True}
# the pre-tier rule (every character in >= 2 shots gets the full set): thresholds lowered through world_rules
FLAT = {"ref_pack_v2": True, "ref_pack_tiers": {"full_min_shots": 2, "side_min_shots": 1}}
STATES = {"fresh": dict(legacy_turnarounds=False, plates=True), "legacy": dict(legacy_turnarounds=True, plates=True),
          "bare": dict(legacy_turnarounds=False, plates=False)}


def _load(proj):
    return (json.loads((proj / "story_bible.json").read_text(encoding="utf-8")),
            json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8")))


def _dirs(proj):
    return proj / "assets" / "anchors", proj / "assets" / "setups"


def _touch(proj, kf_id, seed=3):
    """A valid image for a pack item named like the planner's kf_id (anchors for character files, else setups)."""
    anchors, setups = _dirs(proj)
    where = anchors if kf_id.startswith("CHAR_") else setups
    F.png(where / f"{kf_id}.png", seed=seed)


def _draw_wave(proj):
    """Draw every item the planners list now (as the lane would); returns their ids."""
    bible, manifest = _load(proj)
    anchors, setups = _dirs(proj)
    ids = [i.kf_id for i in KC.plan_missing_character_turnarounds(bible, anchors, manifest=manifest)]
    ids += [i.kf_id for i in KC.plan_missing_location_plates(bible, setups, manifest=manifest)]
    for n, kf_id in enumerate(ids):
        _touch(proj, kf_id, seed=100 + n)
    return ids


def _full_pack(tmp_path, rules=ON):
    proj = F.make_project(tmp_path, rules=rules)
    for _ in range(4):
        if not _draw_wave(proj):
            break
    return proj


def _scene_refs(proj):
    bible, manifest = _load(proj)
    out = {}
    for it in KC.plan_missing_scene_keyframes(bible, manifest, proj):
        out[it.kf_id] = ([r.name for r in it.reference_images], it.prompt)
    return out


# ---------------------------------------------------------------------------------------------------- flag OFF == today
@pytest.mark.parametrize("state", sorted(STATES))
def test_flag_off_is_byte_identical_to_the_golden(tmp_path, state):
    proj = F.make_project(tmp_path, **STATES[state])
    assert F.dump_planner(proj) == GOLDEN[state]


@pytest.mark.parametrize("rules", [{}, {"ref_pack_v2": False}, {"ref_pack_v2": "false"}, {"ref_pack_v2": "true"},
                                   {"ref_pack_v2": 1}, {"ref_pack_v2": None}])
def test_only_a_json_true_enables_the_flag(tmp_path, rules):
    bible = F.bible(rules)
    assert rp.enabled(bible) is False
    proj = F.make_project(tmp_path, rules=rules)
    assert F.dump_planner(proj) == GOLDEN["fresh"]


def test_enabled_survives_a_bible_without_world_rules():
    assert rp.enabled({}) is False and rp.enabled({"world_rules": None}) is False and rp.enabled(None) is False
    assert rp.enabled({"world_rules": {"ref_pack_v2": True}}) is True


def test_manifest_kwarg_changes_nothing_when_off(tmp_path):
    proj = F.make_project(tmp_path)
    bible, manifest = _load(proj)
    anchors, setups = _dirs(proj)
    assert ([(i.kf_id, i.prompt) for i in KC.plan_missing_character_turnarounds(bible, anchors, manifest=manifest)]
            == [(i.kf_id, i.prompt) for i in KC.plan_missing_character_turnarounds(bible, anchors)])
    assert ([i.kf_id for i in KC.plan_missing_location_plates(bible, setups, manifest=manifest)]
            == [i.kf_id for i in KC.plan_missing_location_plates(bible, setups)])


def test_cap_matches_the_muse_still_limit():
    from muse_studio.core import job_dir
    assert rp.MAX_STILL_REFS == job_dir.STILL_MAX_REFS == 4
    from film_pipeline.agentic import lane_jobs
    assert rp.MAX_STILL_REFS == lane_jobs.STILL_MAX_REFS


# ------------------------------------------------------------------------------------------------- 1. character views
def test_first_wave_follows_the_tiers(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)             # default tiers: only ANDRE (6 shots) has a pack
    bible, manifest = _load(proj)
    anchors, _ = _dirs(proj)
    items = KC.plan_missing_character_turnarounds(bible, anchors, manifest=manifest)
    assert [i.kf_id for i in items] == ["CHAR_ANDRE__front_neutral"]
    flat = F.make_project(tmp_path / "flat", rules=FLAT)
    bible, manifest = _load(flat)
    items = KC.plan_missing_character_turnarounds(bible, _dirs(flat)[0], manifest=manifest)
    assert sorted(i.kf_id for i in items) == ["CHAR_ANDRE__front_neutral", "CHAR_BRYCE__front_neutral", "CHAR_CLEO__front_neutral"]
    for it in items:
        assert [p.name for p in it.reference_images] == [it.kf_id.split("__")[0] + ".png"]
        assert "mid-grey seamless backdrop" in it.prompt and "neutral relaxed expression" in it.prompt
        assert "nothing in the hands" in it.prompt and it.prompt.startswith("16:9")


def test_second_wave_draws_the_other_views_from_front_neutral(tmp_path):
    proj = F.make_project(tmp_path, rules=FLAT)
    _draw_wave(proj)
    bible, manifest = _load(proj)
    anchors, _ = _dirs(proj)
    items = {i.kf_id: i for i in KC.plan_missing_character_turnarounds(bible, anchors, manifest=manifest)}
    views = [k for k in rp.VIEW_KEYS if k != rp.FRONT]
    for who in ("ANDRE", "BRYCE"):                     # full tier: all six views
        for v in views:
            it = items[f"CHAR_{who}__{v}"]
            assert [p.name for p in it.reference_images] == [f"CHAR_{who}__front_neutral.png"]
    assert [k for k in items if k.startswith("CHAR_CLEO__") and "__wd_" not in k] == ["CHAR_CLEO__three_quarter_right"]
    assert not [k for k in items if k.startswith("CHAR_DOG__")]
    assert "toward screen-left" in items["CHAR_ANDRE__three_quarter_left"].prompt
    assert "toward screen-right" in items["CHAR_ANDRE__three_quarter_right"].prompt
    assert "behind" in items["CHAR_ANDRE__back_ots"].prompt and "profile" in items["CHAR_ANDRE__profile"].prompt
    assert "head to toe" in items["CHAR_ANDRE__full_body_standing"].prompt
    assert all("no props" in i.prompt and "16:9" in i.prompt for i in items.values() if "__wd_" not in i.kf_id)


def test_no_manifest_plans_the_superset(tmp_path):
    proj = F.make_project(tmp_path, rules=FLAT)
    _draw_wave(proj)
    bible, _ = _load(proj)
    items = KC.plan_missing_character_turnarounds(bible, _dirs(proj)[0])
    assert len([i for i in items if i.kf_id.startswith("CHAR_CLEO__")]) == 5


# -------------------------------------------------------------------------------------------------------------- tiers
def _with_shots(manifest, cid, n, framing="Medium Close-up", gaze="looking screen-left", loc="LOC_ARENA"):
    for k in range(n):
        manifest["shots"].append({"shot_id": f"X{cid}{k}", "beat_id": "B1", "chapter_id": "CH01", "location": loc,
                                  "characters_present": [cid], "primary_character_id": cid, "framing": framing, "gaze": gaze})
    return manifest


def test_default_tiers_by_shot_count(tmp_path):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    t = rp.character_tiers(bible, manifest)
    assert rp.tier_config(bible) == {"full_min_shots": 6, "side_min_shots": 3}
    assert (t["CHAR_ANDRE"]["tier"], t["CHAR_ANDRE"]["shots"], t["CHAR_ANDRE"]["views"]) == ("full", 6, list(rp.VIEW_KEYS))
    for cid, n in (("CHAR_BRYCE", 2), ("CHAR_CLEO", 1), ("CHAR_DOG", 0)):
        assert (t[cid]["tier"], t[cid]["shots"], t[cid]["views"]) == ("anchor", n, [])
        assert f"{n} shots < 3" in t[cid]["why"]
    assert ">= 6" in t["CHAR_ANDRE"]["why"]


@pytest.mark.parametrize("extra", [1, 3])                 # BRYCE 2 + extra = 3 or 5 shots: still the sides tier
def test_sides_tier_takes_the_side_the_shots_need(tmp_path, extra):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    _with_shots(manifest, "CHAR_BRYCE", extra, framing="Close-up", gaze="looking screen-left")
    t = rp.character_tiers(bible, manifest)["CHAR_BRYCE"]
    assert t["tier"] == "sides" and t["shots"] == 2 + extra
    assert t["views"] == ["front_neutral", "three_quarter_left", "three_quarter_right"]   # S2 already asks BRYCE's right side


def test_sides_tier_adds_only_the_side_a_shot_asks_for(tmp_path):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    assert rp.choose_view("Close-up", "camera") not in rp.SIDE_VIEWS
    _with_shots(manifest, "CHAR_CLEO", 2, framing="Close-up", gaze="looking at the camera")
    t = rp.character_tiers(bible, manifest)["CHAR_CLEO"]
    assert t["tier"] == "sides" and t["views"] == ["front_neutral", "three_quarter_right"]   # only S4 (axis gaze right) needs a side


def test_sides_tier_without_a_side_need_is_front_neutral_only(tmp_path):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    _with_shots(manifest, "CHAR_DOG", 3, framing="Wide Shot", gaze="looking at the camera")
    t = rp.character_tiers(bible, manifest)["CHAR_DOG"]
    assert t["tier"] == "sides" and t["views"] == ["front_neutral"] and "no 3/4 side needed" in t["why"]


def test_six_shots_is_the_full_tier_and_thresholds_are_configurable(tmp_path):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    _with_shots(manifest, "CHAR_CLEO", 5)
    assert rp.character_tiers(bible, manifest)["CHAR_CLEO"]["tier"] == "full"          # 1 + 5 = 6
    _, manifest = _load(F.make_project(tmp_path / "b", rules=ON))
    for rules, want in (({"full_min_shots": 3, "side_min_shots": 2}, {"CHAR_ANDRE": "full", "CHAR_BRYCE": "sides", "CHAR_CLEO": "anchor"}),
                        ({"full_min_shots": 2, "side_min_shots": 1}, {"CHAR_ANDRE": "full", "CHAR_BRYCE": "full", "CHAR_CLEO": "sides"})):
        b2 = {**bible, "world_rules": {"ref_pack_v2": True, "ref_pack_tiers": rules}}
        got = {k: v["tier"] for k, v in rp.character_tiers(b2, manifest).items()}
        assert {k: got[k] for k in want} == want


@pytest.mark.parametrize("raw,want", [
    ({"full_min_shots": "4"}, {"full_min_shots": 6, "side_min_shots": 3}),          # a string is not a number
    ({"full_min_shots": 0, "side_min_shots": -1}, {"full_min_shots": 6, "side_min_shots": 3}),
    ({"full_min_shots": True}, {"full_min_shots": 6, "side_min_shots": 3}),
    ({"full_min_shots": 4}, {"full_min_shots": 4, "side_min_shots": 3}),
    ({"full_min_shots": 2, "side_min_shots": 5}, {"full_min_shots": 2, "side_min_shots": 2}),   # sides never above full
    ("junk", {"full_min_shots": 6, "side_min_shots": 3}),
])
def test_tier_config_is_defensive(raw, want):
    assert rp.tier_config({"world_rules": {"ref_pack_tiers": raw}}) == want
    assert rp.tier_config({}) == {"full_min_shots": 6, "side_min_shots": 3} and rp.tier_config(None) == rp.DEFAULT_TIERS


def test_anchor_tier_wardrobe_variants_draw_from_the_anchor(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)
    bible, manifest = _load(proj)
    bryce = next(c for c in bible["characters"] if c["id"] == "CHAR_BRYCE")
    bryce["wardrobe_by_chapter"] = {"CH01": "a black gi", "CH02": "a red jacket"}      # S2 is CH01, S3 is CH02
    resolve, _ = KC._pack_callables()
    plan = [(k, src) for c, k, src, _t, _p in rp._char_slot_plan(bible, _dirs(proj)[0], manifest, resolve) if c["id"] == "CHAR_BRYCE"]
    assert len(plan) == 2 and all(k.startswith("wd_") and src == "anchor" for k, src in plan)


def test_the_ref_manifest_records_tier_and_reason_per_character_and_location(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)
    bible, manifest = _load(proj)
    resolve, match = KC._pack_callables()
    doc = rp.tier_report(bible, manifest, _dirs(proj)[0], resolve=resolve, match=match)
    assert doc["thresholds"] == {"full_min_shots": 6, "side_min_shots": 3}
    assert doc["characters"]["CHAR_ANDRE"]["tier"] == "full" and "front_neutral" in doc["characters"]["CHAR_ANDRE"]["planned"]
    assert doc["characters"]["CHAR_BRYCE"] == {"shots": 2, "tier": "anchor", "views": [], "why": "2 shots < 3: anchor only",
                                               "planned": []}
    assert doc["locations"]["LOC_ARENA"]["angles"] == ["reverse", "detail"] and "reverse" in doc["locations"]["LOC_ARENA"]["why"]
    assert doc["props"]["PROP_TOWEL"]["sheet"] is True and doc["props"]["PROP_TRUNK"]["sheet"] is False


def test_lane_plan_writes_the_ref_manifest_only_when_the_flag_is_on(tmp_path):
    on = F.make_project(tmp_path / "on", rules=ON)
    off = F.make_project(tmp_path / "off")
    lp.plan(on, ["turnarounds"])
    lp.plan(off, ["turnarounds"])
    doc = json.loads((on / "ref_pack_manifest.json").read_text(encoding="utf-8"))
    assert doc["characters"]["CHAR_ANDRE"]["tier"] == "full" and doc["version"] == 1
    assert not (off / "ref_pack_manifest.json").exists()


# -------------------------------------------------------------------------------------------------- 2. wardrobe variants
def test_wardrobe_variants_only_for_two_or_more_distinct_wardrobes(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)
    _draw_wave(proj)
    bible, manifest = _load(proj)
    items = {i.kf_id: i for i in KC.plan_missing_character_turnarounds(bible, _dirs(proj)[0], manifest=manifest)}
    wd = sorted(k for k in items if "__wd_" in k)
    assert wd == sorted(f"CHAR_ANDRE__{rp.wardrobe_key(w)}" for w in (F.W_PLAIN, F.W_SUIT))
    suit = items[f"CHAR_ANDRE__{rp.wardrobe_key(F.W_SUIT)}"]
    assert "charcoal suit" in suit.prompt and "knee-up" in suit.prompt
    assert [p.name for p in suit.reference_images] == ["CHAR_ANDRE__front_neutral.png"]


def test_wardrobe_key_ignores_case_and_spacing():
    assert rp.wardrobe_key("A  Black   GI") == rp.wardrobe_key("a black gi")
    assert rp.wardrobe_key("a black gi") != rp.wardrobe_key("a white gi")


# ---------------------------------------------------------------------------------------------------- 3. location pack
def test_location_angles_need_the_master_and_a_reason(tmp_path):
    proj = F.make_project(tmp_path, rules=ON, plates=False)
    bible, manifest = _load(proj)
    _, setups = _dirs(proj)
    ids = sorted(i.kf_id for i in KC.plan_missing_location_plates(bible, setups, manifest=manifest))
    assert [i for i in ids if i.startswith("LOC_")] == ["LOC_ARENA__master_plate", "LOC_SHED__master_plate"]   # no angle before a master
    F.png(setups / "LOC_ARENA__master_plate.png")
    F.png(setups / "LOC_SHED__master_plate.png")
    got = {i.kf_id: i for i in KC.plan_missing_location_plates(bible, setups, manifest=manifest)}
    assert {k for k in got if k.startswith("LOC_")} == {"LOC_ARENA__reverse_plate", "LOC_ARENA__detail_plate", "LOC_SHED__detail_plate"}
    for it in (got[k] for k in got if k.startswith("LOC_")):
        assert [p.name for p in it.reference_images] == [it.kf_id.split("__")[0] + "__master_plate.png"]
        assert "NO people" in it.prompt
    assert "opposite side" in got["LOC_ARENA__reverse_plate"].prompt
    assert "blue mat in the centre" in got["LOC_ARENA__detail_plate"].prompt


def test_reverse_plate_only_for_a_two_way_exchange(tmp_path):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    _, match = KC._pack_callables()
    assert "reverse" in rp.location_tiers(bible, manifest, match)["LOC_ARENA"]["angles"]       # shots face left and right
    assert "reverse" not in rp.location_tiers(bible, manifest, match)["LOC_SHED"]["angles"]
    one_way = copy.deepcopy(bible)
    for c in one_way["characters"]:
        c["axis_gaze"] = "looking screen-left"
    m2 = copy.deepcopy(manifest)
    for s in m2["shots"]:
        s["gaze"] = "looking screen-left"
    assert "reverse" not in rp.location_tiers(one_way, m2, match)["LOC_ARENA"]["angles"]
    assert rp.location_tiers(bible, None)["LOC_SHED"]["angles"] == ["reverse", "detail"]        # no manifest: superset


def test_detail_plate_needs_a_held_or_changing_prop_or_an_insert(tmp_path):
    bible, manifest = _load(F.make_project(tmp_path, rules=ON))
    _, match = KC._pack_callables()
    bare = copy.deepcopy(bible)
    bare["props_ledger"] = []
    m2 = copy.deepcopy(manifest)
    for s in m2["shots"]:
        s.pop("cutaway_type", None)
    assert rp.location_tiers(bare, m2, match)["LOC_SHED"]["angles"] == []
    assert "master only" in rp.location_tiers(bare, m2, match)["LOC_SHED"]["why"]
    assert "detail" in rp.location_tiers(bare, manifest, match)["LOC_ARENA"]["angles"]          # the S7 prop insert is cut there
    assert "detail" in rp.location_tiers(bible, m2, match)["LOC_SHED"]["angles"]                # PROP_MUG is held in an S8 shot


# ------------------------------------------------------------------------------------------------------ 4. prop sheets
def test_key_prop_rule():
    changes = {"state_tracking": {"B1": "on a shelf", "B2": "on the floor"}}
    held = {"state_tracking": {"B1": "held in Andre's hand"}}
    still = {"state_tracking": {"B1": "closed and padlocked", "B2": "Closed  and padlocked"}}
    assert rp.is_key_prop(changes) and rp.is_key_prop(held) and not rp.is_key_prop(still) and not rp.is_key_prop({})


def test_prop_sheets_cover_key_props_only(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)
    bible, manifest = _load(proj)
    _, setups = _dirs(proj)
    got = {i.kf_id: i for i in KC.plan_missing_location_plates(bible, setups, manifest=manifest)}
    assert {"PROP_TOWEL__sheet", "PROP_MUG__sheet"} <= set(got) and "PROP_TRUNK__sheet" not in got
    towel = got["PROP_TOWEL__sheet"]
    assert towel.reference_images == [] and "mid-grey seamless backdrop" in towel.prompt and "No hands" in towel.prompt
    assert "front view, side view" in towel.prompt


def test_prop_state_windows_use_the_compilers_matching(tmp_path):
    _, match = KC._pack_callables()
    prop = {"id": "P", "state_tracking": {"B01-B10": "held in hand", "CH03": "on the table"}}
    assert rp.prop_state_in_shot(prop, {"beat_id": "B05", "chapter_id": "CH01"}, match) == "held in hand"
    assert rp.prop_state_in_shot(prop, {"beat_id": "B11", "chapter_id": "CH03"}, match) == "on the table"
    assert rp.prop_state_in_shot(prop, {"beat_id": "B11", "chapter_id": "CH01"}, match) is None


# -------------------------------------------------------------------------------------------- 5. per-still selection
@pytest.mark.parametrize("framing,face,back,view", [
    ("Close-up", "left", False, "three_quarter_left"),
    ("Close-up", "right", False, "three_quarter_right"),
    ("Close-up", "camera", False, "front_neutral"),
    ("Close-up", None, False, "front_neutral"),
    ("Profile Close-up", "left", False, "profile"),
    ("Wide Shot", "left", False, "full_body_standing"),
    ("Full Shot", None, False, "full_body_standing"),
    ("Wide Establishing Shot", "right", False, "full_body_standing"),
    ("Medium Close-up over-the-shoulder", "left", False, "three_quarter_left"),
    ("Medium Close-up over-the-shoulder", "left", True, "back_ots"),
    ("Wide over-the-shoulder", "right", False, "three_quarter_right"),
    ("Medium Shot", "right", False, "three_quarter_right"),
])
def test_choose_view(framing, face, back, view):
    assert rp.choose_view(framing, face, two_person_ots_back=back) == view


@pytest.mark.parametrize("text,want", [
    ("looking screen-left", "left"), ("looking screen-right", "right"), ("looking at the camera", "camera"),
    ("looks left then right", None), ("", None), (None, None),
])
def test_gaze_dir(text, want):
    assert rp.gaze_dir(text) == want


@pytest.mark.parametrize("insert,empty,n,face,framing,want", [
    (True, False, 1, "left", "Extreme Close-up", "detail"),
    (False, True, 0, None, "Wide Establishing Shot", "master"),
    (False, False, 2, "left", "Medium Shot", "master"),
    (False, False, 1, "left", "Wide Shot", "master"),
    (False, False, 1, "left", "Medium Close-up", "reverse"),
    (False, False, 1, "right", "Medium Close-up", "master"),
    (False, False, 1, None, "Medium Close-up", "master"),
])
def test_choose_location_angle(insert, empty, n, face, framing, want):
    assert rp.choose_location_angle({"framing": framing}, insert=insert, empty_scene=empty, n_chars=n, face=face) == want


def test_selection_on_a_complete_pack(tmp_path):
    proj = _full_pack(tmp_path, FLAT)
    refs = _scene_refs(proj)
    w_plain, w_suit = rp.wardrobe_key(F.W_PLAIN), rp.wardrobe_key(F.W_SUIT)
    # S1: single, gaze left, plain wardrobe -> variant, reverse plate, the 3/4-left view, then props (cut at 4)
    assert refs["KEY_S1"][0] == [f"CHAR_ANDRE__{w_plain}.png", "LOC_ARENA__reverse_plate.png",
                                 "CHAR_ANDRE__three_quarter_left.png", "PROP_TOWEL__sheet.png"]
    # S2: OTS two-shot: BRYCE (primary, gaze right) 3/4-right; ANDRE (seen from behind) is wardrobe-first, so his variant
    # comes before the shared master plate and his back_ots view is the extra after it
    s2 = refs["KEY_S2"][0]
    assert s2[0] == "CHAR_BRYCE__three_quarter_right.png" and s2[1].startswith("CHAR_ANDRE__wd_")
    assert s2[2] == "LOC_ARENA__master_plate.png" and s2[3] == "CHAR_ANDRE__back_ots.png"
    # S4: FLAT puts CLEO (1 shot) in the sides tier: front_neutral + the 3/4-right her shot asks for
    assert refs["KEY_S4"][0][0] == "CHAR_CLEO__three_quarter_right.png"
    # S8: empty establishing shot -> the master plate leads (tracked prop sheets may follow)
    assert refs["KEY_S8"][0][0] == "LOC_SHED__master_plate.png"
    # S5: profile framing -> profile view of the suit variant first
    assert refs["KEY_S5"][0][0] == f"CHAR_ANDRE__{w_suit}.png" and "CHAR_ANDRE__profile.png" in refs["KEY_S5"][0]
    for name, (files, prompt) in refs.items():
        assert len(files) <= rp.MAX_STILL_REFS == 4, name
        assert len(set(files)) == len(files), name
        if files:
            assert "Reference images: Image 1 is" in prompt and f"Image {len(files)} is" in prompt


def test_prop_insert_keeps_the_hand_reference_first(tmp_path):
    proj = _full_pack(tmp_path)
    files, prompt = _scene_refs(proj)["KEY_S7"]
    w_plain = rp.wardrobe_key(F.W_PLAIN)                            # S7 is in CH01
    assert files[0] == f"CHAR_ANDRE__{w_plain}.png"                 # the hand ref, then prop sheet, then detail plate
    assert files[-1] == "LOC_ARENA__detail_plate.png" and "Use Image 1 only to match the hand's skin tone" in prompt
    assert len(files) <= 4


def test_selection_falls_back_to_legacy_views_then_anchor(tmp_path):
    proj = F.make_project(tmp_path, rules=ON, legacy_turnarounds=True)     # anchors + legacy three_quarter/full_body only
    refs = _scene_refs(proj)
    assert refs["KEY_S3"][0][0] == "CHAR_ANDRE__full_body.png"             # wide -> full_body_standing -> front -> legacy
    assert refs["KEY_S4"][0][0] == "CHAR_CLEO__three_quarter.png"          # close-up -> front_neutral -> legacy 3/4
    bare = F.make_project(tmp_path / "bare", rules=ON)
    assert _scene_refs(bare)["KEY_S4"][0][0] == "CHAR_CLEO.png"            # only the anchor exists


def test_selection_is_deterministic_and_respects_a_smaller_budget(tmp_path):
    proj = _full_pack(tmp_path, FLAT)
    bible, manifest = _load(proj)
    anchors, setups = _dirs(proj)
    shot = next(s for s in manifest["shots"] if s["shot_id"] == "S1")
    _, match = KC._pack_callables()
    resolve, _ = KC._pack_callables()
    runs = [rp.select_refs(bible, shot, anchors, setups, resolve=resolve, match=match, limit=n) for n in (4, 4, 2, 1, 0)]
    assert runs[0] == runs[1] and [len(r) for r in runs] == [4, 4, 2, 1, 0]
    assert runs[2] == runs[0][:2] and runs[3] == runs[0][:1]


def test_lane_two_shot_prompt_labels_left_and_right(tmp_path):
    proj = _full_pack(tmp_path, FLAT)
    prompt = _scene_refs(proj)["KEY_S3"][1]
    assert "screen-left character" in prompt and "screen-right character" in prompt


# ------------------------------------------------------------------------------------------------- 6. face gates
def test_gate_files_order_and_exclusions(tmp_path):
    proj = _full_pack(tmp_path)
    bible, _ = _load(proj)
    anchors, _ = _dirs(proj)
    andre = next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")
    names = [p.name for p in rp.face_gate_files(andre, anchors)]
    assert names[0] == "CHAR_ANDRE__front_neutral.png"
    assert names[1:3] == ["CHAR_ANDRE__three_quarter_left.png", "CHAR_ANDRE__three_quarter_right.png"]
    assert "CHAR_ANDRE.png" in names and sum("__wd_" in n for n in names) == 2
    assert not [n for n in names if any(x in n for x in ("profile", "back_ots", "full_body"))]


def test_build_context_off_is_unchanged_and_on_bumps_the_version(tmp_path):
    proj = _full_pack(tmp_path)
    bible, manifest = _load(proj)
    anchors, _ = _dirs(proj)
    # the bible as the sync wrote it: v2 keys in turnaround_images
    for c in bible["characters"]:
        c["turnaround_images"] = rp.character_sync_keys(c, anchors)
    shot = {"shot_id": "S2", "characters_present": ["CHAR_ANDRE"]}
    off = fi.build_context(shot, bible["characters"], anchors, lead="CHAR_ANDRE")
    on = fi.build_context(shot, bible["characters"], anchors, lead="CHAR_ANDRE", ref_pack_v2=True)
    assert off["gate"] == fi.GATE_VERSION and on["gate"] == fi.GATE_VERSION + "+refpack2"
    on_files = [Path(p).name for p, _ in on["anchors"]["CHAR_ANDRE"]]
    assert on_files[0] == "CHAR_ANDRE__front_neutral.png" and not [n for n in on_files if "profile" in n or "back_ots" in n]
    assert on["anchors"] != off["anchors"]
    legacy_off = fi.build_context(shot, F.bible()["characters"], anchors, lead="CHAR_ANDRE")
    assert legacy_off["gate"] == fi.GATE_VERSION and set(legacy_off) == set(off)


def test_project_flag_reader(tmp_path):
    on = F.make_project(tmp_path / "on", rules=ON)
    off = F.make_project(tmp_path / "off")
    assert fi.ref_pack_v2_for_project(on) is True and fi.ref_pack_v2_for_project(off) is False
    assert fi.ref_pack_v2_for_project(tmp_path / "missing") is False


def test_kf_check_reference_set_and_params(tmp_path):
    from film_pipeline.agentic import kf_check
    proj = _full_pack(tmp_path)
    assert "ref_set" not in kf_check.PARAMS
    bible, _ = _load(proj)
    seen = {}

    class Box:
        score = 1.0

    def fake_detect(img, min_score=0.5):
        return [Box()] if img is not None else []

    import film_pipeline.drama.autoqc as autoqc
    real = (autoqc.detect_faces, autoqc.face_embedding)
    autoqc.detect_faces = fake_detect
    autoqc.face_embedding = lambda img, box: [1.0]
    try:
        import cv2
        reads = []
        orig = cv2.imread
        cv2.imread = lambda p, *a: (reads.append(Path(p).name), orig(p, *a))[1]
        try:
            kf_check.reference_embeddings(proj, bible["characters"][:1], ref_pack_v2=False)
            off = list(reads)
            reads.clear()
            kf_check.reference_embeddings(proj, bible["characters"][:1], ref_pack_v2=True)
            on = list(reads)
        finally:
            cv2.imread = orig
    finally:
        autoqc.detect_faces, autoqc.face_embedding = real
    assert off == ["CHAR_ANDRE.png"]                  # no turnaround_images in this bible: anchor only, as before
    assert on[0] == "CHAR_ANDRE__front_neutral.png" and "CHAR_ANDRE__profile.png" not in on
    assert seen == {}


# --------------------------------------------------------------------------------------- 7. lane plan and the sync
def test_lane_plan_records_valid_pack_items_in_waves(tmp_path):
    proj = F.make_project(tmp_path, rules=ON, plates=False)
    out = lp.plan(proj, ["anchors", "plates", "turnarounds"])
    items = {i["shot_id"] if "shot_id" in i else i["id"]: i for i in json.loads((proj / "design_stills.json").read_text())["items"]}
    assert "CHAR_ANDRE__front_neutral" in items and "LOC_ARENA__master_plate" in items and "PROP_TOWEL__sheet" in items
    assert not [k for k in items if "reverse" in k or "__profile" in k]            # dependent slots wait for their source
    for it in items.values():
        assert len(it.get("refs") or it.get("reference_images") or []) <= 4
        assert str(it["design_target"]).replace("\\", "/").split("/")[-2] in ("anchors", "setups")
    assert out["ok"] is True


def test_promote_sync_registers_views_legacy_keys_and_wardrobe_variants(tmp_path):
    proj = F.make_project(tmp_path, rules=ON, legacy_turnarounds=True)
    anchors, _ = _dirs(proj)
    F.png(anchors / "CHAR_ANDRE__front_neutral.png", seed=5)
    F.png(anchors / "CHAR_ANDRE__profile.png", seed=6)
    F.png(anchors / f"CHAR_ANDRE__{rp.wardrobe_key(F.W_SUIT)}.png", seed=7)
    bible, _ = _load(proj)
    report = {"rejected": [], "turnarounds_generated": []}
    KC.save_character_turnarounds(proj / "story_bible.json", bible, anchors, [], [], report)
    saved = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    imgs = next(c for c in saved["characters"] if c["id"] == "CHAR_ANDRE")["turnaround_images"]
    assert imgs["front_neutral"] == "CHAR_ANDRE__front_neutral.png" and imgs["profile"] == "CHAR_ANDRE__profile.png"
    assert imgs["three_quarter"] == "CHAR_ANDRE__three_quarter.png" and imgs["full_body"] == "CHAR_ANDRE__full_body.png"
    assert imgs[rp.wardrobe_key(F.W_SUIT)] == f"CHAR_ANDRE__{rp.wardrobe_key(F.W_SUIT)}.png"
    assert "three_quarter_left" not in imgs


def test_scene_planner_warns_about_an_incomplete_pack_but_never_blocks(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)
    bible, manifest = _load(proj)
    items = KC.plan_missing_scene_keyframes(bible, copy.deepcopy(manifest), proj)
    assert len(items) == 8
    warn = [w for w in KC.last_plan_warnings if w["code"] == "REF_PACK_INCOMPLETE"]
    assert len(warn) == 1 and warn[0]["count"] > 0 and "CHAR_ANDRE__front_neutral.png" in warn[0]["missing"]
    done = _full_pack(tmp_path / "done")
    bible, manifest = _load(done)
    KC.plan_missing_scene_keyframes(bible, manifest, done)
    assert not [w for w in KC.last_plan_warnings if w["code"] == "REF_PACK_INCOMPLETE"]


# ------------------------------------------------------------------------------------------- Codex diff review (Medium)
def test_gate_files_keep_a_sub_folder_anchor_and_a_relative_root(tmp_path):
    anchors = tmp_path / "anchors"
    F.png(anchors / "cast" / "N.png")
    F.png(anchors / "cast" / "N_three.png")
    char = {"id": "C", "anchor_image": "cast/N.png", "turnaround_images": {"three_quarter": "cast/N_three.png"}}
    got = rp.face_gate_files(char, anchors)
    assert got == [anchors / "cast" / "N.png", anchors / "cast" / "N_three.png"]
    rel = Path("anchors_rel")                      # a relative root: every returned path already carries it (kf_check reads it as is)
    assert rp.face_gate_files(char, rel, ok=lambda p: p.name == "N.png")[0] == rel / "cast" / "N.png"


def test_malformed_shots_are_skipped_not_fatal(tmp_path):
    proj = F.make_project(tmp_path, rules=ON)
    bible, manifest = _load(proj)
    manifest["shots"] = [None, "x", 3, {}] + manifest["shots"]
    resolve, match = KC._pack_callables()
    assert rp.character_tiers(bible, manifest)["CHAR_ANDRE"]["tier"] == "full"
    assert "LOC_ARENA" in rp.location_tiers(bible, manifest, match)
    assert list(rp.prop_slots(bible, _dirs(proj)[1], manifest, match))
    assert rp.tier_report(bible, manifest, _dirs(proj)[0], resolve=resolve, match=match)["version"] == 1
    assert rp.usage({"shots": None}) == ({}, {}) and rp.shots_of({"shots": "junk"}) == []
