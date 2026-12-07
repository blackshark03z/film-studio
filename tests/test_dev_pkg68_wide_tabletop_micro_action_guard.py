from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_wide_tabletop_micro_action
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sanitize_wide_tabletop_micro_action_rewrites_wide_but_keeps_medium_and_insert() -> None:
    raw = "Preston slides a second clean agreement sheet neatly beside the non-renewal notice across the maple workbench."
    wide_out = sanitize_wide_tabletop_micro_action(raw, framing="Medium Wide Shot", is_insert=False)
    assert "slides a second clean agreement sheet" not in wide_out
    assert "gestures calmly toward the surface with steady composure" in wide_out

    # Medium Close-up and Insert keep fine tabletop action intact
    assert sanitize_wide_tabletop_micro_action(raw, framing="Medium Close-up", is_insert=False) == raw
    assert sanitize_wide_tabletop_micro_action(raw, framing="Wide Insert", is_insert=True) == raw


def test_flow_bridge_applies_wide_tabletop_micro_action_guard() -> None:
    bible = {
        "title": "Cello Test",
        "locations": [{"id": "LOC_SHOP", "name": "Luthier Shop", "look_verbatim": "Warm maple luthier shop"}],
        "characters": [
            {"id": "CHAR_PRESTON", "name": "Preston Bramwell", "look_verbatim": "59-year-old man in navy wool jacket"}
        ],
    }
    shot = {
        "shot_id": "SHOT_047_CH03",
        "location": "LOC_SHOP",
        "characters_present": ["CHAR_PRESTON"],
        "primary_character_id": "CHAR_PRESTON",
        "audio_mode": "NATIVE_DIALOGUE",
        "speaker_id": "CHAR_PRESTON",
        "dialogue": "No sudden lock-out. Strictly by contract.",
        "framing": "Medium Wide Shot",
        "action_summary": "Preston slides a second clean agreement sheet neatly beside the non-renewal notice across the maple workbench.",
        "blocking": {"in_frame": ["CHAR_PRESTON"]},
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "slides a second clean agreement sheet" not in pr
    assert "gestures calmly toward the surface" in pr
