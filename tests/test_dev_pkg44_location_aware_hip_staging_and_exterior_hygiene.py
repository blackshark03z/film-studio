"""Dev Package #44: Location-aware hip-level staging & canonical exterior hygiene (Muse + Flow).

Covers real defects discovered during visual QC of E8 (`at_twenty_below_a_night_cook`),
E14 (`an_acid_etch_weld_test`), and E10 (`a_twenty_two_thousand_dollar_cello`):
1. `is_exterior_setting` must classify `LOC_PARKING_LOT` ("Copper Pine Gravel Parking Lot & Storm Vestibule"),
   `LOC_TOWN_SQUARE` ("Berea Town Square Bench and Chestnut Walk"), `LOC_LOADING_BAY` ("Fairgrounds Gravel Loading Bay"),
   and `LOC_MILEPOST_114` ("Highway M-28 Snowbank Drift") as EXTERIOR (`True`), even when adjacent building words
   (`Vestibule`, `Diner`, `Pavilion`, `Warehouse`) appear in name/description, while classifying `LOC_DINER_FLOOR`,
   `LOC_INSPECT_BAY`, `LOC_LUTHIER_SHOP`, and `LOC_AUDITORIUM` as INTERIOR (`False`).
2. `hip_level_staging_for_location` and `plan_cinematic_coverage` must NEVER inject workshop
   `"workbench"` / `"skimming past tools"` / `"foreground tools"` into exterior highway/parking/loading-bay shots,
   diner/culinary interiors (`LOC_DINER_FLOOR`), or institutional/auditorium interiors (`LOC_AUDITORIUM`), while
   preserving authentic workbench staging for true workshops/labs (`LOC_WELD_FLOOR`, `LOC_LUTHIER_SHOP`, `LOC_INSPECT_BAY`).
3. `KeyframeComposer` and `flow_film_bridge` must never emit `"full room architecture, floor-to-ceiling depth"`,
   `"room geography and furniture visible"`, or `"entry threshold"` on exterior locations.
"""
from __future__ import annotations

import json
from pathlib import Path

from muse_studio.core.cinematic_camera_v2 import (
    hip_level_staging_for_location,
    is_exterior_setting,
    plan_cinematic_coverage,
)
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt, build_flow_keyframe_prompt
from muse_studio.core.keyframe_composer import KeyframeComposer


def test_is_exterior_setting_handles_adjacent_building_nouns_and_squares() -> None:
    assert is_exterior_setting(
        "LOC_PARKING_LOT",
        loc_name="Copper Pine Gravel Parking Lot & Storm Vestibule",
        loc_desc="Snow-swept gravel lot outside the glowing Copper Pine Diner windows.",
    ) is True
    assert is_exterior_setting(
        "LOC_TOWN_SQUARE",
        loc_name="Berea Town Square Bench and Chestnut Walk",
        loc_desc="Autumn stone bench across from storefronts and the luthier shop.",
    ) is True
    assert is_exterior_setting(
        "LOC_LOADING_BAY",
        loc_name="Fairgrounds Gravel Loading Bay & Parking Apron",
        loc_desc="Crushed gravel loading apron outside the trade pavilion warehouse doors.",
    ) is True
    assert is_exterior_setting(
        "LOC_MILEPOST_114",
        loc_name="Highway M-28 Snowbank Drift at Milepost 114",
    ) is True

    # True interiors must remain False
    assert is_exterior_setting("LOC_DINER_FLOOR", loc_name="Copper Pine Diner Main Dining Floor & Counter") is False
    assert is_exterior_setting("LOC_INSPECT_BAY", loc_name="Glass-Walled AWS Metallurgical Inspection Room") is False
    assert is_exterior_setting("LOC_LUTHIER_SHOP", loc_name="Bramwell Strings Luthier Workshop") is False
    assert is_exterior_setting("LOC_AUDITORIUM", loc_name="Madison County High School Auditorium") is False


def test_hip_level_staging_adapts_by_location_archetype() -> None:
    fg_ext, ang_ext, tag_ext = hip_level_staging_for_location(
        "LOC_MILEPOST_114",
        loc_name="Highway M-28 Snowbank Drift",
        is_exterior=True,
        subject_label="Craig",
    )
    assert "workbench" not in fg_ext.lower() and "tools" not in fg_ext.lower()
    assert "workbench" not in ang_ext.lower() and "tools" not in ang_ext.lower()
    assert tag_ext == "EXT_HIP"

    fg_din, ang_din, tag_din = hip_level_staging_for_location(
        "LOC_DINER_FLOOR",
        loc_name="Copper Pine Diner Main Dining Floor & Counter",
        is_exterior=False,
        subject_label="Wanda",
    )
    assert "workbench" not in fg_din.lower() and "tools" not in fg_din.lower()
    assert "diner counter" in fg_din.lower()
    assert "counter-level" in ang_din.lower()
    assert tag_din == "COUNTER_HIP"

    fg_aud, ang_aud, tag_aud = hip_level_staging_for_location(
        "LOC_AUDITORIUM",
        loc_name="Madison County High School Auditorium",
        is_exterior=False,
        subject_label="Lila",
        variant="solo",
    )
    assert "workbench" not in fg_aud.lower() and "tools" not in fg_aud.lower()
    assert "table-level" in ang_aud.lower()
    assert tag_aud == "TABLE_HIP"

    fg_shop, ang_shop, tag_shop = hip_level_staging_for_location(
        "LOC_LUTHIER_SHOP",
        loc_name="Bramwell Strings Luthier Workshop",
        is_exterior=False,
        subject_label="Preston",
    )
    assert "workbench" in fg_shop.lower()
    assert "workbench hip-level" in ang_shop.lower()
    assert tag_shop == "WORKBENCH"


