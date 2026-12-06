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
