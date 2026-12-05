"""Tests for `muse_studio.core.cs_handoff_importer` (`fs_handoff/1` hash lock & project compilation)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from muse_studio.core.cs_handoff_importer import (
    HANDOFF_SCHEMA_ID,
    compute_dialogue_lock_sha256,
    compute_story_truth_sha256,
    import_fs_handoff_project,
    verify_handoff_contract,
)


def _sample_handoff() -> dict:
    utts = [
        {
            "utt_id": "U001",
            "beat_id": "B001",
            "scene_id": "S01",
            "role": "narration",
            "speaker_id": "NARRATOR",
            "speaker_name": "NARRATOR",
            "addressee": "VO",
            "listener_anchor": "",
            "text": "At nine thirty-five PM, thirty years of shipyard discipline met an unbolted turbine rig.",
            "emotion": "reflective",
            "pause_after_ms": 300,
            "track_owner": "voice_studio_tts",
            "estimated_start_s": 0.15,
            "estimated_end_s": 5.4,
        },
        {
            "utt_id": "U002",
            "beat_id": "B002",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_CALVIN",
            "speaker_name": "Calvin Brooks",
            "addressee": "CHAR_VAUGHN",
            "listener_anchor": "Vaughn stiffens beside the bench.",
            "text": "That brass bore gauge reads twelve thousandths out of round.",
            "emotion": "calm",
            "pause_after_ms": 200,
            "track_owner": "video_native",
            "estimated_start_s": 7.0,
            "estimated_end_s": 11.2,
        },
    ]
    payload = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": "st_test01",
        "channel_id": "wanglin08ma",
        "rev_no": 4,
        "source_ir_schema_version": "1.1",
        "title": "The Brass Bore Gauge",
        "cs_audio_mode": "hybrid_narrated",
        "fs_audio_mode": "hybrid_narrated",
        "locale_context": {"locale": "en-US", "jurisdiction": "US"},
        "packaging_directives": {"respect_beat_trim_on_hybrid_vo": True, "include_narration_in_srt": False},
        "needs_backfill": False,
        "backfill_reasons": [],
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "prop_id_map": {"prop_gauge": "PROP_GAUGE"},
        "treatment": {"theme": "Craft integrity over institutional shortcuts"},
        "cast": [
            {
                "id": "CHAR_CALVIN",
                "name": "Calvin Brooks",
                "age": 61,
                "gender": "male",
                "role_archetype": "Master machinist",
                "profession": "Night custodian",
                "look_verbatim": "61-year-old Black American man in slate-gray work shirt.",
                "wardrobe_by_chapter": {"CH01": "Slate-gray work shirt."},
                "voice_profile": "steady baritone",
            },
            {
                "id": "CHAR_VAUGHN",
                "name": "Prof. Vaughn",
                "age": 51,
                "gender": "male",
                "role_archetype": "Department chair",
                "profession": "Professor",
                "look_verbatim": "51-year-old white man in charcoal tweed coat.",
                "wardrobe_by_chapter": {"CH01": "Charcoal tweed coat."},
                "voice_profile": "clipped baritone",
            },
        ],
        "locations": [
            {
                "id": "LOC_LAB",
                "name": "Turbine Test Lab",
                "look_verbatim": "High-bay engineering lab with blue turbine test rig and maple workbench.",
                "ambient_sound": "low transformer hum and rain",
                "lighting_mood": "cool_fluorescent_industrial",
            }
        ],
        "props": [
            {
                "id": "PROP_GAUGE",
                "name": "Brass Bore Gauge",
                "kind": "tool",
                "look": "Polished vintage brass dial bore gauge in cedar case",
                "initial_state": "Resting open on bench",
                "keywords": ["bore gauge", "brass"],
                "must_show": True,
                "locations": ["LOC_LAB"],
                "state_by_beat": {"B001": "Resting open on maple bench"},
                "holder_by_beat": {"B001": "none"},
            }
        ],
        "story_calendar": [{"story_day": 1, "scene_ids": ["S01"]}],
        "scene_weather": {"S01": "rain"},
        "knowledge_facts": [],
        "motifs": [],
        "must_show_evidence": [],
        "utterances": utts,
        "scenes": [
            {
                "scene_id": "S01",
                "chapter_id": "CH01",
                "heading": "INT. BAY C TURBINE TEST LAB - NIGHT",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "weather": "rain",
                "value_shift": {"from": "quiet", "to": "conflict"},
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
                "location_id": "LOC_LAB",
                "characters_present": ["CHAR_CALVIN", "CHAR_VAUGHN"],
                "speaker_id": None,
                "speaker_name": None,
                "addressee": None,
                "listener_anchor": "",
                "action_summary": "Time-lapse calibrating and measuring each bearing journal beside the brass bore gauge.",
                "pre_action": "",
                "pre_action_s": 0.0,
                "duration_s": 10,
                "target_trim_duration_s": 6.5,
                "estimated_screen_s": 6.5,
                "utterance_ids": ["U001"],
                "prop_states": {"PROP_GAUGE": "Resting open on maple bench"},
                "prop_holders": {"PROP_GAUGE": "BENCH"},
                "fs_holder_tracking": {"PROP_GAUGE": "none"},
                "prop_placements": {"PROP_GAUGE": "BENCH"},
                "value_shift": {"from": "quiet", "to": "conflict"},
                "is_scene_turn": False,
                "framing_hint": "Wide Shot",
            },
            {
                "beat_id": "B002",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "location_id": "LOC_LAB",
                "characters_present": ["CHAR_CALVIN", "CHAR_VAUGHN"],
                "speaker_id": "CHAR_CALVIN",
                "speaker_name": "Calvin Brooks",
                "addressee": "CHAR_VAUGHN",
                "listener_anchor": "Vaughn stiffens beside the bench.",
                "action_summary": "Calvin points calmly toward the brass dial face.",
                "pre_action": "",
                "pre_action_s": 0.0,
                "duration_s": 10,
                "target_trim_duration_s": 7.5,
                "estimated_screen_s": 7.5,
                "utterance_ids": ["U002"],
                "prop_states": {},
                "prop_holders": {},
                "fs_holder_tracking": {},
                "prop_placements": {},
                "value_shift": {"from": "quiet", "to": "conflict"},
                "is_scene_turn": True,
                "framing_hint": "Medium Shot",
            },
        ],
    }
    payload["dialogue_lock_sha256"] = compute_dialogue_lock_sha256(utts)
    payload["story_truth_sha256"] = compute_story_truth_sha256(payload)
    return payload


def test_importer_verifies_hashes_and_compiles_stabilized_project(tmp_path: Path) -> None:
    ho = _sample_handoff()
    assert verify_handoff_contract(ho) == []

    # Tampered text triggers hash mismatch refusal
    bad = copy.deepcopy(ho)
    bad["utterances"][1]["text"] = "Tampered line."
    with pytest.raises(ValueError, match="DIALOGUE_LOCK_SHA256_MISMATCH"):
        import_fs_handoff_project(bad, tmp_path / "bad_proj")

    res = import_fs_handoff_project(ho, tmp_path / "brass_proj")
    assert res["shot_count"] == 2
    assert res["narration_count"] == 1

    bible = json.loads(Path(res["story_bible"]).read_text(encoding="utf-8"))
    assert bible["world_rules"]["camera_stabilize_v1"] is True
    assert bible["world_rules"]["cinematic_camera_v2"] is True
    assert bible["world_rules"]["flow_native_all_v1"] is True
    assert bible["world_rules"]["flow_duration_plan_v1"] is True
    assert bible["world_rules"]["name_tag_text_only_v1"] is True
    assert bible["film_title"] == "The Brass Bore Gauge"

    manifest = json.loads(Path(res["shots_manifest"]).read_text(encoding="utf-8"))
    s1, s2 = manifest["shots"]
    assert s1["audio_mode"] == "NATIVE_OFFSCREEN_VO"
    assert s1["offscreen_narrator"] is True
    assert s1["speaker"] == "OFFSCREEN_NARRATOR"
    assert s1["speaker_id"] == "NARRATOR"
    assert "steady warm baritone voice says:" in s1["compiled_prompt"]
    assert s1["camera_angle"]
    assert s1["scene_card_overlay"] == "BAY C TURBINE TEST LAB - NIGHT"
    assert s2["blocking"]["marks"]["CHAR_CALVIN"]["side"] == "left"
    assert s2["blocking"]["marks"]["CHAR_VAUGHN"]["side"] == "right"

    # Legacy opt-out flow_native_all=False routes narration to HYBRID_VO cleanly
    res_hybrid = import_fs_handoff_project(ho, tmp_path / "brass_proj_hybrid", flow_native_all=False)
    b_hyb = json.loads(Path(res_hybrid["story_bible"]).read_text(encoding="utf-8"))
    assert b_hyb["world_rules"]["flow_native_all_v1"] is False
    m_hyb = json.loads(Path(res_hybrid["shots_manifest"]).read_text(encoding="utf-8"))
    assert m_hyb["shots"][0]["audio_mode"] == "HYBRID_VO"
    assert m_hyb["shots"][0]["speed_factor"] == 1.35

    # Legacy v1 lock-off mode still defaults to static when cinematic_camera_v2 is disabled
    res_v1 = import_fs_handoff_project(
        ho, tmp_path / "brass_proj_v1", flow_native_all=False, extra_world_rules={"cinematic_camera_v2": False}
    )
    m_v1 = json.loads(Path(res_v1["shots_manifest"]).read_text(encoding="utf-8"))
    assert m_v1["shots"][0]["post_camera_motion"] == "static"
