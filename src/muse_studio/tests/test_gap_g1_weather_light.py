"""gap_g1_v1 S05 + H24: weather authored per scene / location variant and light source / practicals per variant reach
the still, the video prompt and the variant plate; the inference and the "<time> light" fallback become findings."""

import json

import causal_fixture as cf
from muse_studio.core import blocking
from muse_studio.core import gap_g1 as g1
from muse_studio.core import location_graph as lg
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core import take_chaining as tc
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_wp_mf_preprod_director import _finished, _state

NIGHT = {"light": "cold moonlight", "source": "one bare porch bulb", "practicals": ["porch bulb", "kitchen window"],
         "weather": "thin drizzle, wet ground"}
COMPOSED = "cold moonlight; motivated by one bare porch bulb; practicals: porch bulb, kitchen window"


def _graph(night):
    return {"locations": {"LOC_YARD": {"world_pos": [0, 0], "time_variants": {"night": night}},
                          "LOC_GYM": {"world_pos": [4, 0]}}}


def _bible(night, on=True):
    rules = {"location_graph_v1": True, **({"gap_g1_v1": True} if on else {})}
    bible = cf.bible(extra_rules=rules)
    bible["location_graph"] = _graph(night)
    return bible


def _project(tmp_path, night=NIGHT, on=True, scene_weather=None):
    beats = cf.beats()
    for b in beats[8:11]:
        b["time_of_day"] = "night"
    rules = {"location_graph_v1": True, **({"gap_g1_v1": True} if on else {})}
    p = cf.make_project(tmp_path / "p", extra_rules=rules, beats_doc=beats)
    bible = json.loads((p / "story_bible.json").read_text(encoding="utf-8"))
    bible["location_graph"] = _graph(night)
    if scene_weather:
        bible["scene_weather"] = {blocking.scene_keys(beats, bible)[0]: scene_weather}
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    return p, bible, manifest


# ------------------------------------------------------------------------------------------------------ H24 light
def test_a_variant_object_composes_one_lighting_text_only_with_the_flag():
    assert lg.parse(_bible(NIGHT)).variants["LOC_YARD"]["night"] == COMPOSED
    assert lg.parse(_bible(NIGHT, on=False)).variants["LOC_YARD"]["night"] == ""
    beat = {"location": "LOC_YARD", "time_of_day": "night"}
    assert lg.lighting_for(_bible(NIGHT), beat) == COMPOSED


def test_compiled_prompt_carries_source_and_practicals_instead_of_the_fallback(tmp_path):
    _, _, manifest = _project(tmp_path)
    b9 = next(s for s in manifest["shots"] if s["beat_id"] == "B9")
    assert "motivated by one bare porch bulb" in b9["compiled_prompt"]
    assert "practicals: porch bulb, kitchen window" in b9["compiled_prompt"]


def test_variant_plate_prompt_carries_light_and_weather(tmp_path):
    p, bible, manifest = _project(tmp_path)
    plates = {k.kf_id: k for k in KeyframeComposer.plan_missing_location_plates(
        bible, p / "assets" / "setups", manifest=manifest)}
    prompt = plates["LOC_YARD__night_plate"].prompt
    assert "motivated by one bare porch bulb" in prompt and "Weather: thin drizzle, wet ground." in prompt


def _night_plate(p, bible, manifest):
    plates = {k.kf_id: k for k in KeyframeComposer.plan_missing_location_plates(
        bible, p / "assets" / "setups", manifest=manifest)}
    return plates["LOC_YARD__night_plate"].prompt


def _night_shots(manifest):
    return [s for s in manifest["shots"] if s["location"] == "LOC_YARD" and s.get("time_of_day") == "night"]


def test_the_variant_plate_uses_the_weather_of_its_video_shots(tmp_path):
    beats = cf.beats()
    for b in beats[8:11]:
        b["time_of_day"] = "night"
    keys = blocking.scene_keys(beats, _bible(NIGHT))
    p, bible, manifest = _project(tmp_path)
    bible["scene_weather"] = {k: "dry heat, dust" for k in keys[8:11]}
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(p)
    assert _night_shots(manifest)
    assert all("dry heat, dust" in s["continuity"]["sentence"] for s in _night_shots(manifest))
    prompt = _night_plate(p, bible, manifest)
    assert "Weather: dry heat, dust." in prompt and "drizzle" not in prompt


def test_the_plate_names_no_weather_when_its_shots_disagree(tmp_path):
    p, bible, manifest = _project(tmp_path)
    shots = _night_shots(manifest)
    assert len(shots) > 1
    shots[0]["authored_weather"] = "fog"
    assert "Weather:" not in _night_plate(p, bible, manifest)


