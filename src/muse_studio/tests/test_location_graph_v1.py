"""location_graph_v1 (default OFF): the location map - film-wide travel direction, mapped trips (leave / road /
arrive), time-of-day plate variants, preprod WARNs. Flag off: the existing goldens stay byte-identical."""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import pytest

import blocking_fixture as bf
import causal_fixture as cf
from muse_studio.core import lane_plan
from muse_studio.core import location_graph as lg
from muse_studio.core import preprod_review as rv
from muse_studio.core import ref_pack
from muse_studio.core.director_pass import DirectorPassConfig, run_director_pass
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from test_causal_state_v1 import GOLDEN_OFF, GOLDEN_OFF_BLOCKING

WIDE_CAP = DirectorPassConfig(max_fill_ratio=1.0, adjust_framing=False, mark_lead_face=False)


# --------------------------------------------------------------------------------------------------- fixtures
def _graph_block():
    return {
        "locations": {
            "LOC_HOME": {"world_pos": [0, 0], "adjacent": ["LOC_YARD"], "visible_from": ["LOC_YARD"],
                         "time_variants": {"night": "one warm lamp", "morning": "low cold sun"}},
            "LOC_YARD": {"world_pos": [0, 1]},
            "LOC_SCHOOL": {"world_pos": [5, 0]},
            "LOC_MARKET": {"compass": "E", "world_pos": [10, 2]},
            "LOC_ROAD": {"world_pos": [2.5, 0]},
        },
        "edges": [
            {"from": "LOC_HOME", "to": "LOC_SCHOOL", "mode": "walk", "typical_minutes": 15, "via": "LOC_ROAD"},
            {"from": "LOC_SCHOOL", "to": "LOC_MARKET", "mode": "vehicle", "vehicle": "bus", "typical_minutes": 10},
            {"from": "LOC_MARKET", "to": "LOC_HOME", "mode": "walk"},
        ],
    }


def _bible(on=True, graph=True):
    doc = {
        "characters": [{"id": "CHAR_ANNA", "name": "Anna"}, {"id": "CHAR_BEN", "name": "Ben"}],
        "locations": [{"id": i, "name": n, "look_verbatim": f"{n}."} for i, n in (
            ("LOC_HOME", "Home kitchen"), ("LOC_YARD", "Back yard"), ("LOC_SCHOOL", "Village school"),
            ("LOC_MARKET", "Town market"), ("LOC_ROAD", "Dirt road"), ("LOC_MILL", "Old mill"))],
        "world_rules": {"location_graph_v1": True} if on else {},
    }
    if graph:
        doc["location_graph"] = _graph_block()
    return doc


def _beat(i, loc, chapter, action="Anna stands still.", chars=("CHAR_ANNA",), **extra):
    b = {"beat_id": f"B{i}", "shot_id": f"S{i}", "order": i, "chapter_id": chapter, "scene_id": f"SC_{chapter}",
         "location": loc, "characters_present": list(chars), "speaker": None, "dialogue": None,
         "framing": "Medium Shot", "action_summary": action, "source_start_s": float(i), "source_end_s": i + 1.0}
    b.update(extra)
    return b


def _trip_beats(*locs):
    out, n = [], 0
    for k, loc in enumerate(locs):
        for _ in range(2):
            n += 1
            out.append(_beat(n, loc, f"CH{k + 1:02d}"))
    return out


def _dp(report):
    return [b for b in report["beats"] if (b.get("director_pass") or {}).get("inserted")]


def _cls(b):
    return b["director_pass"]["class"]


# ---------------------------------------------------------------------------------------------- graph / direction
def test_direction_is_antisymmetric_and_east_is_screen_right():
    g = lg.parse(_bible())
    assert g.direction("LOC_HOME", "LOC_SCHOOL") == lg.LTR
    assert g.direction("LOC_SCHOOL", "LOC_HOME") == lg.RTL
    assert g.direction("LOC_HOME", "LOC_YARD") == lg.LTR      # pure north: north = left-to-right
    assert g.direction("LOC_YARD", "LOC_HOME") == lg.RTL
    assert g.direction("LOC_HOME", "LOC_MILL") is None        # no position: no map direction
    rng = random.Random(7)
    pts = {f"L{i}": [rng.uniform(-5, 5), rng.uniform(-5, 5)] for i in range(12)}
    g2 = lg.parse({"location_graph": {"locations": {k: {"world_pos": v} for k, v in pts.items()}}})
    for a in pts:
        for b in pts:
            if a != b:
                assert {g2.direction(a, b), g2.direction(b, a)} == {lg.LTR, lg.RTL}


