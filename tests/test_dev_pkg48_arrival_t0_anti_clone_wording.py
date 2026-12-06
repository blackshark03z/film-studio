"""Dev Package #48: Arrival-bridge T0-present anti-clone camera angle wording.

Prevents duplicate character cloning observed on E8 `SHOT_045_CH02` where `Image 1` (`T=0`)
already depicted Wanda at the threshold, and `camera_angle` saying `"capturing Wanda entering from screen-left"`
caused the image-to-video model to spawn a second copy of Wanda entering from off-screen behind her.
"""
from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage


def test_arrival_bridge_frames_t0_character_stepping_forward_without_entering_from_clone_cue() -> None:
    bible = {
        "characters": [
            {"id": "CHAR_CRAIG", "name": "Craig"},
            {"id": "CHAR_WANDA", "name": "Wanda"},
        ],
        "locations": [
            {"id": "LOC_DINER_FLOOR", "name": "Copper Pine Diner Interior"},
            {"id": "LOC_PARKING_LOT", "name": "Copper Pine Gravel Parking Lot"},
        ],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "SC01",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_CRAIG"],
            "primary_character_id": "CHAR_CRAIG",
            "action_summary": "Craig sits at the counter.",
            "duration_s": 8,
        },
        {
            "beat_id": "B02",
            "scene_id": "SC01",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "primary_character_id": "CHAR_WANDA",
            "speaker": "CHAR_WANDA",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Coffee is ready.",
            "action_summary": "Wanda steps into the aisle toward Craig.",
            "duration_s": 8,
        },
        {
            "beat_id": "B03",
            "scene_id": "SC02",
            "location": "LOC_PARKING_LOT",
            "characters_present": ["CHAR_CRAIG"],
            "primary_character_id": "CHAR_CRAIG",
            "action_summary": "Craig waits by the truck.",
            "duration_s": 8,
        },
        {
            "beat_id": "B04",
            "scene_id": "SC02",
            "location": "LOC_PARKING_LOT",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "primary_character_id": "CHAR_WANDA",
            "speaker": "CHAR_WANDA",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Bring the cooler inside.",
            "action_summary": "Wanda walks out across the lot toward Craig.",
            "duration_s": 8,
        },
    ]
    plan_cinematic_coverage(beats, bible=bible)

    int_ang = beats[1]["camera_angle"].lower()
    assert "entry threshold angle" in int_ang
    assert "entering from" not in int_ang
    assert "newly positioned near" in int_ang and "stepping forward" in int_ang

    ext_ang = beats[3]["camera_angle"].lower()
    assert "exterior approach angle" in ext_ang
    assert "arriving from" not in ext_ang
    assert "newly positioned near" in ext_ang and "stepping forward" in ext_ang


def test_arrival_bridge_sanitizes_kitchen_doorway_exit_action_across_muse_and_flow() -> None:
    """Dev Package #54: when `arrival_eyeline_bridge` already places Wanda in `in_frame` at `T=0`,
    `action_summary` saying 'Wanda strides out from the kitchen door down the aisle' caused I2V
    generators to spawn a second Wanda walking out of the kitchen (`SHOT_045_CH02_v197_t1`).
    Both Muse (`ScreenplayCompiler`) and Flow (`build_flow_cinema_prompt`) must sanitize off-set
    threshold/kitchen entrance phrases into in-place forward settling.
    """
    from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    bible = {
        "world_rules": {"cinematic_camera_v2": True, "blocking_v1": True},
        "characters": [
            {"id": "CHAR_CHLOE", "name": "Chloe", "look_verbatim": "15-year-old teen girl in orange parka"},
            {"id": "CHAR_WANDA", "name": "Wanda", "look_verbatim": "58-year-old diner owner in burgundy vest"},
        ],
        "locations": [{"id": "LOC_DINER_FLOOR", "name": "Copper Pine Diner", "look_verbatim": "Warm 1960s diner"}],
    }
    beats = [
        {
            "beat_id": "B044",
            "chapter_id": "CH02",
            "scene_id": "SC02",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_CHLOE"],
            "primary_character_id": "CHAR_CHLOE",
            "action_summary": "Chloe waits in Booth 6.",
            "duration_s": 6,
        },
        {
            "beat_id": "B045",
            "chapter_id": "CH02",
            "scene_id": "SC02",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_CHLOE", "CHAR_WANDA"],
            "primary_character_id": "CHAR_WANDA",
            "speaker": "CHAR_WANDA",
            "addressee": "CHAR_CHLOE",
            "dialogue": "Warm up your hands first.",
            "action_summary": "Wanda strides out from the kitchen pass-through down the center aisle toward Chloe.",
            "duration_s": 8,
        },
    ]
    plan_cinematic_coverage(beats, bible=bible)
    assert beats[1]["shot_craft"] == "arrival_eyeline_bridge"
    assert "strides out from the kitchen" not in beats[1]["action_summary"].lower()

    muse_shot = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"][1]
    assert "strides out from the kitchen" not in muse_shot["compiled_prompt"].lower()

    flow_p = build_flow_cinema_prompt(muse_shot, beat=beats[1], story_bible=bible, duration_s=8).lower()
    assert "strides out from the kitchen" not in flow_p

