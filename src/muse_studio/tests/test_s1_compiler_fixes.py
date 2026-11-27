"""S1 compiler fixes from the 2026-11-27 gap re-measure (docs/production/GAP_REMEASURE_20261127.md section 0).
Offline: compile_shots on in-memory bibles only."""
import copy

import blocking_fixture as fx
import pytest
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

SILENT_MOUTH = "any mouth movement stays silent"
LIPS_CLOSED = "Lips remain completely closed"


def _silent_prompt(action, opening_state=None):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot", "action_summary": action}
    if opening_state:
        beat["opening_state"] = opening_state
    shots = ScreenplayCompiler.compile_shots(fx.bible(), copy.deepcopy([beat]), strict_bible=False)["shots"]
    return shots[0]["compiled_prompt"]


# ---------------------------------------------------------------------------------- group 1: silent mouth (H19, N6, L39)
@pytest.mark.parametrize("action", [
    "Andre stares at the horizon, lips pressed together.",
    "Andre watches the road, no mouth movement.",
    "Andre stands with a closed-mouth smile.",
    "Andre does not open his mouth.",
    "Andre waits, jaw clenched.",
])
def test_a_held_or_negated_mouth_keeps_the_strict_lip_lock(action):
    prompt = _silent_prompt(action)
    assert LIPS_CLOSED in prompt and SILENT_MOUTH not in prompt


@pytest.mark.parametrize("action,opening", [
    ("Andre mouths a word to himself.", None),
    ("Andre waits.", "mouth open mid-breath"),
    ("Andre's jaw drops.", None),
    ("Andre whispers nothing, lips parting.", None),
])
def test_authored_mouth_movement_still_gets_the_silent_mouth_clause(action, opening):
    prompt = _silent_prompt(action, opening)
    assert SILENT_MOUTH in prompt and LIPS_CLOSED not in prompt


def test_beats_with_no_mouth_wording_are_unchanged():
    prompt = _silent_prompt("Andre walks to the fence and rests a hand on the post.")
    assert LIPS_CLOSED in prompt and SILENT_MOUTH not in prompt


# ---------------------------------------------------------------------------------- group 2: stale shot-id still (L71)
def _bound_project(tmp_path):
    import json

    from muse_studio.core import keyframe_bindings as kfb

    project = fx.make_project(tmp_path / "p", blocking=True)
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    shot = next(s for s in manifest["shots"] if s["beat_id"] == "B3")
    sid, key = shot["shot_id"], shot["keyframe_key"]
    kf_dir = project / "assets" / "keyframes"
    still = kf_dir / "old_still.png"
    fx._noise_png(still, 9)
    (kf_dir / "keyframes_index.json").write_text(json.dumps({sid: str(still)}), encoding="utf-8")
    return project, sid, key, str(still), kfb


def _shot_of(project, sid):
    _, _, manifest = ScreenplayCompiler.compile_project_dir(project)
    return next(s for s in manifest["shots"] if s["shot_id"] == sid)


def test_binding_stamped_with_the_current_key_is_bound_without_a_warning(tmp_path):
    project, sid, key, still, kfb = _bound_project(tmp_path)
    kfb.stamp(project, sid, key, still)
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] == still
    assert "BLOCKING_STILL_PREDATES" not in shot["blocking"]["warnings"]


def test_binding_stamped_with_another_key_is_not_bound_and_still_warns(tmp_path):
    project, sid, key, still, kfb = _bound_project(tmp_path)
    kfb.stamp(project, sid, key + "__older", still)
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] != still
    assert "BLOCKING_STILL_PREDATES" in shot["blocking"]["warnings"]


def test_stale_binding_yields_to_a_still_drawn_under_the_current_key(tmp_path):
    import json

    project, sid, key, still, kfb = _bound_project(tmp_path)
    kfb.stamp(project, sid, key + "__older", still)
    kf_dir = project / "assets" / "keyframes"
    fresh = kf_dir / "fresh_still.png"
    fx._noise_png(fresh, 3)
    (kf_dir / "keyframes_index.json").write_text(json.dumps({sid: still, key: str(fresh)}), encoding="utf-8")
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] == str(fresh)
    assert "BLOCKING_STILL_PREDATES" not in shot["blocking"]["warnings"]


def test_unstamped_binding_keeps_the_legacy_behaviour(tmp_path):
    project, sid, _, still, _ = _bound_project(tmp_path)
    shot = _shot_of(project, sid)
    assert shot["first_frame_path"] == still
    assert "BLOCKING_STILL_PREDATES" in shot["blocking"]["warnings"]


def test_stamp_current_adopts_the_compiled_key(tmp_path):
    project, sid, key, still, kfb = _bound_project(tmp_path)
    assert kfb.stamp_current(project) == {sid: key}
    assert kfb.status(kfb.load(project)[sid], still, key) == "current"
    assert kfb.status(kfb.load(project)[sid], still, key + "x") == "stale"
    assert kfb.status(None, still, key) == "unknown"
