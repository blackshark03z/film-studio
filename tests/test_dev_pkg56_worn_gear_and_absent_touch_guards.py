from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import (
    has_worn_head_or_eye_gear,
    sanitize_absent_cast_touch,
    sanitize_worn_gear_manipulation,
)
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_sanitize_worn_gear_manipulation_rewrites_midshot_ppe_lifts() -> None:
    raw = (
        "Sharon lifts her clear face shield, pulls open the inspection bay door wide, "
        "and waves both finalists and mentors up to the stainless bench."
    )
    out = sanitize_worn_gear_manipulation(raw)
    assert "lifts her clear face shield" not in out.lower()
    assert "steadies posture" in out
    assert "pulls open the inspection bay door wide" in out

    hood_raw = "Micah flips up his dark welding hood and exhales."
    hood_out = sanitize_worn_gear_manipulation(hood_raw)
    assert "flips up" not in hood_out.lower()
    assert "steadies posture" in hood_out

    untouched = "Sharon checks Booth Seven's clean manual pass beneath the bright lamp."
    assert sanitize_worn_gear_manipulation(untouched) == untouched


def test_has_worn_head_or_eye_gear_detects_shields_hoods_and_glasses() -> None:
    assert has_worn_head_or_eye_gear("wearing thin rectangular titanium eyeglasses and clear polycarbonate face shield")
    assert has_worn_head_or_eye_gear("wearing a matte-black welding helmet and leather gauntlets")
    assert not has_worn_head_or_eye_gear("wearing a sun-faded rust-brown canvas jacket and work boots")


def test_sanitize_absent_cast_touch_prevents_disembodied_edge_arm_on_solo_frame() -> None:
    char_map = {
        "CHAR_MICAH": {"id": "CHAR_MICAH", "name": "Micah Torres"},
        "CHAR_EARL": {"id": "CHAR_EARL", "name": "Earl Hendrickson"},
    }
    raw = "Earl lets out one quiet steady breath and rests his weathered hand briefly atop Micah's slate-gray shoulder."

    # Solo Micah frame -> cross-person shoulder pat rewritten to untouched solo composure
    solo_out = sanitize_absent_cast_touch(raw, in_frame_ids=["CHAR_MICAH"], char_map=char_map)
    assert "earl" not in solo_out.lower()
    assert "hand" not in solo_out.lower()
    assert "untouched" in solo_out.lower()
    assert solo_out.startswith("Micah ")

    # Two-shot with both Earl and Micah -> preserved
    two_out = sanitize_absent_cast_touch(raw, in_frame_ids=["CHAR_EARL", "CHAR_MICAH"], char_map=char_map)
    assert two_out == raw

    # Arrival shot (has_enter=True) -> preserved
    arr_out = sanitize_absent_cast_touch(raw, in_frame_ids=["CHAR_MICAH"], char_map=char_map, has_enter=True)
    assert arr_out == raw


def test_muse_and_flow_compile_parity_for_gear_lock_and_solo_absent_touch() -> None:
    bible = {
        "title": "Weld Test",
        "world_rules": {"cinema_v2": True, "blocking_v1": True},
        "locations": [
            {
                "id": "LOC_BAY",
                "name": "Inspection Bay",
                "look_verbatim": "bright industrial stainless inspection bay with overhead lamps",
                "ambient_sound": "low ventilation hum",
            }
        ],
        "characters": [
            {
                "id": "CHAR_SHARON",
                "name": "Sharon Takahashi",
                "anchor_image": "CHAR_SHARON.png",
                "look_verbatim": "52-year-old Japanese-American woman with low ponytail and thin rectangular titanium eyeglasses, wearing a clear polycarbonate face shield",
                "voice_profile": "measured crisp alto",
            },
            {
                "id": "CHAR_MICAH",
                "name": "Micah Torres",
                "anchor_image": "CHAR_MICAH.png",
                "look_verbatim": "17-year-old Mexican-American teen with close-cropped dark wavy hair, wearing a slate-gray welding jacket",
                "voice_profile": "calm steady tenor",
            },
            {
                "id": "CHAR_EARL",
                "name": "Earl Hendrickson",
                "anchor_image": "CHAR_EARL.png",
                "look_verbatim": "68-year-old silver-haired mentor wearing a rust-brown canvas jacket",
                "voice_profile": "gravelly baritone",
            },
        ],
        "props_ledger": [],
    }
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH04",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_SHARON"],
            "primary_character_id": "CHAR_SHARON",
            "speaker": "CHAR_SHARON",
            "dialogue": "Bring both coupons up to the bench.",
            "framing": "Medium Shot",
            "action_summary": "Sharon lifts her clear face shield and waves both finalists toward the stainless bench.",
        },
        {
            "beat_id": "B02",
            "chapter_id": "CH04",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "framing": "Medium Shot",
            "action_summary": "Earl lets out one quiet steady breath and rests his weathered hand briefly atop Micah's slate-gray shoulder.",
        },
    ]

    compiled = ScreenplayCompiler.compile_shots(bible, beats)
    shots = compiled["shots"]
    s1, s2 = shots[0], shots[1]

    assert "lifts her clear face shield" not in s1["compiled_prompt"].lower()
    assert "worn eyewear, face shield, or headgear stays firmly in its opening position" in s1["compiled_prompt"].lower()

    assert "rests his weathered hand" not in s2["compiled_prompt"].lower()
    assert "shoulders settled and untouched" in s2["compiled_prompt"].lower()
    assert "no extra people, hands, or arms entering from off-screen edges" in s2["compiled_prompt"].lower()

    # Flow prompt parity
    f1 = build_flow_cinema_prompt(
        {
            "shot_id": "SHOT_090_CH04",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_SHARON"],
            "primary_character_id": "CHAR_SHARON",
            "audio_mode": "NATIVE_DIALOGUE",
            "speaker_id": "CHAR_SHARON",
            "dialogue": "Bring both coupons up to the bench.",
            "framing": "Medium Shot",
            "action_summary": beats[0]["action_summary"],
            "blocking": {"in_frame": ["CHAR_SHARON"]},
        },
        story_bible=bible,
    )
    assert "lifts her clear face shield" not in f1.lower()
    assert "worn eyewear, face shield, or headgear stays firmly in its opening position" in f1.lower()

    f2 = build_flow_cinema_prompt(
        {
            "shot_id": "SHOT_094_CH04",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "audio_mode": "SILENT_ACTION",
            "framing": "Medium Shot",
            "action_summary": beats[1]["action_summary"],
            "blocking": {"in_frame": ["CHAR_MICAH"]},
        },
        story_bible=bible,
    )
    assert "rests his weathered hand" not in f2.lower()
    assert "shoulders settled and untouched" in f2.lower()
    assert "no extra people, hands, or arms entering from off-screen edges" in f2.lower()
