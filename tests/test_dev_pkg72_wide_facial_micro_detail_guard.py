from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import sanitize_facial_micro_detail_for_wide_scale
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_wide_facial_tear_and_eye_wipe_sanitized_but_closeup_preserved() -> None:
    s111 = "A single tear tracks quietly down Esther's weathered cheek as she speaks the guarded truth."
    out111 = sanitize_facial_micro_detail_for_wide_scale(s111, framing="Medium Wide Shot")
    assert "single tear" not in out111.lower()
    assert out111 == "She speaks the guarded truth."
    assert sanitize_facial_micro_detail_for_wide_scale(s111, framing="Medium Close-up") == s111

    s116 = "Preston exhales softly, wiping the corner of his eye with his cuff before glancing up."
    out116 = sanitize_facial_micro_detail_for_wide_scale(s116, framing="Wide Shot")
    assert "wiping the corner of his eye" not in out116
    assert "with bowed head and quiet emotion" in out116


def test_flow_bridge_applies_wide_facial_micro_detail_guard() -> None:
    bible = {
        "title": "Cello Test",
        "locations": [{"id": "LOC_LOBBY", "name": "School Lobby", "look_verbatim": "Sunlit brick foyer"}],
        "characters": [
            {"id": "CHAR_ESTHER", "name": "Esther Bramwell", "look_verbatim": "67yo woman in forest-green wool coat"}
        ],
    }
    shot = {
        "shot_id": "SHOT_111_CH06",
        "location": "LOC_LOBBY",
        "characters_present": ["CHAR_ESTHER"],
        "primary_character_id": "CHAR_ESTHER",
        "audio_mode": "NATIVE_DIALOGUE",
        "speaker_id": "CHAR_ESTHER",
        "dialogue": "He paid the balance that November.",
        "framing": "Medium Wide Shot",
        "action_summary": "A single tear tracks quietly down Esther's weathered cheek as she speaks softly.",
        "blocking": {"in_frame": ["CHAR_ESTHER"]},
    }
    pr = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "single tear" not in pr.lower()