def test_parse_world_pos_wins_over_compass_and_bad_entries_warn():
    bible = _bible()
    bible["location_graph"]["locations"]["LOC_MILL"] = {"compass": "XX", "time_variants": ["Night", "master"]}
    bible["location_graph"]["edges"].append({"from": "LOC_MILL", "to": "LOC_HOME", "mode": "boat"})
    g = lg.parse(bible)
    assert g.positions["LOC_MARKET"] == (10.0, 2.0)
    assert g.variants["LOC_MILL"] == {"night": ""}
    assert g.edge("LOC_HOME", "LOC_MILL")["mode"] == "walk"
    assert g.edge("LOC_YARD", "LOC_HOME")["mode"] == "walk"     # adjacency = implicit walk edge
    text = " ".join(g.warnings)
    assert "compass" in text and "reserved" in text and "boat" in text


# --------------------------------------------------------------------------------------------- director pass
def test_three_location_chain_keeps_one_map_direction_with_leave_road_arrive():
    beats = _trip_beats("LOC_HOME", "LOC_SCHOOL", "LOC_MARKET")
    rep = run_director_pass(beats, _bible(), WIDE_CAP)
    ids = [b["beat_id"] for b in rep["beats"]]
    fills = [b for b in _dp(rep) if _cls(b) in ("travel", "movement")]
    assert [(_cls(b), b["location"]) for b in fills] == [
        ("travel", "LOC_HOME"), ("travel", "LOC_ROAD"), ("movement", "LOC_SCHOOL"),
        ("travel", "LOC_SCHOOL"), ("movement", "LOC_MARKET")]
    for b in fills:
        assert "moving left to right" in b["action_summary"], b["action_summary"]
    leave, road, arrive = fills[:3]
    assert "toward screen-right" in leave["action_summary"] and "from screen-left" in arrive["action_summary"]
    # cross-chapter: the leave belongs to the old chapter, the arrive to the new one, all between B2 and B3
    assert leave["chapter_id"] == "CH01" and arrive["chapter_id"] == "CH02"
    assert ids.index("B2") < ids.index(leave["beat_id"]) < ids.index(road["beat_id"]) < ids.index(
        arrive["beat_id"]) < ids.index("B3")
    bus = [b for b in fills if b["location"] == "LOC_MARKET"][0]
    assert "in a bus" in bus["action_summary"] and bus["generability"]["level"] == "AMBER"


def test_reverse_trip_mirrors_and_does_not_depend_on_first_seen_order():
    rep = run_director_pass(_trip_beats("LOC_SCHOOL", "LOC_HOME", "LOC_SCHOOL"), _bible(), WIDE_CAP)
    arrives = [b for b in _dp(rep) if _cls(b) == "movement"]
    assert [b["location"] for b in arrives] == ["LOC_HOME", "LOC_SCHOOL"]
    assert "from screen-right, moving right to left" in arrives[0]["action_summary"]
    assert "from screen-left, moving left to right" in arrives[1]["action_summary"]


def test_flag_off_or_no_graph_is_today_behaviour():
    beats = _trip_beats("LOC_HOME", "LOC_SCHOOL", "LOC_MARKET")
    off = run_director_pass(copy.deepcopy(beats), _bible(on=False), WIDE_CAP)
    assert not [b for b in _dp(off) if _cls(b) in ("travel", "movement")]   # cross-chapter: hard cuts today
    no_graph = run_director_pass(copy.deepcopy(beats), _bible(on=True, graph=False), WIDE_CAP)
    assert json.dumps(off, sort_keys=True, default=str) == json.dumps(no_graph, sort_keys=True, default=str)
    string_true = _bible(on=False)
    string_true["world_rules"]["location_graph_v1"] = "true"
    assert json.dumps(run_director_pass(copy.deepcopy(beats), string_true, WIDE_CAP), sort_keys=True,
                      default=str) == json.dumps(off, sort_keys=True, default=str)