def test_the_shot_weather_stamp_follows_the_video_precedence():
    bible = _bible(NIGHT)
    shot = {"location": "LOC_YARD", "time_of_day": "night"}
    for extra, want in (({}, NIGHT["weather"]), ({"continuity": {"weather": "fog"}}, "fog"),
                        ({"continuity": {"weather": False}}, "")):
        got = dict(shot)
        g1.stamp_weather(got, bible, {"beat_id": "B9", **extra}, {})
        assert got["authored_weather"] == want
    got = dict(shot)
    g1.stamp_weather(got, bible, {"beat_id": "B9"}, {"B9": "dry heat"})
    assert got["authored_weather"] == "dry heat"


def test_a_bridge_keeps_the_time_of_day_of_its_scene(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    beats[3]["time_of_day"] = "night"
    nb, nbeats, _, errs = pd.apply_ops(bible, beats, [
        {"op": "insert_bridge", "after": beats[3]["beat_id"], "why": "the reaction",
         "fields": {"action_summary": "Bryce doubles over.", "opening_state": "Andre steadies himself.",
                    "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"]}}], segs, open_keys={})
    assert errs == []
    ids = [b["beat_id"] for b in nbeats]
    assert nbeats[ids.index(beats[3]["beat_id"]) + 1]["time_of_day"] == "night"


def test_a_variant_without_source_or_practicals_is_a_finding():
    beats = [{"beat_id": "B1", "location": "LOC_YARD", "time_of_day": "night"},
             {"beat_id": "B2", "location": "LOC_YARD", "time_of_day": "night"}]
    rows = [r for r in lg.review(beats, _bible("porch bulb only")) if r[0] == g1.LIGHT_SOURCE_MISSING]
    assert [r[1] for r in rows] == ["B1"]     # once per location variant
    for bible in (_bible(NIGHT), _bible("porch bulb only", on=False)):
        assert not [r for r in lg.review(beats, bible) if r[0] == g1.LIGHT_SOURCE_MISSING]


def test_the_location_graph_op_accepts_the_object_form(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    block = {"locations": {"LOC_RING": {"time_variants": {"night": NIGHT}}}, "edges": []}
    nb, _, _, errs = pd.apply_ops(bible, beats, [{"op": "location_graph", "location_graph": block}], segs,
                                  open_keys={})
    assert errs == [] and nb["location_graph"] == block


# ------------------------------------------------------------------------------------------------------ S05 weather
def _shot(**kw):
    return {"shot_id": "S1", "order": 1, "beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD",
            "time_of_day": "night", "characters_present": ["CHAR_ANDRE"],
            "action_summary": "Andre stands in the pouring rain.", **kw}


def _weather(bible, beat_extra=None):
    beat = {**cf.beats()[0], **(beat_extra or {})}
    return tc.continuity_states(bible, [beat], [_shot()])["S1"]["weather"]


def test_weather_precedence_continuity_then_scene_then_variant_then_inference():
    bible = _bible(NIGHT)
    key = blocking.scene_keys([cf.beats()[0]], bible)[0]
    assert _weather(bible) == "thin drizzle, wet ground"                       # variant beats the keyword "rain"
    bible["scene_weather"] = {key: "dry heat, dust"}
    assert _weather(bible) == "dry heat, dust"
    assert _weather(bible, {"continuity": {"weather": "fog"}}) == "fog"
    inferred = _weather(_bible("porch bulb only"))
    assert inferred and "rain" in inferred


def test_authored_weather_is_ignored_with_the_flag_off():
    bible = _bible(NIGHT, on=False)
    bible["scene_weather"] = {blocking.scene_keys([cf.beats()[0]], bible)[0]: "dry heat, dust"}
    plain = _bible("porch bulb only", on=False)
    assert _weather(bible) == _weather(plain)


def test_still_and_video_continuity_sentence_carry_the_scene_weather(tmp_path):
    _, _, manifest = _project(tmp_path, night="porch bulb only", scene_weather="dry heat, dust in the air")
    shot = next(s for s in manifest["shots"] if s["beat_id"] == "B1")
    sentence = shot["continuity"]["sentence"]
    assert "dry heat, dust in the air" in sentence and sentence in shot["compiled_prompt"]


def test_outdoor_scene_without_weather_is_a_finding_the_op_clears(tmp_path):
    bible = _bible("porch bulb only")
    beats = cf.beats()
    rows = [f for f in rv._g1_rows(bible, beats) if f["class"] == g1.WEATHER_UNAUTHORED]
    assert rows and {f["severity"] for f in rows} == {"WARN"}
    ops = [{"op": "scene_weather", "scene_id": f["fact_ref"], "weather": "overcast, still air"} for f in rows]
    nb = json.loads(json.dumps(bible))
    for op in ops:
        assert g1.apply_op(nb, beats, op, True) is None
    assert not [f for f in rv._g1_rows(nb, beats) if f["class"] == g1.WEATHER_UNAUTHORED]
    assert g1.apply_op(nb, beats, {"op": "scene_weather", "scene_id": "NOPE", "weather": "x"}, True)
    assert g1.apply_op(nb, beats, {**ops[0], "weather": " "}, True)
