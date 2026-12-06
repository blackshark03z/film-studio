from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import (
    sanitize_phantom_tailgate_lean,
    sanitize_trailing_before_walk_clause,
)
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sanitize_trailing_before_walk_clause_prevents_camera_flip() -> None:
    raw = (
        "Warm afternoon applause washes down the red-curtained booth row as "
        "Micah bows his head briefly toward his steel bench before walking beside Earl."
    )
    out = sanitize_trailing_before_walk_clause(raw, has_exit=False)
    assert out.endswith("Micah bows his head briefly toward his steel bench.")
    assert "before walking" not in out.lower()

    # Exit shot keeps trailing walk
    assert sanitize_trailing_before_walk_clause(raw, has_exit=True) == raw


def test_sanitize_phantom_tailgate_lean_rewrites_foreground_tailgate_trigger() -> None:
    raw = "Earl leans forward casually off the tailgate rail, speaking with ordinary practical warmth."
    out = sanitize_phantom_tailgate_lean(raw)
    assert "tailgate" not in out.lower()
    assert "stands relaxed with easy posture, speaking with ordinary practical warmth." in out


def test_flow_prompt_applies_before_walk_and_tailgate_guards() -> None:
    bible = {
        "title": "Weld Test",
        "locations": [{"id": "LOC_LOT", "name": "Gravel Yard", "look_verbatim": "gravel yard"}],
        "characters": [
            {"id": "CHAR_EARL", "name": "Earl Hendrickson", "look_verbatim": "68-year-old man"},
            {"id": "CHAR_MICAH", "name": "Micah Torres", "look_verbatim": "17-year-old teen"},
        ],
    }
    shot = {
        "shot_id": "SHOT_154_CH07",
        "location": "LOC_LOT",
        "characters_present": ["CHAR_EARL", "CHAR_MICAH"],
        "primary_character_id": "CHAR_EARL",
        "audio_mode": "NATIVE_DIALOGUE",
        "speaker_id": "CHAR_EARL",
        "dialogue": "Good pass today.",
        "framing": "Wide Shot",
        "action_summary": "Earl leans forward casually off the tailgate rail before walking beside Micah.",
        "blocking": {"in_frame": ["CHAR_EARL", "CHAR_MICAH"]},
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "tailgate rail" not in pr.lower()
    assert "before walking" not in pr.lower()
    assert "stands relaxed with easy posture" in pr.lower()
