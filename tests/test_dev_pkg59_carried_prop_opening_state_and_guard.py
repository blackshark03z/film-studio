from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import reconcile_opening_state_for_carried_prop
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt, build_flow_keyframe_prompt
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_reconcile_opening_state_for_carried_prop_rewrites_idle_hands_on_carry_beats() -> None:
    opening = "Already stationed in the work bay mid-task, posture grounded and focused in the space, hands below the bottom frame."
    carry_act = "Micah carries his scuffed matte-black spare auto-darkening welding helmet and clean gray leather gauntlets toward Booth Seven."
    out = reconcile_opening_state_for_carried_prop(opening, carry_act)
    assert "hands below the bottom frame" not in out.lower()
    assert "hands holding the carried item steadily" in out.lower()

    # Non-carry action keeps idle-hands opening untouched
    talk_act = "Micah looks steadily across the stainless inspection bench."
    assert reconcile_opening_state_for_carried_prop(opening, talk_act) == opening


def test_compiler_and_flow_keep_carried_prop_guard_even_when_hand_keywords_match() -> None:
    bible = {
        "title": "Weld Test",
        "world_rules": {"cinematic_camera_v2": True, "blocking_v1": True},
        "locations": [
            {
                "id": "LOC_FLOOR",
                "name": "Weld Floor",
                "look_verbatim": "industrial welding bay with red vinyl curtains",
                "ambient_sound": "quiet shop hum",
            }
        ],
        "characters": [
            {
                "id": "CHAR_MICAH",
                "name": "Micah Torres",
                "anchor_image": "CHAR_MICAH.png",
                "look_verbatim": "17-year-old Mexican-American teen wearing a slate-gray welding jacket",
                "voice_profile": "calm steady tenor",
            }
        ],
        "props_ledger": [],
    }
    carry_act = "Micah carries his scuffed matte-black welding helmet in his hands toward Booth Seven."
    beats = [
        {
            "beat_id": "B139",
            "chapter_id": "CH06",
            "location": "LOC_FLOOR",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "framing": "Wide Shot",
            "opening_state": "Already stationed in the work bay mid-task, posture grounded and focused in the space, hands below the bottom frame.",
            "action_summary": carry_act,
        }
    ]
    compiled = ScreenplayCompiler.compile_shots(bible, beats)
    s0 = compiled["shots"][0]
    pr = s0["compiled_prompt"].lower()
    assert "hands below the bottom frame" not in pr
    assert "hands holding the carried item steadily" in pr
    assert "five distinct fingers" in pr
    assert "maintain steady continuous hold on carried items" in pr

    shot_dict = {
        "shot_id": "SHOT_139_CH06",
        "location": "LOC_FLOOR",
        "characters_present": ["CHAR_MICAH"],
        "primary_character_id": "CHAR_MICAH",
        "audio_mode": "SILENT_ACTION",
        "framing": "Wide Shot",
        "opening_state": beats[0]["opening_state"],
        "action_summary": carry_act,
        "blocking": {"in_frame": ["CHAR_MICAH"]},
    }
    kf_pr = build_flow_keyframe_prompt(shot_dict, story_bible=bible).lower()
    vid_pr = build_flow_cinema_prompt(shot_dict, story_bible=bible).lower()
    assert "hands below the bottom frame" not in kf_pr
    assert "hands holding the carried item steadily" in kf_pr
    assert "hands below the bottom frame" not in vid_pr
    assert "maintain steady continuous hold on carried items" in vid_pr
