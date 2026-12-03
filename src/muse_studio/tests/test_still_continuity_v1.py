"""WP-C still_continuity_v1 (default OFF): prevention clause in the keyframe prompt, the model-first row judge, its
verdict file and the video-spec backstop. Fakes only: the Codex runner is a scripted function, images are noise PNGs."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import ref_pack_fixture as rf
from muse_studio.core import lane_plan as LP
from muse_studio.core import still_continuity as SC
from muse_studio.core.keyframe_composer import KeyframeComposer as KC

ON = {"still_continuity_v1": True}


# ---- prevention: the keyframe prompt --------------------------------------------------------------------------------
def _plan(tmp_path: Path, rules: Dict[str, Any], extra: Optional[Dict[str, Dict[str, Any]]] = None):
    proj = rf.make_project(tmp_path, rules=rules)
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    m = copy.deepcopy(rf.manifest())
    for shot in m["shots"]:
        shot.update((extra or {}).get(shot["shot_id"], {}))
    return {i.kf_id: i.prompt for i in KC.plan_missing_scene_keyframes(bible, m, proj)}


NIGHT = {"S1": {"opening_state": "Night. Andre stands on the blue mat, the white towel on his right shoulder."},
         "S2": {"opening_state": "Bryce stands by the metal trunk, eyes on Andre."}}


@pytest.mark.parametrize("value", [False, "true", 1, None])
def test_flag_off_or_not_json_true_leaves_every_keyframe_prompt_byte_identical(tmp_path, value):
    base = _plan(tmp_path / "base", {}, NIGHT)
    other = _plan(tmp_path / "other", {} if value is None else {"still_continuity_v1": value}, NIGHT)
    assert base == other
    assert not any("Continuity lock" in p for p in other.values())


def test_flag_on_prompt_carries_scene_time_wardrobe_prop_holder_and_not_yet(tmp_path):
    on = _plan(tmp_path, ON, NIGHT)
    s2 = on["KEY_S2"]
    lock = s2[s2.index("Continuity lock"):]
    # the scene's authored time (S1 "Night") reaches S2, which authors none
    assert "time of day: night" in lock
    assert "Andre wears a faded flannel shirt and jeans" in lock and "Bryce wears a black gi" in lock
    assert "white towel: gripped by Bryce, ripped off" in lock          # props ledger state of beat B2
    assert "not in the story yet, never drawn here: metal trunk" in lock  # first tracked at B4, named at B2
    s1 = on["KEY_S1"]
    assert "white towel: on Andre's right shoulder" in s1 and "mug: held in Andre's hand" in s1
    # every scene keyframe gets the clause; the empty shed (S8) gets no wardrobe
    assert all("Continuity lock" in p for p in on.values())
    assert " wears " not in on["KEY_S8"][on["KEY_S8"].index("Continuity lock"):]
    # the rest of the prompt is the flag-OFF prompt: the clause is the only change
    off = _plan(tmp_path / "off", {}, NIGHT)
    bible = rf.bible(ON)
    m = copy.deepcopy(rf.manifest())
    for shot in m["shots"]:
        shot.update(NIGHT.get(shot["shot_id"], {}))
    locks = SC.time_locks(m, bible)
    for shot in m["shots"]:
        k = shot["keyframe_key"]
        clause = SC.still_clause(shot, bible, locks.get(shot["shot_id"]), people=shot["shot_id"] != "S8")
        assert clause and on[k].replace(" " + clause, "", 1) == off[k], k


def test_time_lock_is_the_scene_s_first_authored_value_not_the_location_or_light(tmp_path):
    """D66: S025 authors night; S026 / S026__dp_travel1 author nothing, their light says 'warm low sun' and the porch
    lock says 'evening and early morning': both must be drawn at night."""
    bible = {"locations": [{"id": "PORCH", "time_of_day_lock": "Evening and early morning, low amber light"},
                           {"id": "GYM", "time_of_day_lock": "Evening, artificial light"}]}
    shots = [
        {"shot_id": "A", "order": 1, "location": "PORCH", "lighting_mood": "Warm low sun",
         "opening_state": "Andre sits on the step; night dark around them, a cold blue glow"},
        {"shot_id": "B", "order": 2, "location": "PORCH", "lighting_mood": "Warm low sun"},
        {"shot_id": "C", "order": 3, "location": "PORCH", "action_summary": "Andre drives away in a pickup truck."},
        {"shot_id": "D", "order": 4, "location": "GYM"},
        {"shot_id": "E", "order": 5, "location": "GYM", "opening_state": "Morning light through the doors."},
    ]
    locks = SC.time_locks({"shots": shots}, bible)
    assert [locks[s]["time_of_day"] for s in "ABC"] == ["night"] * 3
    assert locks["B"]["source"] == "scene (A)"
    # a scene authored later: the earlier shots of the row take it too (one scene, one time)
    assert locks["D"]["time_of_day"] == "morning" and locks["E"]["source"] == "authored"
    assert SC.time_locks({"shots": shots[3:4]}, bible)["D"] == {"time_of_day": "Evening, artificial light",
                                                                  "source": "location"}


def test_ledger_state_of_the_beat_wins_over_a_carried_hold():
    bible = {"characters": [{"id": "A", "name": "Andre"}],
             "props_ledger": [{"id": "MUG", "name": "Coffee mug", "keywords": ["mug"],
                               "state_tracking": {"B7": "in Andre's hands", "B8": "resting on the step"}},
                              {"id": "GLOVES", "name": "Combat gloves", "keywords": ["gloves"],
                               "state_tracking": {"B42": "pulled on", "B54": "worn"}}]}
    shot = {"shot_id": "S8", "beat_id": "B8", "characters_present": ["A"], "primary_character_id": "A",
            "wardrobe_resolved": "denim shirt; black combat gloves from the trunk scene onward",
            "continuity": {"characters": {"A": {"held_props": ["Coffee mug"]}}}}
    pr = SC.props(shot, bible)
    assert pr["states"] == ["Coffee mug: resting on the step"]
    assert pr["not_yet"] == ["Combat gloves"]
    later = {**shot, "beat_id": "B54"}
    assert SC.props(later, bible)["not_yet"] == []


# ---- the judge answer ----------------------------------------------------------------------------------------------
def _tile(verdict="PASS", reason="", **checks):
    c = {k: "ok" for k in SC.CHECKS}
    c.update(checks)
    return {"verdict": verdict, "checks": c, "reason": reason}


def _ans(tiles: Dict[str, Any]) -> str:
    return json.dumps({"tiles": tiles})


def test_parse_is_strict_and_never_guesses_in_favour_of_the_still():
    ids = ["S1", "S2"]
    got = SC.parse(_ans({"S1": _tile(), "S2": _tile("PASS", "", action="fail")}), ids)
    assert got["S1"]["verdict"] == "PASS"
    assert "S2" not in got   # a fail with no reason: the redraw would not know what to fix -> no verdict
    got = SC.parse(_ans({"S1": _tile("PASS", "truck leaves without him", action="fail"),
                         "S2": _tile("RESTAGE", "golden light after night")}), ids)
    assert got["S1"]["verdict"] == "RESTAGE" and got["S1"]["failed"] == ["action"]
    assert got["S2"]["verdict"] == "RESTAGE" and got["S2"]["reason"] == "golden light after night"
    assert SC.parse(_ans({"S1": _tile(props="unclear")}), ids)["S1"]["verdict"] == "UNCLEAR"
    assert SC.parse(_ans({"S1": _tile(), "S9": _tile()}), ids) == {}          # an id that was not asked for
    assert SC.parse("Sure! " + _ans({"S1": _tile()}), ids) == {}               # text around the object
    assert SC.parse('{"tiles": {"S1": {}, "S1": {}}}', ids) == {}              # duplicate key
    assert SC.parse(_ans({"S1": {**_tile(), "checks": {"opening": "ok"}}}), ids) == {}   # a check missing
    assert SC.parse(None, ids) == {} and SC.parse("", ids) == {}
    assert "S2" not in SC.parse(_ans({"S1": _tile()}), ids)                    # a judged id left out: no verdict


# ---- the judge on a project ----------------------------------------------------------------------------------------
def _project(tmp_path: Path, rules: Optional[Dict[str, Any]] = None, n: int = 3) -> Path:
    proj = tmp_path / "film"
    bible = rf.bible(ON if rules is None else rules)
    shots = []
    for i in range(1, n + 1):
        sid = f"S{i}"
        rf.png(proj / "assets" / "setups" / f"KF_{sid}.png", seed=i)
        shots.append({"shot_id": sid, "order": i, "beat_id": f"B{i}", "chapter_id": "CH01", "location": "LOC_ARENA",
                      "characters_present": ["CHAR_ANDRE"], "primary_character_id": "CHAR_ANDRE",
                      "framing": "Medium Shot", "action_summary": f"Andre does thing {i}.",
                      "first_frame_path": f"assets/setups/KF_{sid}.png"})
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    return proj


class Runner:
    def __init__(self, verdicts: Optional[Dict[str, Any]] = None, raw: Optional[str] = "auto"):
        self.verdicts = verdicts or {}
        self.raw = raw
        self.calls: List[str] = []

    def __call__(self, prompt, image=None, timeout=0):
        self.calls.append(prompt)
        assert image is not None and Path(image).is_file()
        if self.raw != "auto":
            return self.raw
        ids = re.search(r"exactly once: ([^.]+)\.", prompt).group(1).split(", ")
        return _ans({i: self.verdicts.get(i, _tile()) for i in ids})


def test_judge_records_per_keyframe_verdicts_bound_to_the_window(tmp_path):
    proj = _project(tmp_path)
    r = Runner({"S2": _tile("RESTAGE", "Andre is screen-left of the bag; the card puts him screen-right",
                            opening="fail")})
    res = SC.judge_scene(proj, "LOC_ARENA", runner=r)
    assert res["code"] == "JUDGED" and res["calls"] == 1
    assert {k: v["status"] for k, v in res["shots"].items()} == {"S1": "PASS", "S2": "RESTAGE", "S3": "PASS"}
    m, b = SC._load(proj)
    st = SC.check(proj, m, b)["shots"]
    assert st["S2"]["status"] == "RESTAGE" and "screen-right" in st["S2"]["why"]
    rec = json.loads((proj / SC.VERDICT_FILE).read_text(encoding="utf-8"))["shots"]["S1"]
    assert rec["tiles"] == ["S1", "S2", "S3"] and rec["model"] and rec["prompt_sha256"] and rec["sheet_sha256"]
    # the prompt carries each card's field list
    assert '"time_of_day"' in r.calls[0] and '"wardrobe"' in r.calls[0] and "FIRST FRAME" in r.calls[0]
    # current verdicts: nothing to judge again (no second call)
    assert SC.judge_scene(proj, "LOC_ARENA", runner=r)["code"] == "NOTHING_TO_JUDGE" and len(r.calls) == 1
    # a redrawn still makes every verdict of its window STALE: judged again
    rf.png(proj / "assets" / "setups" / "KF_S2.png", seed=99)
    assert {v["status"] for v in SC.check(proj, m, b)["shots"].values()} == {"STALE"}
    assert SC.judge_scene(proj, "LOC_ARENA", runner=Runner())["code"] == "JUDGED"
    assert {v["status"] for v in SC.check(proj, m, b)["shots"].values()} == {"PASS"}


@pytest.mark.parametrize("raw", [None, "", "not json", '{"tiles": {}}'])
def test_judge_error_is_no_verdict_and_drops_any_old_record(tmp_path, raw):
    proj = _project(tmp_path)
    SC.judge_scene(proj, "LOC_ARENA", runner=Runner())
    rf.png(proj / "assets" / "setups" / "KF_S1.png", seed=77)   # stale -> judged again, and the call fails
    res = SC.judge_scene(proj, "LOC_ARENA", runner=Runner(raw=raw))
    assert res["ok"] is False and res["code"] == "NO_VERDICT"
    assert {v["status"] for v in res["shots"].values()} == {"NO_VERDICT"}
    m, b = SC._load(proj)
    assert {v["status"] for v in SC.check(proj, m, b)["shots"].values()} == {"UNJUDGED"}


def test_a_runner_that_raises_or_a_still_replaced_during_the_call_is_no_verdict(tmp_path):
    proj = _project(tmp_path)

    def boom(*a, **k):
        raise TimeoutError("codex")
    assert SC.judge_scene(proj, "LOC_ARENA", runner=boom)["code"] == "NO_VERDICT"

    def swap(prompt, image=None, timeout=0):
        rf.png(proj / "assets" / "setups" / "KF_S3.png", seed=55)
        return Runner()(prompt, image=image)
    assert SC.judge_scene(proj, "LOC_ARENA", runner=swap)["code"] == "NO_VERDICT"
    assert not (json.loads((proj / SC.VERDICT_FILE).read_text(encoding="utf-8")).get("shots"))


def test_long_rows_are_windows_with_the_previous_still_as_context(tmp_path):
    proj = _project(tmp_path, n=8)
    m, b = SC._load(proj)
    (row,) = SC.rows(proj, m, b)
    assert row["windows"] == [{"ctx": None, "judged": ["S1", "S2", "S3", "S4", "S5", "S6"]},
                              {"ctx": "S6", "judged": ["S7", "S8"]}]
    r = Runner()
    assert SC.judge_scene(proj, "LOC_ARENA", runner=r)["calls"] == 2
    assert "S6 (CONTEXT, not judged)" in r.calls[1] and "exactly once: S7, S8." in r.calls[1]
    only = SC.rows(proj, m, b, only=["S4", "S5"])
    assert only[0]["windows"] == [{"ctx": "S3", "judged": ["S4", "S5"]}]


def test_flag_off_judge_writes_nothing(tmp_path, capsys):
    proj = _project(tmp_path, rules={})
    before = sorted(p.name for p in proj.rglob("*"))
    assert SC.main(["judge", str(proj), "--scene", "LOC_ARENA"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "FLAG_OFF"
    assert SC.main(["check", str(proj)]) == 1
    assert sorted(p.name for p in proj.rglob("*")) == before


# ---- the video-spec backstop ---------------------------------------------------------------------------------------
def test_video_spec_refuses_a_shot_that_is_not_a_current_pass(tmp_path):
    proj = _project(tmp_path)
    with pytest.raises(LP.LanePlanError) as e:
        LP._still_continuity_gate(proj, ["S1"])
    assert e.value.code == "STILL_CONTINUITY_NOT_PASSED" and "S1: UNJUDGED" in str(e.value)
    SC.judge_scene(proj, "LOC_ARENA", runner=Runner({"S3": _tile("RESTAGE", "daylight in a night barn", time="fail")}))
    assert LP._still_continuity_gate(proj, ["S1", "S2"]) == {"passed": 2}
    with pytest.raises(LP.LanePlanError) as e:
        LP._still_continuity_gate(proj, ["S1", "S3"])
    assert "S3: RESTAGE: daylight in a night barn" in str(e.value) and "S1:" not in str(e.value).split("|")[0]


def test_video_spec_gate_is_off_without_the_flag(tmp_path):
    proj = _project(tmp_path, rules={"still_continuity_v1": "true"})
    assert LP._still_continuity_gate(proj, ["S1"]) is None


def test_a_chained_shot_is_judged_on_its_own_keyframe_not_on_the_take_frame(tmp_path):
    proj = _project(tmp_path)
    doc = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    (proj / "design_stills.json").write_text(json.dumps({"version": 1, "items": [
        {"shot_id": "KF_S2", "kf_id": "KEY_S2", "design_kind": "plate", "design_target": "assets/setups/KF_S2.png"}]}),
        encoding="utf-8")
    SC.judge_scene(proj, "LOC_ARENA", runner=Runner())
    frame = rf.png(proj / "assets" / "chain" / "S1__abc__t3450.png", seed=5)
    s2 = doc["shots"][1]
    s2.update(keyframe_key="KEY_S2", first_frame_path=str(frame),
              chain={"decision": "CHAIN", "applied": {"mode": "first_frame", "ref": str(frame)}})
    (proj / "shots_manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    m, b = SC._load(proj)
    assert SC.rows(proj, m, b)[0]["stills"]["S2"] == proj / "assets" / "setups" / "KF_S2.png"
    assert {v["status"] for v in SC.check(proj, m, b)["shots"].values()} == {"PASS"}   # the chain refresh is no re-judge
    assert LP._still_continuity_gate(proj, ["S2"]) == {"passed": 1}
