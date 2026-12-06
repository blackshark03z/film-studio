from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import (
    has_large_parked_vehicle,
    sanitize_carry_then_load_action,
)
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_sanitize_carry_then_load_action_simplifies_two_step_unload() -> None:
    raw = (
        "Micah walks steadily across the gravel carrying his battered olive-brown canvas tool bag "
        "and sets it neatly inside Earl's pickup bed beside the coiled leads."
    )
    out = sanitize_carry_then_load_action(raw)
    assert out == "Micah walks steadily across the gravel carrying his battered olive-brown canvas tool bag."
    assert has_large_parked_vehicle(raw)


def test_compiler_and_flow_lock_static_camera_and_single_vehicle_guard_on_pickup_shots() -> None:
    bible = {
        "title": "Weld Test",
        "world_rules": {"cinematic_camera_v2": True, "blocking_v1": True},
        "locations": [
            {
                "id": "LOC_LOT",
                "name": "Gravel Yard",
                "look_verbatim": "gravel yard outside timber welding shed",
                "ambient_sound": "quiet evening breeze",
            }
        ],
        "characters": [
            {
                "id": "CHAR_MICAH",
                "name": "Micah Torres",
                "anchor_image": "CHAR_MICAH.png",
                "look_verbatim": "17-year-old teen wearing a slate-gray welding jacket",
                "voice_profile": "calm tenor",
            },
            {
                "id": "CHAR_EARL",
                "name": "Earl Hendrickson",
                "anchor_image": "CHAR_EARL.png",
                "look_verbatim": "68-year-old man wearing a rust-brown canvas jacket",
                "voice_profile": "gravelly baritone",
            },
        ],
        "props_ledger": [],
    }
    raw_act = (
        "Micah walks steadily across the gravel carrying his battered olive-brown canvas tool bag "
        "and sets it neatly inside Earl's pickup bed beside the coiled leads."
    )
    beats = [
        {
            "beat_id": "B148",
            "chapter_id": "CH07",
            "location": "LOC_LOT",
            "characters_present": ["CHAR_EARL", "CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "framing": "Medium Wide Two-Shot",
            "camera_motion": "pan_left",
            "action_summary": raw_act,
        }
    ]
    compiled = ScreenplayCompiler.compile_shots(bible, beats)
    s0 = compiled["shots"][0]
    assert s0["allow_camera_motion"] is False
    assert s0["camera_motion"] == "static"
    assert "sets it neatly" not in s0["compiled_prompt"].lower()
    assert "zero duplicate vehicles" in s0["compiled_prompt"].lower()

    flow_pr = build_flow_cinema_prompt(
        {
            "shot_id": "SHOT_148_CH07",
            "location": "LOC_LOT",
            "characters_present": ["CHAR_EARL", "CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "audio_mode": "SILENT_ACTION",
            "framing": "Medium Wide Two-Shot",
            "action_summary": raw_act,
            "blocking": {"in_frame": ["CHAR_EARL", "CHAR_MICAH"]},
        },
        story_bible=bible,
    )
    assert "sets it neatly" not in flow_pr.lower()
    assert "zero duplicate vehicles" in flow_pr.lower()
