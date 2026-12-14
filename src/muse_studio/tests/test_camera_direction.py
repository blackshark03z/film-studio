"""Camera intent must survive both bridges, without modifying the supplied lines or stale frames."""
from copy import deepcopy
import json

import pytest

from muse_studio.core import camera_direction as camera
from muse_studio.core import flow_film_bridge as flow
from muse_studio.core import model_first_contracts as mfc
from muse_studio.core.film_qc_engine import FilmQCEngine
from studio_face import vision_runner


def test_visual_review_needs_attributable_backend_and_model():
    record = dict(request_id="1" * 32, reviewer_schema=vision_runner.SCHEMA,
                  backend="offline", model="board-reviewer", model_source="runner_reported")
    assert vision_runner.valid_record(record)
    for key in record:
        assert not vision_runner.valid_record({**record, key: ""})


def _shot():
    state = {"characters": {"C1": {"present": True, "visible_in_frame": True,
                                     "zone": "WINDOW", "screen_side": "left"}}}
    return {
        "shot_id": "S01", "chapter_id": "CH01", "scene_id": "SC01", "beat_id": "B01",
        "location": "HALL", "view_id": "LEFT", "duration_s": 6, "target_trim_duration_s": 5,
        "state_pre": state, "state_post": state, "keyframe_key": "window",
        "camera_contract": {"framing": "Medium Shot", "camera_angle": "low angle", "lens_mm": 65,
                            "primary_gaze": "looking screen-right", "motion_primitive": "lateral_slider",
                            "direction": "right", "from_mark": "sill", "to_mark": "door",
                            "move_start_s": 1, "move_end_s": 4, "motivation": "Reveal the second exit."},
        "performance_card": {"opening_pose": "The carpenter waits beside the sill.",
                             "physical_action": "The carpenter lifts a hand, revealing the door."},
        "prompt_authored": {"keyframe_prompt": "The carpenter waits beside the sill.",
                            "video_prompt": "The carpenter lifts a hand, revealing the door."},
        "editorial_sound": {"offscreen_sound_cue": "Rain ticking on glass."},
    }


def _compile(folder, shot, enabled=True):
    bible = {"world_rules": {mfc.FLAG: True, camera.FLAG: enabled},
             "characters": [{"id": "C1", "name": "The carpenter", "age": 41}]}
    (folder / "authored_shots.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")
    mfc.compile_authored_contracts(folder, bible=bible)
    manifest = json.loads((folder / "shots_manifest.json").read_text(encoding="utf-8"))
    beat = json.loads((folder / "beats.json").read_text(encoding="utf-8"))["beats"][0]
    assert not mfc.audit_manifest_contracts(manifest, bible, project_dir=folder)
    return bible, manifest["shots"][0], beat


def test_compilation_keeps_camera_and_opening_separate(tmp_path):
    source = _shot()
    original = deepcopy(source)
    bible, shot, beat = _compile(tmp_path, source)
    assert original == source
    kf = flow.build_flow_keyframe_prompt(shot, story_bible=bible)
    prompt = flow.resolve_shot_prompt(shot, story_bible=bible, beat=beat, duration_s=6)
    for opening in (kf, shot["authored_keyframe_prompt"]):
        assert "65mm" in opening and "slide camera" not in opening and "revealing" not in opening
        assert opening.count("waits beside the sill") == 1
    for video in (prompt, shot["compiled_prompt"]):
        assert "65mm" in video and "slide camera right" in video and "1–4s" in video
        assert "tripod" not in video.lower()
    assert "occupies screen-left" in kf and "gaze: looking screen-right" in kf
    assert "Additional co-present" not in kf and "Rain ticking" in prompt
    assert "the person sill" not in prompt.lower()
    assert all(e.startswith("MISSING_REF_FILE") for e in FilmQCEngine.validate_shot_preflight(shot)[1])
    args = dict(story_bible=bible, beat=beat, duration_s=6, model="veo-3.1-lite")
    assert not flow.validate_flow_effective_request(shot, effective_prompt=prompt, **args)
    bad = flow.validate_flow_effective_request(shot, effective_prompt=prompt.replace("65mm", "35mm"), **args)
    assert "FLOW_CAMERA_DIRECTION_DRIFT" in {x["code"] for x in bad}
    shot["camera_direction"]["cue"] = "Locked-off."
    errors = mfc.audit_manifest_contracts({"shots": [shot]}, bible, project_dir=tmp_path)
    assert "CAMERA_DIRECTION_DRIFT" in {e["code"] for e in errors}


