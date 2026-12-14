"""Acceptance & safety tests for opt-in `cinema_camera_craft_v3` (Phase 1 static-first camera grammar)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List
import zipfile

import cv2
import numpy as np
from PIL import Image
import pytest

from muse_studio.core import batch_packager as bp
from muse_studio.core import cinema_grammar_v3 as cg3
from muse_studio.core import cinema_staging_v2 as cs2
from muse_studio.core import cs_handoff_importer as imp
from muse_studio.core import keyframe_composer as kc
from muse_studio.core import master_assembler as ma
from muse_studio.core import production_design as pd
from muse_studio.core import trim_quality as tq
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.screenplay_compiler import ScreenplayCompiler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")


def _make_noise_png(path: Path, seed: int = 11, w: int = 640, h: int = 360) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    Image.fromarray(rng.integers(20, 225, (h, w, 3), dtype=np.uint8)).save(path)
    return path


def _hospital_bible(*, v3_flag: Any = True, cs2_flag: bool = True) -> Dict[str, Any]:
    wr: Dict[str, Any] = {
        "blocking_v1": True,
        "cinematic_camera_v2": True,
        "cinema_staging_v2": cs2_flag,
        "sequence_continuity_v1": cs2_flag,
        "spatial_continuity_v1": True,
        "addressee_v1": True,
        "blank_sign_v1": True,
        "insert_still_v1": True,
        "assemble_fast_v1": True,
    }
    if v3_flag is not None:
        wr["cinema_camera_craft_v3"] = v3_flag
    return {
        "film_title": "Camera Craft v3 Pilot",
        "world_rules": wr,
        "characters": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "role": "Patient",
                "anchor_image": "CHAR_WALTER.png",
                "axis_gaze": "looking screen-left",
                "look_verbatim": "78-year-old Black man with silver hair, gold-rimmed glasses, oatmeal cardigan, charcoal slacks, brown leather loafers.",
                "wardrobe_by_chapter": {"CH01": "Oatmeal cardigan over pale blue shirt, charcoal slacks, brown leather loafers"},
            },
            {
                "id": "CHAR_GAVIN",
                "name": "Gavin Mercer",
                "role": "Nephew",
                "anchor_image": "CHAR_GAVIN.png",
                "axis_gaze": "looking screen-right",
                "look_verbatim": "39-year-old Black man with fade haircut, camel wool overcoat over charcoal turtleneck, dark-gray trousers, polished oxblood leather dress shoes.",
                "wardrobe_by_chapter": {"CH01": "Camel wool overcoat, dark-gray trousers, polished oxblood leather dress shoes"},
            },
            {
                "id": "CHAR_MIRIAM",
                "name": "Miriam Hollis",
                "role": "Charge Nurse — RN",
                "anchor_image": "CHAR_MIRIAM.png",
                "axis_gaze": "looking screen-left",
                "look_verbatim": "46-year-old Black woman with neat low bun, navy hospital scrubs, white nursing clogs.",
                "wardrobe_by_chapter": {"CH01": "Navy hospital scrubs, white nursing clogs"},
            },
        ],
        "locations": [
            {
                "id": "LOC_ROOM_214",
                "name": "Hospital Patient Room 214",
                "lighting_mood": "dim warm night-shift bedside lamp",
                "look_verbatim": "Quiet hospital patient room with oak bed on far left, dark rain-washed window on back wall, and single padded rehab armchair on right.",
                "set_facts": [
                    "Hospital bed sits on screen-left wall.",
                    "Single high-back padded rehab armchair sits on screen-right beside rolling tray table.",
                    "Open wooden corridor doorway stands on screen-left.",
                ],
            },
            {
                "id": "LOC_CORRIDOR",
                "name": "Third-Floor Hospital Corridor",
                "lighting_mood": "soft recessed hospital night lighting",
                "look_verbatim": "Matte-cream hospital corridor with warm maple handrail and polished vinyl tile floor.",
                "set_facts": ["Straight matte-cream hospital corridor running screen-left to screen-right."],
            },
            {
                "id": "LOC_MYSTERY_VOID",
                "name": "Abstract Unclassified Space",
                "look_verbatim": "Unclassified abstract interior chamber.",
                "set_facts": [],
            },
        ],
    }


def _baseline_beats() -> List[Dict[str, Any]]:
    return [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "speaker_id": "CHAR_GAVIN", "addressee": "CHAR_WALTER",
            "dialogue": "Sign the transfer tonight, Uncle Walt.",
            "action_summary": "Gavin stands beside the hospital bed facing Walter seated in the rehab armchair.",
            "target_trim_duration_s": 5.0,
        },
        {
            "beat_id": "B002", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "speaker_id": "CHAR_WALTER", "addressee": "CHAR_GAVIN",
            "dialogue": "Not before Dr. Ortiz checks the morning ledger.",
            "action_summary": "Walter remains seated upright in the rehab armchair facing Gavin.",
            "target_trim_duration_s": 5.0,
        },
    ]


def test_flag_off_parity_and_literal_true_gating(tmp_path: Path) -> None:
    """Group 1 & 2A: Only literal JSON `true` enables v3; flag-OFF outputs stay byte-identical with zero v3 leaks."""
    assert cg3.enabled(None) is False
    assert cg3.enabled({}) is False
    assert cg3.enabled({"world_rules": {"cinema_camera_craft_v3": False}}) is False
    assert cg3.enabled({"world_rules": {"cinema_camera_craft_v3": "true"}}) is False
    assert cg3.enabled({"world_rules": {"cinema_camera_craft_v3": 1}}) is False
    assert cg3.enabled({"world_rules": {"cinema_camera_craft_v3": True}}) is True

    b_absent = _hospital_bible(v3_flag=None)
    b_false = _hospital_bible(v3_flag=False)
    beats_a = _baseline_beats()
    beats_b = _baseline_beats()
    # Even if an authored camera_craft dict exists on a beat while flag is OFF, nothing v3 leaks
    beats_b[0]["camera_craft"] = {
        "version": 3,
        "technique": "authority_low_static",
        "motivation": "Gavin asserts pressure over the bed.",
        "view_id": "PATIENT_ROOM_AUTH_LOW10",
    }
    cn = {c["id"]: c["name"] for c in b_absent["characters"]}
    cs2.apply_cinema_staging_v2_pass(beats_a, b_absent, char_names=cn)
    cs2.apply_cinema_staging_v2_pass(beats_b, b_false, char_names=cn)
    man_a = ScreenplayCompiler.compile_shots(b_absent, beats_a, strict_bible=False, anchors_dir=tmp_path / "anc")
    man_b = ScreenplayCompiler.compile_shots(b_false, beats_b, strict_bible=False, anchors_dir=tmp_path / "anc")
    assert man_a["shots"] == man_b["shots"]
    for sh in man_b["shots"]:
        assert "resolved_camera_craft" not in sh
        assert "camera_craft" not in sh
        assert "camera_craft_errors" not in sh


def test_input_validation_missing_cs2_unknown_profile_contradictory_motion_and_unsafe_reveal() -> None:
    """Group 2 & 8: Fail closed on missing CS2, unknown profiles, missing motivation, contradictory motion, and shoes-to-face reveals."""
    # Missing cinema_staging_v2 dependency fails preflight closed
    bible_no_cs2 = _hospital_bible(v3_flag=True, cs2_flag=False)
    ok_dep, find_dep = FilmQCEngine.validate_manifest_preflight({"shots": []}, bible=bible_no_cs2)
    assert ok_dep is False
    assert any("CGV3_MISSING_CS2_DEPENDENCY" in f["error"] for f in find_dep), find_dep

    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    loc_room = bible["locations"][0]

    # Unknown technique + missing motivation fail closed
    rc_bad, errs_bad = cg3.validate_and_resolve_craft_request(
        {"beat_id": "B1", "camera_craft": {"version": 3, "technique": "dolly_zoom_magic", "motivation": ""}},
        loc_room,
    )
    assert rc_bad is None
    codes_bad = {e["code"] for e in errs_bad}
    assert "CGV3_INVALID_CRAFT_REQUEST" in codes_bad

    # Contradictory raw motion fails closed instead of silently stripping
    _, errs_mot = cg3.validate_and_resolve_craft_request(
        {
            "beat_id": "B2",
            "camera_motion": "pan_left",
            "allow_post_zoom": True,
            "camera_craft": {
                "version": 3,
                "technique": "environment_static",
                "motivation": "Quiet night window breathing room after argument.",
                "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
            },
        },
        loc_room,
    )
    assert any(e["code"] == "CGV3_CONTRADICTORY_CAMERA_MOTION" for e in errs_mot), errs_mot

    # Group 8: Unsafe shoes-to-face reveal fails closed EVEN with force_native_camera_motion=True
    beats_unsafe = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "characters_present": ["CHAR_GAVIN"],
            "force_native_camera_motion": True,
            "camera_motion": "tilt_up",
            "action_summary": "Camera tilts up from Gavin's polished shoes all the way up to his face.",
            "camera_craft": {
                "version": 3,
                "technique": "shoes_to_face",
                "motivation": "Dramatic villain reveal from shoes to face.",
            },
        }
    ]
    cs2.apply_cinema_staging_v2_pass(beats_unsafe, bible, char_names={"CHAR_GAVIN": "Gavin Mercer"})
    man_unsafe = ScreenplayCompiler.compile_shots(bible, beats_unsafe, strict_bible=False)
    ok_u, find_u = FilmQCEngine.validate_manifest_preflight(man_unsafe, bible=bible)
    assert ok_u is False
    assert any("CGV3_UNSAFE_FACE_BLIND_REVEAL" in f["error"] for f in find_u), find_u


def test_footwear_detail_retains_shoes_without_face_while_ordinary_medium_hides_footwear(tmp_path: Path) -> None:
    """Group 3: footwear_detail_static keeps footwear & zero face prose/refs; ordinary medium still strips footwear."""
    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    proj = tmp_path / "proj_fw"
    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    gavin_anc = _make_noise_png(dirs["anchors"] / "CHAR_GAVIN.png", seed=1)
    corr_detail = _make_noise_png(dirs["setups"] / "LOC_CORRIDOR__detail_plate.png", seed=2)

    beats = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN"],
            "action_summary": "Gavin takes one deliberate step forward down the corridor floor.",
            "target_trim_duration_s": 5.0,  # must clamp to 2.5s!
            "camera_craft": {
                "version": 3,
                "technique": "footwear_detail_static",
                "motivation": "Signal Gavin's deliberate arrival through shoes and gait before anchored reveal.",
                "view_id": "CORRIDOR_FLOOR",
            },
        },
        {
            "beat_id": "B002", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN"],
            "speaker_id": "CHAR_GAVIN",
            "dialogue": "Hold the elevator for Room 214.",
            "action_summary": "Gavin speaks calmly in the corridor.",
            "target_trim_duration_s": 4.5,
        },
        {
            "beat_id": "B003", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN"],
            "speaker_id": "CHAR_GAVIN",
            "dialogue": "Tell Nurse Hollis I am on my way.",
            "action_summary": "Gavin waits in the corridor before turning toward the room.",
            "target_trim_duration_s": 4.5,
        },
    ]
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names={"CHAR_GAVIN": "Gavin Mercer"})
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    sh_fw, sh_med = man["shots"][0], man["shots"][1]

    assert sh_fw["resolved_camera_craft"]["technique"] == "footwear_detail_static"
    assert sh_fw["blocking"]["in_frame"] == ["CHAR_GAVIN"]
    assert sh_fw["lead_face_required"] is False
    assert sh_fw["target_trim_duration_s"] <= 2.5
    assert sh_fw["gaze"] == ""
    assert "looking screen-" not in sh_fw["compiled_prompt"].lower()
    assert str(gavin_anc) not in (sh_fw.get("extra_refs") or [])

    planned = kc.KeyframeComposer.plan_missing_scene_keyframes(bible, man, proj)
    by_id = {it.kf_id: it for it in planned}
    fw_item = by_id[sh_fw["keyframe_key"]]
    med_item = by_id[sh_med["keyframe_key"]]

    # Footwear detail keeps exact shoes & takes NO face portrait reference
    assert "oxblood leather dress shoes" in fw_item.prompt.lower()
    assert gavin_anc not in fw_item.reference_images
    assert corr_detail in fw_item.reference_images
    assert "strictly no face" in fw_item.prompt.lower()

    # Ordinary non-wide medium shot STILL hides footwear per L088
    assert "oxblood leather dress shoes" not in med_item.prompt.lower()
    assert gavin_anc in med_item.reference_images

    # Negative check: leaking face/gaze prose into footwear_detail_static triggers HARD CGV3_FOOTWEAR_FACE_LEAK
    tampered = copy.deepcopy(sh_fw)
    tampered["opening_state"] = "Gavin looks screen-right with eyes open and jaw tension."
    codes = {f["code"] for f in cg3.audit_cinema_grammar_v3([tampered], bible)}
    assert "CGV3_FOOTWEAR_FACE_LEAK" in codes


def test_environment_cutaway_zero_cast_contamination_through_import_compile_kf_and_package(tmp_path: Path) -> None:
    """Group 4: environment_static keeps empty_scene=True & zero cast refs end-to-end while preserving blocking.present."""
    utts = [
        {
            "utt_id": "U001",
            "beat_id": "B001",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_WALTER",
            "speaker_name": "Walter Mercer",
            "addressee": "",
            "listener_anchor": "",
            "text": "Leave the lamp on.",
            "emotion": "calm",
            "pause_after_ms": 200,
            "track_owner": "video_native",
            "estimated_start_s": 0.2,
            "estimated_end_s": 2.4,
        }
    ]
    payload: Dict[str, Any] = {
        "handoff_schema": imp.HANDOFF_SCHEMA_ID,
        "story_id": "st_env_test",
        "channel_id": "dev_test",
        "rev_no": 1,
        "source_ir_schema_version": "1.1",
        "title": "Env Test",
        "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama",
        "locale_context": {"locale": "en-US", "jurisdiction": "US"},
        "packaging_directives": {"include_narration_in_srt": False},
        "needs_backfill": False,
        "backfill_reasons": [],
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "prop_id_map": {},
        "treatment": {"theme": "Quiet resilience"},
        "cast": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "age": 78,
                "gender": "male",
                "role_archetype": "Patient",
                "profession": "Retired",
                "look_verbatim": "78-year-old Black man with silver hair and oatmeal cardigan.",
                "wardrobe_by_chapter": {"CH01": "Oatmeal cardigan"},
                "voice_profile": "calm baritone",
            }
        ],
        "locations": [
            {
                "id": "LOC_ROOM_214",
                "name": "Hospital Patient Room 214",
                "look_verbatim": "Hospital patient room with rain-streaked night window.",
                "ambient_sound": "quiet rain",
                "lighting_mood": "dim warm night-shift lamp",
            }
        ],
        "props": [],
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
                "heading": "INT. ROOM 214 - NIGHT",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "weather": "rain",
                "value_shift": {"from": "tense", "to": "still"},
                "causal_link": "therefore",
                "beat_ids": ["B001", "B002"],
            }
        ],
        "beats": [
            {
                "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "story_day": 1, "time_of_day": "NIGHT",
                "location_id": "LOC_ROOM_214",
                "characters_present": ["CHAR_WALTER"],
                "speaker_id": "CHAR_WALTER", "speaker_name": "Walter Mercer",
                "addressee": None, "listener_anchor": "",
                "action_summary": "Walter sits quietly in the rehab armchair.",
                "pre_action": "", "pre_action_s": 0.0,
                "duration_s": 8, "target_trim_duration_s": 4.5, "estimated_screen_s": 4.5,
                "utterance_ids": ["U001"],
                "prop_states": {}, "prop_holders": {}, "fs_holder_tracking": {}, "prop_placements": {},
                "value_shift": {"from": "tense", "to": "still"}, "is_scene_turn": False, "framing_hint": "Medium Shot",
            },
            {
                "beat_id": "B002", "scene_id": "S01", "chapter_id": "CH01", "story_day": 1, "time_of_day": "NIGHT",
                "location_id": "LOC_ROOM_214",
                "characters_present": ["CHAR_WALTER"],
                "speaker_id": None, "speaker_name": None,
                "addressee": None, "listener_anchor": "",
                "action_summary": "Rain beads softly down the dark room window beside the warm lamp.",
                "pre_action": "", "pre_action_s": 0.0,
                "duration_s": 8, "target_trim_duration_s": 7.5, "estimated_screen_s": 7.5,
                "utterance_ids": [],
                "prop_states": {}, "prop_holders": {}, "fs_holder_tracking": {}, "prop_placements": {},
                "value_shift": {"from": "still", "to": "still"}, "is_scene_turn": False, "framing_hint": "Wide Shot",
                "camera_craft": {
                    "version": 3,
                    "technique": "environment_static",
                    "motivation": "Let the decision settle into night silence before scene cut.",
                    "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
                },
            },
        ],
    }
    payload["dialogue_lock_sha256"] = imp.compute_dialogue_lock_sha256(utts)
    payload["story_truth_sha256"] = imp.compute_story_truth_sha256(payload)
    proj = tmp_path / "imp_proj"
    imp.import_fs_handoff_project(
        payload,
        proj,
        require_ready=True,
        extra_world_rules={"cinema_staging_v2": True, "cinema_camera_craft_v3": True},
    )
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    beats = json.loads((proj / "beats.json").read_text(encoding="utf-8"))
    # Importer preserved camera_craft and clamped duration to <= 4.0s
    assert beats[1]["camera_craft"]["technique"] == "environment_static"
    assert beats[1]["target_trim_duration_s"] <= 4.0
    assert beats[1]["characters_present"] == []

    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    w_anc = _make_noise_png(dirs["anchors"] / "CHAR_WALTER.png", seed=3)
    det_plate = _make_noise_png(dirs["setups"] / "LOC_ROOM_214__detail_plate.png", seed=4)

    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names={"CHAR_WALTER": "Walter Mercer"})
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    env_shot = next(s for s in man["shots"] if s.get("beat_id") == "B002")
    assert env_shot["empty_scene"] is True
    assert env_shot["characters_present"] == []
    assert env_shot["blocking"]["in_frame"] == []
    # Critical: empty frame != empty room — Walter remains ON_STAGE in blocking.present!
    assert "CHAR_WALTER" in env_shot["blocking"]["present"]
    assert all("CHAR_WALTER" not in r for r in (env_shot.get("extra_refs") or []))

    planned = kc.KeyframeComposer.plan_missing_scene_keyframes(bible, man, proj)
    env_kf = next(it for it in planned if it.kf_id == env_shot["keyframe_key"])
    assert w_anc not in env_kf.reference_images
    assert det_plate in env_kf.reference_images
    assert "zero people" in env_kf.prompt.lower()

    # Package the environmental still via BatchPackager and verify request.json carries zero cast refs
    env_still = _make_noise_png(dirs["keyframes"] / f"{env_shot['keyframe_key']}.png", seed=5)
    req_shot = bp.ShotItem(
        shot_id=env_shot["shot_id"],
        prompt=env_shot["compiled_prompt"],
        first_frame_path=env_still,
        extra_refs=[Path(r) for r in (env_shot.get("extra_refs") or [])],
        duration_s=env_shot["duration_s"],
        aspect_ratio="16:9",
        audio_mode=env_shot["audio_mode"],
        speaker=env_shot.get("speaker") or "",
        dialogue=env_shot.get("dialogue") or "",
    )
    zip_out, _ = bp.BatchPackager.create_batch_handoff("env_check", [req_shot], tmp_path)
    with zipfile.ZipFile(zip_out) as zf:
        req_name = next(n for n in zf.namelist() if n.endswith("request.json"))
        req_json = json.loads(zf.read(req_name).decode("utf-8"))
        assert req_json["last_frame"] is None
        assert len(req_json["references"]) <= 1  # only detail plate if present, never cast anchor


def test_authority_low_static_angle_face_and_distinct_key(tmp_path: Path) -> None:
    """authority_low_static applies restrained +10-degree upward medium framing with face in Frame 0 and distinct key."""
    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    proj = tmp_path / "proj_auth"
    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    g_anc = _make_noise_png(dirs["anchors"] / "CHAR_GAVIN.png", seed=31)
    beats = _baseline_beats()
    beats[0]["camera_craft"] = {
        "version": 3,
        "technique": "authority_low_static",
        "motivation": "Gavin presses the transfer ultimatum from a position of perceived leverage.",
        "view_id": "PATIENT_ROOM_AUTH_LOW10",
    }
    cn = {c["id"]: c["name"] for c in bible["characters"]}
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names=cn)
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    sh_auth = man["shots"][0]
    assert sh_auth["resolved_camera_craft"]["technique"] == "authority_low_static"
    assert sh_auth["resolved_camera_craft"]["pitch_deg"] == 10
    assert sh_auth["lead_face_required"] is True
    assert cg3.craft_key_fragment(sh_auth["resolved_camera_craft"]).lower() in sh_auth["keyframe_key"].lower()
    planned = kc.KeyframeComposer.plan_missing_scene_keyframes(bible, man, proj)
    auth_kf = next(it for it in planned if it.kf_id == sh_auth["keyframe_key"])
    assert g_anc in auth_kf.reference_images
    assert "+10-degree upward" in auth_kf.prompt.lower()


def test_elevated_diagonal_view_plate_topology_sole_armchair_and_unsupported_archetype(tmp_path: Path) -> None:
    """Group 5: high_diagonal_35_static uses elev_diag_35 plate (never master crop), preserves banks & sole armchair, rejects uncalibrated archetype."""
    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    proj = tmp_path / "proj_hd"
    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    master_p = _make_noise_png(dirs["setups"] / "LOC_ROOM_214__master_plate.png", seed=10)
    elev_p = _make_noise_png(dirs["setups"] / "LOC_ROOM_214__elev_diag_35.png", seed=11)
    _make_noise_png(dirs["anchors"] / "CHAR_WALTER.png", seed=12)
    _make_noise_png(dirs["anchors"] / "CHAR_GAVIN.png", seed=13)

    beats = _baseline_beats()
    beats.append(
        {
            "beat_id": "B003", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "action_summary": "Both men hold tense silence across the room.",
            "target_trim_duration_s": 6.0,  # must clamp to 4.0s
            "camera_craft": {
                "version": 3,
                "technique": "high_diagonal_35_static",
                "motivation": "Reveal Walter's institutional isolation from an elevated corner angle.",
                "view_id": "PATIENT_ROOM_CORNER_HIGH35",
            },
        }
    )
    cn = {c["id"]: c["name"] for c in bible["characters"]}
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names=cn)
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    sh_open, sh_hd = man["shots"][0], next(s for s in man["shots"] if s.get("beat_id") == "B003")

    assert sh_hd["resolved_camera_craft"]["technique"] == "high_diagonal_35_static"
    assert sh_hd["keyframe_key"] != sh_open["keyframe_key"]
    assert cg3.craft_key_fragment(sh_hd["resolved_camera_craft"]).lower() in sh_hd["keyframe_key"].lower()
    assert sh_hd["target_trim_duration_s"] <= 4.0
    # Preserves Bank L/R marks and sole rehab armchair
    assert sh_hd["blocking"]["marks"]["CHAR_WALTER"]["side"] == sh_open["blocking"]["marks"]["CHAR_WALTER"]["side"]
    assert sh_hd["blocking"]["marks"]["CHAR_GAVIN"]["side"] == sh_open["blocking"]["marks"]["CHAR_GAVIN"]["side"]
    assert sh_hd["blocking"]["barrier_slots"]["CHAR_WALTER"]["barrier_relation"] == "seated_armchair"

    planned = kc.KeyframeComposer.plan_missing_scene_keyframes(bible, man, proj)
    hd_item = next(it for it in planned if it.kf_id == sh_hd["keyframe_key"])
    assert elev_p in hd_item.reference_images
    assert master_p not in hd_item.reference_images
    assert "35-degree elevated downward diagonal" in hd_item.prompt.lower()
    assert "zero duplicated armchairs" in hd_item.prompt.lower()

    # Unsupported generic archetype fails closed
    bad_view = pd.resolve_craft_camera_view(bible["locations"][2], "high_diagonal_35_static", "ANY_VIEW", {})
    assert bad_view["supported"] is False


def test_sequence_budget_adjacency_and_lifecycle_interruption_gates() -> None:
    """Group 7: Final expanded timeline enforces <= 20% budget, 0 adjacent specialty shots, and entrance->cross protection."""
    bible = _hospital_bible(v3_flag=True, cs2_flag=True)

    def _mk_ordinary(idx: int) -> Dict[str, Any]:
        return {
            "shot_id": f"S{idx:03d}",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "framing": "Medium Shot",
            "camera_motion": "static",
            "post_camera_motion": "static",
            "subpixel_move": "static",
            "primary_character_id": "CHAR_WALTER",
            "blocking": {"in_frame": ["CHAR_WALTER"], "present": ["CHAR_WALTER", "CHAR_GAVIN"]},
        }

    def _mk_env(idx: int) -> Dict[str, Any]:
        return {
            "shot_id": f"S{idx:03d}",
            "scene_id": "S01",
            "location": "LOC_ROOM_214",
            "framing": "Wide Shot",
            "empty_scene": True,
            "characters_present": [],
            "primary_character_id": "",
            "continuity_role": "v3_environment_cutaway",
            "camera_motion": "static",
            "post_camera_motion": "static",
            "subpixel_move": "static",
            "target_trim_duration_s": 3.5,
            "blocking": {"in_frame": [], "present": ["CHAR_WALTER", "CHAR_GAVIN"]},
            "resolved_camera_craft": {
                "version": 3,
                "technique": "environment_static",
                "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
                "max_keep_s": 4.0,
                "max_source_end_s": 4.0,
            },
        }

    # 1. Adjacent specialty shots fail CGV3_ADJACENT_SPECIALTY_SHOTS
    shots_adj = [_mk_ordinary(1), _mk_env(2), _mk_env(3), _mk_ordinary(4), _mk_ordinary(5), _mk_ordinary(6), _mk_ordinary(7), _mk_ordinary(8), _mk_ordinary(9), _mk_ordinary(10)]
    codes_adj = {f["code"] for f in cg3.audit_cinema_grammar_v3(shots_adj, bible)}
    assert "CGV3_ADJACENT_SPECIALTY_SHOTS" in codes_adj

    # 2. 2/5 = 40% > 20% fails CGV3_SPECIALTY_BUDGET_EXCEEDED even when non-adjacent
    shots_over = [_mk_env(1), _mk_ordinary(2), _mk_env(3), _mk_ordinary(4), _mk_ordinary(5)]
    codes_over = {f["code"] for f in cg3.audit_cinema_grammar_v3(shots_over, bible)}
    assert "CGV3_SPECIALTY_BUDGET_EXCEEDED" in codes_over

    # 3. 1/5 = 20% spaced passes cleanly
    shots_ok = [_mk_env(1), _mk_ordinary(2), _mk_ordinary(3), _mk_ordinary(4), _mk_ordinary(5)]
    assert cg3.audit_cinema_grammar_v3(shots_ok, bible) == []

    # 4. Cutaway splitting opposite-doorway character_entrance -> mandatory character_cross fails CGV3_LIFECYCLE_INTERRUPTION
    ent_shot = {
        "shot_id": "S001",
        "scene_id": "S01",
        "location": "LOC_ROOM_214",
        "continuity_role": "character_entrance",
        "blocking": {
            "door_side": "left",
            "in_frame": ["CHAR_MIRIAM"],
            "present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_MIRIAM"],
            "marks": {
                "CHAR_WALTER": {"side": "right"},
                "CHAR_GAVIN": {"side": "left"},
                "CHAR_MIRIAM": {"side": "right"},
            },
        },
    }
    codes_life = {f["code"] for f in cg3.audit_cinema_grammar_v3([ent_shot, _mk_env(2)], bible)}
    assert "CGV3_LIFECYCLE_INTERRUPTION" in codes_life


def test_duration_custody_in_trim_quality_validator() -> None:
    """Group 6A: trim_quality.validate_window rejects a reviewer window exceeding a specialty shot's max_keep_s / max_source_end_s."""
    facts = {
        "version": tq.VERSION,
        "duration_s": 10.0,
        "current": {"start_s": 0.0, "end_s": 2.0},
        "measured": {"start_s": 0.0, "end_s": 10.0},
        "forbidden": [],
        "speech_words": [],
        "lines": [],
    }
    fw_shot = {
        "shot_id": "S_FW",
        "resolved_camera_craft": {
            "version": 3,
            "technique": "footwear_detail_static",
            "max_keep_s": 2.5,
            "max_source_end_s": 2.5,
        },
    }
    ev_5s = [{"source": "reviewer", "start_s": float(i), "end_s": float(i + 1)} for i in range(5)]
    probs_over = tq.validate_window(facts, 0.0, 5.0, evidence=ev_5s, shot=fw_shot)
    assert any("max_keep_s=2.50s" in p for p in probs_over), probs_over
    assert any("max_source_end_s=2.50s" in p for p in probs_over), probs_over

    ev_25s = [
        {"source": "reviewer", "start_s": 0.0, "end_s": 1.0},
        {"source": "reviewer", "start_s": 1.0, "end_s": 2.0},
        {"source": "reviewer", "start_s": 2.0, "end_s": 2.5},
    ]
    assert tq.validate_window(facts, 0.0, 2.5, evidence=ev_25s, shot=fw_shot) == []