def test_unmapped_pair_falls_back_to_legacy_same_scene_movement():
    beats = [_beat(1, "LOC_HOME", "CH01"), _beat(2, "LOC_HOME", "CH01"),
             _beat(3, "LOC_MILL", "CH01"), _beat(4, "LOC_MILL", "CH01")]
    on = run_director_pass(copy.deepcopy(beats), _bible(), WIDE_CAP)
    off = run_director_pass(copy.deepcopy(beats), _bible(on=False), WIDE_CAP)
    assert [b["action_summary"] for b in _dp(on)] == [b["action_summary"] for b in _dp(off)]
    assert any(_cls(b) == "movement" for b in _dp(on))


def test_time_cue_shown_exit_arrival_and_no_shared_character():
    cue = _trip_beats("LOC_HOME", "LOC_SCHOOL")
    cue[2]["action_summary"] = "Three hours later, Anna sits at a desk."
    assert not [b for b in _dp(run_director_pass(cue, _bible(), WIDE_CAP)) if _cls(b) in ("travel", "movement")]

    shown = _trip_beats("LOC_HOME", "LOC_SCHOOL")
    shown[1]["action_summary"] = "Anna leaves the kitchen."
    shown[2]["action_summary"] = "Anna arrives at the school gate."
    fills = [b for b in _dp(run_director_pass(shown, _bible(), WIDE_CAP)) if _cls(b) in ("travel", "movement")]
    assert [b["location"] for b in fills] == ["LOC_ROAD"]       # only the road, the beats show leave and arrive

    other = _trip_beats("LOC_HOME", "LOC_SCHOOL")
    for b in other[2:]:
        b["characters_present"] = ["CHAR_BEN"]
    assert not [b for b in _dp(run_director_pass(other, _bible(), WIDE_CAP)) if _cls(b) in ("travel", "movement")]


def test_trip_fills_are_silent_no_story_event_and_capped():
    beats = _trip_beats("LOC_HOME", "LOC_SCHOOL", "LOC_MARKET", "LOC_HOME")
    rep = run_director_pass(beats, _bible(), WIDE_CAP)
    for b in _dp(rep):
        assert b["dialogue"] is None and b["speaker"] is None and not b.get("narration")
        assert b["director_pass"]["story_event"] is False and b["director_pass"]["new_dialogue"] is False
        if _cls(b) in ("travel", "movement"):
            assert b["characters_present"] == ["CHAR_ANNA"]
    capped = run_director_pass(copy.deepcopy(beats), _bible(), DirectorPassConfig(max_fill_ratio=0.25))
    cap = max(1, int(len(beats) * 0.25))
    assert len(capped["added"]) <= cap
    # an arrive (movement) outranks the leave / road shots of a trip
    assert all(a["class"] != "travel" for a in capped["added"]) or any(
        a["class"] == "movement" for a in capped["added"])


def test_fill_keeps_anchor_time_of_day():
    beats = _trip_beats("LOC_HOME", "LOC_SCHOOL")
    for b in beats:
        b["time_of_day"] = "night"
    rep = run_director_pass(beats, _bible(), WIDE_CAP)
    assert all(b.get("time_of_day") == "night" for b in _dp(rep))


# ------------------------------------------------------------------------------------------------- time of day
def test_beat_time_of_day_from_authored_value_or_scene_token():
    bible = _bible()
    bible["location_graph"]["locations"]["LOC_HOME"]["time_variants"]["late_night"] = ""
    assert lg.beat_time_of_day(bible, {"location": "LOC_HOME", "scene_id": "SC05_PORCH_NIGHT"}) == "night"
    assert lg.beat_time_of_day(bible, {"location": "LOC_HOME", "scene_id": "SC06_LATE_NIGHT"}) == "late_night"
    assert lg.beat_time_of_day(bible, {"location": "LOC_HOME", "scene_id": "SC05_NIGHTMARE"}) is None
    assert lg.beat_time_of_day(bible, {"location": "LOC_SCHOOL", "scene_id": "SC_NIGHT"}) is None
    assert lg.beat_time_of_day(bible, {"location": "LOC_HOME", "time_of_day": "Dusk"}) == "dusk"


