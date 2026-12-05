"""Comprehensive Directing v3 + Turbo v2 GPU + Flow Native All (`flow_native_all_v1`) verification suite."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import cv2
import numpy as np
import pytest

from muse_studio.core import blocking as blk_mod
from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import framing_gate as fg
from muse_studio.core.cs_handoff_importer import (
    HANDOFF_SCHEMA_ID,
    compute_dialogue_lock_sha256,
    compute_story_truth_sha256,
    import_cs_handoff,
    import_fs_handoff_project,
)
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.master_assembler import MasterAssembler
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from studio_face import face_identity as sface


def _build_signed_handoff(
    *,
    beats: List[Dict[str, Any]],
    utterances: List[Dict[str, Any]],
    cast: List[Dict[str, Any]] | None = None,
    locations: List[Dict[str, Any]] | None = None,
    scenes: List[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    cast_list = cast or [
        {
            "id": "CHAR_MARCUS",
            "name": "Marcus Holt",
            "role_archetype": "Protagonist",
            "profession": "Master Machinist",
            "look_verbatim": "Weathered man in his late forties wearing a dark canvas work jacket.",
            "traits": ["measured", "steady"],
            "reaction_rules": ["stays composed under scrutiny"],
        },
        {
            "id": "CHAR_ELENA",
            "name": "Elena Vance",
            "role_archetype": "Inspector",
            "profession": "Safety Auditor",
            "look_verbatim": "Sharp-eyed woman in her thirties wearing a wool charcoal coat.",
            "traits": ["analytical"],
            "reaction_rules": ["observes without blinking"],
        },
        {
            "id": "CHAR_CHIEF",
            "name": "Chief Miller",
            "role_archetype": "Supervisor",
            "profession": "Station Chief",
            "look_verbatim": "Grey-haired man in his fifties wearing a navy turnout coat.",
            "traits": ["authoritative"],
            "reaction_rules": ["speaks with quiet command"],
        },
    ]
    locs_list = locations or [
        {
            "id": "LOC_SHOP",
            "name": "North Bay Workshop",
            "look_verbatim": "Brick-walled industrial workshop with maple workbenches and tall frosted bay windows.",
            "ambient_sound": "quiet winter wind outside frosted panes and distant shop hum",
            "lighting_mood": "overcast_northern_daylight",
        },
        {
            "id": "LOC_OFFICE",
            "name": "Records Office",
            "look_verbatim": "Narrow oak-paneled records office with hanging brass lamp and inspection ledgers.",
            "ambient_sound": "soft wall clock ticking in quiet office room",
            "lighting_mood": "warm_amber_tungsten",
        },
    ]
    scenes_list = scenes or [
        {"scene_id": "S01", "chapter_id": "CH01", "heading": "INT. NORTH BAY WORKSHOP - DAWN", "story_day": 1},
        {"scene_id": "S02", "chapter_id": "CH01", "heading": "INT. RECORDS OFFICE - DAY", "story_day": 1},
    ]
    payload: Dict[str, Any] = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": "STORY_V3_TEST",
        "channel_id": "CH_TEST",
        "rev_no": 1,
        "title": "County Line Proof",
        "cs_audio_mode": "hybrid_narrated",
        "fs_audio_mode": "hybrid_narrated",
        "ownership_policy": {"dialogue_owner": "video_native", "narration_owner": "voice_studio_tts"},
        "locale_context": {"country": "US", "language": "en-US"},
        "treatment": {"tone": "restrained realistic cinema"},
        "cast": cast_list,
        "locations": locs_list,
        "props": [
            {"id": "PROP_GAUGE", "name": "Brass Bore Gauge", "look": "Heavy brass cylinder bore gauge in oak case", "must_show": True}
        ],
        "story_calendar": [{"day": 1, "label": "Day 1"}],
        "scene_weather": {"S01": "cold overcast dawn", "S02": "crisp morning sun"},
        "scenes": scenes_list,
        "beats": beats,
        "utterances": utterances,
        "knowledge_facts": [],
        "motifs": [],
        "must_show_evidence": [],
        "needs_backfill": False,
        "backfill_reasons": [],
        "packaging_directives": {"include_narration_in_srt": True},
    }
    payload["story_truth_sha256"] = compute_story_truth_sha256(payload)
    payload["dialogue_lock_sha256"] = compute_dialogue_lock_sha256(utterances)
    return payload


def _sample_v3_handoff() -> Dict[str, Any]:
    utts = [
        {
            "utt_id": "U01",
            "beat_id": "B001",
            "speaker_id": "NARRATOR",
            "speaker_name": "Narrator",
            "role": "narration",
            "addressee": None,
            "text": "Before sunrise, Marcus checks the cold steel gauge twice along the empty bench and refuses to rush a single reading.",
            "track_owner": "voice_studio_tts",
            "emotion": "reflective",
            "pause_after_ms": 300,
        },
        {
            "utt_id": "U02",
            "beat_id": "B002",
            "speaker_id": "CHAR_MARCUS",
            "speaker_name": "Marcus Holt",
            "role": "dialogue",
            "addressee": "CHAR_ELENA",
            "text": "Hold the line.",
            "track_owner": "video_native",
            "emotion": "firm",
            "pause_after_ms": 200,
        },
        {
            "utt_id": "U03",
            "beat_id": "B003",
            "speaker_id": "CHAR_ELENA",
            "speaker_name": "Elena Vance",
            "role": "dialogue",
            "addressee": "CHAR_MARCUS",
            "text": "We have twelve separate county signatures demanding we shut the entire bay down before noon unless you prove the casing holds.",
            "track_owner": "video_native",
            "emotion": "tense",
            "pause_after_ms": 350,
        },
    ]
    beats = [
        {
            "beat_id": "B001",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "story_day": 1,
            "time_of_day": "DAWN",
            "location_id": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS"],
            "speaker_id": None,
            "speaker_name": "",
            "addressee": None,
            "utterance_ids": ["U01"],
            "action_summary": "Morning frost clings to the bay doorway while steam lifts off the steel lathe.",
            "pre_action": "",
            "pre_action_s": 0.0,
            "duration_s": 10,
            "framing_hint": "Wide Shot",
        },
        {
            "beat_id": "B002",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "story_day": 1,
            "time_of_day": "DAWN",
            "location_id": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker_name": "Marcus Holt",
            "addressee": "CHAR_ELENA",
            "listener_anchor": "across the workbench",
            "utterance_ids": ["U02"],
            "action_summary": "Marcus sets his palm firmly beside the gauge at the maple workbench.",
            "pre_action": "",
            "pre_action_s": 0.0,
            "duration_s": 10,
            "framing_hint": "Medium Wide Two-Shot",
        },
        {
            "beat_id": "B003",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "story_day": 1,
            "time_of_day": "DAWN",
            "location_id": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA",
            "speaker_name": "Elena Vance",
            "addressee": "CHAR_MARCUS",
            "listener_anchor": "facing Marcus across the bench",
            "utterance_ids": ["U03"],
            "action_summary": "Elena confronts Marcus over the inspection clipboard.",
            "pre_action": "",
            "pre_action_s": 0.0,
            "duration_s": 10,
            "framing_hint": "Over-the-Shoulder",
        },
        {
            "beat_id": "B004",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "story_day": 1,
            "time_of_day": "DAWN",
            "location_id": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS"],
            "speaker_id": None,
            "speaker_name": "",
            "addressee": None,
            "utterance_ids": [],
            "action_summary": "Snow drifts silently outside the frosted bay window over the quiet bench.",
            "pre_action": "",
            "pre_action_s": 0.0,
            "duration_s": 10,
            "framing_hint": "Static Prop Insert",
        },
    ]
    return _build_signed_handoff(beats=beats, utterances=utts)


def _make_dummy_clip(path: Path, *, duration_s: float = 1.5, width: int = 320, height: int = 180, with_audio: bool = True) -> Path:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=24:duration={duration_s:.2f}",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s:.2f}"]
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    else:
        cmd += ["-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path


# ---------------------------------------------------------------------- Deliverable 1
def test_import_cs_handoff_flow_native_all_default_and_legacy_hybrid_vo(tmp_path: Path) -> None:
    payload = _sample_v3_handoff()
    snapshot = copy.deepcopy(payload)

    # Default (flow_native_all=True): NATIVE_OFFSCREEN_VO without mutating payload or breaking lock hash
    out_native = import_cs_handoff(payload, tmp_path / "native_proj")
    assert payload == snapshot

    bible = json.loads(Path(out_native["story_bible"]).read_text(encoding="utf-8"))
    wr = bible["world_rules"]
    assert wr["flow_native_all_v1"] is True
    assert wr["cinematic_camera_v2"] is True
    assert wr["flow_duration_plan_v1"] is True
    assert wr["blocking_v1"] is True
    assert wr["causal_state_v1"] is True

    man = json.loads(Path(out_native["shots_manifest"]).read_text(encoding="utf-8"))
    s1, s2, s3, s4 = man["shots"]
    assert s1["audio_mode"] == "NATIVE_OFFSCREEN_VO"
    assert s1["offscreen_narrator"] is True
    assert s1["speaker"] == "OFFSCREEN_NARRATOR"
    assert s1["speaker_id"] == "NARRATOR"
    assert s1["voiceover_text"] == payload["utterances"][0]["text"]
    assert s1["dialogue"] == payload["utterances"][0]["text"]
    expected_lock = (
        'Off-screen voiceover by a calm, weathered 55-year-old American male narrator '
        f'in a steady warm baritone voice says: "{payload["utterances"][0]["text"]}". '
        'Any characters visible in frame keep their mouths completely closed with zero lip movement.'
    )
    assert expected_lock in s1["compiled_prompt"]
    assert s1["flow_model_hint"] == "omni_flash"
    assert 9 <= int(s1["duration_s"]) <= 15

    # Short dialogue -> discrete 6s veo_lite; Long dialogue -> omni_flash 9..15s; Silent prop/pillow -> 4s/6s veo_lite
    assert s2["duration_s"] in (4, 6, 8) and s2["flow_model_hint"] == "veo_lite"
    assert 9 <= int(s3["duration_s"]) <= 15 and s3["flow_model_hint"] == "omni_flash"
    assert s4["duration_s"] in (4, 6) and s4["flow_model_hint"] == "veo_lite"

    # Legacy opt-out via flow_native_all=False -> HYBRID_VO preserved
    out_legacy = import_fs_handoff_project(payload, tmp_path / "legacy_proj", flow_native_all=False)
    leg_bible = json.loads(Path(out_legacy["story_bible"]).read_text(encoding="utf-8"))
    assert leg_bible["world_rules"]["flow_native_all_v1"] is False
    leg_man = json.loads(Path(out_legacy["shots_manifest"]).read_text(encoding="utf-8"))
    ls1 = leg_man["shots"][0]
    assert ls1["audio_mode"] == "HYBRID_VO"
    assert not ls1.get("offscreen_narrator")
    assert ls1["voiceover_text"] == payload["utterances"][0]["text"]
    assert not ls1.get("dialogue")


def test_lossless_vo_and_directing_metadata_roundtrip_recompile(tmp_path: Path) -> None:
    payload = _sample_v3_handoff()
    for mode_flag, expected_audio in ((True, "NATIVE_OFFSCREEN_VO"), (False, "HYBRID_VO")):
        proj = tmp_path / f"rt_{mode_flag}"
        res = import_cs_handoff(payload, proj, flow_native_all=mode_flag)
        bible = json.loads(Path(res["story_bible"]).read_text(encoding="utf-8"))
        beats = json.loads(Path(res["beats"]).read_text(encoding="utf-8"))
        # Inject custom voiceover_path to prove ScreenplayCompiler preserves it natively across recompile
        beats[0]["voiceover_path"] = "assets/audio/vo_custom.wav"
        initial_shots = json.loads(Path(res["shots_manifest"]).read_text(encoding="utf-8"))["shots"]
        recompiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]

        assert len(recompiled) == len(initial_shots)
        for orig, re_s in zip(initial_shots, recompiled):
            for key in (
                "blocking",
                "transition_out",
                "camera_angle",
                "camera_setup_cache_key",
                "intentional_camera_motion",
                "director_angle_locked",
                "lead_face_required",
                "flow_model_hint",
                "continuity_role",
                "dialogue_utterances",
                "duration_s",
            ):
                assert re_s.get(key) == orig.get(key), f"mismatch on {key} ({orig['shot_id']})"
        assert recompiled[0]["audio_mode"] == expected_audio
        assert recompiled[0]["voiceover_text"] == payload["utterances"][0]["text"]
        assert recompiled[0]["voiceover_utt_ids"] == ["U01"]
        assert recompiled[0]["voiceover_path"] == "assets/audio/vo_custom.wav"
        if mode_flag:
            assert recompiled[0].get("offscreen_narrator") is True
            assert "steady warm baritone voice says:" in recompiled[0]["compiled_prompt"]


def test_duration_validation_3_to_15_and_smart_flow_model_assignment() -> None:
    # Default Muse bounds stay strictly {5, 10} when Flow duration flags are absent
    assert ScreenplayCompiler.beat_duration_issues({"duration_s": 5}) == []
    assert ScreenplayCompiler.beat_duration_issues({"duration_s": 10}) == []
    assert ScreenplayCompiler.beat_duration_issues({"duration_s": 7})
    assert ScreenplayCompiler.beat_duration_issues({"duration_s": 8})

    # When Flow duration planning is enabled (allow_flow_durations=True or flow_model_hint set), 3..15s are valid
    for d in range(3, 16):
        assert ScreenplayCompiler.beat_duration_issues({"duration_s": d}, allow_flow_durations=True) == []
        assert ScreenplayCompiler.beat_duration_issues({"duration_s": d, "flow_model_hint": "veo_lite"}) == []
    for bad_d in (2, 16, 7.5, True, "10"):
        assert ScreenplayCompiler.beat_duration_issues({"duration_s": bad_d}, allow_flow_durations=True)

    beats = [
        {"beat_id": "SIL_PILLOW", "shot_craft": "pillow_atmospheric_cutaway", "action_summary": "Snow falls outside.", "audio_mode": "SILENT_ACTION"},
        {"beat_id": "BRIDGE", "shot_craft": "env_pan_to_subject_reveal", "continuity_role": "arrival_bridge", "action_summary": "Door opens.", "audio_mode": "SILENT_ACTION"},
        {"beat_id": "SHORT_DLG", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Stay right here by the steel bench.", "pre_action_s": 0.2, "pause_after_ms": 200},
        {
            "beat_id": "LONG_VO",
            "audio_mode": "NATIVE_OFFSCREEN_VO",
            "offscreen_narrator": True,
            "voiceover_text": " ".join(["word"] * 22),
            "pre_action_s": 0.4,
            "dialogue_utterances": [{"pause_after_ms": 400}],
        },
        {
            "beat_id": "CLAMP_15",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": " ".join(["word"] * 45),
        },
    ]
    cam_v2.assign_flow_duration_and_model(beats)
    assert beats[0]["duration_s"] in (4, 6) and beats[0]["flow_model_hint"] == "veo_lite"
    assert beats[1]["duration_s"] in (6, 8) and beats[1]["flow_model_hint"] == "veo_lite"
    assert beats[2]["duration_s"] in (6, 8) and beats[2]["flow_model_hint"] == "veo_lite"
    # 22 / 2.30 + 0.4 + 0.4 + 1.25 = 11.615 -> ceil = 12 -> omni_flash
    assert beats[3]["duration_s"] == 12 and beats[3]["flow_model_hint"] == "omni_flash"
    assert beats[4]["duration_s"] == 15 and beats[4]["flow_model_hint"] == "omni_flash"


def test_qc_and_master_assembler_native_offscreen_vo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = _make_dummy_clip(tmp_path / "vo_shot.mp4", duration_s=1.5, with_audio=True)
    vo_line = "Cold wind rattles the metal siding while the foreman inspects the morning gauge."
    compiled = ScreenplayCompiler.compile_shots(
        {
            "film_title": "VO QC Check",
            "world_rules": {"cinematic_camera_v2": True, "flow_native_all_v1": True, "flow_duration_plan_v1": True},
            "characters": [{"id": "CHAR_A", "name": "Alex", "look_verbatim": "Adult worker in grey coat."}],
            "locations": [{"id": "LOC_YARD", "name": "Yard", "look_verbatim": "Snowy yard."}],
        },
        [
            {
                "beat_id": "B1",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "location": "LOC_YARD",
                "characters_present": ["CHAR_A"],
                "speaker": "OFFSCREEN_NARRATOR",
                "speaker_id": "NARRATOR",
                "audio_mode": "NATIVE_OFFSCREEN_VO",
                "offscreen_narrator": True,
                "voiceover_text": vo_line,
                "dialogue": vo_line,
                "action_summary": "Snow blows across the yard.",
                "framing": "Wide Shot",
                "camera_angle": "24mm environment-first panoramic reveal",
                "intentional_camera_motion": {"kind": "env_pan_to_subject_reveal", "native_3d": True},
                "force_native_camera_motion": True,
                "duration_s": 9,
                "flow_model_hint": "omni_flash",
            }
        ],
        strict_bible=False,
    )
    shot = compiled["shots"][0]
    ok_pre, pre_errs = FilmQCEngine.validate_shot_preflight(shot)
    assert ok_pre, f"preflight errors on NATIVE_OFFSCREEN_VO + native_3d: {pre_errs}"

    # Evaluate generated clip: mock optical flow high drift (42px), ASR match against voiceover_text, frozen lips (0.01)
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_temporal_motion_and_freeze",
        classmethod(lambda cls, *a, **kw: {"is_frozen": False, "has_flicker": False, "has_internal_cut": False, "has_black_out": False, "mean_y_limited": 90.0}),
    )
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_optical_flow",
        classmethod(lambda cls, *a, **kw: {"camera_drift_px": 42.0, "nod_range_pct": 2.0, "shake_range_pct": 2.0}),
    )
    asr_seen: List[str] = []

    def _fake_asr(cls, _clip, expected_text, **_kw):
        asr_seen.append(expected_text)
        return {"passed": True, "wer": 0.0, "speech_start_s": 0.4, "speech_end_s": 1.2, "warnings": [], "words": []}

    monkeypatch.setattr(FilmQCEngine, "verify_native_dialogue", classmethod(_fake_asr))
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_audio_signal_and_lipsync",
        classmethod(lambda cls, *a, **kw: {"clipping_ratio": 0.0, "rms_dbfs": -20.0, "mouth_motion_energy": 0.0}),
    )

    qc = FilmQCEngine.evaluate_generated_clip(clip, shot)
    assert asr_seen == [vo_line]
    assert "DEFECT_CAMERA_DRIFT" not in " ".join(qc["defects"])
    assert "DEFECT_LIPSYNC_FROZEN_MOUTH" not in " ".join(qc["defects"])
    assert not any("VENTRILOQUIST_LIPSYNC_WARNING" in w for w in qc["warnings"])
    assert qc["metrics"]["speaker_lip"]["status"] == "SKIPPED_BY_DESIGN"

    # MasterAssembler SRT extraction + raw native audio preservation for NATIVE_OFFSCREEN_VO
    shot_asm = dict(shot, first_frame_path=None, duration_s=1.5, target_trim_duration_s=1.4)
    out_dir = tmp_path / "master_out"
    out_mp4 = out_dir / "master.mp4"
    res_asm = MasterAssembler.assemble_project(
        shots_manifest={"shots": [shot_asm]},
        clip_paths_by_shot={shot_asm["shot_id"]: clip},
        output_mp4=out_mp4,
        story_bible={
            "film_title": "VO Master",
            "world_rules": {"srt_include_narration": False, "assemble_fast_v1": True},
            "characters": [{"id": "CHAR_A", "name": "Alex"}],
            "locations": [{"id": "LOC_YARD", "name": "Yard"}],
        },
        include_narration_in_srt=False,
        with_titles=False,
        export_stems=False,
    )
    assert res_asm["success"] is True
    srt_p = Path(res_asm.get("srt") or out_mp4.with_suffix(".srt"))
    srt_text = srt_p.read_text(encoding="utf-8")
    assert "OFFSCREEN_NARRATOR" not in srt_text
    assert "Cold wind rattles the metal siding while the foreman inspects the morning gauge." in " ".join(srt_text.split())


# ---------------------------------------------------------------------- Deliverable 2 & 3
def test_blocking_separates_scene_cast_in_frame_180_axis_z_depth_and_arrivals() -> None:
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "time_of_day": "DAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Frost coats the frosted workshop window above empty steel tables.",
            "framing": "Wide Shot",
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "time_of_day": "DAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Check the first weld coupon carefully.",
            "action_summary": "Marcus points toward the stamped coupon on the bench.",
            "framing": "Medium Shot",
        },
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "time_of_day": "DAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Every tolerance meets county code.",
            "action_summary": "Marcus holds his position cleanly.",
            "framing": "Over-the-Shoulder",
        },
        {
            "beat_id": "B04",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "time_of_day": "DAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA",
            "speaker": "Elena Vance",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Then sign the inspection book now.",
            "action_summary": "Elena turns from her angle cleanly.",
            "framing": "Over-the-Shoulder",
        },
        {
            "beat_id": "B05",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "time_of_day": "DAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Already signed ten minutes ago.",
            "action_summary": "Marcus leans forward across the bench.",
            "framing": "Over-the-Shoulder",
        },
        {
            "beat_id": "B06",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "time_of_day": "DAY",
            "characters_present": ["CHAR_CHIEF", "CHAR_MARCUS", "CHAR_ELENA"],
            "scene_events": [{"type": "enter", "character_id": "CHAR_CHIEF"}],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Chief Miller enters through the side bay door carrying the dispatch folder.",
            "framing": "Wide Shot",
        },
    ]
    cam_v2.plan_cinematic_coverage(beats)

    # Opener is empty establishing frame (in_frame=[]), while scene_cast knows initial pair
    assert beats[0]["shot_craft"] == "architectural_establishing"
    assert beats[0]["blocking"]["in_frame"] == []
    assert set(beats[0]["scene_cast"]) == {"CHAR_MARCUS", "CHAR_ELENA"}

    # Locked 180-degree sides hold steady across the scene
    assert beats[2]["blocking"]["screen_positions"]["CHAR_MARCUS"] == "screen-left"
    assert beats[2]["blocking"]["screen_positions"]["CHAR_ELENA"] == "screen-right"
    assert beats[3]["blocking"]["screen_positions"]["CHAR_MARCUS"] == "screen-left"
    assert beats[3]["blocking"]["screen_positions"]["CHAR_ELENA"] == "screen-right"
    assert set(beats[2]["blocking"]["z_depth"].values()) <= {"fore", "mid", "bg"}
    assert beats[2]["blocking"]["spatial_anchor"]

    # Recurring camera setup (OTS Marcus over Elena) shares identical setup cache key!
    assert beats[2]["shot_craft"] == "dirty_ots_axis_pair"
    assert beats[4]["shot_craft"] == "dirty_ots_axis_pair"
    assert len(beats[2]["camera_setup_cache_key"]) == 16
    assert beats[2]["camera_setup_cache_key"] == beats[4]["camera_setup_cache_key"]
    assert beats[2]["camera_setup_cache_key"] != beats[3]["camera_setup_cache_key"]

    # Mid-scene arrival bridges in with CHAR_CHIEF joining scene_cast
    assert beats[5]["continuity_role"] == "arrival_bridge"
    assert beats[5]["duration_s"] in (6, 8) and beats[5]["flow_model_hint"] == "veo_lite"
    assert "CHAR_CHIEF" in beats[5]["scene_cast"]

    # blocking.shot_blocking preserves explicit in_frame override when compiled
    bible = {"world_rules": {"blocking_v1": True, "cinematic_camera_v2": True}, "characters": [], "locations": []}
    states = blk_mod.resolve(bible, beats)
    sb0 = blk_mod.shot_blocking(states[0], beats[0], framing="Wide Shot", chars_present=beats[0]["characters_present"], primary_cid="CHAR_MARCUS", char_map={}, loc=None)
    assert sb0["in_frame"] == []
    assert set(sb0["present"]) >= {"CHAR_MARCUS", "CHAR_ELENA"}


def test_all_12_directing_craft_techniques_and_zero_eye_level() -> None:
    beats = [
        {"beat_id": "B01", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "audio_mode": "SILENT_ACTION", "dialogue": "", "action_summary": "Cold dawn over the brick bay.", "framing": "Wide Shot"},
        {"beat_id": "B02", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "speaker_id": "A", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Start here.", "action_summary": "They stand across the workbench.", "framing": "Medium Shot"},
        {"beat_id": "B03", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "speaker_id": "A", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Check the rim.", "action_summary": "A speaks to B.", "framing": "OTS"},
        {"beat_id": "B04", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "speaker_id": "A", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "I refuse to let this engine fail on my watch.", "action_summary": "A demands immediate proof of authority.", "framing": "Medium Shot"},
        {"beat_id": "B05", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "audio_mode": "SILENT_ACTION", "dialogue": "", "action_summary": "A spreads the blueprint and weld coupon flat on the bench to inspect.", "framing": "Medium Shot"},
        {"beat_id": "B06", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "speaker_id": "B", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Look closer at the bay doorway.", "action_summary": "Seen past the frosted bay doorway frame and shelving.", "framing": "Medium Shot"},
        {"beat_id": "B07", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A", "B"], "audio_mode": "SILENT_ACTION", "dialogue": "", "action_summary": "Steam drifts past empty rain-streaked glass in total silence.", "framing": "Medium Shot"},
        {"beat_id": "B08", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "audio_mode": "SILENT_ACTION", "dialogue": "", "action_summary": "A's calloused hands grip the mug before he raises his head slowly.", "framing": "Medium Shot"},
        {"beat_id": "B09", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "speaker_id": "A", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Everything changed.", "action_summary": "A realizes the ledger date was forged.", "framing": "Close-up", "is_scene_turn": True},
        {"beat_id": "B10", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "speaker_id": "A", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "I sit alone here every winter.", "action_summary": "A slumps seated alone under heavy pressure, whispering.", "framing": "Medium Shot"},
        {"beat_id": "B11", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "speaker_id": "A", "audio_mode": "NATIVE_DIALOGUE", "dialogue": "Look at these calipers.", "action_summary": "A calibrates the steel wrench and lathe on the workbench.", "framing": "Medium Shot"},
        {"beat_id": "B12", "scene_id": "S01", "chapter_id": "CH01", "location": "L1", "characters_present": ["A"], "audio_mode": "SILENT_ACTION", "dialogue": "", "action_summary": "A stands silently in the empty bay.", "framing": "Wide Shot"},
        {"beat_id": "B13", "scene_id": "S02", "chapter_id": "CH01", "location": "L2", "characters_present": ["A"], "audio_mode": "NATIVE_OFFSCREEN_VO", "offscreen_narrator": True, "voiceover_text": "Across town, the empty office waits.", "dialogue": "Across town, the empty office waits.", "action_summary": "A walks across the office threshold.", "framing": "Wide Shot"},
    ]
    cam_v2.plan_cinematic_coverage(beats)

    crafts = {b["shot_craft"] for b in beats}
    expected_12 = set(cam_v2.CRAFT_TECHNIQUES)
    assert expected_12 <= crafts, f"Missing crafts: {expected_12 - crafts}"
    for b in beats:
        ang = str(b.get("camera_angle") or "").lower()
        assert ang and ("eye-level" not in ang and "eye level" not in ang)
        assert isinstance(b.get("camera_angle_provenance"), list) and len(b["camera_angle_provenance"]) >= 1


def test_framing_gate_respects_director_angle_locked_and_no_eye_level_collapse() -> None:
    chars = [{"id": "CHAR_A", "name": "Alex Mercer", "look_verbatim": "Adult engineer."}]
    locked_low = {
        "beat_id": "B1",
        "characters_present": ["CHAR_A"],
        "speaker": "CHAR_A",
        "dialogue": "We hold this bridge.",
        "framing": "Medium Wide Shot",
        "camera_angle": "motivated 20-degree low-angle heroic framing",
        "action_summary": "Alex keeps his head lowered briefly before staring down the room.",
        "director_angle_locked": True,
        "lead_face_required": True,
    }
    res_locked = fg.assess(locked_low, "CHAR_A", chars)
    assert res_locked["verdict"] == fg.OK
    assert "eye level" not in fg._FRONT_34.lower()

    faceless_oh = {
        "beat_id": "B2",
        "shot_craft": "overhead_90_tabletop",
        "characters_present": ["CHAR_A"],
        "framing": "Static Prop Insert",
        "camera_angle": "90-degree top-down bird's-eye overhead tabletop view",
        "action_summary": "Hands spread map across the bench.",
        "director_angle_locked": True,
        "lead_face_required": False,
    }
    assert fg.assess(faceless_oh, "CHAR_A", chars)["verdict"] == fg.NOT_REQUIRED


def test_sface_honest_unverified_by_design_for_faceless_and_strict_for_faces(tmp_path: Path) -> None:
    ad = tmp_path / "assets" / "anchors"
    ad.mkdir(parents=True)
    (ad / "CHAR_A.png").write_bytes(b"anchor")
    chars = [{"id": "CHAR_A", "name": "Alex Mercer", "anchor_image": "CHAR_A.png"}]

    for craft in ("architectural_establishing", "pillow_atmospheric_cutaway", "overhead_90_tabletop", "macro_prop_insert"):
        chs = [] if craft in ("architectural_establishing", "pillow_atmospheric_cutaway") else ["CHAR_A"]
        sh = {
            "shot_id": f"SH_{craft}",
            "shot_craft": craft,
            "characters_present": chs,
            "lead_face_required": False,
            "opening_state": "hands on bench" if chs else "empty space",
        }
        ctx = sface.build_context(sh, chars, ad, lead="CHAR_A")
        out = sface.run_gate(
            tmp_path / "dummy.mp4",
            ctx,
            needed_s=4.0,
            refs={"CHAR_A": [[1.0, 0.0]]} if chs else None,
            frames_fn=lambda _p, _s: [(0.0, np.zeros((32, 32, 3), dtype=np.uint8))],
            faces_fn=lambda _f: [],
        )
        assert out["status"] == sface.UNVERIFIED_BY_DESIGN, f"{craft} returned {out}"

    # Directed non-faceless angles stay strict (never fake PASS when faces missing)
    for strict_craft in ("low_angle_dominance", "high_angle_isolation", "dirty_ots_axis_pair", "workbench_hip_level", "deep_focus_z_staging"):
        sh_strict = {
            "shot_id": f"SH_{strict_craft}",
            "shot_craft": strict_craft,
            "characters_present": ["CHAR_A"],
            "lead_face_required": True,
            "opening_state": "Alex stands ready",
        }
        ctx_strict = sface.build_context(sh_strict, chars, ad, lead="CHAR_A")
        out_strict = sface.run_gate(
            tmp_path / "dummy.mp4",
            ctx_strict,
            needed_s=4.0,
            refs={"CHAR_A": [[1.0, 0.0]]},
            frames_fn=lambda _p, _s: [(0.0, np.zeros((32, 32, 3), dtype=np.uint8)), (1.0, np.zeros((32, 32, 3), dtype=np.uint8))],
            faces_fn=lambda _f: [],
        )
        assert out_strict["status"] not in ("PASS", sface.UNVERIFIED_BY_DESIGN)


def test_native_3d_camera_motion_bypasses_vidstab_and_deshake() -> None:
    qc_drifty = {"defects": ["DEFECT_CAMERA_DRIFT"], "metrics": {"optical_flow": {"camera_drift_px": 25.0}}}
    sh_native = {"intentional_camera_motion": {"kind": "env_pan_to_subject_reveal", "native_3d": True}, "stabilize_raw": True}
    assert cam_v2.should_stabilize_raw(qc_drifty, sh_native) is False

    vf = MasterAssembler._build_virtual_camera_vf(
        {
            "deshake_raw": True,
            "intentional_camera_motion": {"kind": "prop_tilt_up_to_face_reveal", "native_3d": True},
        },
        clip_dur=6.0,
        di_tail_vf="format=yuv420p",
        stabilize=True,
    )
    assert "deshake" not in vf


# ---------------------------------------------------------------------- Deliverable 4
def test_cross_process_os_nvenc_semaphore_caps_at_2_across_subprocesses(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import tempfile

    sem = cam_v2.CrossProcessNvencSemaphore(
        slot_names=("filmstudio_nvenc_slot_0.lock", "filmstudio_nvenc_slot_1.lock"),
        poll_s=0.01,
    )
    assert sem.acquire(blocking=False) is True
    assert sem.acquire(blocking=False) is True
    # Export active tempdir into child process env so pytest session isolation matches production OS temp dir
    child_env = {**os.environ, "TMP": tempfile.gettempdir(), "TEMP": tempfile.gettempdir()}
    try:
        # Both OS slots held in parent -> separate OS subprocess MUST fail non-blocking acquire
        probe_code = (
            "import sys; sys.path.insert(0, r'D:\\FilmStudio\\src'); "
            "from muse_studio.core.cinematic_camera_v2 import CrossProcessNvencSemaphore; "
            "s = CrossProcessNvencSemaphore(); "
            "got = s.acquire(blocking=False); "
            "print('GOT=' + str(got)); "
            "s.release() if got else None"
        )
        r_blocked = subprocess.run(
            [sys.executable, "-c", probe_code], capture_output=True, text=True, check=True, env=child_env
        )
        assert "GOT=False" in r_blocked.stdout

        # Release 1 slot -> separate OS subprocess now acquires 1 slot cleanly
        sem.release()
        r_free = subprocess.run(
            [sys.executable, "-c", probe_code], capture_output=True, text=True, check=True, env=child_env
        )
        assert "GOT=True" in r_free.stdout
    finally:
        sem.release()
        sem.release()

    # Fallback cleanly to threading.Semaphore(2) when OS locking fails
    monkeypatch.setattr(cam_v2.CrossProcessNvencSemaphore, "_try_os_lock", staticmethod(lambda _p: -2))
    fb_sem = cam_v2.CrossProcessNvencSemaphore()
    assert fb_sem.acquire(blocking=False) is True
    assert fb_sem.acquire(blocking=False) is True
    assert fb_sem.acquire(blocking=False) is False
    fb_sem.release()
    fb_sem.release()


def test_nvenc_fallback_to_libx264_in_camera_master_and_delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_run = subprocess.run
    calls: List[List[str]] = []

    def _fake_subproc_run(cmd, **_kwargs):
        calls.append(list(cmd))
        out_p = Path(cmd[-1])
        if "h264_nvenc" in cmd:
            out_p.write_bytes(b"corrupt")
            return subprocess.CompletedProcess(cmd, 1)
        out_p.write_bytes(b"0" * 4096)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cam_v2, "nvenc_available", lambda: True)
    with monkeypatch.context() as mp1:
        mp1.setattr(cam_v2.subprocess, "run", _fake_subproc_run)
        target_mp4 = tmp_path / "fallback.mp4"
        proc = cam_v2.run_ffmpeg_nvenc_or_x264(
            ["ffmpeg", "-y", "-c:v", "h264_nvenc", str(target_mp4)],
            ["ffmpeg", "-y", "-c:v", "libx264", str(target_mp4)],
            out_path=target_mp4,
            min_bytes=1024,
            capture_output=False,
        )
        assert proc.returncode == 0
        assert len(calls) == 2
        assert "h264_nvenc" in calls[0] and "libx264" in calls[1]
        assert target_mp4.stat().st_size == 4096

    wrapped: List[Tuple[List[str], List[str]]] = []

    def _spy_helper(cmd_nv, cmd_x264, **kw):
        wrapped.append((list(cmd_nv), list(cmd_x264)))
        run_kw = {k: v for k, v in kw.items() if k in ("timeout", "check", "capture_output")}
        if run_kw.get("capture_output") is False:
            run_kw.pop("capture_output", None)
            run_kw.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif run_kw.get("capture_output") is True:
            run_kw.update(text=True)
        return real_run([str(x) for x in cmd_x264], **run_kw)

    monkeypatch.setattr(cam_v2, "run_ffmpeg_nvenc_or_x264", _spy_helper)
    # Force fallback test without altering real ffprobe/check_output: restore subprocess.run cleanly
    with monkeypatch.context() as mp2:
        mp2.setattr(subprocess, "run", real_run)
        c1 = _make_dummy_clip(tmp_path / "c1.mp4", duration_s=1.2, width=320, height=180, with_audio=True)
        c2 = _make_dummy_clip(tmp_path / "c2.mp4", duration_s=1.2, width=320, height=180, with_audio=True)
        MasterAssembler._render_dissolve_run(
            [{"path": str(c1), "dur": 1.2, "ov_in": 0.0}, {"path": str(c2), "dur": 1.2, "ov_in": 0.3}],
            tmp_path / "dissolve.mp4",
        )
        DeliveryPackager.render_slate_clip(
            tmp_path / "slate.mp4",
            kind="opening",
            title="COUNTY LINE PROOF",
            duration_s=1.2,
        )
        kit_clip = _make_dummy_clip(tmp_path / "kit_src.mp4", duration_s=1.8, width=1280, height=720, with_audio=True)
        kit_res = DeliveryPackager.build_delivery_kit(
            output_mp4=kit_clip,
            normalized_clips=[kit_clip],
            shots=[
                {
                    "shot_id": "SH01",
                    "duration_s": 1.8,
                    "action_summary": "Alex inspects gauge.",
                    "shot_role": "dialogue",
                }
            ],
            project_title="COUNTY LINE PROOF",
            qc_reports={},
            master_timeline={"SH01": {"start_s": 0.0, "duration_s": 1.8}},
        )
        assert Path(kit_res["trailer_mp4"]).is_file()
        assert Path(kit_res["shorts_mp4"]).is_file()
    assert len(wrapped) >= 4
    for nv_cmd, x_cmd in wrapped:
        assert "h264_nvenc" in nv_cmd
        assert "libx264" in x_cmd


def test_review_fixes_high1_quoted_vo_verbatim_and_high2_blocking_in_frame_cast_and_sface(tmp_path: Path) -> None:
    # HIGH 1: dialogue_speech_only_v1 must NOT strip quotes inside NATIVE_OFFSCREEN_VO narration
    quoted_vo = 'Then the old chief whispered, "Measure twice," before locking the iron bay door.'
    ad = tmp_path / "assets" / "anchors"
    ad.mkdir(parents=True)
    (ad / "CHAR_MARCUS.png").write_bytes(b"m")
    (ad / "CHAR_ELENA.png").write_bytes(b"e")
    chars = [
        {"id": "CHAR_MARCUS", "name": "Marcus Holt", "look_verbatim": "Marcus tall man.", "anchor_image": "CHAR_MARCUS.png"},
        {"id": "CHAR_ELENA", "name": "Elena Vance", "look_verbatim": "Elena sharp auditor.", "anchor_image": "CHAR_ELENA.png"},
    ]
    bible = {
        "film_title": "Review Guards",
        "world_rules": {
            "dialogue_speech_only_v1": True,
            "cinematic_camera_v2": True,
            "flow_native_all_v1": True,
            "flow_duration_plan_v1": True,
            "blocking_v1": True,
        },
        "characters": chars,
        "locations": [{"id": "LOC_BAY", "name": "Bay", "look_verbatim": "Concrete workshop bay."}],
    }
    beats = [
        {
            "beat_id": "B_EMPTY",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "scene_cast": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker": "OFFSCREEN_NARRATOR",
            "speaker_id": "NARRATOR",
            "audio_mode": "NATIVE_OFFSCREEN_VO",
            "offscreen_narrator": True,
            "voiceover_text": quoted_vo,
            "dialogue": quoted_vo,
            "action_summary": "Cold bay floor stands empty.",
            "framing": "Wide Shot",
            "shot_craft": "architectural_establishing",
            "lead_face_required": False,
            "duration_s": 9,
            "flow_model_hint": "omni_flash",
            "blocking": {"in_frame": [], "off_frame": ["CHAR_MARCUS", "CHAR_ELENA"], "scene_cast": ["CHAR_MARCUS", "CHAR_ELENA"]},
        },
        {
            "beat_id": "B_SINGLE",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_BAY",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "scene_cast": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Check the gauge again.",
            "action_summary": "Marcus raises his lantern.",
            "framing": "Medium Wide Shot",
            "shot_craft": "low_angle_dominance",
            "lead_face_required": True,
            "duration_s": 6,
            "flow_model_hint": "veo_lite",
            "blocking": {
                "in_frame": ["CHAR_MARCUS"],
                "off_frame": ["CHAR_ELENA"],
                "scene_cast": ["CHAR_MARCUS", "CHAR_ELENA"],
                "spatial_anchor": "180-degree spatial anchor: Marcus looks off-screen right toward CHAR_ELENA.",
            },
        },
    ]
    shots = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)["shots"]
    s_empty, s_single = shots

    # Verbatim quoted narration preserved intact
    assert s_empty["dialogue"] == quoted_vo
    assert s_empty["voiceover_text"] == quoted_vo
    assert quoted_vo in s_empty["compiled_prompt"]

    # HIGH 2: visible characters_present, prompt & SFace strictly follow blocking.in_frame while keeping scene_cast
    assert s_empty["characters_present"] == []
    assert s_empty["scene_cast"] == ["CHAR_MARCUS", "CHAR_ELENA"]
    assert "Marcus tall man" not in s_empty["compiled_prompt"]
    assert s_single["characters_present"] == ["CHAR_MARCUS"]
    assert s_single["scene_cast"] == ["CHAR_MARCUS", "CHAR_ELENA"]
    assert "Elena sharp auditor" not in s_single["compiled_prompt"]
    assert "Other character present across the axis:" not in s_single["compiled_prompt"]
    assert "looks off-screen right toward CHAR_ELENA" in s_single["compiled_prompt"]

    ctx_empty = sface.build_context(s_empty, chars, ad, lead="CHAR_MARCUS")
    assert ctx_empty["anchors"] == {}
    ctx_single = sface.build_context(s_single, chars, ad, lead="CHAR_MARCUS")
    assert list(ctx_single["anchors"].keys()) == ["CHAR_MARCUS"]


def test_review_fixes_high3_arrival_trim_and_med1_med2_med3(tmp_path: Path) -> None:
    # HIGH 3: Silent arrival_bridge / env_pan_to_subject_reveal keeps ~5.0-5.5s visible duration on 6s clip
    handoff = _sample_v3_handoff()
    b_reveal = copy.deepcopy(handoff["beats"][3])
    b_reveal["beat_id"] = "B005"
    b_reveal["scene_id"] = "S02"
    b_reveal["location_id"] = "LOC_OFFICE"
    b_reveal["framing_hint"] = "Wide Shot"
    b_reveal["action_summary"] = "Chief Miller enters the office and surveys the dark oak desk."
    b_reveal["scene_events"] = [{"type": "enter", "character_id": "CHAR_CHIEF"}]
    b_reveal["characters_present"] = ["CHAR_CHIEF"]
    b_reveal["estimated_screen_s"] = 5.4
    handoff["beats"].append(b_reveal)
    handoff["story_truth_sha256"] = compute_story_truth_sha256(handoff)
    res_ho = import_cs_handoff(handoff, tmp_path / "arrival_proj")
    sh_rev = json.loads(Path(res_ho["shots_manifest"]).read_text(encoding="utf-8"))["shots"][-1]
    assert sh_rev["continuity_role"] == "arrival_bridge"
    assert sh_rev["duration_s"] == 6
    assert 5.0 <= float(sh_rev["target_trim_duration_s"]) <= 5.5

    # MEDIUM 1: clean 3.0s clip at 24fps (4fps sample span = 3.0s) must NOT trigger has_internal_cut
    clip_3s = _make_dummy_clip(tmp_path / "clean_3s.mp4", duration_s=3.0, width=320, height=180, with_audio=False)
    sp = FilmQCEngine.analyze_spatial_continuity(clip_3s, has_dialogue=False, min_duration_s=3.0)
    assert sp["has_internal_cut"] is False
    assert sp["clean_seg_duration_s"] >= 3.0

    # MEDIUM 2: explicit scene_events exit prevents heuristic removal of the remaining actor on the same beat
    ex_beats = [
        {
            "beat_id": "E1",
            "scene_id": "S9",
            "chapter_id": "CH1",
            "location": "L1",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "audio_mode": "NATIVE_DIALOGUE",
            "speaker_id": "CHAR_A",
            "dialogue": "Wait a second.",
            "action_summary": "CHAR_A watches while CHAR_B walks out the side door.",
            "scene_events": [{"type": "exit", "character_id": "CHAR_B"}],
            "framing": "Medium Shot",
        },
        {
            "beat_id": "E2",
            "scene_id": "S9",
            "chapter_id": "CH1",
            "location": "L1",
            "characters_present": ["CHAR_A"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "CHAR_A stands alone.",
            "framing": "Medium Shot",
        },
    ]
    cam_v2.plan_cinematic_coverage(ex_beats)
    assert "CHAR_A" in ex_beats[1]["scene_cast"]
    assert "CHAR_B" not in ex_beats[1]["scene_cast"]

    # MEDIUM 3: camera_setup_cache_key distinguishes shifted 30-degree adjustments + framing/angle changes
    ck_a = cam_v2.compute_camera_setup_cache_key(
        scene_id="S1", location="L1", time_of_day="DAY", in_frame=["A"],
        camera_setup_tag="LOW_A", framing="Medium Wide Shot",
        camera_angle="motivated 20-degree low-angle heroic framing",
    )
    ck_b = cam_v2.compute_camera_setup_cache_key(
        scene_id="S1", location="L1", time_of_day="DAY", in_frame=["A"],
        camera_setup_tag="LOW_A", framing="Medium Wide Shot",
        camera_angle="motivated 20-degree low-angle heroic framing (oblique 30-degree shifted setup)",
    )
    assert ck_a != ck_b