@needs_ffmpeg
def test_end_to_end_15_shot_sequence_integration_and_assembly_duration_caps(tmp_path: Path) -> None:
    """Group 6B, 9 & 10: End-to-end 15-shot sequence (3 spaced v3 specialty shots = 20%) through staging, compile,
    preflight, keyframe planning, and synthetic FFmpeg assembly verifying duration caps hold even under HYBRID_VO."""
    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    proj = tmp_path / "e2e_v3"
    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    for anc in ("CHAR_WALTER.png", "CHAR_GAVIN.png"):
        _make_noise_png(dirs["anchors"] / anc, seed=21)
    _make_noise_png(dirs["setups"] / "LOC_ROOM_214__master_plate.png", seed=22)
    _make_noise_png(dirs["setups"] / "LOC_ROOM_214__detail_plate.png", seed=23)
    _make_noise_png(dirs["setups"] / "LOC_ROOM_214__elev_diag_35.png", seed=24)
    _make_noise_png(dirs["setups"] / "LOC_CORRIDOR__detail_plate.png", seed=25)

    # 15 beats: B001 environment_static, B006 footwear_detail_static -> B007 anchored face, B011 high_diagonal_35_static (3/15 = 20%, spaced)
    beats: List[Dict[str, Any]] = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": [],
            "action_summary": "Rain slips down the dark patient-room window beside the warm bedside lamp.",
            "target_trim_duration_s": 3.5,
            "camera_craft": {
                "version": 3,
                "technique": "environment_static",
                "motivation": "Establish quiet night atmosphere before the confrontation begins.",
                "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
            },
        }
    ]
    lines = [
        ("CHAR_GAVIN", "CHAR_WALTER", "The papers are ready tonight."),
        ("CHAR_WALTER", "CHAR_GAVIN", "I am not signing anything at midnight."),
        ("CHAR_GAVIN", "CHAR_WALTER", "Morning transport is already booked."),
        ("CHAR_WALTER", "CHAR_GAVIN", "Then cancel the transport."),
    ]
    for i, (spk, adr, txt) in enumerate(lines, start=2):
        beats.append(
            {
                "beat_id": f"B{i:03d}", "scene_id": "S02", "chapter_id": "CH01", "location": "LOC_ROOM_214",
                "time_of_day": "NIGHT",
                "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
                "speaker_id": spk, "addressee": adr, "dialogue": txt,
                "action_summary": f"{spk} speaks across the room.",
                "target_trim_duration_s": 4.0,
            }
        )
    # B006 footwear detail in corridor -> B007 ordinary anchored face shot
    beats.append(
        {
            "beat_id": "B006", "scene_id": "S03", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN"],
            "action_summary": "Gavin takes one slow weight-bearing step down the corridor tile.",
            "target_trim_duration_s": 2.4,
            "camera_craft": {
                "version": 3,
                "technique": "footwear_detail_static",
                "motivation": "Mark Gavin's pause in the hall via gait before revealing his face.",
                "view_id": "CORRIDOR_FLOOR",
            },
        }
    )
    beats.append(
        {
            "beat_id": "B007", "scene_id": "S03", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN"],
            "speaker_id": "CHAR_GAVIN",
            "dialogue": "Give me five minutes.",
            "action_summary": "Gavin stops at the threshold, then turns the handle of Room 214.",
            "target_trim_duration_s": 3.5,
        }
    )
    # B008..B015 back in Room 214, with B011 as elevated diagonal
    for i in range(8, 16):
        spk = "CHAR_GAVIN" if i % 2 == 0 else "CHAR_WALTER"
        adr = "CHAR_WALTER" if spk == "CHAR_GAVIN" else "CHAR_GAVIN"
        b_item: Dict[str, Any] = {
            "beat_id": f"B{i:03d}", "scene_id": "S04", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "target_trim_duration_s": 4.0,
        }
        if i == 11:
            b_item["action_summary"] = "Both men hold tense silence across the room."
            b_item["camera_craft"] = {
                "version": 3,
                "technique": "high_diagonal_35_static",
                "motivation": "Emphasize Walter's isolation in the institutional room.",
                "view_id": "PATIENT_ROOM_CORNER_HIGH35",
            }
        else:
            b_item["speaker_id"] = spk
            b_item["addressee"] = adr
            b_item["dialogue"] = f"Check line {i} on the clinic receipt."
            b_item["action_summary"] = f"{spk} holds firm eye contact."
            if i == 8:
                b_item["transition_motivation"] = "Match cut on the door handle as Gavin enters from the corridor."
                b_item["action_summary"] = "Gavin steps through the open door and looks directly at Walter."
        beats.append(b_item)

    cn = {c["id"]: c["name"] for c in bible["characters"]}
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names=cn)
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    ok_pf, pf_findings = FilmQCEngine.validate_manifest_preflight(man, bible=bible)
    assert ok_pf is True, f"Expected clean preflight on 15-shot v3 sequence, got: {pf_findings}"
    broken = copy.deepcopy(man)
    del broken["shots"][7]["transition_motivation"]
    ok, issues = FilmQCEngine.validate_manifest_preflight(broken, bible=bible)
    assert not ok and any("SEQ_CROSS_SCENE_UNMOTIVATED_JUMP" in x["error"] for x in issues)

    planned = kc.KeyframeComposer.plan_missing_scene_keyframes(bible, man, proj)
    assert planned

    # Assemble the 3 specialty shots (including a 6.5s VO track on the 4.0s environment shot) to prove assembly enforces caps
    raw_6s = tmp_path / "raw_6s.mp4"
    long_vo = tmp_path / "long_vo.wav"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:d=6.0",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:d=6.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(raw_6s),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:d=6.5",
            str(long_vo),
        ],
        check=True,
    )
    spec_shots = [copy.deepcopy(s) for s in man["shots"] if cg3.get_resolved_craft(s) is not None]
    assert len(spec_shots) == 3
    # Attempt to stretch environment_static via HYBRID_VO with a 6.5s VO track and footwear_detail via 6.0s raw clip
    spec_shots[0]["audio_mode"] = "HYBRID_VO"
    spec_shots[0]["voiceover_path"] = str(long_vo)
    out_mp4 = tmp_path / "out" / "v3_master.mp4"
    rep = ma.MasterAssembler.assemble_project(
        shots_manifest={"shots": spec_shots},
        clip_paths_by_shot={s["shot_id"]: raw_6s for s in spec_shots},
        output_mp4=out_mp4,
        story_bible=bible,
        export_stems=True,
    )
    assert rep["success"] is True and out_mp4.is_file() and rep["stem_ok"] is True
    tl = {t["shot_id"]: t["duration_s"] for t in rep["shot_timeline"]}
    by_tech = {s["resolved_camera_craft"]["technique"]: tl[s["shot_id"]] for s in spec_shots}
    assert by_tech["environment_static"] <= 4.05, by_tech
    assert by_tech["footwear_detail_static"] <= 2.55, by_tech
    assert by_tech["high_diagonal_35_static"] <= 4.05, by_tech

    # Flag-OFF parity in MasterAssembler: stale resolved_camera_craft on a shot must NOT clamp when v3 is False!
    bible_off_ma = copy.deepcopy(bible)
    bible_off_ma["world_rules"]["cinema_camera_craft_v3"] = False
    stale_fw = copy.deepcopy(next(s for s in spec_shots if s["resolved_camera_craft"]["technique"] == "footwear_detail_static"))
    stale_fw["target_trim_duration_s"] = 5.0
    out_off_mp4 = tmp_path / "out_off" / "off_master.mp4"
    rep_off = ma.MasterAssembler.assemble_project(
        shots_manifest={"shots": [stale_fw]},
        clip_paths_by_shot={stale_fw["shot_id"]: raw_6s},
        output_mp4=out_off_mp4,
        story_bible=bible_off_ma,
        export_stems=True,
    )
    assert rep_off["success"] is True and rep_off["shot_timeline"][0]["duration_s"] >= 4.5, rep_off["shot_timeline"]


