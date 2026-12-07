from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_absent_cast_touch
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_solo_shot_with_absent_leading_actor_rewritten_to_solo_reaction() -> None:
    char_map = {
        "CHAR_CURTIS": {"id": "CHAR_CURTIS", "name": "Curtis Cantrell", "look_verbatim": "45yo man in canvas jacket"},
        "CHAR_ESTHER": {"id": "CHAR_ESTHER", "name": "Esther Bramwell", "look_verbatim": "67yo woman in cardigan"},
    }
    raw = "Esther guides the carved spruce cello safely into the forest-green velvet lining."
    out = sanitize_absent_cast_touch(raw, in_frame_ids=["CHAR_CURTIS"], char_map=char_map, has_enter=False)
    assert "Esther" not in out
    assert "Curtis watches quietly with steady, grounded composure" in out

    # Two-person shot keeps Esther's action intact
    assert (
        sanitize_absent_cast_touch(
            raw, in_frame_ids=["CHAR_CURTIS", "CHAR_ESTHER"], char_map=char_map, has_enter=False
        )
        == raw
    )


def test_flow_bridge_eliminates_absent_leading_actor_on_solo_shot() -> None:
    bible = {
        "title": "Cello Test",
        "locations": [{"id": "LOC_SHOP", "name": "Luthier Shop", "look_verbatim": "Warm maple luthier shop"}],
        "characters": [
            {"id": "CHAR_CURTIS", "name": "Curtis Cantrell", "look_verbatim": "45yo man in canvas jacket"},
            {"id": "CHAR_ESTHER", "name": "Esther Bramwell", "look_verbatim": "67yo woman in cardigan"},
        ],
    }
    shot = {
        "shot_id": "SHOT_039_CH02",
        "location": "LOC_SHOP",
        "characters_present": ["CHAR_CURTIS"],
        "primary_character_id": "CHAR_CURTIS",
        "audio_mode": "SILENT_ACTION",
        "framing": "Medium Shot",
        "action_summary": "Esther guides the carved spruce cello safely into the forest-green velvet lining.",
        "blocking": {"in_frame": ["CHAR_CURTIS"], "off_frame": ["CHAR_ESTHER"]},
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "guides the carved spruce cello" not in pr
    assert "watches quietly with steady, grounded composure" in pr
