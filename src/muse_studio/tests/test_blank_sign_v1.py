"""blank_sign_v1 (default OFF): a still whose set has a sign / screen / paper and no story text draws it blank (AP1 S501)."""
from __future__ import annotations

import copy
import json

import pytest

import ref_pack_fixture as rf
from muse_studio.core.keyframe_composer import KeyframeComposer as KC
from studio_face import kf_text

SIGN_LOOK = "a converted barn arena with chrome letters over the door"


def _plan(tmp_path, *, flag, look=SIGN_LOOK, shot_extra=None):
    rules = {"blank_sign_v1": True} if flag else {}
    proj = rf.make_project(tmp_path, rules=rules)
    bible_path = proj / "story_bible.json"
    bible = json.loads(bible_path.read_text(encoding="utf-8"))
    for loc in bible["locations"]:
        if loc["id"] == "LOC_ARENA":
            loc["look_verbatim"] = look
    bible_path.write_text(json.dumps(bible), encoding="utf-8")
    m = copy.deepcopy(rf.manifest())
    for shot in m["shots"]:
        if shot_extra and shot.get("shot_id") in shot_extra:
            shot.update(shot_extra[shot["shot_id"]])
    return {i.kf_id: i for i in KC.plan_missing_scene_keyframes(bible, m, proj)}


def test_flag_off_prompt_is_unchanged(tmp_path):
    off = _plan(tmp_path / "off", flag=False)
    assert all(kf_text.CLAUSE not in it.prompt for it in off.values())
    assert all(it.prompt.endswith("nobody looks into the lens.") for it in off.values())


@pytest.mark.parametrize("value", ["true", 1, "yes"])
def test_only_json_true_turns_the_flag_on(tmp_path, value):
    proj = rf.make_project(tmp_path, rules={"blank_sign_v1": value})
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    bible["locations"][0]["look_verbatim"] = SIGN_LOOK
    items = KC.plan_missing_scene_keyframes(bible, copy.deepcopy(rf.manifest()), proj)
    assert all(kf_text.CLAUSE not in i.prompt for i in items)


def test_flag_on_adds_the_clause_to_shots_of_a_lettered_set(tmp_path):
    on = _plan(tmp_path, flag=True)
    arena = [it for it in on.values() if "converted barn arena" in it.prompt]
    assert arena and all(kf_text.CLAUSE in it.prompt for it in arena)
    assert all(it.prompt.endswith(kf_text.CLAUSE) for it in arena)


def test_flag_on_without_a_text_surface_changes_nothing(tmp_path):
    off = _plan(tmp_path / "off", flag=False, look="a converted barn arena")
    on = _plan(tmp_path / "on", flag=True, look="a converted barn arena")
    for key in off:
        if "paper" in off[key].prompt or "screen" in off[key].prompt or "sign" in off[key].prompt.lower():
            continue   # a shot that names a surface in its own action text is covered by the unit test below
        assert off[key].prompt == on[key].prompt, key


def test_a_shot_with_story_text_keeps_its_text(tmp_path):
    shot_id = rf.manifest()["shots"][0]["shot_id"]
    on = _plan(tmp_path, flag=True, shot_extra={shot_id: {"insert_text": "OPEN"}})
    key = next(k for k in on if k.endswith(shot_id))
    assert kf_text.CLAUSE not in on[key].prompt


def test_needs_clause_unit():
    assert kf_text.needs_clause({}, "a shop with a sign over the door")
    assert kf_text.needs_clause({"action_summary": "He reads the letter."}, "a porch")
    assert not kf_text.needs_clause({}, "a bare porch")
    for field in kf_text.STORY_TEXT_FIELDS:
        assert not kf_text.needs_clause({field: "COUNTY NOTICE"}, "a sign over the door")
    assert kf_text.needs_clause({"scene_card_overlay": "THE ARENA"}, "a sign")   # burned in post, never drawn in the still
