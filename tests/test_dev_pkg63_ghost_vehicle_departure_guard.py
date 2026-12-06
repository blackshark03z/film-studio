from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_pedestrian_ghost_vehicle_departure
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sanitize_pedestrian_ghost_vehicle_departure_prevents_driverless_truck() -> None:
    char_map = {
        "CHAR_EARL": {"id": "CHAR_EARL", "name": "Earl Hendrickson"},
        "CHAR_MICAH": {"id": "CHAR_MICAH", "name": "Micah Torres"},
    }
    raw = (
        "Across the bright Klamath Basin gravel lot, Earl's faded blue pickup rolls steadily "
        "toward the pine-lined road beneath snow-dusted Cascade peaks."
    )
    out = sanitize_pedestrian_ghost_vehicle_departure(
        raw,
        in_frame_ids=["CHAR_EARL", "CHAR_MICAH"],
        char_map=char_map,
    )
    assert "rolls steadily" not in out.lower()
    assert "Earl and Micah walk side by side at an unhurried pace toward Earl's faded blue pickup parked near" in out

    # Empty cast (pure exterior vehicle departure shot) keeps vehicle rolling!
    empty_out = sanitize_pedestrian_ghost_vehicle_departure(raw, in_frame_ids=[], char_map=char_map)
    assert empty_out == raw

    # Cast explicitly inside cab keeps vehicle rolling!
    cab_raw = "Inside the cab, Earl's faded blue pickup rolls steadily down the highway."
    assert sanitize_pedestrian_ghost_vehicle_departure(cab_raw, in_frame_ids=["CHAR_EARL"], char_map=char_map) == cab_raw


def test_flow_prompt_prevents_driverless_vehicle_departure() -> None:
    bible = {
        "title": "Weld Test",
        "locations": [{"id": "LOC_LOT", "name": "Gravel Lot", "look_verbatim": "sunny gravel lot"}],
        "characters": [
            {"id": "CHAR_EARL", "name": "Earl Hendrickson", "look_verbatim": "68-year-old man in rust-brown jacket"},
            {"id": "CHAR_MICAH", "name": "Micah Torres", "look_verbatim": "17-year-old teen in slate-gray jacket"},
        ],
    }
    shot = {
        "shot_id": "SHOT_160_CH07",
        "location": "LOC_LOT",
        "characters_present": ["CHAR_EARL", "CHAR_MICAH"],
        "primary_character_id": "CHAR_EARL",
        "audio_mode": "SILENT_ACTION",
        "framing": "Wide Shot",
        "action_summary": "Across the bright Klamath Basin gravel lot, Earl's faded blue pickup rolls steadily toward the pine-lined road.",
        "blocking": {"in_frame": ["CHAR_EARL", "CHAR_MICAH"]},
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "rolls steadily" not in pr.lower()
    assert "walk side by side" in pr.lower()
