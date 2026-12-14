"""S2 small craft gaps. Offline fixtures only; flag-off bytes compared to the immutable work-package base."""
import copy
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from muse_studio.core import causal_state as cs, director_pass as dp, director_wiring as dw, persona, preprod as pp
from muse_studio.core import preprod_director as pd, preprod_review as pr
from muse_studio.core.master_assembler import MasterAssembler as MA
from muse_studio.core.screenplay_compiler import ScreenplayCompiler as SC
from studio_face import take_drift as td
from muse_studio.cli import _take_drift_key
from muse_studio.tests.test_preprod_fast import _prepared, _fake_answers, _good_beats, _bible
from muse_studio.tests.test_wp_c_r_i_compiler import _bible as film_bible, _line

BASE = "7f6b655c4ce4ee32eeafc7282de3a4a13d83ffac"
ROOT = Path(__file__).resolve().parents[3]
ON = {"world_rules": {"craft_s2_v1": True}}
OFF = [None, False, "true", 1, "false"]


@pytest.fixture(scope="module")
def legacy():
    """Load pinned, unedited functions with their package-relative imports; never modifies Git state."""
    modules = {}
    for name in ("preprod", "persona", "screenplay_compiler", "director_pass", "director_wiring",
                 "preprod_director", "preprod_review", "master_assembler", "take_drift", "cli"):
        package = "studio_face" if name == "take_drift" else "muse_studio" if name == "cli" else "muse_studio.core"
        path = "src/" + package.replace(".", "/") + "/" + name + ".py"
        source = subprocess.run(["git", "show", f"{BASE}:{path}"], cwd=ROOT,
                                capture_output=True, check=True).stdout.decode("utf-8")
        mod = types.ModuleType(f"{package}._s2_baseline_{name}")
        mod.__package__, mod.__file__ = package, str(ROOT / path)
        sys.modules[mod.__name__] = mod
        exec(compile(source, mod.__file__, "exec"), mod.__dict__)
        modules[name] = mod
    yield modules
    for mod in modules.values():
        sys.modules.pop(mod.__name__, None)