def test_live_action_pass_keyframe_and_flow_never_leak_workbench_or_room_to_exterior_or_diner(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "assets" / "anchors").mkdir(parents=True)
    (proj / "assets" / "setups").mkdir(parents=True)
    bible = {
        "world_rules": {"cinematic_camera_v2": True},
        "characters": [
            {"id": "CHAR_WANDA", "name": "Wanda", "look_verbatim": "a 54-year-old woman in a diner apron"},
            {"id": "CHAR_CRAIG", "name": "Craig", "look_verbatim": "a 49-year-old man in a tan canvas jacket"},
        ],
        "locations": [
            {
                "id": "LOC_PARKING_LOT",
                "name": "Copper Pine Gravel Parking Lot & Storm Vestibule",
                "look_verbatim": "Snow-covered gravel parking lot outside the diner neon window at night",
            },
            {
                "id": "LOC_DINER_FLOOR",
                "name": "Copper Pine Diner Main Dining Floor & Counter",
                "look_verbatim": "Warm Formica counter and vinyl booths inside a 1970s roadside diner",
            },
        ],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "SC01",
            "location": "LOC_PARKING_LOT",
            "characters_present": ["CHAR_CRAIG"],
            "primary_character_id": "CHAR_CRAIG",
            "action_summary": "Craig leans near the truck hood in the blowing snow.",
            "duration_s": 8,
        },
        {
            "beat_id": "B02",
            "scene_id": "SC01",
            "location": "LOC_PARKING_LOT",
            "characters_present": ["CHAR_CRAIG"],
            "primary_character_id": "CHAR_CRAIG",
            "action_summary": "Craig checks the rig bumper in the snow.",
            "duration_s": 8,
        },
        {
            "beat_id": "B03",
            "scene_id": "SC01",
            "location": "LOC_PARKING_LOT",
            "characters_present": ["CHAR_CRAIG", "CHAR_WANDA"],
            "primary_character_id": "CHAR_WANDA",
            "speaker": "CHAR_WANDA",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Come inside before the diesel gels up.",
            "action_summary": "Wanda steps out into the lot toward Craig.",
            "duration_s": 8,
        },
        {
            "beat_id": "B04",
            "scene_id": "SC02",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_WANDA"],
            "primary_character_id": "CHAR_WANDA",
            "speaker": "CHAR_WANDA",
            "dialogue": "Fresh pot is already on the burner.",
            "action_summary": "Wanda stands behind the coffee counter.",
            "duration_s": 8,
        },
        {
            "beat_id": "B05",
            "scene_id": "SC02",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_WANDA"],
            "primary_character_id": "CHAR_WANDA",
            "action_summary": "Wanda steadies a ceramic mug at the coffee counter.",
            "duration_s": 8,
        },
    ]
    plan_cinematic_coverage(beats, bible=bible)

    for b in beats:
        ang_l = (b.get("camera_angle") or "").lower()
        fg_l = (b.get("foreground_element") or "").lower()
        assert "workbench" not in ang_l and "skimming past tools" not in ang_l
        assert "workbench" not in fg_l and "tools/equipment" not in fg_l

    # Exterior arrival beat B03 must use outdoor approach, never indoor entry threshold jamb
    b3 = beats[2]
    assert "entry threshold" not in (b3.get("camera_angle") or "").lower()
    assert "entry threshold" not in (b3.get("opening_state") or "").lower()
    assert "doorway and existing interior cast" not in (b3.get("foreground_element") or "").lower()
    assert "without indoor doorway frames" in (b3.get("foreground_element") or "").lower()

    # KeyframeComposer on exterior Wide / Medium-Wide shots must never emit room architecture / furniture visible
    shots_for_kf = []
    for idx, b in enumerate(beats[:3], 1):
        s = dict(b)
        s["shot_id"] = f"SHOT_{idx:03d}_CH01"
        s["keyframe_key"] = f"KF_SHOT_{idx:03d}_CH01"
        shots_for_kf.append(s)
    manifest = {"shots": shots_for_kf}
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    stills = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    assert len(stills) >= 1
    for st in stills:
        cp_low = st.prompt.lower()
        assert "room architecture" not in cp_low
        assert "room geography" not in cp_low
        assert "furniture visible" not in cp_low
        assert "entry threshold" not in cp_low
        assert "workbench" not in cp_low

    # Flow bridge on exterior arrival shot must also stay indoor-free
    flow_kf = build_flow_keyframe_prompt(shots_for_kf[2], story_bible=bible)
    flow_vid = build_flow_cinema_prompt(shots_for_kf[2], story_bible=bible, beat=beats[2])
    assert "entry threshold" not in flow_kf.lower()
    assert "room tone" not in flow_vid.lower()
