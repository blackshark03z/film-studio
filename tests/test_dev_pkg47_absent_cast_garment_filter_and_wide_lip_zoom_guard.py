"""Dev Package #47: Absent-cast garment prop custody filter & wide-shot anti-lip-zoom guard.

Covers real production defects discovered on E8 (`at_twenty_below_a_night_cook`):
1. `KF_SHOT_011_CH01`: `PROP_PLOW_PATCH` ("Hi-vis county orange winter parka with salt-faded silver stripes and
   stitched navy 'MARQUETTE COUNTY — PLOW 47' patch") had state `"collar_zipped_high_in_booth"`, which leaked into
   Craig's solo counter still via `Starting state (first frame, before the action): ...`, dressing Craig in Chloe's
   orange parka instead of his tan duck-canvas jacket. `still_scope.garment_belongs_only_to_absent_cast` and
   `KeyframeComposer` must strip worn garments belonging exclusively to absent cast while keeping them when the
   wearing character IS in frame or when folded/hanging loose on set.
2. `SHOT_004_CH01` & `SHOT_006_CH01`: Wide / Medium-Wide shots under `cinematic_camera_v2` / `editorial_continuity_v5`
   must emit `"holding the exact opening wide camera distance"` instead of `"clear view of lips"` in `[0-0.5s]` so
   video generators do not punch 2.5x closer into a close-up at `0.5s..2.0s` (while preserving legacy `"clear view of lips"`
   on Medium/Close shots and legacy bibles).
"""
from __future__ import annotations

import json
from pathlib import Path

from muse_studio.core import still_scope
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _e8_style_bible(*, cinema_v2: bool = True) -> dict:
    return {
        "world_rules": {
            "causal_state_v1": True,
            "still_scope_v1": True,
            **({"cinematic_camera_v2": True, "editorial_continuity_v5": True} if cinema_v2 else {}),
        },
        "characters": [
            {
                "id": "CHAR_CRAIG",
                "name": "Craig Donovan",
                "look_verbatim": "49-year-old white man wearing a thick tan duck-canvas work jacket over a dark green flannel shirt",
            },
            {
                "id": "CHAR_CHLOE",
                "name": "Chloe Halvorsen",
                "look_verbatim": "15-year-old girl wearing an oversized hi-vis county orange winter parka with faded silver stripes",
            },
        ],
        "locations": [
            {"id": "LOC_DINER_FLOOR", "name": "Copper Pine Diner Floor", "look_verbatim": "Warm 1960s highway diner"}
        ],
        "props_ledger": [
            {
                "id": "PROP_PLOW_PATCH",
                "name": "Hi-vis county orange winter parka with salt-faded silver stripes and stitched navy 'MARQUETTE COUNTY — PLOW 47' patch",
                "description": "Hi-vis county orange winter parka with salt-faded silver stripes",
                "keywords": ["parka", "plow patch"],
            }
        ],
    }


def test_absent_cast_worn_garment_is_stripped_from_other_character_solo_still(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "assets" / "anchors").mkdir(parents=True)
    (proj / "assets" / "setups").mkdir(parents=True)
    bible = _e8_style_bible(cinema_v2=True)
    kf_ctx = (
        "Starting state (first frame, before the action): "
        "Hi-vis county orange winter parka with salt-faded silver stripes and stitched navy 'MARQUETTE COUNTY — PLOW 47' patch: "
        "collar_zipped_high_in_booth."
    )
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_011_CH01",
                "keyframe_key": "KF_SHOT_011_CH01",
                "beat_id": "B011",
                "chapter_id": "CH01",
                "location": "LOC_DINER_FLOOR",
                "framing": "Medium Wide Shot",
                "characters_present": ["CHAR_CRAIG"],
                "primary_character_id": "CHAR_CRAIG",
                "action_summary": "Craig leans at the diner counter.",
                "kf_context": kf_ctx,
                "state_in": {"PROP_PLOW_PATCH": "collar_zipped_high_in_booth"},
            },
            {
                "shot_id": "SHOT_012_CH01",
                "keyframe_key": "KF_SHOT_012_CH01",
                "beat_id": "B012",
                "chapter_id": "CH01",
                "location": "LOC_DINER_FLOOR",
                "framing": "Medium Wide Shot",
                "characters_present": ["CHAR_CHLOE"],
                "primary_character_id": "CHAR_CHLOE",
                "action_summary": "Chloe sits quietly in Booth 6.",
                "kf_context": kf_ctx,
                "state_in": {"PROP_PLOW_PATCH": "collar_zipped_high_in_booth"},
            },
        ]
    }
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    stills = {it.kf_id: it.prompt for it in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)}
    # Craig's solo still MUST NOT mention Chloe's orange PLOW 47 parka!
    assert "orange winter parka" not in stills["KF_SHOT_011_CH01"].lower()
    assert "plow 47" not in stills["KF_SHOT_011_CH01"].lower()
    # Chloe's still keeps her own parka!
    assert "orange winter parka" in stills["KF_SHOT_012_CH01"].lower()

    # Loose folded garment on counter remains visible even when owner is absent
    loose_shot = dict(manifest["shots"][0], state_in={"PROP_PLOW_PATCH": "folded on the counter beside Craig"})
    assert still_scope.garment_belongs_only_to_absent_cast(
        bible, loose_shot, bible["props_ledger"][0], "folded on the counter beside Craig"
    ) is False