def _yard_graph_project(tmp_path, *, variants=True):
    beats = cf.beats()
    for b in beats[8:11]:
        b["time_of_day"] = "night"
    p = cf.make_project(tmp_path / "p", extra_rules={"location_graph_v1": True}, beats_doc=beats)
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    bible["location_graph"] = {"locations": {"LOC_YARD": {"world_pos": [0, 0], **(
        {"time_variants": {"night": "porch bulb only"}} if variants else {})}, "LOC_GYM": {"world_pos": [4, 0]}}}
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return p, bible


def test_compile_passes_time_of_day_and_keys_the_still_by_variant(tmp_path):
    p, _ = _yard_graph_project(tmp_path)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    by = {s["beat_id"]: s for s in manifest["shots"]}
    assert by["B9"]["time_of_day"] == "night" and "__tod_night" in by["B9"]["keyframe_key"]
    assert "time_of_day" not in by["B1"] and "__tod_" not in by["B1"]["keyframe_key"]


def test_variant_without_declared_plate_keeps_master_key_and_warns(tmp_path):
    p, bible = _yard_graph_project(tmp_path, variants=False)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    b9 = next(s for s in manifest["shots"] if s["beat_id"] == "B9")
    assert b9["time_of_day"] == "night" and "__tod_" not in b9["keyframe_key"]
    rows = lg.review([], bible, manifest)
    assert any(code == lg.TIME_VARIANT_MISSING and sid == b9["shot_id"] for code, _, _, sid in rows)


def test_variant_plate_is_planned_from_master_and_picked_with_master_fallback(tmp_path):
    p, bible = _yard_graph_project(tmp_path)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    setups = p / "assets" / "setups"
    plates = {k.kf_id: k for k in KeyframeComposer.plan_missing_location_plates(bible, setups, manifest=manifest)}
    item = plates["LOC_YARD__night_plate"]
    assert [Path(r).name for r in item.reference_images] == ["LOC_YARD__master_plate.png"]
    assert "porch bulb only" in item.prompt and "LOC_GYM__night_plate" not in plates
    # lane_plan keeps it (a used location's plate)
    wanted = lane_plan._wanted_designs(p, {"LOC_YARD__night_plate": {
        "design_target": str(setups / "LOC_YARD__night_plate.png"), "design_kind": "plate"}})
    assert "LOC_YARD__night_plate" in wanted

    b9 = next(s for s in manifest["shots"] if s["beat_id"] == "B9")
    ok = KeyframeComposer._pack_ok
    pick = lambda: ref_pack._location_ref(setups, "LOC_YARD", "master", ok, lg.plate_variant(bible, b9))
    assert pick().path.name == "LOC_YARD__master_plate.png"          # fallback: no night plate drawn yet
    bf._noise_png(setups / "LOC_YARD__night_plate.png", 9)
    assert pick().path.name == "LOC_YARD__night_plate.png"
    refs = ref_pack.select_refs(bible, b9, p / "assets" / "anchors", setups, ok=ok)
    assert any(r.path.name == "LOC_YARD__night_plate.png" for r in refs)
    # ref_pack off: the composer's own plate pick
    assert lg.plate_for(bible, b9, setups, ok).name == "LOC_YARD__night_plate.png"
    day = next(s for s in manifest["shots"] if s["beat_id"] == "B1")
    assert lg.plate_for(bible, day, setups, ok) is None
    flag_off = dict(bible, world_rules={})
    assert lg.plate_for(flag_off, b9, setups, ok) is None