def blob(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")


def bible(flag=None, **rules):
    b = film_bible(**rules)
    if flag is not None:
        b["world_rules"]["craft_s2_v1"] = flag
    b["characters"][0]["emotion_line"] = "anger: jaw tight | fear: fingers tremble"
    return b


def compile_(b, beats, cls=SC, **kw):
    return cls.compile_shots(b, copy.deepcopy(beats), strict_bible=False, **kw)


def samples(rungs):
    planned = td.planned_rung({"framing": "Medium Shot"})
    scale = td._centre(planned + rungs) / td._centre(planned)
    return [{"t": i * .5, "scale": scale, "p50": 55, "dark": .3} for i in range(6)]


@pytest.mark.parametrize("flag", OFF)
def test_flag_off_compiler_director_persona_and_drift_bytes(legacy, flag):
    b = bible(flag, persona_v1=True, scene_turn_v1=True)
    beats = [_line(beat_id="B1", present=("CHAR_ANDRE",), framing="Medium Shot", emotion="fear"),
             _line(beat_id="B2", present=("CHAR_ANDRE",), framing="Medium Close-up", scene_turn=True),
             _line(beat_id="B3", dialogue="", action_summary="Andre opens the door and drops the cup.")]
    expected = compile_(b, beats, legacy["screenplay_compiler"].ScreenplayCompiler)
    # G07 carries scene membership and the authored turn independently of S2.
    for shot, beat in zip(expected["shots"], beats, strict=True):
        assert shot["beat_id"] == beat["beat_id"]
        shot["scene_id"] = beat["scene_id"]
        if "scene_turn" in beat:
            shot["scene_turn"] = beat["scene_turn"]
    assert blob(compile_(b, beats)) == blob(expected)
    for method in ("validate", "run_director_pass"):
        assert blob(getattr(dp, method)(copy.deepcopy(beats), b)) == blob(
            getattr(legacy["director_pass"], method)(copy.deepcopy(beats), b))
    assert dw.inputs_sha256(b) == legacy["director_wiring"].inputs_sha256(b)
    char = b["characters"][0]
    assert blob(persona.emotion_behaviour(char, "anger then fear")) == blob(
        legacy["persona"].emotion_behaviour(char, "anger then fear"))
    shot = {"framing": "Medium Shot", "world_rules": b["world_rules"]}
    assert blob(td.judge(shot, samples(-1.5), (0, 3), None)) == blob(
        legacy["take_drift"].judge(shot, samples(-1.5), (0, 3), None))
    b["world_rules"]["take_drift_gate_v1"] = True
    assert _take_drift_key(b) == legacy["cli"]._take_drift_key(b)


@pytest.mark.parametrize("flag", OFF)
def test_flag_off_preprod_schema_prompt_validation_merge_bytes(legacy, tmp_path, flag):
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    if flag is not None:
        (P / "story_bible.json").write_text(json.dumps({"world_rules": {"craft_s2_v1": flag}}), encoding="utf-8")
    old = legacy["preprod"]
    ch = man["chunks"][0]
    by = {s["id"]: s for s in segs}
    raw = _good_beats(segs)(ch)
    b = _bible()
    if flag is not None:
        b["world_rules"]["craft_s2_v1"] = flag
    assert blob(pp.bible_schema()) == blob(old.bible_schema())
    assert blob(pp.chunk_schema()) == blob(old.chunk_schema())
    assert blob(pp.validate_chunk({"beats": raw}, ch, by, b)) == blob(old.validate_chunk({"beats": raw}, ch, by, b))
    assert blob(pp.validate_bible(b, [])) == blob(old.validate_bible(b, []))
    assert blob(pp.merge_answers(P, copy.deepcopy(man), segs)) == blob(old.merge_answers(P, copy.deepcopy(man), segs))
    for mod in (old, pp):
        mod._materialize(P, P / "preprod", segs, man["chapters"], 120, "Test Farmer")
        files = {str(p.relative_to(P)): p.read_bytes() for folder in ("tasks", "schemas")
                 for p in (P / "preprod" / folder).iterdir() if p.is_file()}
        if mod is old:
            before = files
        else:
            assert files == before


@pytest.mark.parametrize("flag", OFF)
def test_flag_off_prop_patch_review_and_director_prompt_bytes(legacy, tmp_path, flag):
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    b, beats, _ = pp.merge_answers(P, man, segs)
    if flag is not None:
        b["world_rules"]["craft_s2_v1"] = flag
    ops = [{"op": "prop", "prop_id": "PROP_TOWEL", "locations": ["LOC_RING"], "description": "huge white towel"}]
    assert blob(pd.apply_ops(b, beats, ops, segs)) == blob(legacy["preprod_director"].apply_ops(b, beats, ops, segs))
    assert blob(pr.code_checks(beats, b)) == blob(legacy["preprod_review"].code_checks(beats, b))
    (P / "story_bible.json").write_text(json.dumps(b), encoding="utf-8")
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    before = legacy["preprod_director"].write_director_task(P, 1, []).read_bytes()
    # WP P: the default round cap is 1 and the rules name the answer-time gates and the caption split (rewrapped);
    # craft_s2 off changes nothing else
    now = pd.write_director_task(P, 1, [], max_rounds=3).read_bytes().decode("utf-8")
    now = re.sub(r"- Your answer is checked on the beats it leaves.*?Code never rewrites a beat you wrote\.\r?\n", "",
                 now, flags=re.S)
    now = re.sub(r" Each fact counts wherever it is\s+carried:.*?never drop one\.", "", now, flags=re.S)
    now = re.sub(r"Answer from this task alone\..*?every error to fix\.\s*", "", now, flags=re.S)   # round 3
    now = re.sub(r"## Field values \(anything else is rejected\).*?When the file is written, reply with one line\.\s*",
                 "", now, flags=re.S)   # round 4: enum spec + patch-only block
    assert " ".join(now.split()) == " ".join(before.decode("utf-8").split())


def test_f02_treatment_requires_close_size_and_warns_separate_runs(tmp_path):
    from muse_studio.core import causal_state
    from unittest.mock import patch
    beats = [_line(beat_id=f"B{i}", framing=f) for i, f in enumerate(
        ("Wide Shot", "Close-up", "Medium Shot", "Extreme Close-up"), 1)]
    with patch.object(causal_state, "read_treatment", return_value={"climax": ["CH01"]}), \
         patch.object(causal_state, "in_windows", return_value=True):
        off = compile_(bible(treatment_v1=True), beats)
        on = compile_(bible(True, treatment_v1=True), beats)
    assert all(s["is_climax_closeup"] for s in off["shots"])
    assert [s["is_climax_closeup"] for s in on["shots"]] == [False, True, False, True]
    assert any("CLIMAX_CLOSE_RUNS" in w for w in on["coverage_warnings"])


def authored_project(tmp_path):
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    (P / "story_bible.json").write_text(json.dumps(ON), encoding="utf-8")
    return P, man, segs


def test_s01_scene_turn_authored_preserved_and_one_per_merged_scene(tmp_path):
    P, man, segs = authored_project(tmp_path)
    for ch in man["chunks"]:
        path = P / "preprod" / "answers" / f"{ch['chunk_id']}.json"
        ans = json.loads(path.read_text(encoding="utf-8"))
        for i, b in enumerate(ans["beats"]):
            b["scene_turn"] = i == 2
        path.write_text(json.dumps(ans), encoding="utf-8")
    b, beats, _ = pp.merge_answers(P, man, segs)
    assert sum(x.get("scene_turn") is True for x in beats) == 1
    assert dp.scene_turn_enabled(b)
    assert next(iter(dp.scene_turns(beats).values()))["source"] == "authored"
    assert not [f for f in dp.validate(beats, b) if f["code"] == "SCENE_TURN_COUNT"]
    for count in (0, 2):
        bad = [dict(x, scene_turn=i < count) for i, x in enumerate(beats)]
        assert any(f["code"] == "SCENE_TURN_COUNT" and f["severity"] == "WARN" for f in dp.validate(bad, b))
        assert any(f["class"] == "SCENE_TURN_COUNT" and f["severity"] == "WARN" for f in pr.code_checks(bad, b))
    assert dw.inputs_sha256(b) != dw.inputs_sha256({**b, "world_rules": {}})
    schema = pp.chunk_schema(craft_s2=True)["properties"]["beats"]["items"]
    assert schema["properties"]["scene_turn"] == {"type": "boolean"}
    assert "scene_turn" not in schema["required"]


def test_h16_performance_schema_validation_merge_and_prompt(tmp_path):
    P, man, segs = authored_project(tmp_path)
    ch = man["chunks"][0]
    path = P / "preprod" / "answers" / f"{ch['chunk_id']}.json"
    ans = json.loads(path.read_text(encoding="utf-8"))
    for b in ans["beats"]:
        b["performance"] = "He slowly curls his fingers."
    path.write_text(json.dumps(ans), encoding="utf-8")
    b, beats, _ = pp.merge_answers(P, man, segs)
    assert all(x["performance"] == "He slowly curls his fingers." for x in beats)
    assert "Performance: He slowly curls his fingers." in compile_(b, beats)["shots"][0]["compiled_prompt"]
    ans["beats"][0]["performance"] = []
    errors, _ = pp.validate_chunk(ans, ch, {s["id"]: s for s in segs}, {**_bible(), **ON})
    assert any("performance must be" in e for e in errors)
    cp = pp.chunk_schema(craft_s2=True)["properties"]["beats"]["items"]
    assert "performance" in cp["properties"] and "performance" not in cp["required"]
    pp._materialize(P, P / "preprod", segs, man["chapters"], 120, "Test")
    assert "observable `performance`" in (P / "preprod" / "tasks" / f"{ch['chunk_id']}_task.md").read_text(encoding="utf-8")


def test_h22_trim_tracks_action_steps_with_existing_bounds():
    acts = ["Andre waits.", "Andre opens the door and drops the cup.",
            "Andre opens the door, drops the cup and spills the water."]
    beats = [_line(beat_id=f"B{i}", dialogue="", framing="Medium Shot", action_summary=a,
                   duration_s=10, target_trim_duration_s=9.5) for i, a in enumerate(acts, 1)]
    on = compile_(bible(True), beats, request_10s=True)["shots"]
    assert [s["target_trim_duration_s"] for s in on] == [3.5, 5.5, 7.5]
    short = compile_(bible(True), [dict(beats[-1], framing="Close-up")], request_10s=True)["shots"][0]
    assert short["target_trim_duration_s"] == 4.5
    many = dict(beats[-1], action_summary="Andre drops the cup. " * 10)
    assert compile_(bible(True), [many], request_10s=True)["shots"][0]["target_trim_duration_s"] == 9.5


def test_p04_explicit_emotion_beats_tone_matching_and_is_optional(tmp_path):
    beat = _line(emotion="fear", subtext="anger", present=("CHAR_ANDRE",))
    on = compile_(bible(True), [beat])["shots"][0]["compiled_prompt"]
    assert "fingers tremble" in on and "jaw tight" not in on
    explicit = compile_(bible(True), [dict(beat, performance="He goes still.")])["shots"][0]["compiled_prompt"]
    assert "He goes still" in explicit and "fingers tremble" not in explicit
    missing = compile_(bible(True), [dict(beat, emotion="unknown")])["shots"][0]["compiled_prompt"]
    assert "jaw tight" not in missing and "fingers tremble" not in missing
    P, man, segs = authored_project(tmp_path)
    ch = man["chunks"][0]
    ans = json.loads((P / "preprod" / "answers" / f"{ch['chunk_id']}.json").read_text(encoding="utf-8"))
    ans["beats"][0]["emotion"] = "unknown"
    _, warnings = pp.validate_chunk(ans, ch, {s["id"]: s for s in segs}, {**_bible(), **ON})
    assert any("EMOTION_UNKNOWN" in w for w in warnings)


def test_w02_prop_description_patch_requires_scale_and_review_warns(tmp_path):
    P, man, segs = authored_project(tmp_path)
    b, beats, _ = pp.merge_answers(P, man, segs)
    assert any(f["class"] == "PROP_NO_SIZE_WORD" and f["severity"] == "WARN" for f in pr.code_checks(beats, b))
    op = {"op": "prop", "prop_id": "PROP_TOWEL", "description": "A small white towel, 20 cm wide."}
    nb, _, _, errs = pd.apply_ops(b, beats, [op], segs)
    assert not errs and nb["props_ledger"][0]["description"] == op["description"]
    assert not [f for f in pr.code_checks(beats, nb) if f["class"] == "PROP_NO_SIZE_WORD"]
    for bad in ("white towel", "", 1, None):
        assert pd.apply_ops(b, beats, [{**op, "description": bad}], segs)[-1]


def test_c02_warns_adjacent_sizes_same_setup_and_skips_angle_scene_insert():
    a = _line(present=("CHAR_ANDRE",), framing="Medium Shot")
    b = dict(a, beat_id="B2", framing="Medium Close-up")
    assert not dp._check_jump_cuts([a, b])
    assert dp._check_jump_cuts([a, b], True)[0]["severity"] == "WARN"
    for change in ({"framing": "Close-up"}, {"camera_angle": "low"}, {"scene_id": "S2"},
                   {"characters_present": ["CHAR_BRYCE"]}, {"framing": "Insert Shot"}):
        assert not dp._check_jump_cuts([a, {**b, **change}], True)


def test_c16_supers_only_on_visible_humans_and_later_face_remains_eligible():
    char = {"id": "CHAR_ANDRE", "name": "Andre", "kind": "human"}
    shot = {"primary_character_id": char["id"], "characters_present": [char["id"]], "framing": "Medium Shot"}
    assert MA.character_tag_allowed(shot, char, ON)
    for change in ({"framing": "Insert Shot"}, {"lead_face_required": False}, {"characters_present": []},
                   {"blocking": {"in_frame": []}}, {"shot_role": "insert"}):
        assert not MA.character_tag_allowed({**shot, **change}, char, ON)
    for kind in ("animal", "extra"):
        assert not MA.character_tag_allowed(shot, {**char, "kind": kind}, ON)
    assert MA.character_tag_allowed(shot, char, ON)   # rejected inserts never consume the first-appearance slot


def test_dg_warn_band_keeps_fail_span_and_untracked_rules():
    current_bible = {"world_rules": {"craft_s2_v1": True, "take_drift_gate_v1": True}}
    shot = {"framing": "Medium Shot", "take_drift_gate": _take_drift_key(current_bible)}
    for rungs, status in ((-.9, "PASS"), (-1., "WARN"), (1., "WARN"), (1.5, "WARN"),
                          (-1.99, "WARN"), (-2., "FAIL"), (2., "FAIL")):
        result = td.judge(shot, samples(rungs), (0, 3), None)
        # the WARN band is advisory: the verdict stays PASS and the advisory rides in ``warnings``
        assert result["status"] == ("PASS" if status == "WARN" else status)
        assert bool(result["reasons"]) == (status == "FAIL")
        assert bool(result.get("warnings")) == (status == "WARN")
        if status == "WARN":
            assert not td.defect_text(result) and td.pipeline_text(result) and not result["pipeline"]
    lost = samples(-1.5)
    lost[-1]["lost"] = True
    assert td.judge(shot, lost, (0, 3), None)["status"] == "NOT_JUDGED"
    assert td.SIZE_STEPS == 2.0
    current_bible["world_rules"]["craft_s2_v1"] = False
    shot["take_drift_gate"] = _take_drift_key(current_bible)
    assert td.judge(shot, samples(-1.5), (0, 3), None)["status"] == "PASS"


@pytest.mark.parametrize("flag", OFF)
def test_flag_off_master_tag_png_bytes_match_legacy(legacy, monkeypatch, tmp_path, flag):
    """Run the real assembly prefix through tag generation; stop before encoding the synthetic stand-in clip."""
    clip = tmp_path / "fake.mp4"
    clip.write_bytes(b"offline stand-in; probes are injected")
    char = {"id": "CHAR_CAT", "name": "Cat", "kind": "animal"}
    shot = {"shot_id": "S1", "primary_character_id": char["id"], "framing": "Insert Shot"}
    b = {"film_title": "A Quiet Day", "characters": [char], "world_rules": {}}
    if flag is not None:
        b["world_rules"]["craft_s2_v1"] = flag

    class TagRendered(Exception):
        pass

    outputs = []
    for cls in (legacy["master_assembler"].MasterAssembler, MA):
        monkeypatch.setattr(cls, "_measure_clip_color_stats", staticmethod(lambda _: (80, 80, 80, 80)))
        monkeypatch.setattr(cls, "_probe_duration", staticmethod(lambda _: 4.0))
        monkeypatch.setattr(cls, "_probe_has_audio", staticmethod(lambda _: False))
        render = cls.create_character_tag_png

        def capture(name, role, out):
            render(name, role, out)
            outputs.append(out.read_bytes())
            raise TagRendered

        monkeypatch.setattr(cls, "create_character_tag_png", staticmethod(capture))
        with pytest.raises(TagRendered):
            cls.assemble_project({"shots": [shot]}, {"S1": clip}, tmp_path / "master.mp4", story_bible=b,
                                 enable_film_grain=False)
    assert len(outputs) == 2 and outputs[0] == outputs[1]


@pytest.mark.parametrize("rungs", [0.0, 1.5])
def test_craft_take_drift_result_is_accepted_by_the_assemble_hold(rungs):
    """Codex r1 High: a craft_s2_v1 result (craft version, advisory band) must not hold the take at assemble."""
    from muse_studio.core import take_review as tr
    bible = {"world_rules": {"craft_s2_v1": True, "take_drift_gate_v1": True}}
    shot = {"framing": "Medium Shot", "take_drift_gate": _take_drift_key(bible)}
    drift = td.judge(shot, samples(rungs), (0, 3), None)
    assert drift["version"] == td.CRAFT_VERSION and drift["status"] == "PASS"
    record = {"metrics": {"take_drift": drift, "trim_window": {"trim_in_s": 0.0, "trim_out_s": 3.0}}}
    assert tr.hold_reason(record) == ""


def test_director_patch_may_set_craft_fields_only_with_the_flag_on(tmp_path):
    """Codex r1 Medium: the director must be able to fix SCENE_TURN_COUNT; the whitelist stays legacy with the flag off."""
    P, man, segs = authored_project(tmp_path)
    b, beats, _ = pp.merge_answers(P, man, segs)
    assert b["world_rules"].get("craft_s2_v1") is True
    bid = beats[0]["beat_id"]
    fields = {"scene_turn": True, "performance": "He sets the towel down and looks away.", "emotion": "anger"}
    _, nbeats, _, errs = pd.apply_ops(b, beats, [{"op": "set", "beat_id": bid, "fields": fields}], segs)
    assert not errs, errs
    assert {k: nbeats[0][k] for k in fields} == fields
    assert set(pd.CRAFT_FIELDS) <= set(pd.patch_fields(b))
    assert pd.apply_ops(b, beats, [{"op": "set", "beat_id": bid, "fields": {"scene_turn": "yes"}}], segs)[-1]
    off = copy.deepcopy(b)
    off["world_rules"]["craft_s2_v1"] = False
    assert pd.patch_fields(off) == pd.BEAT_FIELDS
    for k, v in fields.items():
        errs = pd.apply_ops(off, beats, [{"op": "set", "beat_id": bid, "fields": {k: v}}], segs)[-1]
        assert errs and "not allowed" in " ".join(errs), (k, errs)


def test_prop_notes_end_each_sentence_once():
    ledger = [{"id": "PROP_TRUCK", "name": "truck", "keywords": ["truck"],
               "description": "Old faded pickup truck Andre drives to the gym and back."}]
    # flag off: the legacy bytes, double period included (compiled prompts and their hashes must not move)
    off, _ = SC._match_props("C1", "Andre climbs into the truck.", ledger)
    assert off == "Prop detail: Old faded pickup truck Andre drives to the gym and back.."
    on, _ = SC._match_props("C1", "Andre climbs into the truck.", ledger, craft_s2=True)
    assert on == "Prop detail: Old faded pickup truck Andre drives to the gym and back."
    ledger[0]["description"] = "Old faded pickup truck"
    for flag in (False, True):
        assert SC._match_props("C1", "the truck", ledger, craft_s2=flag)[0] == "Prop detail: Old faded pickup truck."
    for text in ("done.", "done!", "done?", "done…"):
        assert cs.end_sentence(text, True) == text and cs.end_sentence(text) == text + "."
    assert cs.end_sentence("done ", True) == "done." and cs.end_sentence("done ") == "done ."


def test_video_state_note_double_period_follows_the_flag():
    bible = {"props_ledger": [{"id": "PROP_BAG", "name": "bag", "description": "A heavy bag."}], "world_rules": {}}
    state = {"state_in": {}, "state_out": {"PROP_BAG": "dropped on the straw."}}
    assert cs.video_state_note("PROP_BAG", state, bible) ==         "Prop continuity (A heavy bag.): by the end of the shot: dropped on the straw.."
    bible["world_rules"]["craft_s2_v1"] = True
    assert cs.video_state_note("PROP_BAG", state, bible) ==         "Prop continuity (A heavy bag.): by the end of the shot: dropped on the straw."
    assert cs.video_state_note("PROP_BAG", {}, bible) == "Prop detail: A heavy bag."
