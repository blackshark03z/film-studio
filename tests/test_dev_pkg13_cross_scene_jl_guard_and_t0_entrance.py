"""Dev Package #13 tests:
1. `jl_speech.laps_for_boundaries` (`editorial_v5=True`) keeps rich intra-scene L-cut bridges (`0.85s..1.25s`)
   across silent reactions/prop inserts within the same scene while capping cross-scene / cross-location
   tail bleed to `0.08s` (`CROSS_SCENE_TAIL_MAX_S`) when no word crosses the cut.
2. T0 keyframe prompts in BOTH `KeyframeComposer.plan_missing_scene_keyframes` and
   `flow_film_bridge.build_flow_keyframe_prompt` stage `blocking.enter_side` arrivals at the doorway/frame
   edge with open interior depth ahead (preventing mid-room teleportation in `00.png`).
3. `KeyframeComposer.build_contact_sheet(..., max_side=1280)` caps contact sheet dimensions cleanly.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image
import pytest

from muse_studio.core import flow_film_bridge as ffb
from muse_studio.core import jl_speech as jl
from muse_studio.core.keyframe_composer import KeyframeComposer


def test_cross_scene_jl_guard_prevents_old_location_room_bleed_while_keeping_intra_scene_bridge():
    # Intra-scene (same location LOC_KITCHEN): spoken -> silent reaction gets 0.85s L-cut bridge!
    intra_laps = jl.laps_for_boundaries(
        [
            {
                "trim_in": 0.5,
                "clip_dur": 2.4,
                "raw_dur": 6.0,
                "words": [{"start": 0.7, "end": 2.6}],
                "shot": {"scene_id": "S01", "location": "LOC_KITCHEN", "dialogue": "Stay right here."},
            },
            {
                "trim_in": 0.0,
                "clip_dur": 2.0,
                "raw_dur": 4.0,
                "words": [],
                "shot": {"scene_id": "S01", "location": "LOC_KITCHEN", "dialogue": ""},
            },
        ],
        editorial_v5=True,
    )
    assert intra_laps[0]["post_lap_max_s"] == pytest.approx(0.85)

    # Cross-scene (LOC_KITCHEN -> LOC_COURTHOUSE): old kitchen room tone is capped at 0.08s anti-click!
    cross_laps = jl.laps_for_boundaries(
        [
            {
                "trim_in": 0.5,
                "clip_dur": 2.4,
                "raw_dur": 6.0,
                "words": [{"start": 0.7, "end": 2.6}],
                "shot": {"scene_id": "S01", "location": "LOC_KITCHEN", "dialogue": "Stay right here."},
            },
            {
                "trim_in": 0.0,
                "clip_dur": 3.0,
                "raw_dur": 5.0,
                "words": [],
                "shot": {"scene_id": "S02", "location": "LOC_COURTHOUSE", "dialogue": ""},
            },
        ],
        editorial_v5=True,
    )
    assert cross_laps[0]["post_lap_max_s"] == pytest.approx(jl.CROSS_SCENE_TAIL_MAX_S)


def test_t0_keyframe_entrance_staging_in_muse_and_flow_plus_contact_sheet_max_side(tmp_path: Path):
    bible = {
        "title": "Threshold Proof",
        "world_rules": {"cinematic_camera_v2": True},
        "characters": [
            {
                "id": "CHAR_BRENDA",
                "name": "Brenda",
                "look_verbatim": "a 48-year-old woman with short silver-streaked hair",
                "wardrobe_by_chapter": {"CH01": "a navy fleece jacket"},
            }
        ],
        "locations": [
            {"id": "LOC_FREEZER", "name": "Walk-In Freezer", "look_verbatim": "frost-lined walk-in freezer"}
        ],
    }
    shot = {
        "shot_id": "SHOT_003",
        "keyframe_key": "KF_S02_ARRIVE",
        "chapter_id": "CH01",
        "location": "LOC_FREEZER",
        "characters_present": ["CHAR_BRENDA"],
        "primary_character_id": "CHAR_BRENDA",
        "framing": "Medium Wide Shot",
        "camera_angle": "35mm medium-wide entry threshold angle",
        "action_summary": "Brenda walks into the frost-lined walk-in freezer.",
        "opening_state": "Brenda steps across the entry threshold into the space with purposeful momentum, hands at sides.",
        "blocking": {
            "in_frame": ["CHAR_BRENDA"],
            "enters": ["CHAR_BRENDA"],
            "enter_side": {"CHAR_BRENDA": "left"},
            "screen_positions": {"CHAR_BRENDA": "screen-left"},
        },
    }
    planned = KeyframeComposer.plan_missing_scene_keyframes(bible, {"shots": [shot]}, tmp_path)
    assert len(planned) == 1
    assert "Threshold entrance T0 staging:" in planned[0].prompt
    assert "screen-left entry threshold stepping inward" in planned[0].prompt

    flow_kf_prompt = ffb.build_flow_keyframe_prompt(shot, story_bible=bible, kept_char_ids=["CHAR_BRENDA"])
    assert "Threshold entrance T0 staging:" in flow_kf_prompt
    assert "screen-left entry threshold stepping inward" in flow_kf_prompt

    # Contact sheet max_side=1280 downscales cleanly from 1920px width
    imgs = []
    for k in range(8):
        p = tmp_path / f"kf_{k:02d}.png"
        Image.new("RGB", (640, 360), (40 + k * 10, 60, 80)).save(p)
        imgs.append(p)
    sheet_p = KeyframeComposer.build_contact_sheet(imgs, tmp_path / "sheet_1280.jpg", cols=4, max_side=1280)
    assert sheet_p is not None and sheet_p.is_file()
    with Image.open(sheet_p) as im:
        assert max(im.size) <= 1280
