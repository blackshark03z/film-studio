"""Regression suite for Dev Package #31 (film-lesson from E8 `SHOT_131_CH05` / `LOC_MILEPOST_114`):
1. `cinematic_camera_v2.plan_cinematic_coverage`:
   - Exterior locations (`LOC_MILEPOST_114`, `EXT. HIGHWAY`, etc.) never receive indoor
     `"entry threshold jamb anchoring depth between doorway and existing interior cast"` or
     `"architectural foreground threshold or structural bay frame"`, using natural outdoor
     approach/terrain foreground depth instead.
   - Interior locations (`LOC_DINER_KITCHEN`, `INT. OFFICE`, etc.) preserve the exact architectural
     entry-threshold doorway framing.
2. `keyframe_composer.KeyframeComposer.plan_missing_scene_keyframes`:
   - Exterior `enter_side` T0 notes emit `"Exterior approach T0 staging: ... (no indoor doorway or wooden doorjamb)"`
     instead of `"open room depth ahead"`.
"""
from __future__ import annotations

import json
from pathlib import Path

from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage
from muse_studio.core.keyframe_composer import KeyframeComposer


def test_exterior_arrival_and_establishing_never_inject_indoor_doorway_jamb() -> None:
    bible = {
        "characters": [
            {"id": "CHAR_CRAIG", "name": "Craig Donovan", "axis_gaze": "looking screen-left"},
            {"id": "CHAR_BRENDA", "name": "Brenda", "axis_gaze": "looking screen-right"},
        ],
        "locations": [
            {"id": "LOC_MILEPOST_114", "name": "Milepost 114 Snowy Highway Ditch", "description": "Outdoor rural highway ditch in blowing night snow"},
            {"id": "LOC_DINER_FLOOR", "name": "Copper Pine Diner Interior", "description": "Indoor diner counter and booths"},
        ],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "SC_EXT",
            "location": "LOC_MILEPOST_114",
            "characters_present": [],
            "action_summary": "Snow blows across the highway guardrail above the steep ditch.",
            "dialogue": "",
        },
        {
            "beat_id": "B02",
            "scene_id": "SC_EXT",
            "location": "LOC_MILEPOST_114",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda shines her flashlight down the snowy embankment.",
            "dialogue": "",
        },
        {
            "beat_id": "B03",
            "scene_id": "SC_EXT",
            "location": "LOC_MILEPOST_114",
            "characters_present": ["CHAR_BRENDA", "CHAR_CRAIG"],
            "scene_events": [{"character_id": "CHAR_CRAIG", "type": "enter"}],
            "action_summary": "Craig arrives down the snowy ditch bank carrying a yellow tow-strap.",
            "dialogue": "",
        },
        {
            "beat_id": "B04",
            "scene_id": "SC_INT",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda stands inside near the counter.",
            "dialogue": "",
        },
        {
            "beat_id": "B05",
            "scene_id": "SC_INT",
            "location": "LOC_DINER_FLOOR",
            "characters_present": ["CHAR_BRENDA", "CHAR_CRAIG"],
            "scene_events": [{"character_id": "CHAR_CRAIG", "type": "enter"}],
            "action_summary": "Craig steps inside through the diner doorway.",
            "dialogue": "",
        },
    ]
    plan_cinematic_coverage(beats, bible=bible)

    # B01 exterior establishing -> terrain foreground, no structural bay frame
    assert "natural terrain or environmental foreground" in beats[0]["foreground_element"]
    assert "bay frame" not in beats[0]["foreground_element"]

    # B03 exterior arrival -> outdoor approach, NO doorway / interior cast!
    assert "without indoor doorway frames" in beats[2]["foreground_element"]
    assert "doorway and existing interior cast" not in beats[2]["foreground_element"]
    assert "exterior approach angle" in beats[2]["camera_angle"]

    # B05 interior arrival -> preserves architectural doorway entry threshold!
    assert beats[4]["foreground_element"] == "entry threshold jamb anchoring depth between doorway and existing interior cast"


def test_keyframe_composer_exterior_enter_side_avoids_room_doorjamb_wording(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "assets" / "anchors").mkdir(parents=True)
    (proj / "assets" / "setups").mkdir(parents=True)
    bible = {
        "world_rules": {"cinematic_camera_v2": True},
        "characters": [
            {"id": "CHAR_CRAIG", "name": "Craig", "look_verbatim": "49-year-old man in tan canvas jacket", "axis_gaze": "looking screen-left"}
        ],
        "locations": [
            {"id": "LOC_MILEPOST_114", "name": "Milepost 114 Highway Ditch", "visual_dna": "Snowy pine ditch along night highway"}
        ],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_131_CH05",
                "keyframe_key": "KF_SHOT_131_CH05",
                "beat_id": "B131",
                "chapter_id": "CH05",
                "location": "LOC_MILEPOST_114",
                "framing": "Medium Wide Shot",
                "characters_present": ["CHAR_CRAIG"],
                "primary_character_id": "CHAR_CRAIG",
                "action_summary": "Craig anchors the yellow tow-strap around a pine trunk.",
                "blocking": {"in_frame": ["CHAR_CRAIG"], "enter_side": {"CHAR_CRAIG": "right"}},
            }
        ]
    }
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    items = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    assert len(items) == 1
    prompt = items[0].prompt
    assert "Exterior approach T0 staging:" in prompt
    assert "no indoor doorway or wooden doorjamb" in prompt
    assert "open room depth ahead" not in prompt
