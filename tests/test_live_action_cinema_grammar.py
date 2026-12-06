"""Unit and integration tests for `live_action_grammar_v1` + `cinematic_camera_v2` wiring."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List
import json

from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import live_action_grammar as lag
from muse_studio.core.cs_handoff_importer import (
    HANDOFF_SCHEMA_ID,
    compute_dialogue_lock_sha256,
    compute_story_truth_sha256,
    import_fs_handoff_project,
)


def _make_mixed_thriller_beats() -> List[Dict[str, Any]]:
    return [
        {
            "beat_id": "B01",
            "scene_id": "SC01",
            "location": "GLASS_BUNKER",
            "characters_present": ["CHAR_YOOJIN", "CHAR_JEHA"],
            "speaker_id": "CHAR_YOOJIN",
            "speaker": "Yoojin",
            "dialogue": "You have nowhere left to run, so sit down and listen carefully.",
            "action_summary": "Yoojin stands looming over seated Jeha across the desk.",
            "dramatic_intensity": 4,
        },
        {
            "beat_id": "B02",
            "scene_id": "SC01",
            "location": "GLASS_BUNKER",
            "characters_present": ["CHAR_JEHA"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Cornered Jeha silently absorbs the blackmail threat, jaw clenched.",
            "dramatic_intensity": 4,
        },
        {
            "beat_id": "B03",
            "scene_id": "SC01",
            "location": "GLASS_BUNKER",
            "characters_present": ["CHAR_YOOJIN", "CHAR_JEHA"],
            "speaker_id": "CHAR_YOOJIN",
            "speaker": "Yoojin",
            "dialogue": "And the translator who died that night was Rania.",
            "action_summary": "Yoojin delivers the final revelation coldly.",
            "dramatic_intensity": 5,
            "is_scene_turn": True,
        },
        {
            "beat_id": "B04",
            "scene_id": "SC02",
            "location": "METRO_CORRIDOR",
            "characters_present": ["CHAR_ANNA"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Anna sprints down the tiled corridor fleeing her pursuers.",
            "dramatic_intensity": 4,
        },
        {
            "beat_id": "B05",
            "scene_id": "SC02",
            "location": "METRO_CORRIDOR",
            "characters_present": ["CHAR_JEHA"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Tactical guard patrols past van headlights in dark perimeter.",
            "dramatic_intensity": 3,
        },
        {
            "beat_id": "B06",
            "scene_id": "SC02",
            "location": "METRO_CORRIDOR",
            "characters_present": ["CHAR_ANNA"],
            "speaker_id": "",
            "dialogue": "",
            "action_summary": "Anna sprints across the concourse to slam coins onto the slot.",
            "dramatic_intensity": 4,
        },
    ]


def test_red_multi_limb_and_prop_action_decomposition() -> None:
    grapple_beat = {
        "beat_id": "ACT_01",
        "scene_id": "SC_HOTEL",
        "characters_present": ["CHAR_YOOJIN", "CHAR_SEJOON"],
        "dialogue": "Today I stop being polite.",
        "action_summary": "Yoojin lunges forward and shoves Sejoon onto the pillows, grappling across the bed.",
        "dramatic_intensity": 4,
    }
    decomposed = lag.decompose_red_action_to_generable_shots(grapple_beat)
    assert len(decomposed) == 3
    assert [s["shot_craft"] for s in decomposed] == [
        "kinetic_pursuit_tracking",
        "action_impact_micro_cut",
        "reaction_landing_hold",
    ]
    assert all(s["ai_generability_tier"] == "GREEN" for s in decomposed)
    assert decomposed[2]["camera_move"] == "static"
    assert decomposed[2]["dialogue"] == "Today I stop being polite."
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    for ds in decomposed:
        assert ScreenplayCompiler.beat_duration_issues(ds, allow_flow_durations=True) == []
        assert "CHAR_" not in ds["action_summary"]

    chase_prop_beat = {
        "beat_id": "ACT_02",
        "scene_id": "SC_GARAGE",
        "characters_present": ["CHAR_JEHA"],
        "dialogue": "",
        "action_summary": "Jeha sprints across the lot to retrieve the hidden device from the grass.",
    }
    prop_split = lag.decompose_red_action_to_generable_shots(chase_prop_beat)
    assert len(prop_split) == 2
    assert prop_split[0]["shot_craft"] == "kinetic_pursuit_tracking"
    assert prop_split[1]["shot_craft"] == "tactical_prop_isolation_insert"
    assert prop_split[1]["lead_face_required"] is False
    assert prop_split[1]["characters_present"] == []


def test_camera_v2_with_live_action_grammar_enforces_lockoff_and_rescues_silent_action() -> None:
    beats = _make_mixed_thriller_beats()
    # Force idx=5 (B06) into silent beat path; under live_action_grammar_v1 it must never drop Anna from in_frame
    bible = {"world_rules": {"cinematic_camera_v2": True, "live_action_grammar_v1": True}}
    cam_v2.plan_cinematic_coverage(
        beats,
        apply_duration_plan=True,
        char_names={"CHAR_YOOJIN": "Yoojin", "CHAR_JEHA": "Jeha", "CHAR_ANNA": "Anna"},
        bible=bible,
    )

    # Vertical power confrontation -> asymmetric_vertical_power_ots (or establishing on beat 0; test mid-scene too)
    assert beats[1]["shot_craft"] == "short_sided_entrapment_single"
    assert beats[1]["look_room_grammar"] == "short_sided_tension"
    assert beats[1]["post_camera_motion"] == "static"

    # Silent action beats must keep active character in frame and humanize CHAR_* IDs in camera_angle!
    for idx_act in (3, 4, 5):
        assert beats[idx_act]["shot_craft"] != "pillow_atmospheric_cutaway"
        assert len(beats[idx_act]["blocking"]["in_frame"]) >= 1
        assert "CHAR_" not in beats[idx_act]["camera_angle"]

    # Push-in scarcity: across 6 beats, at most 1 shot (the explicit scene turn B03) may use push_in
    push_count = sum(
        1 for b in beats if b.get("post_camera_motion") == "push_in" or b.get("subpixel_move") == "push_in"
    )
    assert push_count <= 1
    assert all(b.get("lighting_directive") for b in beats)

    # Audit reports 0 push-in overuse warnings on calibrated beats
    warnings = lag.audit_live_action_grammar(beats, bible)
    assert not any(w["class"] == "LIVE_PUSH_IN_OVERUSE" for w in warnings)


def test_audit_flags_push_in_spam_and_undecomposed_red_grapple() -> None:
    bad_beats = [
        {"beat_id": f"B0{i}", "camera_move": "push_in", "action_summary": "They grapple and wrestle across the floor."}
        for i in range(1, 7)
    ]
    bible = {"world_rules": {"live_action_grammar_v1": True}}
    warnings = lag.audit_live_action_grammar(bad_beats, bible)
    classes = {w["class"] for w in warnings}
    assert "LIVE_PUSH_IN_OVERUSE" in classes
    assert "LIVE_RED_MULTI_LIMB_UNDECOMPOSED" in classes


def test_cs_handoff_importer_wires_live_action_grammar_and_humanizes_ids(tmp_path: Path) -> None:
    utts = [
        {
            "utt_id": "U001",
            "beat_id": "B001",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_YOOJIN",
            "speaker_name": "Yoojin Choi",
            "addressee": "CHAR_JEHA",
            "listener_anchor": "Jeha sits motionless.",
            "text": "Sit down and listen to every word I say.",
            "emotion": "cold",
            "pause_after_ms": 200,
            "track_owner": "video_native",
            "estimated_start_s": 0.2,
            "estimated_end_s": 4.2,
        }
    ]
    payload: Dict[str, Any] = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": "st_k2_test",
        "channel_id": "wanglin08ma",
        "rev_no": 1,
        "source_ir_schema_version": "1.1",
        "title": "Glass Bunker Test",
        "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama",
        "locale_context": {"locale": "en-US", "jurisdiction": "US"},
        "packaging_directives": {"respect_beat_trim_on_hybrid_vo": True, "include_narration_in_srt": False},
        "needs_backfill": False,
        "backfill_reasons": [],
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "prop_id_map": {},
        "treatment": {"theme": "Power vs survival"},
        "cast": [
            {
                "id": "CHAR_YOOJIN",
                "name": "Yoojin Choi",
                "age": 42,
                "gender": "female",
                "role_archetype": "Strategist",
                "profession": "Executive",
                "look_verbatim": "42-year-old woman in a sharp black blazer.",
                "wardrobe_by_chapter": {"CH01": "Sharp black blazer."},
                "voice_profile": "calm contralto",
            },
            {
                "id": "CHAR_JEHA",
                "name": "Jeha Kim",
                "age": 30,
                "gender": "male",
                "role_archetype": "Operative",
                "profession": "Bodyguard",
                "look_verbatim": "30-year-old man in a dark suit.",
                "wardrobe_by_chapter": {"CH01": "Dark tailored suit."},
                "voice_profile": "low baritone",
            },
        ],
        "locations": [
            {
                "id": "LOC_BUNKER",
                "name": "Glass Bunker",
                "look_verbatim": "Underground glass briefing room with steel pillars.",
                "ambient_sound": "quiet server hum",
                "lighting_mood": "low_key_chiaroscuro",
            }
        ],
        "props": [],
        "story_calendar": [{"story_day": 1, "scene_ids": ["S01"]}],
        "scene_weather": {"S01": "clear"},
        "knowledge_facts": [],
        "motifs": [],
        "must_show_evidence": [],
        "utterances": utts,
        "scenes": [
            {
                "scene_id": "S01",
                "chapter_id": "CH01",
                "heading": "INT. GLASS BUNKER - NIGHT",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "weather": "clear",
                "value_shift": {"from": "calm", "to": "trapped"},
                "causal_link": "therefore",
                "beat_ids": ["B001", "B002"],
            }
        ],
        "beats": [
            {
                "beat_id": "B001",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "location_id": "LOC_BUNKER",
                "characters_present": ["CHAR_YOOJIN", "CHAR_JEHA"],
                "speaker_id": "CHAR_YOOJIN",
                "speaker_name": "Yoojin Choi",
                "addressee": "CHAR_JEHA",
                "listener_anchor": "Jeha sits motionless.",
                "action_summary": "Yoojin stands looming over seated Jeha across the desk.",
                "pre_action": "",
                "pre_action_s": 0.0,
                "duration_s": 8,
                "target_trim_duration_s": 5.0,
                "estimated_screen_s": 5.0,
                "utterance_ids": ["U001"],
                "prop_states": {},
                "prop_holders": {},
                "fs_holder_tracking": {},
                "prop_placements": {},
                "value_shift": {"from": "calm", "to": "threat"},
                "is_scene_turn": False,
                "framing_hint": "Over-the-Shoulder",
                "dramatic_intensity": 4,
            },
            {
                "beat_id": "B002",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "location_id": "LOC_BUNKER",
                "characters_present": ["CHAR_JEHA"],
                "speaker_id": None,
                "speaker_name": None,
                "addressee": None,
                "listener_anchor": "",
                "action_summary": "Cornered Jeha silently absorbs the blackmail threat.",
                "pre_action": "",
                "pre_action_s": 0.0,
                "duration_s": 6,
                "target_trim_duration_s": 4.0,
                "estimated_screen_s": 4.0,
                "utterance_ids": [],
                "prop_states": {},
                "prop_holders": {},
                "fs_holder_tracking": {},
                "prop_placements": {},
                "value_shift": {"from": "threat", "to": "trapped"},
                "is_scene_turn": False,
                "framing_hint": "Medium Close-up",
                "dramatic_intensity": 4,
            },
        ],
    }
    payload["dialogue_lock_sha256"] = compute_dialogue_lock_sha256(utts)
    payload["story_truth_sha256"] = compute_story_truth_sha256(payload)

    res = import_fs_handoff_project(
        payload,
        tmp_path / "k2_proj",
    )
    bible_out = json.loads(Path(res["story_bible"]).read_text(encoding="utf-8"))
    assert bible_out["world_rules"]["live_action_grammar_v1"] is True
    manifest = json.loads(Path(res["shots_manifest"]).read_text(encoding="utf-8"))
    shots = manifest["shots"]
    assert len(shots) == 2
    assert shots[1]["shot_craft"] == "short_sided_entrapment_single"
    assert shots[1]["post_camera_motion"] == "static"
    assert shots[1].get("lighting_directive")
    assert "CHAR_" not in shots[0]["camera_angle"]
    assert "CHAR_" not in shots[1]["camera_angle"]

