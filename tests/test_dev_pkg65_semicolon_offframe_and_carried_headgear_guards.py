from __future__ import annotations

from muse_studio.core.cinematic_camera_v2 import (
    has_worn_head_or_eye_gear,
    sanitize_carried_prop_description,
    sanitize_semicolon_secondary_clause,
    sanitize_t0_arrival_action,
)
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_has_worn_head_or_eye_gear_ignores_carried_helmet_but_keeps_worn_gear() -> None:
    carried = (
        "Unzipped slate-gray FR welding jacket over plain dark-olive tee. "
        "Back in the hushed, sunlit welding booth row, Micah carries his scuffed matte-black spare "
        "auto-darkening welding helmet and clean gray leather gauntlets toward Booth Seven."
    )
    assert has_worn_head_or_eye_gear(carried) is False
    worn = "Navy work shirt and clear polycarbonate face shield over dark hair. Micah inspects the weld."
    assert has_worn_head_or_eye_gear(worn) is True
    mixed = "Wearing safety glasses while Micah carries his spare welding helmet down the aisle."
    assert has_worn_head_or_eye_gear(mixed) is True


def test_sanitize_carried_prop_description_strips_resting_bench_tail() -> None:
    desc = (
        "Scuffed matte-black auto-darkening welding helmet with fresh clear cover lens "
        "resting beside clean gray leather welding gauntlets."
    )
    cleaned = sanitize_carried_prop_description(desc, "carried_down_aisle_by_micah")
    assert "resting beside" not in cleaned.lower()
    assert cleaned == "Scuffed matte-black auto-darkening welding helmet with fresh clear cover lens."
    # Uncarried bench state keeps its full description
    untouched = sanitize_carried_prop_description(desc, "on_steel_workbench_booth_seven")
    assert "resting beside" in untouched.lower()


def test_semicolon_off_frame_clause_and_t0_doorway_step_into_sanitized() -> None:
    raw = (
        "Spencer steps into the open roll-up freight doorway calling sharply across the yard; "
        "Colton gives Micah one brief uneasy glance and walks swiftly back inside."
    )
    char_map = {
        "CHAR_SPENCER": {"id": "CHAR_SPENCER", "name": "Spencer Maddox"},
        "CHAR_COLTON": {"id": "CHAR_COLTON", "name": "Colton Maddox"},
        "CHAR_MICAH": {"id": "CHAR_MICAH", "name": "Micah Torres"},
    }
    s1 = sanitize_semicolon_secondary_clause(
        raw, off_frame_ids=["CHAR_COLTON"], char_map=char_map, has_exit=False
    )
    assert "Colton" not in s1
    assert "walks swiftly back inside" not in s1
    s2 = sanitize_t0_arrival_action(s1)
    assert "steps into" not in s2.lower()
    assert "stands at the open roll-up freight doorway" in s2


def test_screenplay_compiler_and_flow_bridge_apply_pkg65_guards() -> None:
    bible = {
        "title": "Pkg65 Test",
        "visual_style": "photorealistic 35mm film",
        "world_rules": {"cinema_v2": True, "blocking_v1": True, "editorial_single_scale_v5": True},
        "characters": [
            {
                "id": "CHAR_SPENCER",
                "name": "Spencer Maddox",
                "anchor_image": "assets/characters/CHAR_SPENCER.png",
                "look_verbatim": "46-year-old man in navy vest",
                "visual_description": "46-year-old man in navy vest",
            },
            {
                "id": "CHAR_MICAH",
                "name": "Micah Torres",
                "anchor_image": "assets/characters/CHAR_MICAH.png",
                "look_verbatim": "17-year-old teen in slate-gray jacket",
                "visual_description": "17-year-old teen in slate-gray jacket",
            },
            {
                "id": "CHAR_COLTON",
                "name": "Colton Maddox",
                "anchor_image": "assets/characters/CHAR_COLTON.png",
                "look_verbatim": "18-year-old teen in crimson jacket",
                "visual_description": "18-year-old teen in crimson jacket",
            },
        ],
        "locations": [
            {
                "id": "LOC_YARD",
                "name": "Fairgrounds Gravel Loading Bay",
                "look_verbatim": "Wide outdoor crushed-gravel loading bay.",
                "description": "Wide outdoor crushed-gravel loading bay.",
                "environment_type": "EXTERIOR",
            },
            {
                "id": "LOC_AISLE",
                "name": "Welding Booth Row",
                "look_verbatim": "Indoor sunlit steel-truss trade pavilion.",
                "description": "Indoor sunlit steel-truss trade pavilion.",
                "environment_type": "INTERIOR",
            },
        ],
        "props_ledger": [
            {
                "id": "PROP_HELMET",
                "name": "Spare Welding Helmet",
                "description": (
                    "Scuffed matte-black auto-darkening welding helmet with fresh clear cover lens "
                    "resting beside clean gray leather welding gauntlets."
                ),
                "keywords": ["welding helmet"],
                "state_tracking": {"B02": "carried_down_aisle_by_micah"},
            }
        ],
    }
    beats = [
        {
            "beat_id": "B00",
            "chapter_id": "CH03",
            "location": "LOC_YARD",
            "characters_present": ["CHAR_MICAH", "CHAR_COLTON"],
            "primary_character_id": "CHAR_MICAH",
            "action_summary": "Micah waits quietly in the gravel yard.",
        },
        {
            "beat_id": "B01",
            "chapter_id": "CH03",
            "location": "LOC_YARD",
            "characters_present": ["CHAR_SPENCER", "CHAR_MICAH", "CHAR_COLTON"],
            "primary_character_id": "CHAR_SPENCER",
            "speaker": "CHAR_SPENCER",
            "dialogue": "Inspection call in two minutes. Inside.",
            "action_summary": (
                "Spencer steps into the open roll-up freight doorway calling sharply across the yard; "
                "Colton gives Micah one brief uneasy glance and walks swiftly back inside."
            ),
        },
        {
            "beat_id": "B02",
            "chapter_id": "CH06",
            "location": "LOC_AISLE",
            "characters_present": ["CHAR_MICAH"],
            "primary_character_id": "CHAR_MICAH",
            "action_summary": (
                "Back in the hushed, sunlit welding booth row, Micah carries his scuffed matte-black "
                "spare auto-darkening welding helmet toward Booth Seven."
            ),
        },
    ]
    manifest = ScreenplayCompiler.compile_shots(bible, beats)
    s01, s02 = manifest["shots"][1], manifest["shots"][2]
    p01 = s01["compiled_prompt"]
    assert "walks swiftly back inside" not in p01
    assert "steps into the open roll-up freight doorway" not in p01
    assert "stands at the open roll-up freight doorway" in p01
    assert "enters the frame from screen-" not in p01

    p02 = s02["compiled_prompt"]
    assert "resting beside clean gray leather" not in p02
    assert "Worn eyewear, face shield, or headgear stays firmly" not in p02

    flow_p01 = build_flow_cinema_prompt(s01, beat=beats[1], story_bible=bible)
    assert "walks swiftly back inside" not in flow_p01
    assert "steps into the open roll-up freight doorway" not in flow_p01

    flow_p02 = build_flow_cinema_prompt(s02, beat=beats[2], story_bible=bible)
    assert "Worn eyewear, face shield, or headgear stays firmly" not in flow_p02