def test_gpt_sol_v3_review_regressions_all_8_fixes(tmp_path: Path) -> None:
    """Regressions for all 8 code findings from GPT Sol 6.1 review of c1b4c0d6:
    1. Missing elev_diag_35 plate fails closed (ValueError CGV3_MISSING_ELEVATED_PLATE) for BOTH pack_on=False and pack_on=True.
    2. Flag-OFF preserves CS2 subpixel_move='static' (never overwritten by authored pan_left) and MasterAssembler ignores stale resolved_camera_craft when v3 is False.
    3. Footwear detail with anchors_dir=None never falls back to portrait anchor in first_frame_path; audit catches portrait anchors in first_frame_path.
    4. Face-free prompt isolation: converted environment_static scrubs character names from video prompt; footwear keyframe omits 'Readable exposure on faces' and 'Five distinct fingers'.
    5. Early staging branches (insert + camera_motion='tilt_up' / camera_move='footstep_tilt_up') preserve validation errors before motion normalization.
    6. Compiler-generated v3 key (without canonical_kf_override) finalizes BEFORE keyframes_map lookup so recompiling binds approved elevated still.
    7. Unconditional hard <= 20% budget ceiling catches 1/4 (25%) and 1/1 (100%) specialty timelines.
    8. `take-verdict record` passes manifest shot into validate_window and rejects over-cap footwear windows immediately.
    """
    from muse_studio import cli

    # 1. Missing elevated plate fails closed for pack_on=False AND pack_on=True
    for pack_flag in (False, True):
        b_hd = _hospital_bible(v3_flag=True, cs2_flag=True)
        b_hd["world_rules"]["ref_pack_v1"] = pack_flag
        proj_miss = tmp_path / f"miss_elev_{pack_flag}"
        dirs_m = kc.KeyframeComposer.ensure_asset_dirs(proj_miss)
        _make_noise_png(dirs_m["setups"] / "LOC_ROOM_214__master_plate.png", seed=41)
        _make_noise_png(dirs_m["anchors"] / "CHAR_WALTER.png", seed=42)
        _make_noise_png(dirs_m["anchors"] / "CHAR_GAVIN.png", seed=43)
        beats_m = _baseline_beats()
        beats_m.append(
            {
                "beat_id": "B003", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
                "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
                "action_summary": "Silent standoff.",
                "camera_craft": {
                    "version": 3,
                    "technique": "high_diagonal_35_static",
                    "motivation": "Show institutional isolation.",
                    "view_id": "PATIENT_ROOM_CORNER_HIGH35",
                },
            }
        )
        cs2.apply_cinema_staging_v2_pass(beats_m, b_hd, char_names={"CHAR_WALTER": "Walter Mercer", "CHAR_GAVIN": "Gavin Mercer"})
        man_m = ScreenplayCompiler.compile_shots(b_hd, beats_m, strict_bible=False, anchors_dir=dirs_m["anchors"])
        with pytest.raises(ValueError, match="CGV3_MISSING_ELEVATED_PLATE"):
            kc.KeyframeComposer.plan_missing_scene_keyframes(b_hd, man_m, proj_miss)

    # 2. Flag-OFF parity: subpixel_move stays 'static' under CS2 even if authored beat had subpixel_move='pan_left'
    b_off = _hospital_bible(v3_flag=False, cs2_flag=True)
    beats_off = _baseline_beats()
    beats_off[0]["subpixel_move"] = "pan_left"
    man_off = ScreenplayCompiler.compile_shots(b_off, beats_off, strict_bible=False)
    assert man_off["shots"][0]["subpixel_move"] == "static"

    # 3 & 4. Footwear with anchors_dir=None has empty first_frame_path (no portrait!), no dim-face or fingers text in KF;
    #        converted environment_static scrubs character names from video prompt!
    b_on = _hospital_bible(v3_flag=True, cs2_flag=True)
    beats_iso = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "action_summary": "Gavin stands beside the hospital bed facing Walter seated in the armchair.",
            "camera_craft": {
                "version": 3,
                "technique": "environment_static",
                "motivation": "Hold empty window after Gavin leaves.",
                "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
            },
        },
        {
            "beat_id": "B002", "scene_id": "S02", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT",
            "characters_present": ["CHAR_GAVIN"],
            "action_summary": "Gavin takes one slow step forward.",
            "camera_craft": {
                "version": 3,
                "technique": "footwear_detail_static",
                "motivation": "Establish arrival through footwear before anchored cut.",
                "view_id": "CORRIDOR_FLOOR",
            },
        },
    ]
    cs2.apply_cinema_staging_v2_pass(beats_iso, b_on, char_names={"CHAR_WALTER": "Walter Mercer", "CHAR_GAVIN": "Gavin Mercer"})
    man_iso = ScreenplayCompiler.compile_shots(b_on, beats_iso, strict_bible=False, anchors_dir=None)
    sh_env, sh_fw = man_iso["shots"][0], man_iso["shots"][1]
    assert "gavin" not in sh_env["compiled_prompt"].lower() and "walter" not in sh_env["compiled_prompt"].lower()
    assert sh_fw["first_frame_path"] == ""
    proj_iso = tmp_path / "proj_iso"
    dirs_iso = kc.KeyframeComposer.ensure_asset_dirs(proj_iso)
    _make_noise_png(dirs_iso["setups"] / "LOC_CORRIDOR__detail_plate.png", seed=44)
    planned_iso = kc.KeyframeComposer.plan_missing_scene_keyframes(b_on, man_iso, proj_iso)
    fw_kf = next(it for it in planned_iso if it.kf_id == sh_fw["keyframe_key"])
    assert "readable exposure on faces" not in fw_kf.prompt.lower()
    assert "five distinct fingers" not in fw_kf.prompt.lower()

    # Audit catches portrait anchor in first_frame_path on footwear_detail_static
    sh_fw_bad = {**sh_fw, "first_frame_path": "CHAR_GAVIN.png"}
    assert any(f["code"] == "CGV3_FOOTWEAR_FACE_LEAK" for f in cg3.audit_cinema_grammar_v3([sh_fw_bad], b_on))

    # 3b. Directory-qualified bible anchor_image ('anchors/CHAR_GAVIN.png') + anchors_dir=None + stale shot-ID binding
    b_dir_anc = copy.deepcopy(b_on)
    for ch in b_dir_anc["characters"]:
        ch["anchor_image"] = f"anchors/{ch['anchor_image']}"
    stale_still = tmp_path / "stale_shot_still.png"
    _make_noise_png(stale_still, seed=45)
    sid_env, sid_fw = sh_env["shot_id"], sh_fw["shot_id"]
    stale_rec = {"keyframe_key": "OLD_STALE_KEY_BEFORE_V3", "still": str(stale_still)}
    beats_stale = copy.deepcopy(beats_iso)
    cs2.apply_cinema_staging_v2_pass(
        beats_stale, b_dir_anc, char_names={"CHAR_WALTER": "Walter Mercer", "CHAR_GAVIN": "Gavin Mercer"}
    )
    man_stale = ScreenplayCompiler.compile_shots(
        b_dir_anc,
        beats_stale,
        strict_bible=False,
        anchors_dir=None,
        keyframes_map={sid_env: str(stale_still), sid_fw: str(stale_still)},
        keyframe_bindings={sid_env: stale_rec, sid_fw: stale_rec},
    )
    sh_env_stale, sh_fw_stale = man_stale["shots"][0], man_stale["shots"][1]
    assert sh_env_stale["first_frame_path"] == "", sh_env_stale["first_frame_path"]
    assert sh_fw_stale["first_frame_path"] == "", sh_fw_stale["first_frame_path"]
    assert "BLOCKING_STILL_PREDATES" in ((sh_fw_stale.get("blocking") or {}).get("warnings") or [])
    # And audit catches directory-qualified portrait anchors on both footwear_detail_static and environment_static
    sh_fw_dir_bad = {**sh_fw_stale, "first_frame_path": "anchors/CHAR_GAVIN.png"}
    assert any(
        f["code"] == "CGV3_FOOTWEAR_FACE_LEAK" for f in cg3.audit_cinema_grammar_v3([sh_fw_dir_bad], b_dir_anc)
    )
    sh_env_dir_bad = {**sh_env_stale, "first_frame_path": "anchors\\CHAR_GAVIN.png"}
    assert any(
        f["code"] == "CGV3_ENVIRONMENT_CONTAMINATION" for f in cg3.audit_cinema_grammar_v3([sh_env_dir_bad], b_dir_anc)
    )

    # 5. Early insert branch preserves invalid tilt_up / camera_move='footstep_tilt_up' errors before normalization
    beats_early = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "framing": "Static Prop Insert",
            "cutaway_type": "prop_insert",
            "camera_motion": "tilt_up",
            "force_native_camera_motion": True,
            "action_summary": "Still night window.",
            "camera_craft": {
                "version": 3,
                "technique": "environment_static",
                "motivation": "Quiet room window.",
                "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
            },
        },
        {
            "beat_id": "B002", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "framing": "Static Prop Insert",
            "camera_move": "footstep_tilt_up",
            "action_summary": "Low floor move.",
        },
    ]
    cs2.apply_cinema_staging_v2_pass(beats_early, b_on, char_names={"CHAR_WALTER": "Walter Mercer"})
    man_early = ScreenplayCompiler.compile_shots(b_on, beats_early, strict_bible=False)
    codes_early = {f["code"] for f in cg3.audit_cinema_grammar_v3(man_early["shots"], b_on)}
    assert "CGV3_CONTRADICTORY_CAMERA_MOTION" in codes_early
    assert "CGV3_UNSAFE_FACE_BLIND_REVEAL" in codes_early

    # 6. Compiler-generated v3 key (without canonical_kf_override) binds approved still on recompile
    b_rebind = _baseline_beats()[0]
    b_rebind["camera_craft"] = {
        "version": 3,
        "technique": "high_diagonal_35_static",
        "motivation": "Show institutional isolation.",
        "view_id": "PATIENT_ROOM_CORNER_HIGH35",
    }
    man_k1 = ScreenplayCompiler.compile_shots(b_on, [copy.deepcopy(b_rebind)], strict_bible=False)
    emitted_k = man_k1["shots"][0]["keyframe_key"]
    assert cg3.craft_key_fragment(man_k1["shots"][0]["resolved_camera_craft"]).lower() in emitted_k.lower()
    approved_still = str(tmp_path / "approved_elevated.png")
    man_k2 = ScreenplayCompiler.compile_shots(
        b_on, [copy.deepcopy(b_rebind)], strict_bible=False, keyframes_map={emitted_k: approved_still}
    )
    assert man_k2["shots"][0]["first_frame_path"] == approved_still

    # 7. Unconditional hard <= 20% budget ceiling catches 1/4 (25%) and 1/1 (100%)
    sh_ord = {"shot_id": "SO", "scene_id": "S01", "location": "LOC_ROOM_214", "blocking": {"in_frame": ["CHAR_WALTER"]}}
    codes_1_of_4 = {f["code"] for f in cg3.audit_cinema_grammar_v3([sh_env, sh_ord, sh_ord, sh_ord], b_on)}
    assert "CGV3_SPECIALTY_BUDGET_EXCEEDED" in codes_1_of_4
    codes_1_of_1 = {f["code"] for f in cg3.audit_cinema_grammar_v3([sh_env], b_on)}
    assert "CGV3_SPECIALTY_BUDGET_EXCEEDED" in codes_1_of_1

    # 8. CLI take-verdict record rejects over-cap 5.0s footwear window immediately
    from types import SimpleNamespace

    tv_proj = tmp_path / "tv_proj"
    tv_proj.mkdir()
    b_tv = _hospital_bible(v3_flag=True, cs2_flag=True)
    b_tv["world_rules"]["trim_by_quality_v1"] = True
    (tv_proj / "story_bible.json").write_text(json.dumps(b_tv), encoding="utf-8")
    (tv_proj / "shots_manifest.json").write_text(json.dumps({"shots": [sh_fw]}), encoding="utf-8")
    clip_dummy = tv_proj / "verified_clips" / f"{sh_fw['shot_id']}.mp4"
    clip_dummy.parent.mkdir(parents=True, exist_ok=True)
    clip_dummy.write_bytes(b"\x00" * 1024)
    (tv_proj / "qc_audit_report.json").write_text(
        json.dumps(
            {
                "passed_clips": {sh_fw["shot_id"]: str(clip_dummy)},
                "per_shot_qc": {
                    sh_fw["shot_id"]: {
                        "metrics": {
                            tq.FACTS_KEY: {
                                "version": tq.VERSION,
                                "duration_s": 10.0,
                                "current": {"start_s": 0.0, "end_s": 2.0},
                                "measured": {"start_s": 0.0, "end_s": 10.0},
                                "forbidden": [],
                                "speech_words": [],
                                "lines": [],
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    args_tv = SimpleNamespace(
        project_dir=str(tv_proj),
        action="record",
        shot=sh_fw["shot_id"],
        verdict="APPROVED",
        reviewer="qa",
        evidence=[f"{i}-{i + 1}|floor|clean step|ok" for i in range(5)],
        kept_start=None,
        kept_end=None,
        self_review=False,
        window_start=0.0,
        window_end=5.0,
        window_reason="",
    )
    rc_tv = cli.cmd_take_verdict(args_tv)
    assert rc_tv == 2  # rejected immediately by validate_window with specialty shot context!


def _write_synthetic_camera_video(
    out_path: Path,
    *,
    mode: str,
    n_frames: int = 72,
    fps: float = 24.0,
    inject_bg_anomaly: bool = False,
) -> Path:
    """Create a deterministic 640x360 synthetic textured video simulating real camera trajectories."""
    rng = np.random.default_rng(777)
    W, H = 640, 360
    # Rich multi-scale architectural grid + texture canvas (960x540) so optical flow & homography lock crisply
    cw, ch = 960, 540
    canvas = np.full((ch, cw, 3), 90, dtype=np.uint8)
    for x in range(20, cw, 48):
        cv2.line(canvas, (x, 0), (x, ch), (150, 145, 138), 2)
    for y in range(20, ch, 48):
        cv2.line(canvas, (0, y), (cw, y), (140, 136, 130), 2)
    for _ in range(180):
        px = int(rng.integers(30, cw - 30))
        py = int(rng.integers(30, ch - 30))
        rad = int(rng.integers(5, 16))
        col = tuple(int(c) for c in rng.integers(45, 225, size=3))
        cv2.rectangle(canvas, (px - rad, py - rad), (px + rad, py + rad), col, -1)

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    vw = cv2.VideoWriter(str(out_path), fourcc, fps, (W, H))
    assert vw.isOpened(), f"Could not open VideoWriter for {out_path}"
    ox0, oy0 = (cw - W) // 2, (ch - H) // 2
    try:
        for fi in range(n_frames):
            u = fi / float(max(1, n_frames - 1))
            if mode == "slider_right":
                # Camera slides right -> crop window moves right -> background shifts screen-left (negative tx)
                dx = int(round(u * 90.0))
                frm = canvas[oy0 : oy0 + H, ox0 + dx : ox0 + dx + W].copy()
            elif mode == "slider_left":
                dx = int(round(u * 90.0))
                frm = canvas[oy0 : oy0 + H, ox0 - dx : ox0 - dx + W].copy()
            elif mode == "dolly_in_slow":
                scale = 1.0 + 0.10 * u
                win_w = int(round(W / scale))
                win_h = int(round(H / scale))
                x0 = (cw - win_w) // 2
                y0 = (ch - win_h) // 2
                frm = cv2.resize(canvas[y0 : y0 + win_h, x0 : x0 + win_w], (W, H), interpolation=cv2.INTER_LINEAR)
            elif mode == "runaway_zoom":
                scale = 1.0 + 0.36 * u
                win_w = int(round(W / scale))
                win_h = int(round(H / scale))
                x0 = (cw - win_w) // 2
                y0 = (ch - win_h) // 2
                frm = cv2.resize(canvas[y0 : y0 + win_h, x0 : x0 + win_w], (W, H), interpolation=cv2.INTER_LINEAR)
            elif mode == "rack_focus_fg_to_bg":
                base = canvas[oy0 : oy0 + H, ox0 : ox0 + W].copy()
                blur_fg = cv2.GaussianBlur(base, (15, 15), 4.0)
                blur_bg = cv2.GaussianBlur(base, (15, 15), 4.0)
                frm = base.copy()
                # Foreground band (bottom 35%) starts sharp -> blurs out; subject band (upper-mid) starts soft -> sharpens
                fg_y = int(H * 0.65)
                frm[fg_y:, :] = cv2.addWeighted(base[fg_y:, :], max(0.0, 1.0 - u), blur_fg[fg_y:, :], min(1.0, u), 0)
                frm[:fg_y, :] = cv2.addWeighted(blur_bg[:fg_y, :], max(0.0, 1.0 - u), base[:fg_y, :], min(1.0, u), 0)
            elif mode == "tilt_up":
                # Camera tilts UP -> crop window moves UP on canvas -> static background moves DOWN (+ty)
                dy = int(round(u * 84.0))
                frm = canvas[oy0 - dy : oy0 - dy + H, ox0 : ox0 + W].copy()
            elif mode == "tilt_down":
                dy = int(round(u * 84.0))
                frm = canvas[oy0 + dy : oy0 + dy + H, ox0 : ox0 + W].copy()
            elif mode == "tilt_up_pullback":
                dy = int(round(u * 60.0))
                scale = 1.0 - 0.28 * u
                win_w = min(cw - 4, int(round(W / scale)))
                win_h = min(ch - 4, int(round(H / scale)))
                x0 = max(0, (cw - win_w) // 2)
                y0 = max(0, min(ch - win_h, (ch - win_h) // 2 - dy))
                frm = cv2.resize(canvas[y0 : y0 + win_h, x0 : x0 + win_w], (W, H), interpolation=cv2.INTER_LINEAR)
            else:  # static
                frm = canvas[oy0 : oy0 + H, ox0 : ox0 + W].copy()

            if inject_bg_anomaly and fi >= n_frames // 2:
                # Sudden self-opening dark cabinet / solid anomaly block appearing mid-clip in upper-left interior cell
                cv2.rectangle(frm, (140, 70), (260, 175), (245, 245, 245), -1)
                cv2.rectangle(frm, (155, 85), (245, 160), (15, 15, 15), -1)
            vw.write(frm)
    finally:
        vw.release()
    return out_path


def test_phase2a_camera_move_profiles_compile_preflight_and_cli_gating(tmp_path: Path) -> None:
    """Phase 2A: environment_lateral_slider, dolly_push_in_slow, and rack_focus_static compile cleanly under v3,
    obey single-axis contracts, preserve flag-OFF parity, and wire into CLI QC context safely."""
    from muse_studio import cli

    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    # 15 beats so 3 Phase 2A specialty shots sit exactly at 3/15 = 20% and are non-adjacent
    beats: List[Dict[str, Any]] = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT", "characters_present": [],
            "action_summary": "Quiet dark hospital window beside the warm practical lamp.",
            "target_trim_duration_s": 3.5,
            "camera_craft": {
                "version": 3,
                "technique": "environment_lateral_slider",
                "direction": "right",
                "motivation": "Open the scene with 3D architectural parallax past the doorway edge.",
                "view_id": "PATIENT_ROOM_WINDOW_NIGHT",
            },
        }
    ]
    for i in range(2, 16):
        spk = "CHAR_GAVIN" if i % 2 == 0 else "CHAR_WALTER"
        adr = "CHAR_WALTER" if spk == "CHAR_GAVIN" else "CHAR_GAVIN"
        b_it: Dict[str, Any] = {
            "beat_id": f"B{i:03d}", "scene_id": "S02", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "target_trim_duration_s": 3.8,
        }
        if i == 7:
            b_it["characters_present"] = ["CHAR_WALTER"]
            b_it["primary_character_id"] = "CHAR_WALTER"
            b_it["action_summary"] = "Focus glides from the foreground bedside cup onto Walter's calm eyes."
            b_it["camera_craft"] = {
                "version": 3,
                "technique": "rack_focus_static",
                "focus_direction": "fg_to_bg",
                "motivation": "Shift visual attention optically from bedside prop to Walter without moving the tripod.",
                "view_id": "RACK_FOCUS_FG_TO_FACE",
            }
        elif i == 13:
            b_it["characters_present"] = ["CHAR_WALTER"]
            b_it["primary_character_id"] = "CHAR_WALTER"
            b_it["action_summary"] = "Walter absorbs the betrayal in quiet stillness."
            b_it["camera_craft"] = {
                "version": 3,
                "technique": "dolly_push_in_slow",
                "motivation": "Slow physical dolly push-in on Walter's realization turn.",
                "view_id": "DOLLY_PUSH_EYELINE",
            }
        else:
            b_it["speaker_id"] = spk
            b_it["addressee"] = adr
            b_it["dialogue"] = f"Check line {i} on the clinic chart."
            b_it["action_summary"] = f"{spk} holds calm eye contact."
        beats.append(b_it)

    cn = {c["id"]: c["name"] for c in bible["characters"]}
    proj_2a = tmp_path / "p2a"
    dirs_2a = kc.KeyframeComposer.ensure_asset_dirs(proj_2a)
    for anc in ("CHAR_WALTER.png", "CHAR_GAVIN.png"):
        _make_noise_png(dirs_2a["anchors"] / anc, seed=61)
    _make_noise_png(dirs_2a["setups"] / "LOC_ROOM_214__master_plate.png", seed=62)
    _make_noise_png(dirs_2a["setups"] / "LOC_ROOM_214__detail_plate.png", seed=63)
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names=cn)
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs_2a["anchors"])
    ok_pf, pf_findings = FilmQCEngine.validate_manifest_preflight(man, bible=bible)
    assert ok_pf is True, f"Expected clean Phase 2A preflight, got: {pf_findings}"

    sh_slider = next(s for s in man["shots"] if (s.get("resolved_camera_craft") or {}).get("technique") == "environment_lateral_slider")
    sh_rack = next(s for s in man["shots"] if (s.get("resolved_camera_craft") or {}).get("technique") == "rack_focus_static")
    sh_dolly = next(s for s in man["shots"] if (s.get("resolved_camera_craft") or {}).get("technique") == "dolly_push_in_slow")

    assert sh_slider["allow_camera_motion"] is True
    assert sh_slider["empty_scene"] is True and sh_slider["first_frame_path"] == ""
    assert "horizontal slider camera motion" in sh_slider["compiled_prompt"].lower()
    assert sh_slider["subpixel_move"] == "static" and sh_slider["post_camera_motion"] == "static"

    assert sh_rack["allow_camera_motion"] is False
    assert "rack focus" in sh_rack["compiled_prompt"].lower()
    assert "does not move, pan, tilt, or zoom" in sh_rack["compiled_prompt"].lower()

    assert sh_dolly["allow_camera_motion"] is True
    assert sh_dolly["lead_face_required"] is True
    assert len((sh_dolly.get("blocking") or {}).get("in_frame") or []) == 1
    assert "physical 50mm dolly push-in" in sh_dolly["compiled_prompt"].lower()

    # CLI _qc_eval_shot injects cinema_camera_craft_v3 flag ONLY on v3 shots when enabled,
    # and skips _with_face_gate on faces=='forbidden' (footwear_detail_static)
    fw_shot_cli = {
        "shot_id": "S_FW_CLI",
        "characters_present": ["CHAR_GAVIN"],
        "resolved_camera_craft": {"version": 3, "technique": "footwear_detail_static", "faces": "forbidden"},
    }
    qc_s_on = cli._qc_eval_shot(fw_shot_cli, tmp_path, bible, bible["characters"], "CHAR_WALTER", None, None, False)
    assert (qc_s_on.get("world_rules") or {}).get("cinema_camera_craft_v3") is True
    assert "face_gate" not in qc_s_on
    qc_s_off = cli._qc_eval_shot(fw_shot_cli, tmp_path, _hospital_bible(v3_flag=False), bible["characters"], "CHAR_WALTER", None, None, False)
    assert not (qc_s_off.get("world_rules") or {}).get("cinema_camera_craft_v3")

    # Negative validation: dolly with >12 spoken words fails closed with CGV3_DOLLY_SUBJECT_CONTRACT
    # Also verify causal_state_v1=True + character-owned props_ledger never leaks character names into empty v3 environment slider!
    b_cs = _hospital_bible(v3_flag=True, cs2_flag=True)
    b_cs["world_rules"]["causal_state_v1"] = True
    b_cs["props_ledger"] = [
        {
            "id": "PROP_PIN",
            "name": "Cardholder",
            "description": "Tan leather cardholder",
            "state_by_chapter": {"CH01": "Held against Walter's cardigan pocket."},
        }
    ]
    b_cs_beats = [copy.deepcopy(beats[0])]
    cs2.apply_cinema_staging_v2_pass(b_cs_beats, b_cs, char_names=cn)
    man_cs = ScreenplayCompiler.compile_shots(b_cs, b_cs_beats, strict_bible=False, anchors_dir=dirs_2a["anchors"])
    assert "walter" not in man_cs["shots"][0]["compiled_prompt"].lower()

    bad_dolly_beat = {
        "beat_id": "B_BAD", "scene_id": "S01", "location": "LOC_ROOM_214",
        "characters_present": ["CHAR_WALTER"],
        "dialogue": "One two three four five six seven eight nine ten eleven twelve thirteen fourteen words.",
        "camera_craft": {
            "version": 3,
            "technique": "dolly_push_in_slow",
            "motivation": "Invalid long speech dolly.",
        },
    }
    _, errs_d = cg3.validate_and_resolve_craft_request(bad_dolly_beat, bible["locations"][0])
    assert any(e["code"] == "CGV3_DOLLY_SUBJECT_CONTRACT" for e in errs_d)


def test_phase2a_motion_aware_qc_trajectory_homography_residual_and_face_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Phase 2A Motion-Aware QC verifies real optical trajectories, rejects wrong axis / runaway zoom /
    homography-compensated moving-background anomalies, checks rack focus, and catches face leaks."""
    sl_right_clip = _write_synthetic_camera_video(tmp_path / "sl_right.mp4", mode="slider_right")
    sl_left_clip = _write_synthetic_camera_video(tmp_path / "sl_left.mp4", mode="slider_left")
    sl_anom_clip = _write_synthetic_camera_video(tmp_path / "sl_anom.mp4", mode="slider_right", inject_bg_anomaly=True)
    dolly_ok_clip = _write_synthetic_camera_video(tmp_path / "dolly_ok.mp4", mode="dolly_in_slow")
    zoom_bad_clip = _write_synthetic_camera_video(tmp_path / "zoom_bad.mp4", mode="runaway_zoom")
    rack_ok_clip = _write_synthetic_camera_video(tmp_path / "rack_ok.mp4", mode="rack_focus_fg_to_bg")
    static_clip = _write_synthetic_camera_video(tmp_path / "static.mp4", mode="static")

    # Force YuNet off so synthetic non-face patterns don't depend on local ONNX model presence, and test face guard via mock
    monkeypatch.setattr(FilmQCEngine, "_get_yunet_bg_detector", classmethod(lambda cls, w=384, h=216: False))
    monkeypatch.setattr(FilmQCEngine, "_detect_face_rects", staticmethod(lambda frm: []))

    spec_sl_r = {
        "shot_id": "S_SLR",
        "empty_scene": True,
        "resolved_camera_craft": {
            "version": 3,
            "technique": "environment_lateral_slider",
            "direction": "right",
            "allow_native_motion": True,
            "max_keep_s": 4.0,
            "max_source_end_s": 4.0,
        },
    }
    res_ok = FilmQCEngine.analyze_camera_trajectory(sl_right_clip, spec_sl_r)
    assert res_ok["valid"] is True and res_ok["defects"] == [], res_ok
    assert res_ok["tx_cum_px"] < -20.0 and abs(res_ok["scale_cum_pct"]) < 4.0

    # Wrong direction (left clip tested against right contract) -> DEFECT_CAMERA_TRAJECTORY_MISMATCH
    res_rev = FilmQCEngine.analyze_camera_trajectory(sl_left_clip, spec_sl_r)
    assert any("DEFECT_CAMERA_TRAJECTORY_MISMATCH" in d for d in res_rev["defects"]), res_rev

    # Accidental zoom on slider -> DEFECT_CAMERA_UNINTENDED_ZOOM
    res_z = FilmQCEngine.analyze_camera_trajectory(zoom_bad_clip, spec_sl_r)
    assert any("DEFECT_CAMERA_UNINTENDED_ZOOM" in d for d in res_z["defects"]), res_z

    # Self-opening cabinet / moving anomaly while camera is smoothly sliding -> DEFECT_MOVING_BG_ANOMALY
    res_anom = FilmQCEngine.analyze_camera_trajectory(sl_anom_clip, spec_sl_r)
    assert any("DEFECT_MOVING_BG_ANOMALY" in d for d in res_anom["defects"]), res_anom

    # Dolly push-in: PASS slow +10% push, FAIL static 0% push, FAIL runaway +36% zoom
    spec_dolly = {
        "shot_id": "S_DLY",
        "blocking": {"in_frame": ["CHAR_WALTER"], "screen_positions": {"CHAR_WALTER": "screen-right"}},
        "resolved_camera_craft": {
            "version": 3,
            "technique": "dolly_push_in_slow",
            "allow_native_motion": True,
            "max_keep_s": 4.5,
            "max_source_end_s": 4.5,
        },
    }
    res_d_ok = FilmQCEngine.analyze_camera_trajectory(dolly_ok_clip, spec_dolly)
    assert res_d_ok["valid"] is True and res_d_ok["defects"] == [], res_d_ok
    assert 4.0 <= res_d_ok["scale_cum_pct"] <= 18.0
    res_d_stat = FilmQCEngine.analyze_camera_trajectory(static_clip, spec_dolly)
    assert any("DEFECT_CAMERA_TRAJECTORY_MISMATCH" in d for d in res_d_stat["defects"]), res_d_stat
    res_d_zoom = FilmQCEngine.analyze_camera_trajectory(zoom_bad_clip, spec_dolly)
    assert any("DEFECT_CAMERA_UNINTENDED_ZOOM" in d for d in res_d_zoom["defects"]), res_d_zoom

    # Rack focus static: PASS locked tripod with focus shift, FAIL drifting slider clip
    spec_rack = {
        "shot_id": "S_RF",
        "resolved_camera_craft": {
            "version": 3,
            "technique": "rack_focus_static",
            "focus_direction": "fg_to_bg",
            "allow_native_motion": False,
            "max_keep_s": 4.0,
            "max_source_end_s": 4.0,
        },
    }
    res_rf_ok = FilmQCEngine.analyze_camera_trajectory(rack_ok_clip, spec_rack)
    assert res_rf_ok["valid"] is True and res_rf_ok["defects"] == [], res_rf_ok
    assert res_rf_ok["focus_shift_ratio"] is not None and res_rf_ok["focus_shift_ratio"] > 1.2
    res_rf_drift = FilmQCEngine.analyze_camera_trajectory(sl_right_clip, spec_rack)
    assert any("DEFECT_CAMERA_DRIFT" in d for d in res_rf_drift["defects"]), res_rf_drift

    # Continuous face-leak guard on empty slider and footwear detail
    monkeypatch.setattr(FilmQCEngine, "_detect_face_rects", staticmethod(lambda frm: [(140, 40, 60, 60)]))
    res_leak_env = FilmQCEngine.analyze_camera_trajectory(sl_right_clip, spec_sl_r)
    assert any("DEFECT_ENVIRONMENT_PERSON_LEAK" in d for d in res_leak_env["defects"]), res_leak_env
    spec_fw = {
        "shot_id": "S_FW",
        "resolved_camera_craft": {
            "version": 3,
            "technique": "footwear_detail_static",
            "max_keep_s": 2.5,
            "max_source_end_s": 2.5,
        },
    }
    res_leak_fw = FilmQCEngine.analyze_camera_trajectory(static_clip, spec_fw)
    assert any("DEFECT_FOOTWEAR_FACE_LEAK" in d for d in res_leak_fw["defects"]), res_leak_fw


def _write_two_plane_parallax_slider_video(out_path: Path, *, n_frames: int = 72, fps: float = 24.0) -> Path:
    """Create a 1280x720 synthetic 2-depth-plane horizontal slider video (distant background + faster foreground edge)."""
    rng = np.random.default_rng(909)
    W, H = 1280, 720
    bw, bh = 1600, 720
    bg = np.full((bh, bw, 3), 82, dtype=np.uint8)
    for x in range(40, bw, 80):
        cv2.line(bg, (x, 0), (x, bh), (145, 140, 132), 3)
    for y in range(40, bh, 80):
        cv2.line(bg, (0, y), (bw, y), (135, 130, 125), 3)
    for _ in range(260):
        px, py = int(rng.integers(40, bw - 40)), int(rng.integers(40, bh - 40))
        rad = int(rng.integers(8, 22))
        col = tuple(int(c) for c in rng.integers(50, 215, size=3))
        cv2.rectangle(bg, (px - rad, py - rad), (px + rad, py + rad), col, -1)

    # Textured foreground pillar on the right third moving at 2.3x horizontal speed (pure horizontal parallax, sy == 1.0)
    pw = 220
    pillar = np.full((H, pw, 3), 55, dtype=np.uint8)
    for y in range(20, H, 36):
        cv2.line(pillar, (0, y), (pw, y), (105, 88, 72), 4)
    for _ in range(80):
        px, py = int(rng.integers(12, pw - 12)), int(rng.integers(12, H - 12))
        cv2.circle(pillar, (px, py), 6, (165, 145, 120), -1)

    vw = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (W, H))
    assert vw.isOpened()
    try:
        for fi in range(n_frames):
            u = fi / float(max(1, n_frames - 1))
            bg_dx = int(round(u * 100.0))
            frm = bg[:, bg_dx : bg_dx + W].copy()
            # Foreground pillar translates 2.3x faster leftward across the frame
            fg_x0 = int(round(980 - u * 230.0))
            x_a = max(0, fg_x0)
            x_b = min(W, fg_x0 + pw)
            if x_b > x_a:
                frm[:, x_a:x_b] = pillar[:, x_a - fg_x0 : x_b - fg_x0]
            vw.write(frm)
    finally:
        vw.release()
    return out_path


@needs_ffmpeg
def test_phase2a_gpt_sol_all_6_review_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regressions for all 6 findings from GPT Sol 6.1 audit of Phase 2A (42236b78):
    1. Stale resolved_camera_craft.faces='forbidden' does NOT disable _with_face_gate when v3 is OFF.
    2. Specialty duration clamp rejects verified speech overflow (speech_end=5.6s vs 4.5s cap) instead of silent truncation.
    3. Reaction-tail extension respects v3 specialty caps (cannot stretch 4.5s cap to 5.1s).
    4. Two-depth-plane horizontal parallax slider (720p) passes Motion-Aware QC without fake zoom or parallax anomaly.
    5. Every 6Hz frame is scanned for faces so a brief frames 9-15 leak in footwear_detail_static is caught.
    6. Gate 3E exceptions or invalid results fail closed with DEFECT_CAMERA_TRAJECTORY_UNVERIFIED.
    """
    from muse_studio import cli

    # 1. Flag-OFF stale faces='forbidden' still attaches face_gate
    b_off = _hospital_bible(v3_flag=False, cs2_flag=True)
    stale_fw = {
        "shot_id": "S_STALE_FW",
        "characters_present": ["CHAR_WALTER"],
        "resolved_camera_craft": {"version": 3, "technique": "footwear_detail_static", "faces": "forbidden"},
    }
    qc_off = cli._qc_eval_shot(stale_fw, tmp_path, b_off, b_off["characters"], "CHAR_WALTER", "MOCK_SETUP_ERR", None, False)
    assert "face_gate" in qc_off  # NOT skipped when v3 flag is OFF!

    # 4. Two-depth-plane 720p horizontal parallax slider passes cleanly without false zoom or anomaly
    monkeypatch.setattr(FilmQCEngine, "_get_yunet_bg_detector", classmethod(lambda cls, w=384, h=216: False))
    monkeypatch.setattr(FilmQCEngine, "_detect_face_rects", staticmethod(lambda frm: []))
    p2_clip = _write_two_plane_parallax_slider_video(tmp_path / "parallax_2plane.mp4")
    spec_p2 = {
        "shot_id": "S_P2",
        "empty_scene": True,
        "resolved_camera_craft": {
            "version": 3,
            "technique": "environment_lateral_slider",
            "direction": "right",
            "allow_native_motion": True,
            "max_keep_s": 4.0,
            "max_source_end_s": 4.0,
        },
    }
    res_p2 = FilmQCEngine.analyze_camera_trajectory(p2_clip, spec_p2)
    assert res_p2["valid"] is True and res_p2["defects"] == [], res_p2
    assert abs(res_p2["scale_cum_pct"]) <= 4.0, res_p2

    # 5. Brief face leak ONLY on 6Hz frame index 2 (frames 8-12 at 24fps) is caught
    static_clip = _write_synthetic_camera_video(tmp_path / "fw_flash.mp4", mode="static", n_frames=60)
    call_counter = {"n": 0}

    def _flash_face(frm: np.ndarray) -> List[tuple]:
        idx_c = call_counter["n"]
        call_counter["n"] += 1
        return [(140, 40, 60, 60)] if idx_c == 3 else []

    monkeypatch.setattr(FilmQCEngine, "_detect_face_rects", staticmethod(_flash_face))
    spec_fw = {
        "shot_id": "S_FW_FLASH",
        "resolved_camera_craft": {"version": 3, "technique": "footwear_detail_static", "max_keep_s": 2.5, "max_source_end_s": 2.5},
    }
    res_flash = FilmQCEngine.analyze_camera_trajectory(static_clip, spec_fw)
    assert any("DEFECT_FOOTWEAR_FACE_LEAK" in d for d in res_flash["defects"]), res_flash
    assert call_counter["n"] >= 14  # scanned every 6Hz frame over 2.5s (~15 frames), not just 8!

    # 2, 3, 6: Full evaluate_generated_clip tests with a valid 6.5s H.264+AAC clip
    monkeypatch.setattr(FilmQCEngine, "_detect_face_rects", staticmethod(lambda frm: []))
    dolly_raw = _write_synthetic_camera_video(tmp_path / "dolly_6s_raw.mp4", mode="dolly_in_slow", n_frames=156)
    dolly_mp4 = tmp_path / "dolly_6s_av.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(dolly_raw),
            "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:d=6.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-b:v", "1500k",
            "-c:a", "aac", "-shortest", str(dolly_mp4),
        ],
        check=True,
    )

    # 2. Speech ending at 5.6s exceeds dolly 4.5s cap -> REJECT with DEFECT_SPECIALTY_SPEECH_OVERFLOW
    monkeypatch.setattr(
        FilmQCEngine,
        "verify_native_dialogue",
        classmethod(lambda cls, *a, **kw: {"passed": True, "wer": 0.0, "transcript": "Check the chart.", "speech_start_s": 0.4, "speech_end_s": 5.6, "pauses": []}),
    )
    monkeypatch.setattr(FilmQCEngine, "detect_hard_cuts", staticmethod(lambda *a, **kw: {"cuts": [], "fps": 24.0, "frames": 156}))
    spec_ov = {
        "shot_id": "S_DOLLY_OV",
        "dialogue": "Check the chart.",
        "audio_mode": "NATIVE_DIALOGUE",
        "duration_s": 6.5,
        "target_trim_duration_s": 4.5,
        "allow_camera_motion": True,
        "world_rules": {"cinema_staging_v2": True, "cinema_camera_craft_v3": True},
        "resolved_camera_craft": {"version": 3, "technique": "dolly_push_in_slow", "allow_native_motion": True, "max_keep_s": 4.5, "max_source_end_s": 4.5},
    }
    res_ov = FilmQCEngine.evaluate_generated_clip(dolly_mp4, spec_ov, min_duration_s=2.0)
    assert res_ov["verdict"] == "REJECT"
    assert any("DEFECT_SPECIALTY_SPEECH_OVERFLOW" in d for d in res_ov["defects"]), res_ov["defects"]

    # 3. Reaction-tail cannot stretch dolly trim_out past 4.5s cap (speech ends at 3.8s, reaction_tail_s=1.4 -> capped <= 4.5s)
    monkeypatch.setattr(
        FilmQCEngine,
        "verify_native_dialogue",
        classmethod(lambda cls, *a, **kw: {"passed": True, "wer": 0.0, "transcript": "Check the chart.", "speech_start_s": 0.4, "speech_end_s": 3.8, "pauses": []}),
    )
    spec_rt = {**spec_ov, "reaction_tail_s": 1.4}
    res_rt = FilmQCEngine.evaluate_generated_clip(dolly_mp4, spec_rt, min_duration_s=2.0)
    assert res_rt["metrics"]["trim_window"]["trim_out_s"] <= 4.50, res_rt["metrics"]["trim_window"]

    # 6. Gate 3E exception fails closed with DEFECT_CAMERA_TRAJECTORY_UNVERIFIED
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_camera_trajectory",
        classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated tracker crash"))),
    )
    res_boom = FilmQCEngine.evaluate_generated_clip(dolly_mp4, spec_rt, min_duration_s=2.0)
    assert res_boom["verdict"] == "REJECT"
    assert any("DEFECT_CAMERA_TRAJECTORY_UNVERIFIED" in d for d in res_boom["defects"]), res_boom["defects"]


def test_phase2a_finding4_adversarial_parallax_zoom_and_blob_anomalies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Adversarial CV regressions for Finding 4A/4B:
    - 2-plane horizontal slider + genuine +12% optical zoom is CAUGHT (not canceled by horizontal parallax!).
    - 2-plane forward dolly (+6%) with side foreground pillar PASSES (not false-rejected!).
    - Compact 100x100 anomaly AND 180x180 grid-corner anomaly on a 720p moving slider are BOTH caught!
    """
    monkeypatch.setattr(FilmQCEngine, "_get_yunet_bg_detector", classmethod(lambda cls, w=384, h=216: False))
    monkeypatch.setattr(FilmQCEngine, "_detect_face_rects", staticmethod(lambda frm: []))

    W, H, n_frames = 1280, 720, 72
    rng = np.random.default_rng(1234)
    bw, bh = 1600, 900
    bg = np.full((bh, bw, 3), 85, dtype=np.uint8)
    for x in range(40, bw, 76):
        cv2.line(bg, (x, 0), (x, bh), (150, 145, 138), 3)
    for y in range(40, bh, 76):
        cv2.line(bg, (0, y), (bw, y), (138, 132, 128), 3)
    for _ in range(300):
        px, py = int(rng.integers(40, bw - 40)), int(rng.integers(40, bh - 40))
        r = int(rng.integers(8, 22))
        col = tuple(int(c) for c in rng.integers(45, 220, size=3))
        cv2.rectangle(bg, (px - r, py - r), (px + r, py + r), col, -1)
    pw = 220
    pillar = np.full((H, pw, 3), 55, dtype=np.uint8)
    for y in range(20, H, 36):
        cv2.line(pillar, (0, y), (pw, y), (110, 92, 74), 4)
    for _ in range(90):
        px, py = int(rng.integers(12, pw - 12)), int(rng.integers(12, H - 12))
        cv2.circle(pillar, (px, py), 6, (170, 148, 122), -1)

    def _build_adv(out_p: Path, *, mode: str) -> Path:
        vw = cv2.VideoWriter(str(out_p), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (W, H))
        assert vw.isOpened()
        oy0 = (bh - H) // 2
        try:
            for fi in range(n_frames):
                u = fi / float(n_frames - 1)
                if mode == "slider_2plane_plus_zoom12":
                    bg_dx = int(round(u * 100.0))
                    base = bg[oy0 : oy0 + H, bg_dx : bg_dx + W].copy()
                    fg_x0 = int(round(980 - u * 230.0))
                    xa, xb = max(0, fg_x0), min(W, fg_x0 + pw)
                    if xb > xa:
                        base[:, xa:xb] = pillar[:, xa - fg_x0 : xb - fg_x0]
                    # Apply +12% genuine optical zoom on top of the 2-plane parallax slider!
                    sc = 1.0 + 0.12 * u
                    ww, wh = int(round(W / sc)), int(round(H / sc))
                    x0, y0 = (W - ww) // 2, (H - wh) // 2
                    frm = cv2.resize(base[y0 : y0 + wh, x0 : x0 + ww], (W, H), interpolation=cv2.INTER_LINEAR)
                elif mode == "dolly_6pct_with_pillar":
                    sc = 1.0 + 0.06 * u
                    ww, wh = int(round(W / sc)), int(round(H / sc))
                    x0, y0 = (bw - ww) // 2, (bh - wh) // 2
                    frm = cv2.resize(bg[y0 : y0 + wh, x0 : x0 + ww], (W, H), interpolation=cv2.INTER_LINEAR)
                    # Side pillar moves slightly faster outward on the right edge
                    fg_x0 = int(round(1040 + u * 60.0))
                    xa, xb = max(0, fg_x0), min(W, fg_x0 + pw)
                    if xb > xa:
                        frm[:, xa:xb] = pillar[:, xa - fg_x0 : xb - fg_x0]
                elif mode in ("slider_anom_100", "slider_anom_180_corner"):
                    bg_dx = int(round(u * 100.0))
                    frm = bg[oy0 : oy0 + H, bg_dx : bg_dx + W].copy()
                    if fi >= n_frames // 2:
                        if mode == "slider_anom_100":
                            cv2.rectangle(frm, (340, 220), (440, 320), (248, 248, 248), -1)
                            cv2.rectangle(frm, (356, 236), (424, 304), (12, 12, 12), -1)
                        else:
                            # Straddles exact 4-cell boundary center (426, 360)
                            cv2.rectangle(frm, (336, 270), (516, 450), (248, 248, 248), -1)
                            cv2.rectangle(frm, (356, 290), (496, 430), (15, 15, 15), -1)
                else:
                    raise ValueError(mode)
                vw.write(frm)
        finally:
            vw.release()
        return out_p

    spec_sl = {
        "shot_id": "S_ADV_SL",
        "empty_scene": True,
        "resolved_camera_craft": {
            "version": 3, "technique": "environment_lateral_slider", "direction": "right",
            "allow_native_motion": True, "max_keep_s": 4.0, "max_source_end_s": 4.0,
        },
    }
    res_z12 = FilmQCEngine.analyze_camera_trajectory(_build_adv(tmp_path / "sl_z12.mp4", mode="slider_2plane_plus_zoom12"), spec_sl)
    assert any("DEFECT_CAMERA_UNINTENDED_ZOOM" in d for d in res_z12["defects"]), res_z12

    spec_dl = {
        "shot_id": "S_ADV_DL",
        "blocking": {"in_frame": ["CHAR_WALTER"], "screen_positions": {"CHAR_WALTER": "screen-left"}},
        "resolved_camera_craft": {
            "version": 3, "technique": "dolly_push_in_slow",
            "allow_native_motion": True, "max_keep_s": 4.5, "max_source_end_s": 4.5,
        },
    }
    res_dl_pil = FilmQCEngine.analyze_camera_trajectory(_build_adv(tmp_path / "dl_pil.mp4", mode="dolly_6pct_with_pillar"), spec_dl)
    assert res_dl_pil["valid"] is True and res_dl_pil["defects"] == [], res_dl_pil

    res_a100 = FilmQCEngine.analyze_camera_trajectory(_build_adv(tmp_path / "sl_a100.mp4", mode="slider_anom_100"), spec_sl)
    assert any("DEFECT_MOVING_BG_ANOMALY" in d for d in res_a100["defects"]), res_a100

    res_a180 = FilmQCEngine.analyze_camera_trajectory(_build_adv(tmp_path / "sl_a180.mp4", mode="slider_anom_180_corner"), spec_sl)
    assert any("DEFECT_MOVING_BG_ANOMALY" in d for d in res_a180["defects"]), res_a180


def test_v3_auto_plans_elevated_and_detail_plates_without_scene_deadlock(tmp_path: Path) -> None:
    """`lane_plan.plan(..., groups=('plates',))` & `lane_plan.spec(kind='stills', ids=[elev_plate])` auto-plan
    missing v3 elevated/detail plates without deadlocking on `CGV3_MISSING_ELEVATED_PLATE` from scene keyframe planning."""
    from muse_studio.core import lane_plan as lp

    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    proj = tmp_path / "v3_plate_plan"
    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    _make_noise_png(dirs["setups"] / "LOC_ROOM_214__master_plate.png", seed=81)
    for anc in ("CHAR_WALTER.png", "CHAR_GAVIN.png"):
        _make_noise_png(dirs["anchors"] / anc, seed=82)
    beats = _baseline_beats()
    beats.append(
        {
            "beat_id": "B003", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "action_summary": "Silent standoff.",
            "camera_craft": {
                "version": 3, "technique": "high_diagonal_35_static",
                "motivation": "Elevated standoff view.", "view_id": "PATIENT_ROOM_CORNER_HIGH35",
            },
        }
    )
    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names={"CHAR_WALTER": "Walter Mercer", "CHAR_GAVIN": "Gavin Mercer"})
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(man), encoding="utf-8")

    res_pl = lp.plan(proj, groups=("plates",))
    assert "LOC_ROOM_214__elev_diag_35" in res_pl["planned"], res_pl
    spec_res = lp.spec(
        proj, kind="stills", ids=["LOC_ROOM_214__elev_diag_35"],
        film_root=tmp_path / "film", wave_id="w1", account_id="acc_test",
        lease_key="L-1", epoch=1, muse_tag="studio-rt-test",
    )
    assert spec_res["ok"] is True
    assert spec_res["spec"]["slots"][0]["slot_id"] == "LOC_ROOM_214__elev_diag_35"


def test_kf_insert_exempts_v3_environment_slider_wide() -> None:
    """v3 environment wide/slider shots intentionally preserve the location's wide geometry and must not trip INSERT_DRAWN_AS_WIDE."""
    from studio_face import kf_drift, kf_insert

    env_shot = {
        "shot_id": "S_ENV",
        "empty_scene": True,
        "framing": "Wide Shot",
        "framing_gate": {"classes": ["INSERT_OR_BODY_PART"]},
        "resolved_camera_craft": {
            "version": 3,
            "technique": "environment_lateral_slider",
            "shot_class": "environment",
        },
    }
    assert kf_drift.is_detail_shot(env_shot) is True
    assert kf_insert.plate_item(env_shot, 329) is None

    prop_insert = {
        "shot_id": "S_INS",
        "empty_scene": True,
        "shot_role": "insert",
        "framing": "Insert",
    }
    res_ins = kf_insert.plate_item(prop_insert, 329)
    assert isinstance(res_ins, dict) and res_ins["status"] == "FAIL" and "INSERT_DRAWN_AS_WIDE" in res_ins["reasons"]


def test_phase2b_dramatic_4beat_arrival_grammar_and_end_mark_lock(tmp_path: Path) -> None:
    """Phase 2B: arrival_tilt_feet_to_hand + 4-beat arrival (tilt -> entrance -> occupant_turn_reaction -> cross),
    End-Mark Continuity Lock, footwear 1-step-stop calibration, face-blind rejection, and flag-OFF parity."""
    bible = _hospital_bible(v3_flag=True, cs2_flag=True)
    # Add 3rd character (Nurse Miriam) on Walter's right bank to test cross-room End-Mark Continuity Lock!
    bible["characters"].append(
        {
            "id": "CHAR_MIRIAM",
            "name": "Miriam Hollis",
            "role": "charge nurse",
            "anchor_image": "CHAR_MIRIAM.png",
            "look_verbatim": "49-year-old Black woman in navy nursing scrubs and white nursing sneakers",
            "axis_gaze": "looking screen-left",
        }
    )
    bible["locations"][0]["bank_cast_locks"] = {
        "left": ["CHAR_GAVIN"],
        "right": ["CHAR_WALTER", "CHAR_MIRIAM"],
    }
    cn = {c["id"]: c["name"] for c in bible["characters"]}

    beats: List[Dict[str, Any]] = [
        {
            "beat_id": "B001", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_GAVIN", "CHAR_WALTER"],
            "speaker_id": "CHAR_GAVIN", "addressee": "CHAR_WALTER",
            "dialogue": "Sign the transfer tonight, Uncle Walt.",
            "action_summary": "Gavin stands beside the bed pressing Walter.",
        },
        {
            "beat_id": "B002", "scene_id": "S01", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "speaker_id": "CHAR_WALTER", "addressee": "CHAR_GAVIN",
            "dialogue": "My house is not for sale, Gavin.",
            "action_summary": "Walter stays calm in the armchair.",
        },
        # Beat 1 of Dramatic Arrival: exterior 3/4 rear-side tilt from feet to hand pushing door
        {
            "beat_id": "B003", "scene_id": "S02", "chapter_id": "CH01", "location": "LOC_CORRIDOR",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_MIRIAM"], "primary_character_id": "CHAR_MIRIAM",
            "target_trim_duration_s": 3.0,
            "action_summary": (
                "Miriam's white nursing sneakers plant to a crisp halt beside the wooden room door threshold as the "
                "camera tilts smoothly up to waist height where her flat palm pushes the unlatched door slightly ajar."
            ),
            "camera_craft": {
                "version": 3,
                "technique": "arrival_tilt_feet_to_hand",
                "direction": "left",
                "motivation": "Build tactile anticipation from footsteps to hand pushing door open without revealing face.",
                "view_id": "CORRIDOR_DOOR_THRESHOLD",
            },
        },
        # Entering scene in Room 214: Gavin & Walter already inside; Miriam enters on B005 after B004 establish
        {
            "beat_id": "B004", "scene_id": "S03", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "transition_motivation": "Match cut from Miriam pushing the door to the same door opening behind Gavin.",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_GAVIN", "CHAR_WALTER"],
            "speaker_id": "CHAR_GAVIN", "addressee": "CHAR_WALTER",
            "dialogue": "You do not have another choice.",
            "action_summary": "The door opens slightly behind Gavin as he leans forward waiting for an answer.",
        },
        {
            "beat_id": "B005", "scene_id": "S03", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_MIRIAM", "CHAR_GAVIN", "CHAR_WALTER"],
            "arrival_profile": "dramatic_4beat",
            "speaker_id": "CHAR_MIRIAM", "addressee": "CHAR_GAVIN",
            "dialogue": "Visiting hours ended at nine, Gavin.",
            "action_summary": "Miriam speaks firmly from Walter's side.",
        },
        {
            "beat_id": "B006", "scene_id": "S03", "chapter_id": "CH01", "location": "LOC_ROOM_214",
            "time_of_day": "NIGHT", "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM", "CHAR_GAVIN"],
            "speaker_id": "CHAR_WALTER", "addressee": "CHAR_MIRIAM",
            "dialogue": "Thank you, Nurse.",
            "action_summary": "Walter nods toward Miriam.",
        },
    ]

    proj = tmp_path / "p2b_arrival"
    dirs = kc.KeyframeComposer.ensure_asset_dirs(proj)
    for anc in ("CHAR_WALTER.png", "CHAR_GAVIN.png", "CHAR_MIRIAM.png"):
        _make_noise_png(dirs["anchors"] / anc, seed=71)
    for pl in ("LOC_ROOM_214__master_plate.png", "LOC_ROOM_214__detail_plate.png", "LOC_CORRIDOR__detail_plate.png"):
        _make_noise_png(dirs["setups"] / pl, seed=72)

    cs2.apply_cinema_staging_v2_pass(beats, bible, char_names=cn)
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    ok_pf, pf_findings = FilmQCEngine.validate_manifest_preflight(man, bible=bible)
    hard_pf = [f for f in pf_findings if str(f.get("severity") or "").upper() == "HARD"]
    assert ok_pf and not hard_pf, f"Unexpected preflight hard findings: {hard_pf}"
    broken = copy.deepcopy(man)
    del broken["shots"][3]["transition_motivation"]
    ok, issues = FilmQCEngine.validate_manifest_preflight(broken, bible=bible)
    assert not ok and any("SEQ_CROSS_SCENE_UNMOTIVATED_CUT" in x["error"] for x in issues)

    roles = [str(s.get("continuity_role") or "") for s in man["shots"]]
    assert "v3_arrival_tilt_feet_to_hand" in roles, roles
    idx_ent = roles.index("character_entrance")
    assert roles[idx_ent + 1] == "occupant_turn_reaction", roles
    assert roles[idx_ent + 2] == "character_cross", roles

    sh_tilt = next(s for s in man["shots"] if s.get("continuity_role") == "v3_arrival_tilt_feet_to_hand")
    assert sh_tilt["allow_camera_motion"] is True
    assert sh_tilt["lead_face_required"] is False
    assert "vertical tilt-up" in sh_tilt["compiled_prompt"].lower()

    # Keyframe composer keeps portrait anchors out of arrival_tilt_feet_to_hand and auto-plans detail plate
    kf_items = kc.KeyframeComposer.plan_missing_scene_keyframes(bible, man, proj)
    tilt_kf = next(it for it in kf_items if it.kf_id == sh_tilt["keyframe_key"])
    assert not any("CHAR_MIRIAM" in r.name for r in tilt_kf.reference_images), tilt_kf.reference_images
    assert "three-quarter rear-side exterior doorway" in tilt_kf.prompt.lower()
    proj_empty_pl = tmp_path / "p2b_pl_check"
    kc.KeyframeComposer.ensure_asset_dirs(proj_empty_pl)
    stills_plan = kc.KeyframeComposer.plan_missing_location_plates(bible, proj_empty_pl, manifest=man)
    assert any(it.kf_id == "LOC_CORRIDOR__detail_plate" for it in stills_plan)

    # Occupant reaction shot faces door_side (screen-left), uses bank-scoped side plate, and excludes entering Miriam
    sh_rxn = man["shots"][idx_ent + 1]
    assert sh_rxn["gaze"] == "looking screen-left"
    assert sh_rxn["blocking"].get("plate") in ("side_left", "side_right")
    assert "CHAR_MIRIAM" not in (sh_rxn["blocking"].get("in_frame") or [])
    assert len(sh_rxn["blocking"].get("in_frame") or []) >= 1

    # End-Mark Continuity Lock: bank_right = [CHAR_WALTER, CHAR_MIRIAM] => Miriam stops on Walter's screen-right
    sh_crs = man["shots"][idx_ent + 2]
    assert sh_crs["blocking"].get("cross_end_side_of_ally") == "screen-right"
    assert sh_crs["blocking"].get("in_frame") == ["CHAR_WALTER", "CHAR_MIRIAM"]
    assert "walter mercer's screen-right" in sh_crs["action_summary"].lower()

    # Gate 3 still fails HARD if character_cross is dropped after occupant_turn_reaction!
    shots_missing_cross = [s for s in man["shots"] if s.get("continuity_role") != "character_cross"]
    cs2_findings = cs2.audit_cinema_staging_v2(shots_missing_cross, bible)
    assert any(f["code"] == "CS2_MISSING_CROSS_AFTER_OPPOSITE_PORTAL" for f in cs2_findings), cs2_findings

    # Unsafe face-blind reveal ("from shoes up to face") STILL fails closed even with technique=arrival_tilt_feet_to_hand
    bad_beat = {
        "beat_id": "B_BAD", "scene_id": "S01", "location": "LOC_CORRIDOR",
        "action_summary": "Tilt up from her shoes revealing her face at the door.",
        "camera_craft": {
            "version": 3, "technique": "arrival_tilt_feet_to_hand", "direction": "left",
            "motivation": "Reveal face from shoes.", "view_id": "CORRIDOR_DOOR_THRESHOLD",
        },
    }
    _, bad_errs = cg3.validate_and_resolve_craft_request(bad_beat, bible["locations"][1])
    assert any(e["code"] == "CGV3_UNSAFE_FACE_BLIND_REVEAL" for e in bad_errs), bad_errs

    # Flag-OFF parity: cinema_camera_craft_v3=False does NOT emit occupant_turn_reaction
    bible_off = _hospital_bible(v3_flag=False, cs2_flag=True)
    bible_off["characters"] = copy.deepcopy(bible["characters"])
    bible_off["locations"][0]["bank_cast_locks"] = copy.deepcopy(bible["locations"][0]["bank_cast_locks"])
    beats_off = copy.deepcopy([b for b in beats if b["beat_id"] != "B003"])
    cs2.apply_cinema_staging_v2_pass(beats_off, bible_off, char_names=cn)
    assert not any(b.get("continuity_role") == "occupant_turn_reaction" for b in beats_off)


def test_phase2b_gate3e_vertical_tilt_up_face_free_synthetic_videos(tmp_path: Path) -> None:
    """Gate 3E vertical_tilt_up_face_free passes true upward tilt and rejects downward tilt, pullback zoom, and door morphs."""
    shot_tilt = {
        "shot_id": "S_ARVTILT",
        "resolved_camera_craft": {
            "version": 3,
            "technique": "arrival_tilt_feet_to_hand",
            "direction": "left",
            "allow_native_motion": True,
            "faces": "forbidden",
        },
        "blocking": {"in_frame": ["CHAR_MIRIAM"]},
    }

    p_ok = _write_synthetic_camera_video(tmp_path / "tilt_up_ok.mp4", mode="tilt_up")
    r_ok = FilmQCEngine.analyze_camera_trajectory(p_ok, shot_tilt, min_t=0.0, max_t=3.0)
    assert r_ok["valid"] is True and r_ok["kind"] == "vertical_tilt_up_face_free"
    assert r_ok["ty_cum_px"] > 10.0 and r_ok["ty_monotonicity"] >= 0.85
    assert r_ok["defects"] == [], r_ok

    p_down = _write_synthetic_camera_video(tmp_path / "tilt_down.mp4", mode="tilt_down")
    r_down = FilmQCEngine.analyze_camera_trajectory(p_down, shot_tilt, min_t=0.0, max_t=3.0)
    assert any("DEFECT_CAMERA_TRAJECTORY_MISMATCH" in d for d in r_down["defects"]), r_down

    p_pull = _write_synthetic_camera_video(tmp_path / "tilt_pullback.mp4", mode="tilt_up_pullback")
    r_pull = FilmQCEngine.analyze_camera_trajectory(p_pull, shot_tilt, min_t=0.0, max_t=3.0)
    assert any("DEFECT_CAMERA_UNINTENDED_ZOOM" in d for d in r_pull["defects"]), r_pull

    p_morph = _write_synthetic_camera_video(tmp_path / "tilt_morph.mp4", mode="tilt_up", inject_bg_anomaly=True)
    r_morph = FilmQCEngine.analyze_camera_trajectory(p_morph, shot_tilt, min_t=0.0, max_t=3.0)
    assert any("DEFECT_MOVING_BG_ANOMALY" in d for d in r_morph["defects"]), r_morph