@pytest.mark.parametrize("custom", [False, True])
def test_new_composition_cannot_reuse_old_still(tmp_path, custom):
    source = _shot()
    if custom:
        source["first_frame_rel"] = "custom.png"
        (tmp_path / "custom.png").write_bytes(b"old custom frame")
    _, before, _ = _compile(tmp_path, source)
    old = tmp_path / "KEYFRAMES" / "S01.png"
    old.parent.mkdir()
    old.write_bytes(b"previous setup")
    assert flow.resolve_shot_keyframe(before, tmp_path) is None
    source["camera_contract"]["move_end_s"] = 3
    _, timing, _ = _compile(tmp_path, source)
    assert timing["first_frame_path"] == before["first_frame_path"]
    source["camera_contract"]["lens_mm"] = 32
    _, after, _ = _compile(tmp_path, source)
    assert after["keyframe_key"] != before["keyframe_key"]
    assert after["first_frame_path"] != before["first_frame_path"]
    assert flow._frame_stem(after) != flow._frame_stem(before)
    stale = {**after, "first_frame_path": before["first_frame_path"]}
    with pytest.raises(ValueError, match="Stale"):
        flow.resolve_shot_keyframe(stale, tmp_path)
    with pytest.raises(ValueError, match="recompile"):
        mfc.plan_model_first_scene_keyframes(tmp_path, {"shots": [stale]}, tmp_path)
    _, legacy, _ = _compile(tmp_path, source, enabled=False)
    assert "camera_direction" not in legacy and legacy["keyframe_key"] == "window"
    assert flow.resolve_shot_keyframe(legacy, tmp_path) == old


@pytest.mark.parametrize("invalid", [
    {"move_end_s": 5.1}, {"move_start_s": True}, {"move_start_s": float("nan")},
    {"direction": ""}, {"from_mark": "DOOR"}, {"motion_primitive": "swirl"},
    {"motion_primitive": "vertical_tilt_up_face_free"}, {"motion_primitive": "rack_focus"},
    {"lens_mm": -1}, {"lock_static_camera": True}, {"motivation": " "},
])
def test_invalid_camera_contracts_stop_before_compilation(invalid):
    shot = _shot()
    shot["camera_contract"].update(invalid)
    with pytest.raises(ValueError):
        camera.check_prompts(shot, 4000)


@pytest.mark.parametrize("move", ["lateral_slider", "locked_static"])
def test_opening_marks_do_not_freeze_two_actors(tmp_path, move):
    source = _shot()
    source["camera_contract"]["motion_primitive"] = move
    bible, shot, _ = _compile(tmp_path, source)
    bible["characters"].append({"id": "C2", "name": "The apprentice", "age": 26})
    shot["blocking"] = {"in_frame": ["C1", "C2"]}
    shot["characters_present"] = ["C1", "C2"]
    shot["action_summary"] = "Both climb the steps together."
    prompt = flow.build_flow_cinema_prompt(shot, story_bible=bible, duration_s=6)
    assert "climb the steps together" in prompt
    assert "Start at the marks and poses in Image 1" in prompt
    assert "changing position or posture only as directed" in prompt
    assert "Preserve identities and screen order" in prompt
    assert "holds their opening" not in prompt
    del shot["camera_direction"]
    legacy = flow.build_flow_cinema_prompt(shot, story_bible=bible, duration_s=6)
    assert "holds their opening" in legacy


def test_coverage_does_not_count_focus_as_travel_or_invent_motion():
    shot = _shot()
    shot["camera_contract"].update(motion_primitive="rack_focus", focus_direction="fg_to_bg")
    issues = camera.coverage([shot] * 4)["SC01"]["review"]
    assert set(issues) == {"SINGLE_ANGLE", "SINGLE_SIZE", "NO_CAMERA_TRAVEL", "REPEATED_SETUP"}
    assert "fixed camera" in camera.direction(shot)["cue"]
    shot["camera_contract"]["motion_primitive"] = "locked_static"
    assert "Locked-off" in camera.direction(shot)["cue"]


def test_budget_and_conflicting_prose_fail_closed():
    shot = _shot()
    with pytest.raises(ValueError, match="budget"):
        camera.check_prompts(shot, 100)
    shot["prompt_authored"]["video_prompt"] = 'She says "Locked-off camera".'
    camera.check_prompts(shot, 4000)
    shot["prompt_authored"]["video_prompt"] = "Locked-off camera."
    with pytest.raises(ValueError, match="locks"):
        camera.check_prompts(shot, 4000)


def test_conflicting_spoken_span_is_never_silently_repaired():
    shot = {"dialogue_text": "Stay here.", "compiled_prompt": 'She says "Come in."'}
    prompt = flow.resolve_shot_prompt(shot)
    assert "Stay here." not in prompt
    errors = flow.validate_flow_effective_request(shot, model="veo-3.1-lite", duration_s=4, effective_prompt=prompt)
    assert "FLOW_QUOTED_DIALOGUE_MUTATED" in {e["code"] for e in errors}