def test_wide_shots_under_cinema_v2_avoid_clear_view_of_lips_zoom_trigger() -> None:
    bible = _e8_style_bible(cinema_v2=True)
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH01",
            "location": "LOC_DINER_FLOOR",
            "framing": "Medium Wide Shot",
            "characters_present": ["CHAR_CRAIG", "CHAR_CHLOE"],
            "primary_character_id": "CHAR_CRAIG",
            "speaker": "CHAR_CRAIG",
            "addressee": "CHAR_CHLOE",
            "dialogue": "Keep the truck idling outside.",
            "action_summary": "Craig stands by the counter.",
            "duration_s": 8,
        },
        {
            "beat_id": "B02",
            "chapter_id": "CH01",
            "location": "LOC_DINER_FLOOR",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_CRAIG"],
            "primary_character_id": "CHAR_CRAIG",
            "speaker": "CHAR_CRAIG",
            "dialogue": "I checked that latch myself.",
            "action_summary": "Craig speaks firmly.",
            "duration_s": 8,
        },
    ]
    compiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]
    assert "clear view of lips" not in compiled[0]["compiled_prompt"].lower()
    assert "holding the exact opening wide camera distance" in compiled[0]["compiled_prompt"].lower()
    assert "clear view of lips" in compiled[1]["compiled_prompt"].lower()


def test_video_compiler_strips_absent_cast_worn_garment_from_prop_continuity() -> None:
    """Dev Package #52: when Craig's solo dialogue mentions 'road parka', Chloe's worn orange
    `PLOW 47` parka (`collar_zipped_high_in_booth`) must NOT be injected into Craig's solo video
    prompt as `Prop continuity (...)`, which caused a phantom Chloe to materialize in Booth 6.
    """
    bible = _e8_style_bible(cinema_v2=True)
    bible["props_ledger"][0]["state_tracking"] = {"CH01": "collar_zipped_high_in_booth"}
    beats = [
        {
            "beat_id": "B011",
            "chapter_id": "CH01",
            "location": "LOC_DINER_FLOOR",
            "framing": "Medium Wide Shot",
            "characters_present": ["CHAR_CRAIG"],
            "primary_character_id": "CHAR_CRAIG",
            "speaker": "CHAR_CRAIG",
            "dialogue": "Ordering supper, kid, or hiding out? Where'd you get a road parka?",
            "action_summary": "Craig leans by the counter speaking gruffly.",
            "duration_s": 8,
        },
        {
            "beat_id": "B012",
            "chapter_id": "CH01",
            "location": "LOC_DINER_FLOOR",
            "framing": "Medium Wide Shot",
            "characters_present": ["CHAR_CHLOE"],
            "primary_character_id": "CHAR_CHLOE",
            "action_summary": "Chloe sits quietly in the corner booth.",
            "duration_s": 6,
        },
    ]
    shots = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]
    assert "orange winter parka" not in shots[0]["compiled_prompt"].lower()
    assert "plow 47" not in shots[0]["compiled_prompt"].lower()
    assert "orange winter parka" in shots[1]["compiled_prompt"].lower()

