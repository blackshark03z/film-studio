"""gap_g1_v1 absent / false = byte-identical: a project that carries every G1 authoring field gives the same compile,
KF plan, plate plan, review rows and preprod task files as the same project without that data."""

import copy
import json

import pytest

import blocking_fixture as bf
import causal_fixture as cf
from muse_studio.core import blocking
from muse_studio.core import gap_g1 as g1
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_wp_mf_preprod_director import _finished, _prepared, _state

RULES = {"location_graph_v1": True, "persona_v1": True, "causal_state_v1": True, "character_state_v1": True}


def _beats():
    beats = cf.beats()
    for b in beats[8:11]:
        b["time_of_day"] = "night"
    beats[1]["action_summary"] = "Bryce punches Andre in the jaw, then Andre kicks him in the ribs."
    return beats


def _bible(flag, data):
    rules = {**RULES, **({} if flag is None else {"gap_g1_v1": flag})}
    bible = cf.bible(causal=True, extra_rules=rules)
    night = {"light": "moonlight", "source": "porch bulb", "practicals": ["lamp"], "weather": "drizzle"}
    # off the flag a dict variant reads as an empty text, so that is the "data stripped" form of it
    bible["location_graph"] = {"locations": {"LOC_YARD": {"world_pos": [0, 0],
                                                          "time_variants": {"night": night if data else ""}},
                                             "LOC_GYM": {"world_pos": [4, 0]}}}
    andre = next(c for c in bible["characters"] if c["id"] == "CHAR_ANDRE")
    andre["emotion_line"] = "anger: goes still"
    andre["character_state"] = {"B1": {"injury": "cut lip", **({"emotion_out": "anger"} if data else {})}}
    truck = {"id": "PROP_TRUCK", "name": "farm truck", "description": "a truck", "keywords": ["truck"],
             "state_tracking": {}}
    if data:
        truck.update({"kind": "vehicle", "look": "a red pickup", "state": "parked"})
        bible["motifs"] = [{"motif": "towel", "plant": "on the rope"}]
        bible["scene_weather"] = {blocking.scene_keys(_beats(), bible)[0]: "dry heat"}
    bible["props_ledger"].append(truck)
    return bible


def _digest(root, bible):
    p = cf.make_project(root, beats_doc=_beats())
    (p / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    return bf.digest(p)[1]


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_compile_and_plans_are_identical_without_the_flag(tmp_path, flag):
    with_data = _digest(tmp_path / "a", _bible(flag, True))
    stripped = _digest(tmp_path / "b", _bible(flag, False))
    norm = lambda doc, root: json.dumps(doc, sort_keys=True, default=str).replace(
        json.dumps(str(root))[1:-1], "<P>").replace(str(root).replace("\\", "/"), "<P>")
    assert norm(with_data["manifest"]["shots"], tmp_path / "a") == norm(stripped["manifest"]["shots"], tmp_path / "b")
    assert norm(with_data["kf"], tmp_path / "a") == norm(stripped["kf"], tmp_path / "b")
    assert norm(with_data["plates"], tmp_path / "a") == norm(stripped["plates"], tmp_path / "b")


def test_the_flag_on_does_change_the_compile(tmp_path):
    on = _digest(tmp_path / "a", _bible(True, True))
    stripped = _digest(tmp_path / "b", _bible(True, False))
    assert [s["compiled_prompt"] for s in on["manifest"]["shots"]] != \
        [s["compiled_prompt"] for s in stripped["manifest"]["shots"]]


def test_review_rows_and_checks_version_are_unchanged_without_the_flag():
    with_data, stripped = _bible(False, True), _bible(False, False)
    assert rv.code_checks(_beats(), with_data) == rv.code_checks(_beats(), stripped)
    assert rv._g1_rows(with_data, _beats()) == []
    assert rv._checks_version(with_data) == rv._checks_version(stripped)
    assert not [f for f in rv.code_checks(_beats(), with_data) if f["class"] in g1.CODES]


def test_g1_ops_are_unknown_and_a_replay_ignores_them_without_the_flag(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["motifs"] = [{"motif": "towel", "plant": "on the rope"}]
    ops = [{"op": "motif", "index": 0, "payoff": "in the dirt"},
           {"op": "scene_weather", "scene_id": "S1", "weather": "rain"},
           {"op": "add_prop", "id": "PROP_DOG", "name": "dog", "kind": "animal", "look": "brown", "state": "alert",
            "keywords": ["dog"]}]
    for op in ops:
        _, _, _, errs = pd.apply_ops(bible, beats, [op], segs, open_keys={})
        assert errs and "op must be one of" in errs[0] and op["op"] not in errs[0].split("one of")[1]
    kept = copy.deepcopy(bible)
    nb, _, _, errs = pd.apply_ops(bible, beats, ops, segs)     # replay of patches accepted while the flag was on
    assert errs == [] and nb == kept
    _, _, _, errs = pd.apply_ops(bible, beats, [{"op": "prop", "prop_id": "PROP_TOWEL", "kind": "vehicle"}], segs,
                                 open_keys={})
    assert errs and "prop needs locations and/or holder_tracking" in errs[0]


def test_preprod_task_files_are_unchanged_by_a_false_flag(tmp_path):
    def files(root, rules):
        proj = root / "proj"
        proj.mkdir(parents=True)
        (proj / "story_bible.json").write_text(json.dumps({"world_rules": rules}), encoding="utf-8")
        P, _, _ = _prepared(root)
        text = (P / "preprod" / "tasks" / "bible_task.md").read_text(encoding="utf-8")
        for spelled in (str(root.resolve()), root.resolve().as_posix(), str(root), root.as_posix()):
            text = text.replace(spelled, "<R>")
        return text

    off = files(tmp_path / "a", {"gap_g1_v1": False})
    plain = files(tmp_path / "b", {})
    on = files(tmp_path / "c", {"gap_g1_v1": True})
    assert off == plain and "gap_g1_v1" not in plain
    assert "gap_g1_v1" in on
    assert pp.bible_schema() == pp.bible_schema(g1=False)