# ------------------------------------------------------------------------------------------------- preprod WARN
def test_preprod_warns_on_unmapped_trip_and_missing_graph_only_with_flag_on():
    beats = [_beat(1, "LOC_HOME", "CH01"), _beat(2, "LOC_MILL", "CH02"), _beat(3, "LOC_SCHOOL", "CH03")]
    found = [f for f in rv.code_checks(beats, _bible()) if f["class"].startswith("LOCATION_")]
    assert [(f["class"], f["severity"], f["beat_id"]) for f in found] == [
        (lg.TRAVEL_NO_EDGE, "WARN", "B2"), (lg.TRAVEL_NO_EDGE, "WARN", "B3")]
    assert not [f for f in rv.code_checks(beats, _bible(on=False)) if f["class"].startswith("LOCATION_")]
    missing = [f["class"] for f in rv.code_checks(beats, _bible(graph=False)) if f["class"].startswith("LOCATION_")]
    assert missing[0] == lg.GRAPH_MISSING and all(f != "HARD" for f in missing)


# ------------------------------------------------------------------------------------------- flag-off goldens
def _with_graph(p: Path, rules=None) -> Path:
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    bible["location_graph"] = {"locations": {"LOC_YARD": {"world_pos": [0, 0], "time_variants": ["night"]},
                                             "LOC_GYM": {"world_pos": [3, 0], "adjacent": ["LOC_YARD"]}}}
    bible["world_rules"].update(rules or {})
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return p


@pytest.mark.parametrize("blocking,golden", [(False, GOLDEN_OFF), (True, GOLDEN_OFF_BLOCKING)])
def test_flag_off_with_a_graph_block_is_byte_identical_to_the_goldens(tmp_path, blocking, golden):
    beats = cf.beats()
    p = _with_graph(cf.make_project(tmp_path / "p", blocking=blocking, beats_doc=beats))
    assert cf.digest(p)[0] == golden


@pytest.mark.parametrize("value", ["true", 1, "yes", False])
def test_only_json_true_turns_the_map_on(tmp_path, value):
    p = _with_graph(cf.make_project(tmp_path / "p"), {"location_graph_v1": value})
    assert cf.digest(p)[0] == GOLDEN_OFF


