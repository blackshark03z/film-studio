"""Regression suite for Dev Package #34 (film-lesson across E8/E14/E10 exterior shots):
1. `cinematic_camera_v2.plan_cinematic_coverage`:
   - Exterior locations (including `porch`, `loading bay`, `parking lot`, `milepost`, and `look_verbatim`-described
     outdoor sets) NEVER receive indoor `_CLEAN_WALL_ANCHORS` (`plaster wall`, `booth back`, `door jamb`, `pillar`),
     indoor `doorway jamb, window mullion, or workshop beam` foreground frames, or `room geography` / `against room depth`.
   - Interior locations preserve architectural doorway/wall framing unchanged.
2. `flow_film_bridge.build_flow_keyframe_prompt` & `keyframe_composer.KeyframeComposer.plan_missing_scene_keyframes`:
   - Exterior mid-scene arrivals emit `Exterior approach T0 staging` (`no indoor doorway or wooden doorjamb`) instead of
     `Threshold entrance T0 staging ... stepping inward with open room depth ahead`, even when exterior nature is only
     stated in `look_verbatim` or uses `porch` / `loading bay`.
"""
from __future__ import annotations

from pathlib import Path

from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage
from muse_studio.core.flow_film_bridge import build_flow_keyframe_prompt
from muse_studio.core.keyframe_composer import KeyframeComposer


INDOOR_LEAK_TOKENS = (
    "plaster wall",
    "wooden booth back",
    "painted vertical door jamb",
    "doorway jamb",
    "window mullion",
    "workshop beam",
    "room depth",
    "room geography",
    "interior cast",
)


def test_cinematic_camera_v2_never_emits_indoor_walls_or_doorjambs_on_exterior_scenes() -> None:
    bible = {
        "locations": [
            {
                "id": "LOC_CANTRELL_PORCH",
                "name": "Cantrell Front Porch",
                "look_verbatim": "Weathered cedar front porch overlooking gravel driveway and rain-soaked pines.",
            },
            {
                "id": "LOC_LOADING_BAY",
                "name": "Fabrication Yard Loading Bay",
                "look_verbatim": "Open-air concrete loading bay apron beside parked flatbed trailers.",
            },
            {
                "id": "LOC_DINER_FLOOR",
                "name": "Copper Pine Diner",
                "look_verbatim": "Warm 1960s indoor highway diner with red vinyl booths and Formica counter.",
            },
        ],
        "characters": [
            {"id": "CHAR_A", "name": "Craig Donovan"},
            {"id": "CHAR_B", "name": "Brenda Vance"},
        ],
    }

    beats = [
        # Exterior solo & frame-within-a-frame & single reverse dialogue across porch & loading bay:
        {
            "shot_id": "SHOT_001",
            "scene_id": "S01",
            "location": "LOC_CANTRELL_PORCH",
            "characters_present": ["CHAR_A"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Craig stands quietly on the windswept porch scanning the driveway.",
        },
        {
            "shot_id": "SHOT_002",
            "scene_id": "S01",
            "location": "LOC_CANTRELL_PORCH",
            "characters_present": ["CHAR_A"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Seen past the porch post frame, Craig checks the latched case.",
        },
        {
            "shot_id": "SHOT_003",
            "scene_id": "S01",
            "location": "LOC_CANTRELL_PORCH",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "scene_events": [{"type": "enter", "character_id": "CHAR_B"}],
            "speaker_id": "CHAR_B",
            "dialogue": "Hold up there on the steps.",
            "action_summary": "Brenda approaches up the gravel steps toward Craig.",
        },
        {
            "shot_id": "SHOT_004",
            "scene_id": "S01",
            "location": "LOC_CANTRELL_PORCH",
            "characters_present": ["CHAR_A"],
            "speaker_id": "CHAR_A",
            "dialogue": "You came all this way in the rain?",
            "action_summary": "Craig answers steadily from the porch rail.",
        },
        {
            "shot_id": "SHOT_005",
            "scene_id": "S02",
            "location": "LOC_LOADING_BAY",
            "characters_present": ["CHAR_A"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Craig inspects the steel weld coupon along the loading bay apron.",
        },
        # Interior control beat keeps architectural framing:
        {
            "shot_id": "SHOT_006",
            "scene_id": "S03",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_A"],
            "speaker_id": "CHAR_A",
            "dialogue": "Pour another mug when you get a minute.",
            "action_summary": "Framed past the doorway arch, Craig speaks from the counter.",
        },
    ]

    plan_cinematic_coverage(beats, bible=bible)

    for ext_b in beats[:5]:
        blob = " ".join(
            str(x or "")
            for x in (
                ext_b.get("camera_angle"),
                ext_b.get("foreground_element"),
                (ext_b.get("blocking") or {}).get("spatial_anchor"),
            )
        ).lower()
        for bad in INDOOR_LEAK_TOKENS:
            assert bad not in blob, f"{ext_b['shot_id']} leaked {bad!r} into exterior metadata: {blob}"

    int_blob = " ".join(
        str(x or "")
        for x in (
            beats[5].get("camera_angle"),
            beats[5].get("foreground_element"),
        )
    ).lower()
    assert "room" in int_blob or "doorway" in int_blob or "plaster" in int_blob or "pillar" in int_blob


def test_flow_bridge_and_keyframe_composer_use_exterior_approach_for_porch_and_look_verbatim(tmp_path: Path) -> None:
    bible = {
        "world_rules": {"cinematic_camera_v2": True},
        "locations": [
            {
                "id": "LOC_FRONT_STEPS",
                "name": "Cantrell House",
                "look_verbatim": "Snow-dusted outdoor front porch and gravel yard.",
            }
        ],
        "characters": [
            {"id": "CHAR_CRAIG", "name": "Craig Donovan", "visual_description": "49-year-old bearded man", "anchor_image": "CHAR_CRAIG.png"},
        ],
    }
    shot = {
        "shot_id": "SHOT_010_CH01",
        "keyframe_key": "KF_SHOT_010_CH01",
        "chapter_id": "CH01",
        "scene_id": "S02",
        "location": "LOC_FRONT_STEPS",
        "framing": "Medium Wide Shot",
        "camera_angle": "35mm medium-wide exterior approach angle",
        "characters_present": ["CHAR_CRAIG"],
        "primary_character_id": "CHAR_CRAIG",
        "action_summary": "Craig steps onto the snow-dusted porch.",
        "blocking": {
            "in_frame": ["CHAR_CRAIG"],
            "enter_side": {"CHAR_CRAIG": "left"},
        },
    }

    flow_prompt = build_flow_keyframe_prompt(shot, story_bible=bible)
    assert "Exterior approach T0 staging" in flow_prompt
    assert "open room depth ahead" not in flow_prompt

    dirs = KeyframeComposer.ensure_asset_dirs(tmp_path)
    from PIL import Image

    Image.new("RGB", (64, 64), (80, 80, 80)).save(dirs["anchors"] / "CHAR_CRAIG.png")
    Image.new("RGB", (64, 64), (80, 80, 80)).save(dirs["setups"] / "LOC_FRONT_STEPS__master_plate.png")
    items = KeyframeComposer.plan_missing_scene_keyframes(bible, {"shots": [shot]}, tmp_path)
    assert len(items) == 1
    assert "Exterior approach T0 staging" in items[0].prompt
    assert "open room depth ahead" not in items[0].prompt
