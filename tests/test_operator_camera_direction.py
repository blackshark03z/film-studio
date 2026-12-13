"""Pure operator camera handoff checks; no provider or runtime dispatch."""
import pytest

from film_pipeline.compiler import compile_prompt
from film_pipeline.core import ActionIntent, PerformanceSpec, ProviderCapabilities
from film_pipeline.e2e_flow import shot_spec
from film_pipeline.flow_r2v_runtime import compact_r2v_prompt
from film_pipeline.flow_r2v_runtime import MAX_PROMPT_CHARS, MAX_PROMPT_WORDS
from film_pipeline.performance import BodyProportionAuthority
from film_pipeline.performance_compiler import (
    compile_causal_r2v_prompt, compile_performance_r2v_prompt)


def _capabilities():
    return ProviderCapabilities(profile_version="offline", provider_id="flow_veo",
        transport_type="other", supports_image_input=True,
        supports_duration_control=True)


def _shot(**changes):
    shot = {"shot_id": "CAMERA", "visual_intent": "Reveal guarded distrust",
        "video_prompt": "She looks away as he steps into frame.",
        "spec_version": 2, "continuity": {"screen_direction": None,
            "eyeline": None, "start_state": {}, "end_state": {}},
        "camera": {"framing": "OTS", "height": "low", "lens_intent": "wide",
            "focal_hint_mm": 28, "movement": {"type": "dolly_in",
                "purpose": "close the emotional distance", "timing": "begins at 3s"}}}
    shot.update(changes)
    return shot


def test_v2_camera_reaches_shot_spec_and_compact_prompt():
    spec = shot_spec(_shot(), "reference", plan_version=2)
    assert spec.camera.framing == "OTS"
    assert spec.camera.focal_hint_mm == 28
    assert spec.camera.movement.type == "dolly_in"
    plan = compile_prompt(spec, _capabilities(), reference_hashes={"reference": "a" * 64})
    prompt = compact_r2v_prompt(plan, "job_" + "b" * 64, model="offline")
    assert "OTS from low, wide lens, 28mm focal length, dolly_in (close the emotional distance) camera" in prompt.text
    assert "begins at 3s" in prompt.text


def test_legacy_camera_defaults_and_conflicts_remain_explicit():
    legacy = shot_spec({"shot_id": "OLD", "visual_intent": "A held look",
        "video_prompt": "She looks up."}, "reference")
    assert (legacy.camera.framing, legacy.camera.height, legacy.camera.lens_intent,
            legacy.camera.movement.type) == ("MS", "eye_level", "normal", "locked")
    with pytest.raises(ValueError, match="conflicts"):
        shot_spec(_shot(framing="CU"), "reference", plan_version=2)
    with pytest.raises(ValueError):
        shot_spec(_shot(camera={**_shot()["camera"], "zoom": "fast"}),
                  "reference", plan_version=2)


def test_all_compact_compilers_keep_focal_and_movement_timing():
    spec = shot_spec(_shot(), "reference", plan_version=2)
    plan = compile_prompt(spec, _capabilities(), reference_hashes={"reference": "a" * 64})
    authority = BodyProportionAuthority(character_id="actor", identity_version="v1",
        authority_basis="offline test")
    common = {"plan": plan, "provider_job_id": "job_" + "b" * 64,
        "model": "offline", "performance_spec": PerformanceSpec(primary_action="looks away"),
        "body_authority": authority}
    performance = compile_performance_r2v_prompt(**common)
    causal = compile_causal_r2v_prompt(**common, action_intent=ActionIntent())
    for prompt in (performance, causal):
        assert "28mm focal length" in prompt.text
        assert "begins at 3s" in prompt.text
        body = prompt.text.removesuffix(" " + prompt.marker)
        assert len(body) <= MAX_PROMPT_CHARS
        assert len(body.split()) <= MAX_PROMPT_WORDS


if __name__ == "__main__":
    for check in (test_v2_camera_reaches_shot_spec_and_compact_prompt,
                  test_legacy_camera_defaults_and_conflicts_remain_explicit,
                  test_all_compact_compilers_keep_focal_and_movement_timing):
        check()
    print("3 operator camera checks passed")
