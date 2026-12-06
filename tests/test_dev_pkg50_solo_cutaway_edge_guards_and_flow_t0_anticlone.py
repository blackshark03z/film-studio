"""Dev Package #50: solo/cutaway off-screen edge-intrusion guards + Flow T=0 arrival anti-clone parity.

Fixes live visual defects observed during E8 & E14 production review:
1. Unoccupied cutaway / macro insert (`in_frame == []`, e.g. E14 `SHOT_096_CH04` macro-etch tray)
   hallucinated an off-screen arm popping into the frame edge when voiceover/off-screen speech played.
   Both `ScreenplayCompiler` (under `cinematic_camera_v2` / `editorial_continuity_v5`) and `flow_film_bridge`
   now explicitly lock zero people, hands, or arms entering frame on empty-cast shots.
2. Solo reaction / single shots (`len(in_frame) == 1` with no `enter_side`, e.g. E14 `SHOT_094_CH04`
   solo Micah reaction) hallucinated an uncast arm/torso reaching in from the frame edge. Both
   `ScreenplayCompiler` and `flow_film_bridge` now append an explicit anti-edge-intrusion lock.
3. Flow I2V parity with Dev Package #48: when `blk["enter_side"]` names a character who is ALREADY
   in `in_frame` at `T=0` (`arrival_eyeline_bridge`), `build_flow_cinema_prompt` says
   `"steps forward from near screen-<side>"` instead of `"enters frame from screen-<side>"` so Veo/Flow
   never spawns a duplicate clone walking in from off-screen.
"""
from __future__ import annotations

from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _sample_bible() -> dict:
    return {
        "title": "Etch Lab Test",
        "world_rules": {
            "cinematic_camera_v2": True,
            "blocking_v1": True,
        },
        "characters": [
            {
                "id": "CHAR_MICAH",
                "name": "Micah",
                "look_verbatim": "17-year-old Mexican-American teen wearing a faded slate-gray FR welding jacket",
            },
            {
                "id": "CHAR_SHARON",
                "name": "Sharon",
                "look_verbatim": "52-year-old Japanese-American woman wearing a charcoal AWS inspector shirt",
            },
        ],
        "locations": [
            {
                "id": "LOC_INSPECT_BAY",
                "name": "Metallurgical Inspection Room",
                "look_verbatim": "Windowed inspection room with stainless metallurgical workbench and optical lamp",
            }
        ],
        "props_ledger": [
            {
                "id": "PROP_WAFER",
                "name": "Etched Weld Wafer",
                "description": "Polished steel cross-section wafer in stainless macro-etch tray",
            }
        ],
    }


def test_muse_solo_reaction_and_dialogue_guard_against_offscreen_arm_intrusion() -> None:
    bible = _sample_bible()
    beats = [
        {
            "beat_id": "B094",
            "chapter_id": "CH04",
            "location": "LOC_INSPECT_BAY",
            "framing": "Medium Shot",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "action_summary": "Micah watches the inspection tray in tense silence.",
            "duration_s": 6,
        },
        {
            "beat_id": "B095",
            "chapter_id": "CH04",
            "location": "LOC_INSPECT_BAY",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "speaker": "CHAR_MICAH",
            "dialogue": "Check the root pass under the lamp.",
            "action_summary": "Micah speaks steadily across the bench.",
            "duration_s": 6,
        },
    ]
    shots = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]
    for s in shots:
        cp = s["compiled_prompt"].lower()
        assert "no extra people, hands, or arms entering from off-screen edges" in cp


def test_muse_unoccupied_cutaway_locks_out_people_hands_and_arms() -> None:
    bible = _sample_bible()
    beats = [
        {
            "beat_id": "B096",
            "chapter_id": "CH04",
            "location": "LOC_INSPECT_BAY",
            "framing": "Extreme Close-up",
            "shot_craft": "macro_prop_insert",
            "characters_present": [],
            "offscreen_narrator": True,
            "voiceover": "The nitric acid reveals three distinct fusion bands.",
            "action_summary": "The etched steel wafer gleams in the shallow stainless tray under the lamp.",
            "duration_s": 6,
        }
    ]
    shots = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]
    cp = shots[0]["compiled_prompt"].lower()
    assert "keep all people, hands, and arms completely out of frame" in cp or "keep all people, hands and faces out of frame" in cp


def test_flow_solo_and_unoccupied_vo_cutaway_enforce_edge_intrusion_guards() -> None:
    bible = _sample_bible()
    solo_shot = {
        "shot_id": "SHOT_094_CH04",
        "location": "LOC_INSPECT_BAY",
        "framing": "Medium Shot",
        "characters_present": ["CHAR_MICAH"],
        "primary_character_id": "CHAR_MICAH",
        "blocking": {"in_frame": ["CHAR_MICAH"], "off_frame": ["CHAR_SHARON"]},
        "action_summary": "Micah watches quietly.",
        "duration_s": 6,
    }
    p_solo = build_flow_cinema_prompt(solo_shot, beat=solo_shot, story_bible=bible, duration_s=6).lower()
    assert "no extra people, hands, or arms entering from off-screen edges" in p_solo

    cutaway_vo = {
        "shot_id": "SHOT_096_CH04",
        "location": "LOC_INSPECT_BAY",
        "framing": "Macro Insert",
        "characters_present": [],
        "blocking": {"in_frame": [], "off_frame": ["CHAR_MICAH", "CHAR_SHARON"]},
        "shot_audio_mode": "NATIVE_OFFSCREEN_VO",
        "offscreen_narrator": True,
        "voiceover": "Three manual passes appear clearly under the lens.",
        "action_summary": "The steel wafer rests motionless under the lamp.",
        "duration_s": 6,
    }
    p_cut = build_flow_cinema_prompt(cutaway_vo, beat=cutaway_vo, story_bible=bible, duration_s=6).lower()
    assert "keep all people, hands, and arms completely out of frame" in p_cut


def test_flow_t0_arrival_in_frame_uses_anti_clone_step_forward_wording() -> None:
    bible = _sample_bible()
    in_frame_arrival = {
        "shot_id": "SHOT_045_CH02",
        "location": "LOC_INSPECT_BAY",
        "framing": "Medium Wide Shot",
        "shot_craft": "arrival_eyeline_bridge",
        "characters_present": ["CHAR_SHARON", "CHAR_MICAH"],
        "primary_character_id": "CHAR_SHARON",
        "blocking": {
            "in_frame": ["CHAR_SHARON", "CHAR_MICAH"],
            "enter_side": {"CHAR_SHARON": "left"},
        },
        "action_summary": "Sharon pauses near the bench across from Micah.",
        "duration_s": 6,
    }
    p_in = build_flow_cinema_prompt(in_frame_arrival, beat=in_frame_arrival, story_bible=bible, duration_s=6).lower()
    assert "enters frame from screen-left" not in p_in
    assert "steps forward from near screen-left" in p_in

    # True mid-shot off-screen entrance (character NOT in in_frame at T=0) preserves "enters frame from"
    offscreen_arrival = {
        **in_frame_arrival,
        "blocking": {
            "in_frame": ["CHAR_MICAH"],
            "enter_side": {"CHAR_SHARON": "left"},
        },
    }
    p_off = build_flow_cinema_prompt(offscreen_arrival, beat=offscreen_arrival, story_bible=bible, duration_s=6).lower()
    assert "enters frame from screen-left" in p_off
