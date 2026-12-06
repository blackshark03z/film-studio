"""Dev Package #41: End-to-end arrival & departure causal continuity across both Muse (ScreenplayCompiler) and Flow (flow_film_bridge)."""
from __future__ import annotations

from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt
from muse_studio.core.live_action_grammar import FLAG, apply_live_action_cinematography_pass
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _sample_bible() -> dict:
    return {
        "project_title": "Arrival & Departure Test",
        "world_rules": {
            "cinematic_camera_v2": True,
            "editorial_continuity_v5": True,
            FLAG: True,
        },
        "characters": [
            {
                "id": "CHAR_WANDA",
                "name": "Wanda Pruitt",
                "look_verbatim": "58-year-old white American woman with silver-streaked chestnut hair in a low bun, wearing a burgundy fleece vest and charcoal apron",
                "visual_dna": "58-year-old white American woman with silver-streaked chestnut hair in a low bun, wearing a burgundy fleece vest and charcoal apron",
                "anchor_image": "assets/anchors/CHAR_WANDA.png",
            },
            {
                "id": "CHAR_CRAIG",
                "name": "Craig Halvorsen",
                "look_verbatim": "49-year-old white American man with trimmed reddish-gray beard, wearing a charcoal knit cap and tan duck-canvas jacket",
                "visual_dna": "49-year-old white American man with trimmed reddish-gray beard, wearing a charcoal knit cap and tan duck-canvas jacket",
                "anchor_image": "assets/anchors/CHAR_CRAIG.png",
            },
        ],
        "locations": [
            {
                "id": "LOC_DINER_FLOOR",
                "name": "Copper Pine Diner Floor",
                "look_verbatim": "Warm 1960s highway diner with red vinyl booths and frosted picture windows",
            },
            {
                "id": "LOC_PARKING_LOT",
                "name": "Snowy Diner Parking Lot",
                "look_verbatim": "Outdoor gravel parking lot in blowing night snow beside highway M-28",
            },
        ],
    }


def test_muse_screenplay_compiler_preserves_and_emits_arrival_and_departure_continuity() -> None:
    bible = _sample_bible()
    beats = [
        {
            "beat_id": "BEAT_001",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_DINER_FLOOR",
            "duration_sec": 8,
            "characters_present": ["CHAR_WANDA", "CHAR_CRAIG"],
            "speaker": "CHAR_CRAIG",
            "dialogue": "Plow rig is warmed up outside.",
            "action_summary": "Craig zips his canvas jacket by the counter.",
        },
        {
            "beat_id": "BEAT_002",
            "chapter_id": "CH01",
            "scene_id": "SC02",
            "location": "LOC_PARKING_LOT",
            "duration_sec": 8,
            "characters_present": ["CHAR_CRAIG"],
            "action_summary": "Craig steps across the plowed gravel apron toward his yellow rig.",
        },
    ]
    apply_live_action_cinematography_pass(beats, bible)
    enriched = beats
    assert enriched[0].get("scene_entry_motivate")
    assert enriched[0].get("scene_exit_motivate")

    compiled = ScreenplayCompiler.compile_shots(bible, enriched)
    shots = compiled["shots"]
    s0, s1 = shots[0], shots[1]

    # Manifest preserves structured arrival/departure fields for downstream Flow bridge & QC
    assert s0.get("scene_entry_motivate")
    assert s0.get("scene_exit_motivate")
    assert s1.get("scene_entry_motivate")

    # Muse video compiled_prompt weaves both arrival and departure continuity so characters don't stand frozen
    cp0 = s0["compiled_prompt"]
    assert "Arrival continuity:" in cp0
    assert "Departure continuity:" in cp0

    # Exterior scene arrival uses outdoor threshold language (no indoor doorway)
    cp1 = s1["compiled_prompt"]
    assert "Arrival continuity:" in cp1
    assert "doorway" not in s1["scene_entry_motivate"].lower()


def test_flow_film_bridge_emits_departure_continuity_and_sanitizes_character_names() -> None:
    bible = _sample_bible()
    shot = {
        "shot_id": "SHOT_001_CH01",
        "location": "LOC_DINER_FLOOR",
        "framing": "Medium Wide Shot",
        "duration_sec": 8,
        "primary_character_id": "CHAR_CRAIG",
        "speaker": "CHAR_CRAIG",
        "addressee_id": "CHAR_WANDA",
        "dialogue": "I am heading out to Milepost 114 now.",
        "action_summary": "Craig lifts his lantern from the counter.",
        "scene_entry_motivate": "Craig steps in from the vestibule brushing frost from his sleeves",
        "scene_exit_motivate": "Near the end of the beat, Craig turns toward the exit to motivate relocating to the parking lot",
        "continuity_link_out": "departure_to_loc_parking_lot",
        "blocking": {
            "in_frame": ["CHAR_CRAIG", "CHAR_WANDA"],
            "marks": {"CHAR_CRAIG": {"side": "left"}, "CHAR_WANDA": {"side": "right"}},
        },
    }
    prompt = build_flow_cinema_prompt(shot, story_bible=bible)
    assert "Opening state:" in prompt or "Arrival continuity:" in prompt
    assert "Departure continuity:" in prompt
    # Proper name 'Craig' outside dialogue quotes is sanitized to visual description for Flow/Veo!
    non_quoted = prompt.replace('"I am heading out to Milepost 114 now."', "")
    assert "Craig" not in non_quoted
