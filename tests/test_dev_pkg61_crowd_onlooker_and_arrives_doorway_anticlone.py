from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import (
    sanitize_crowd_onlooker_lead_in,
    sanitize_t0_arrival_action,
)
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sanitize_crowd_onlooker_lead_in_and_arrives_doorway_rewrite() -> None:
    raw = (
        "Outside the wide clear observation panes, a dozen trade students watch as "
        "Colton arrives silently behind Spencer's shoulder inside the doorway."
    )
    step1 = sanitize_crowd_onlooker_lead_in(raw, in_frame_count=3)
    assert step1.startswith("Colton ")
    assert "trade students" not in step1.lower()

    step2 = sanitize_t0_arrival_action(step1)
    assert "arrives" not in step2.lower()
    assert "doorway" not in step2.lower()
    assert "stands silently behind Spencer's shoulder inside the room" in step2


def test_flow_prompt_applies_crowd_lead_in_and_t0_arrival_rewrite() -> None:
    bible = {
        "title": "Weld Test",
        "locations": [{"id": "LOC_BAY", "name": "Inspection Bay", "look_verbatim": "bright inspection room"}],
        "characters": [
            {"id": "CHAR_COLTON", "name": "Colton Maddox", "look_verbatim": "17-year-old teen in navy jacket"},
            {"id": "CHAR_SPENCER", "name": "Spencer Maddox", "look_verbatim": "46-year-old man in navy softshell"},
            {"id": "CHAR_SHARON", "name": "Sharon Takahashi", "look_verbatim": "52-year-old Japanese-American woman"},
        ],
    }
    shot = {
        "shot_id": "SHOT_082_CH04",
        "location": "LOC_BAY",
        "characters_present": ["CHAR_COLTON", "CHAR_SPENCER", "CHAR_SHARON"],
        "primary_character_id": "CHAR_COLTON",
        "audio_mode": "SILENT_ACTION",
        "framing": "Medium Wide Shot",
        "action_summary": (
            "Outside the wide clear observation panes, a dozen trade students watch as "
            "Colton arrives silently behind Spencer's shoulder inside the doorway."
        ),
        "blocking": {
            "in_frame": ["CHAR_COLTON", "CHAR_SPENCER", "CHAR_SHARON"],
            "enter_side": {"CHAR_COLTON": "right"},
        },
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "trade students" not in pr.lower()
    assert "arrives silently" not in pr.lower()
    assert "stands silently" in pr.lower()