def test_flag_off_never_calls_the_map_code(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("location_graph code called with the flag off")
    for name in ("parse", "plan_trip", "beat_time_of_day", "spatial_facts", "used_variants", "variant_plate_path"):
        monkeypatch.setattr(lg, name, boom)
    assert cf.digest(_with_graph(cf.make_project(tmp_path / "p")))[0] == GOLDEN_OFF
    beats = _trip_beats("LOC_HOME", "LOC_SCHOOL")
    run_director_pass(beats, _bible(on=False), WIDE_CAP)


def test_core_is_provider_agnostic_stdlib_only_no_file_io():
    import ast
    import sys
    tree = ast.parse(Path(lg.__file__).read_text(encoding="utf-8"))
    mods = {(n.module or "") if isinstance(n, ast.ImportFrom) else a.name
            for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
            for a in (n.names if isinstance(n, ast.Import) else [None])}
    assert all(m.split(".")[0] in sys.stdlib_module_names for m in mods), mods
    calls = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
             for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not calls & {"open", "read_text", "read_bytes", "write_text", "write_bytes", "exists", "is_file", "stat",
                        "mkdir", "unlink"}


# ------------------------------------------------------------------------------------------ codex round-1 fixes
def test_huge_world_pos_warns_instead_of_raising():
    g = lg.parse({"location_graph": {"locations": {"A": {"world_pos": [10 ** 400, 0]}, "B": {"world_pos": [1, 0]}}}})
    assert "A" not in g.positions and any("world_pos" in w for w in g.warnings)


def test_edge_without_positions_keeps_the_legacy_direction_memory():
    bible = _bible()
    bible["location_graph"] = {"edges": [{"from": "LOC_HOME", "to": "LOC_SCHOOL", "mode": "walk"}]}
    rep = run_director_pass(_trip_beats("LOC_HOME", "LOC_SCHOOL", "LOC_HOME"), bible, WIDE_CAP)
    arrives = [b for b in _dp(rep) if _cls(b) == "movement"]
    assert len(arrives) == 2
    assert "moving left to right" in arrives[0]["action_summary"]
    assert "moving right to left" in arrives[1]["action_summary"]


def test_time_variant_plate_beats_a_day_angle_plate(tmp_path):
    ok = KeyframeComposer._pack_ok
    for name, seed in (("LOC_YARD__master_plate.png", 1), ("LOC_YARD__reverse_plate.png", 2)):
        bf._noise_png(tmp_path / name, seed)
    assert ref_pack._location_ref(tmp_path, "LOC_YARD", "reverse", ok, "night").path.name == "LOC_YARD__reverse_plate.png"
    bf._noise_png(tmp_path / "LOC_YARD__night_plate.png", 3)
    assert ref_pack._location_ref(tmp_path, "LOC_YARD", "reverse", ok, "night").path.name == "LOC_YARD__night_plate.png"
    assert ref_pack._location_ref(tmp_path, "LOC_YARD", "reverse", ok, None).path.name == "LOC_YARD__reverse_plate.png"


@pytest.mark.parametrize("variants,light", [(True, "porch bulb only"), (False, "night light")])
def test_night_shot_lighting_follows_its_time_of_day(tmp_path, variants, light):
    p, _ = _yard_graph_project(tmp_path, variants=variants)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    by = {s["beat_id"]: s for s in manifest["shots"]}
    assert by["B9"]["lighting_mood"] == light
    off_p = cf.make_project(tmp_path / "off", beats_doc=cf.beats())
    _, _, off = ScreenplayCompiler.compile_project_dir(off_p)
    assert by["B1"]["lighting_mood"] == next(s for s in off["shots"] if s["beat_id"] == "B1")["lighting_mood"]


def test_blocking_keyframe_uses_the_drawn_night_plate(tmp_path):
    beats = cf.beats()
    for b in beats[8:11]:
        b["time_of_day"] = "night"
    p = cf.make_project(tmp_path / "p", blocking=True, extra_rules={"location_graph_v1": True}, beats_doc=beats)
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    bible["location_graph"] = {"locations": {"LOC_YARD": {"time_variants": {"night": "porch bulb only"}}}}
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    bf._noise_png(p / "assets" / "setups" / "LOC_YARD__night_plate.png", 11)
    _, doc = cf.digest(p)
    night = [k for k in doc["kf"] if "tod_night" in k["id"]]
    assert night, [k["id"] for k in doc["kf"]]
    for k in night:
        assert "LOC_YARD__night_plate.png" in k["refs"], k["refs"]
        assert not [r for r in k["refs"] if r.startswith("LOC_YARD__") and r != "LOC_YARD__night_plate.png"]


# ------------------------------------------------------------------------------------------ codex round-2 fixes
def test_mapped_trip_passes_preprod_without_hard_findings():
    beats = _trip_beats("LOC_HOME", "LOC_SCHOOL", "LOC_MARKET")
    before = {f["class"] for f in rv.code_checks(beats, _bible()) if f["severity"] == "HARD"}
    rep = run_director_pass(copy.deepcopy(beats), _bible(), WIDE_CAP)
    assert any(b["location"] == "LOC_ROAD" for b in _dp(rep))
    after = {f["class"] for f in rv.code_checks(rep["beats"], _bible()) if f["severity"] == "HARD"}
    assert after <= before, after - before


def test_unknown_via_and_huge_minutes_degrade_with_a_warning():
    bible = _bible()
    bible["location_graph"]["edges"][0].update(via="LOC_TYPO", typical_minutes=10 ** 400)
    g = lg.parse(bible)
    edge = g.edge("LOC_HOME", "LOC_SCHOOL")
    assert edge["via"] is None and edge["typical_minutes"] is None
    assert any("LOC_TYPO" in w for w in g.warnings) and any("typical_minutes" in w for w in g.warnings)
    rep = run_director_pass(_trip_beats("LOC_HOME", "LOC_SCHOOL"), bible, WIDE_CAP)
    assert {b["location"] for b in _dp(rep)} <= {"LOC_HOME", "LOC_SCHOOL"}
