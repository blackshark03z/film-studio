from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_off_frame_accompaniment
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sanitize_off_frame_accompaniment_strips_beside_absent_character() -> None:
    char_map = {
        "CHAR_SPENCER": {"id": "CHAR_SPENCER", "name": "Spencer Maddox"},
        "CHAR_MICAH": {"id": "CHAR_MICAH", "name": "Micah Torres"},
        "CHAR_EARL": {"id": "CHAR_EARL", "name": "Earl Hendrickson"},
        "CHAR_SHARON": {"id": "CHAR_SHARON", "name": "Sharon Takahashi"},
    }
    raw = (
        "The moment Earl clears the roll-up freight door, Spencer Maddox strides briskly "
        "down the concrete aisle beside Judge Sharon Takahashi carrying a navy protest binder."
    )
    out = sanitize_off_frame_accompaniment(
        raw,
        off_frame_ids=["CHAR_SHARON"],
        in_frame_ids=["CHAR_SPENCER", "CHAR_MICAH", "CHAR_EARL"],
        char_map=char_map,
    )
    assert "sharon" not in out.lower()
    assert "takahashi" not in out.lower()
    assert "strides briskly down the concrete aisle carrying a navy protest binder." in out

    # When Sharon IS in_frame, keep untouched
    kept = sanitize_off_frame_accompaniment(
        raw,
        off_frame_ids=[],
        in_frame_ids=["CHAR_SPENCER", "CHAR_SHARON"],
        char_map=char_map,
    )
    assert kept == raw


def test_flow_cinema_prompt_strips_off_frame_accompaniment() -> None:
    bible = {
        "title": "Weld Test",
        "locations": [{"id": "LOC_FLOOR", "name": "Weld Floor", "look_verbatim": "industrial welding bay"}],
        "characters": [
            {"id": "CHAR_SPENCER", "name": "Spencer Maddox", "look_verbatim": "46-year-old man in navy softshell"},
            {"id": "CHAR_MICAH", "name": "Micah Torres", "look_verbatim": "17-year-old teen in slate-gray jacket"},
            {"id": "CHAR_EARL", "name": "Earl Hendrickson", "look_verbatim": "68-year-old man in rust-brown jacket"},
            {"id": "CHAR_SHARON", "name": "Sharon Takahashi", "look_verbatim": "52-year-old Japanese-American woman"},
        ],
    }
    shot = {
        "shot_id": "SHOT_006_CH01",
        "location": "LOC_FLOOR",
        "characters_present": ["CHAR_SPENCER", "CHAR_MICAH", "CHAR_EARL"],
        "primary_character_id": "CHAR_SPENCER",
        "audio_mode": "SILENT_ACTION",
        "framing": "Medium Wide Shot",
        "action_summary": "Spencer Maddox strides briskly down the concrete aisle beside Judge Sharon Takahashi carrying a navy protest binder.",
        "blocking": {
            "in_frame": ["CHAR_SPENCER", "CHAR_MICAH", "CHAR_EARL"],
            "off_frame": ["CHAR_SHARON"],
        },
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "52-year-old japanese-american woman" not in pr.lower()
    assert "beside judge" not in pr.lower()
