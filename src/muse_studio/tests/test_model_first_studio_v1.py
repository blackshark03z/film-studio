"""Unit & integration verification for the Model-First Studio Architecture (`model_first_contracts_v1`):
- Open custom-world `ScenePackage` (non-hospital rainy train platform) + Planned vs Observed `plate_sha256` drift invalidation
- Zero-mutation contract adapter (`compile_authored_contracts`), lossless adaptation diff, signage-safe boilerplate suppression
- Explicit validation failures: state replay (`STATE_PRESENCE_TELEPORT` not waived by `intentional_jump_cut`,
  `STATE_POSTURE_TELEPORT`, `STATE_PROP_CUSTODY_MISMATCH`, `STATE_SAME_VIEW_VANISH`), context-aware micro-action vs
  macro door action, prompt-budget overflow, and 2-round `BLOCKED_NO_PROGRESS` retry control
- `lane_plan` planning custom location/view plates & un-mutated authored scene keyframes
- Compositional `camera_contract` trajectory primitives + `UNVERIFIED` fail-closed handling on uncalibrated motions
- Scratch-Audio Animatic (`CREATIVE_ANIMATIC_ELIGIBLE` vs `PLACEHOLDER_TIMING_ONLY`)
- `Dailies -> Selects -> Scene Recut` (`build_dailies_packet` & `apply_scene_recut` enforcing QC & ASR bounds)
"""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from muse_studio.core import cinema_grammar_v3 as cg3
from muse_studio.core import dailies_recut as dr
from muse_studio.core import lane_plan as lp
from muse_studio.core import model_first_contracts as mfc
from muse_studio.core.animatic_builder import AnimaticBuilder
from muse_studio.core.film_qc_engine import FilmQCEngine


def _platform_bible(*, flag_on: bool = True) -> dict:
    return {
        "story_id": "night_platform_test",
        "film_title": "Last Express at Platform 4",
        "world_rules": {
            "model_first_contracts_v1": flag_on,
            "sound_spotting_v1": True,
        },
        "characters": [
            {
                "id": "CHAR_ARTHUR",
                "name": "Arthur Vance",
                "gender": "male",
                "anchor_image": "CHAR_ARTHUR.png",
                "look_verbatim": "64-year-old retired railway inspector, charcoal wool overcoat, silver beard.",
                "voice_profile": "Deep weathered baritone, measured pace.",
            },
            {
                "id": "CHAR_ELENA",
                "name": "Elena Vance",
                "gender": "female",
                "anchor_image": "CHAR_ELENA.png",
                "look_verbatim": "34-year-old woman, slate trench coat, dark hair tied back.",
                "voice_profile": "Clear composed alto.",
            },
        ],
        "locations": [
            {
                "id": "LOC_PLATFORM_4",
                "name": "Rain-Swept Suburban Train Platform 4",
                "domain_archetype": "custom_railway_platform",
                "look_verbatim": "Elevated wet concrete train platform under steel canopy with warm sodium lamps and rain.",
            }
        ],
    }


def _platform_scene_packages() -> dict:
    return {
        "scenes": [
            {
                "scene_id": "SC01",
                "location_id": "LOC_PLATFORM_4",
                "dramatic_objective": "Elena tries to get Arthur to sign the NDA before the midnight express arrives.",
                "resistance_conflict": "Arthur refuses to bury the track-fault inspection ledger.",
                "turn_beat_id": "B002",
                "audience_focus": "Closed leather inspection ledger resting on the wet oak bench between them.",
                "geography": {
                    "zones": ["BENCH_CANOPY_WEST", "STAIR_THRESHOLD_EAST"],
                    "doors": ["STAIRWELL_IRON_GATE"],
                    "barriers": ["OAK_PLATFORM_BENCH", "YELLOW_TACTILE_TRACK_LINE"],
                    "movement_lanes": ["CANOPY_WALKWAY_EAST_TO_WEST"],
                    "camera_islands": ["ISLAND_NORTH_CANOPY", "ISLAND_SOUTH_REVERSE"],
                },
                "lighting_motivation": {
                    "key_source": "Overhead warm amber canopy sodium vapor lamps along steel beam",
                    "key_screen_side_by_island": {"ISLAND_NORTH_CANOPY": "left", "ISLAND_SOUTH_REVERSE": "right"},
                    "practicals": ["warm canopy sodium fixtures", "distant cold blue signal light"],
                    "weather": "steady night rain outside canopy drip-line",
                },
                "approved_views": {
                    "VIEW_CANOPY_MASTER": {
                        "island": "ISLAND_NORTH_CANOPY",
                        "axis_side": "master",
                        "key_light_side": "left",
                        "plate_ref": "assets/setups/LOC_PLATFORM_4__master_plate.png",
                        "plate_prompt": "16:9 empty wet night railway platform under steel canopy, oak bench on left, iron stair gate on right, warm sodium lamps.",
                    },
                    "VIEW_CANOPY_REVERSE": {
                        "island": "ISLAND_SOUTH_REVERSE",
                        "axis_side": "reverse",
                        "key_light_side": "right",
                        "plate_ref": "assets/setups/LOC_PLATFORM_4__reverse_plate.png",
                        "parent_plate_ref": "assets/setups/LOC_PLATFORM_4__master_plate.png",
                        "plate_prompt": "16:9 reverse angle of empty wet night railway platform matching master canopy architecture, warm sodium key on right.",
                    },
                },
            }
        ]
    }


def _valid_two_shots() -> list[dict]:
    return [
        {
            "shot_id": "SHOT_001_CH01",
            "beat_id": "B001",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_PLATFORM_4",
            "view_id": "VIEW_CANOPY_MASTER",
            "duration_s": 5.0,
            "target_trim_duration_s": 3.8,
            "speaker_id": "CHAR_ELENA",
            "dialogue": "Sign the settlement tonight, Dad.",
            "state_pre": {
                "characters": {
                    "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "BENCH_CANOPY_WEST", "posture": "seated", "screen_side": "left", "props_held": ["LEDGER"]},
                    "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "BENCH_CANOPY_WEST", "posture": "standing", "screen_side": "right", "props_held": []},
                }
            },
            "state_post": {
                "characters": {
                    "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "BENCH_CANOPY_WEST", "posture": "seated", "screen_side": "left", "props_held": ["LEDGER"]},
                    "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "BENCH_CANOPY_WEST", "posture": "standing", "screen_side": "right", "props_held": []},
                }
            },
            "performance_card": {
                "objective": "Press for signature before midnight",
                "tactic_verb": "plead_quietly",
                "subtext_hold": "Afraid for his pension rather than loyal to the board",
                "physical_action": "Elena pushes open the iron stair gate and stops beside the oak bench, hands clasped at her coat belt.",
                "pause_before_s": 0.25,
                "pause_after_s": 0.35,
            },
            "camera_contract": {
                "framing": "Medium Two-Shot",
                "lens_mm": 50,
                "motion_primitive": "locked_static",
                "primary_gaze": "looking screen-left",
            },
            "editorial_sound": {
                "music_cue": "silent",
                "l_cut_trail_s": 0.35,
                "offscreen_sound_cue": "distant train horn in rain",
            },
            "prompt_authored": {
                "keyframe_prompt": "16:9 50mm night railway platform medium two-shot: Arthur seated on oak bench left holding closed leather ledger on lap, Elena standing right in wet slate trench coat.",
                "video_prompt": "50mm locked static night railway platform two-shot. Elena stops by the bench and speaks quietly to Arthur while rain falls beyond the canopy drip-line.",
            },
        },
        {
            "shot_id": "SHOT_002_CH01",
            "beat_id": "B002",
            "chapter_id": "CH01",
            "scene_id": "SC01",
            "location": "LOC_PLATFORM_4",
            "view_id": "VIEW_CANOPY_REVERSE",
            "duration_s": 5.0,
            "target_trim_duration_s": 3.6,
            "is_scene_turn": True,
            "requires_signage": True,
            "speaker_id": "CHAR_ARTHUR",
            "dialogue": "My name stays on that report.",
            "state_pre": {
                "characters": {
                    "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "BENCH_CANOPY_WEST", "posture": "seated", "screen_side": "left", "props_held": ["LEDGER"]},
                    "CHAR_ELENA": {"present": True, "visible_in_frame": False, "zone": "BENCH_CANOPY_WEST", "posture": "standing", "screen_side": "right", "props_held": []},
                }
            },
            "state_post": {
                "characters": {
                    "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "BENCH_CANOPY_WEST", "posture": "seated", "screen_side": "left", "props_held": ["LEDGER"]},
                    "CHAR_ELENA": {"present": True, "visible_in_frame": False, "zone": "BENCH_CANOPY_WEST", "posture": "standing", "screen_side": "right", "props_held": []},
                }
            },
            "performance_card": {
                "objective": "Refuse to erase safety testimony",
                "tactic_verb": "anchor_firmly",
                "subtext_hold": "Holds his gaze steady until she understands the decision is final",
                "physical_action": "Arthur keeps one gloved palm flat over the closed leather ledger on his knee and answers without raising his voice.",
                "pause_before_s": 0.4,
                "pause_after_s": 0.5,
            },
            "camera_contract": {
                "framing": "Medium Close-Up",
                "lens_mm": 85,
                "motion_primitive": "dolly_push_in",
                "require_face_continuous": True,
                "primary_gaze": "looking screen-right",
            },
            "editorial_sound": {
                "music_cue": "drop_to_silence",
                "silence_pocket_s": 1.2,
            },
            "prompt_authored": {
                "keyframe_prompt": "16:9 85mm reverse medium close-up of Arthur seated under Platform 4 sign, warm sodium key on right cheek, palm resting on closed ledger.",
                "video_prompt": "85mm slow physical dolly push-in on Arthur seated on Platform 4 bench as he answers calmly.",
            },
        },
    ]


def test_zero_mutation_adapter_custom_world_plates_and_observed_state_drift(tmp_path: Path) -> None:
    bible = _platform_bible()
    (tmp_path / "story_bible.json").write_text(json.dumps(bible, indent=2), encoding="utf-8")
    (tmp_path / "scene_packages.json").write_text(json.dumps(_platform_scene_packages(), indent=2), encoding="utf-8")
    (tmp_path / "authored_shots.json").write_text(json.dumps({"shots": _valid_two_shots()}, indent=2), encoding="utf-8")

    res = mfc.compile_authored_contracts(tmp_path)
    assert res["ok"] is True and res["total_shots"] == 2

    manifest = json.loads((tmp_path / "shots_manifest.json").read_text(encoding="utf-8"))
    adapt = json.loads((tmp_path / "contract_adaptation_report.json").read_text(encoding="utf-8"))
    assert adapt["total_semantic_mutations"] == 0
    # Shot 2 has requires_signage=True -> anti-artifact boilerplate MUST NOT be appended!
    s2 = manifest["shots"][1]
    assert s2["compiled_prompt"] == _valid_two_shots()[1]["prompt_authored"]["video_prompt"]
    assert adapt["shots"][1]["effective"]["anti_artifact_boilerplate_appended"] is False

    # lane_plan plans BOTH custom railway plates AND exact un-mutated authored scene keyframes!
    anchors_d = tmp_path / "assets" / "anchors"
    setups_d = tmp_path / "assets" / "setups"
    anchors_d.mkdir(parents=True)
    setups_d.mkdir(parents=True)
    for fn in ("CHAR_ARTHUR.png", "CHAR_ELENA.png"):
        Image.new("RGB", (64, 64), (80, 90, 100)).save(anchors_d / fn)

    plate_plan = lp.plan(tmp_path, groups=["plates"])
    assert "LOC_PLATFORM_4__master_plate" in plate_plan["planned"]
    assert "LOC_PLATFORM_4__reverse_plate" in plate_plan["planned"]

    # Create plates & bind Observed-State pixel reconciliation; then modify bytes to verify drift invalidation!
    for p_name in ("LOC_PLATFORM_4__master_plate.png", "LOC_PLATFORM_4__reverse_plate.png"):
        Image.new("RGB", (128, 72), (30, 35, 48)).save(setups_d / p_name)

    kf_plan = lp.plan(tmp_path, groups=["scenes"], allow_staging=True)
    ds_doc = json.loads((tmp_path / "design_stills.json").read_text(encoding="utf-8"))
    kf1 = next(x for x in ds_doc["items"] if x["shot_id"] == "KF_SHOT_001_CH01")
    assert kf1["compiled_prompt"] == _valid_two_shots()[0]["prompt_authored"]["keyframe_prompt"]
    assert "KF_SHOT_001_CH01" in kf_plan["planned"]

    rec = mfc.record_observed_plate(
        tmp_path,
        "SC01",
        "assets/setups/LOC_PLATFORM_4__master_plate.png",
        observed_landmarks=["oak bench left", "iron stair gate right", "sodium canopy lamps"],
        reviewed_by="agent:gpt-6-astra",
    )
    assert rec["status"] == "OBSERVED_VERIFIED"
    mfc.record_observed_plate(
        tmp_path,
        "SC01",
        "assets/setups/LOC_PLATFORM_4__reverse_plate.png",
        observed_landmarks=["warm sodium key right", "platform canopy"],
        reviewed_by="agent:gpt-6-astra",
    )
    # Require observed lock passes when SHA matches
    assert mfc.compile_authored_contracts(tmp_path, require_observed_lock=True)["ok"] is True

    # Overwrite master plate with different pixels -> MUST fail closed with OBSERVED_PLATE_DRIFT_INVALIDATED!
    Image.new("RGB", (128, 72), (190, 40, 40)).save(setups_d / "LOC_PLATFORM_4__master_plate.png")
    with pytest.raises(ValueError, match="OBSERVED_PLATE_DRIFT_INVALIDATED"):
        mfc.compile_authored_contracts(tmp_path, require_observed_lock=True)


def test_state_replay_action_risk_and_no_progress_retry_cap(tmp_path: Path) -> None:
    bible = _platform_bible()
    shots = _valid_two_shots()
    # 1. Macro "pushes open the iron stair gate" in shot 1 already passed above; now inject micro handoff + vanish + posture jump
    shots[1]["view_id"] = "VIEW_CANOPY_MASTER"
    shots[1]["camera_contract"]["lens_mm"] = 55  # < 1.75x from 50mm!
    shots[1]["overrides"] = {"intentional_jump_cut": True}  # Must NOT excuse vanished actor in state_pre!
    shots[1]["state_pre"]["characters"]["CHAR_ELENA"]["present"] = False  # Undeclared vanish!
    shots[1]["state_pre"]["characters"]["CHAR_ARTHUR"]["posture"] = "standing"  # Undeclared posture teleport!
    shots[1]["state_pre"]["characters"]["CHAR_ARTHUR"]["props_held"] = []  # Dropped LEDGER without handoff!
    shots[1]["performance_card"]["physical_action"] = "Arthur hands over the brass key to Elena."

    val = mfc.validate_authored_contracts(shots, bible, scene_packages=_platform_scene_packages()["scenes"])
    assert val["ok"] is False
    codes = {f["code"] for f in val["findings"]}
    assert "STATE_PRESENCE_TELEPORT" in codes
    assert "STATE_POSTURE_TELEPORT" in codes
    assert "STATE_PROP_CUSTODY_MISMATCH" in codes
    assert "STATE_SAME_VIEW_VANISH" in codes
    assert "EMPIRICAL_MICRO_ACTION_RISK" in codes

    # 2-round no-progress guard: Round 1 = RETRY_ELIGIBLE; Round 2 with same unresolved finding_id = BLOCKED_NO_PROGRESS!
    r1 = mfc.record_and_check_retry_progress(tmp_path, val)
    assert r1["round"] == 1 and r1["status"] == "RETRY_ELIGIBLE"
    r2 = mfc.record_and_check_retry_progress(tmp_path, val)
    assert r2["round"] == 2 and r2["status"] == "BLOCKED_NO_PROGRESS"
    assert r2["action_required"] == "RESTAGE_SCENE_OR_CUT_SCOPE"


def test_compositional_camera_primitives_and_unverified_custom_motion(tmp_path: Path) -> None:
    # Supported primitive resolves to calibrated Gate 3E contract without needing 11-preset name
    s_dolly = {"shot_id": "S_DOLLY", "camera_contract": {"motion_primitive": "dolly_push_in", "require_face_continuous": True}}
    tr_dolly = cg3.trajectory_contract_for(s_dolly)
    assert tr_dolly is not None and tr_dolly["kind"] == "dolly_push_in" and not tr_dolly.get("unverified")

    # Unsupported / custom motion returns explicit UNVERIFIED (never inherits PASS or silently skips!)
    s_custom = {"shot_id": "S_ORBIT", "camera_contract": {"motion_primitive": "custom_unverified"}}
    tr_custom = cg3.trajectory_contract_for(s_custom)
    assert tr_custom is not None and tr_custom.get("unverified") is True

    dummy_mp4 = tmp_path / "dummy.mp4"
    vw = cv2.VideoWriter(str(dummy_mp4), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (320, 180))
    for _ in range(36):
        vw.write(np.full((180, 320, 3), 90, dtype=np.uint8))
    vw.release()

    res = FilmQCEngine.analyze_camera_trajectory(dummy_mp4, s_custom, min_t=0.0, max_t=1.5)
    assert res["valid"] is False and res.get("unverified") is True
    assert res.get("trajectory_verdict") == "UNVERIFIED"


def test_scratch_audio_animatic_distinguishes_placeholder_slates_from_creative_eligible(tmp_path: Path) -> None:
    bible = _platform_bible()
    (tmp_path / "story_bible.json").write_text(json.dumps(bible, indent=2), encoding="utf-8")
    (tmp_path / "scene_packages.json").write_text(json.dumps(_platform_scene_packages(), indent=2), encoding="utf-8")
    (tmp_path / "authored_shots.json").write_text(json.dumps({"shots": _valid_two_shots()}, indent=2), encoding="utf-8")
    mfc.compile_authored_contracts(tmp_path)

    # 1. Before keyframes exist -> synthetic slates -> MUST cap verdict at PLACEHOLDER_TIMING_ONLY!
    rep_slate = AnimaticBuilder.build_animatic(tmp_path, scratch_audio=True)
    assert rep_slate["success"] is True
    assert rep_slate["placeholder_slates_count"] == 2
    assert rep_slate["animatic_verdict_tier"] == "PLACEHOLDER_TIMING_ONLY"

    # 2. Once real keyframe boards exist on disk -> upgrades to CREATIVE_ANIMATIC_ELIGIBLE!
    setups_d = tmp_path / "assets" / "setups"
    setups_d.mkdir(parents=True, exist_ok=True)
    for sid in ("SHOT_001_CH01", "SHOT_002_CH01"):
        Image.new("RGB", (640, 360), (42, 54, 72)).save(setups_d / f"KF_{sid}.png")

    rep_real = AnimaticBuilder.build_animatic(tmp_path, scratch_audio=True)
    assert rep_real["success"] is True
    assert rep_real["real_boards_count"] == 2 and rep_real["placeholder_slates_count"] == 0
    assert rep_real["animatic_verdict_tier"] == "CREATIVE_ANIMATIC_ELIGIBLE"


def test_dailies_packet_and_scene_recut_enforce_qc_and_speech_bounds(tmp_path: Path) -> None:
    bible = _platform_bible()
    (tmp_path / "story_bible.json").write_text(json.dumps(bible, indent=2), encoding="utf-8")
    (tmp_path / "scene_packages.json").write_text(json.dumps(_platform_scene_packages(), indent=2), encoding="utf-8")
    (tmp_path / "authored_shots.json").write_text(json.dumps({"shots": _valid_two_shots()}, indent=2), encoding="utf-8")
    mfc.compile_authored_contracts(tmp_path)

    ver_d = tmp_path / "verified_clips"
    ver_d.mkdir(parents=True)
    for sid, luma in (("SHOT_001_CH01", 70), ("SHOT_002_CH01", 74)):
        mp4 = ver_d / f"{sid}.mp4"
        vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (320, 180))
        for _ in range(120):
            vw.write(np.full((180, 320, 3), luma, dtype=np.uint8))
        vw.release()

    qc_doc = {
        "passed_clips": {
            "SHOT_001_CH01": str(ver_d / "SHOT_001_CH01.mp4"),
            "SHOT_002_CH01": str(ver_d / "SHOT_002_CH01.mp4"),
        },
        "per_shot_qc": {
            "SHOT_001_CH01": {
                "passed": True,
                "metrics": {
                    "trim_window": {"trim_in_s": 0.1, "trim_out_s": 4.8, "trimmed_duration_s": 4.7},
                    "dialogue_qc": {"speech_start_s": 0.45, "speech_end_s": 2.35},
                },
            },
            "SHOT_002_CH01": {
                "passed": True,
                "metrics": {
                    "trim_window": {"trim_in_s": 0.0, "trim_out_s": 4.9, "trimmed_duration_s": 4.9},
                    "dialogue_qc": {"speech_start_s": 1.30, "speech_end_s": 3.20},
                },
            },
        },
    }
    (tmp_path / "qc_audit_report.json").write_text(json.dumps(qc_doc, indent=2), encoding="utf-8")

    pkt = dr.build_dailies_packet(tmp_path)
    assert pkt["shots_count"] == 2
    assert pkt["shots"][0]["dead_air_excess_over_target_s"] > 0.5
    assert pkt["shots"][1]["adjacent_cut_from_prev"]["luma_delta"] < 10.0

    # 1. Attempting to cut across spoken dialogue [0.45, 2.35] MUST fail closed!
    with pytest.raises(ValueError, match="RECUT_CLIPS_SPOKEN_DIALOGUE"):
        dr.apply_scene_recut(
            tmp_path,
            {"reviewer": "agent:gpt-6-astra", "selects": {"SHOT_001_CH01": {"in_s": 0.2, "out_s": 1.8}}},
        )

    # 2. Attempting to escape QC eligible window [0.1, 4.8] MUST fail closed!
    with pytest.raises(ValueError, match="RECUT_ESCAPES_QC_ELIGIBLE_WINDOW"):
        dr.apply_scene_recut(
            tmp_path,
            {"reviewer": "agent:gpt-6-astra", "selects": {"SHOT_001_CH01": {"in_s": 0.2, "out_s": 4.95}}},
        )

    # 3. Valid editorial recut tightening dead air while preserving full speech + reaction succeeds cleanly!
    rep = dr.apply_scene_recut(
        tmp_path,
        {
            "reviewer": "agent:gpt-6-astra",
            "selects": {
                "SHOT_001_CH01": {"in_s": 0.25, "out_s": 3.15, "l_cut_trail_s": 0.4, "reason": "Tighten post-line hold for sharp turn cut"},
                "SHOT_002_CH01": {"in_s": 0.10, "out_s": 3.85, "silence_pocket_s": 1.2, "reason": "Hold silent pocket then land clean reaction"},
            },
        },
    )
    assert rep["applied_count"] == 2 and rep["new_target_duration_s"] == 6.65
    updated_qc = json.loads((tmp_path / "qc_audit_report.json").read_text(encoding="utf-8"))
    tw1 = updated_qc["per_shot_qc"]["SHOT_001_CH01"]["metrics"]["trim_window"]
    assert tw1["trim_in_s"] == 0.25 and tw1["trim_out_s"] == 3.15 and tw1["qc_max_trim_out_s"] == 4.8


def test_techlead_regressions_cli_qc_world_rules_duration_bounds_custom_kf_and_rel_recut(tmp_path: Path) -> None:
    """Covers TechLead review HIGH 1 & 2, MEDIUM 3, 4, 5, 6, and LOW 2."""
    from muse_studio import cli as cli_mod

    bible = _platform_bible()
    bible["route_capabilities"] = {"duration_bounds_s": [3.0, 10.0]}

    # HIGH 1: cli._qc_eval_shot forwards world_rules.model_first_contracts_v1 AND exempts forbid_faces from face_gate!
    shot_custom = {
        "shot_id": "SHOT_CUSTOM",
        "characters_present": ["CHAR_ARTHUR"],
        "camera_contract": {"motion_primitive": "custom_unverified", "forbid_faces": False},
    }
    eval_s = cli_mod._qc_eval_shot(shot_custom, tmp_path, bible, bible["characters"], "CHAR_ARTHUR", None, None, False)
    assert (eval_s.get("world_rules") or {}).get("model_first_contracts_v1") is True

    dummy_mp4 = tmp_path / "custom_take.mp4"
    vw = cv2.VideoWriter(str(dummy_mp4), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (320, 180))
    for _ in range(36):
        vw.write(np.full((180, 320, 3), 85, dtype=np.uint8))
    vw.release()
    ev_res = cli_mod._qc_evaluate(dummy_mp4, eval_s, 1.0)
    assert any("DEFECT_CAMERA_TRAJECTORY_UNVERIFIED" in d for d in (ev_res.get("defects") or [])), ev_res

    shot_forbid = {
        "shot_id": "SHOT_TILT_FEET",
        "characters_present": ["CHAR_ELENA"],
        "camera_contract": {"motion_primitive": "vertical_tilt_up_face_free", "forbid_faces": True},
    }
    eval_ff = cli_mod._qc_eval_shot(shot_forbid, tmp_path, bible, bible["characters"], "CHAR_ELENA", "MISSING_MODELS", None, False)
    assert "face_gate" not in eval_ff

    # HIGH 2 & MEDIUM 4: No silent [3,10] clamping; route_capabilities bounds, aspect, absent-visible, and solo axis flip fail closed!
    bad_shots = _valid_two_shots()
    bad_shots[0]["duration_s"] = 12.0
    bad_shots[0]["target_trim_duration_s"] = 11.0
    bad_shots[0]["aspect_ratio"] = "9:16"
    bad_shots[0]["state_pre"]["characters"]["CHAR_ELENA"]["present"] = False
    bad_shots[0]["state_pre"]["characters"]["CHAR_ELENA"]["visible_in_frame"] = True
    bad_shots[1]["view_id"] = "VIEW_CANOPY_MASTER"
    bad_shots[1]["state_pre"]["characters"]["CHAR_ARTHUR"]["screen_side"] = "right"  # Solo left -> right flip on same view!

    val_bad = mfc.validate_authored_contracts(bad_shots, bible, scene_packages=_platform_scene_packages()["scenes"])
    bad_codes = {f["code"] for f in val_bad["findings"]}
    assert "DURATION_OUTSIDE_ROUTE_CAPABILITIES" in bad_codes
    assert "ASPECT_CONVERSION_CONFLICT" in bad_codes
    assert "STATE_IMPOSSIBLE_VISIBILITY_WHEN_ABSENT" in bad_codes
    assert "STATE_UNMOTIVATED_AXIS_FLIP" in bad_codes

    # LOW 2: Round 2 with brand-new finding_id (0 repeated findings) stays RETRY_ELIGIBLE (not premature BLOCKED_NO_PROGRESS)
    r1 = mfc.record_and_check_retry_progress(tmp_path, {"findings": [{"finding_id": "MFC_A", "severity": "HARD"}]})
    r2 = mfc.record_and_check_retry_progress(tmp_path, {"findings": [{"finding_id": "MFC_B", "severity": "HARD"}]})
    assert r1["status"] == "RETRY_ELIGIBLE" and r2["status"] == "RETRY_ELIGIBLE"

    # MEDIUM 3: Custom first_frame_rel & shared keyframe_key with distinct targets both plan cleanly!
    p2 = tmp_path / "proj_m3"
    (p2 / "assets" / "anchors").mkdir(parents=True)
    (p2 / "assets" / "setups").mkdir(parents=True)
    for fn in ("CHAR_ARTHUR.png", "CHAR_ELENA.png"):
        Image.new("RGB", (64, 64), (70, 80, 90)).save(p2 / "assets" / "anchors" / fn)
    for fn in ("LOC_PLATFORM_4__master_plate.png", "LOC_PLATFORM_4__reverse_plate.png"):
        Image.new("RGB", (128, 72), (30, 35, 45)).save(p2 / "assets" / "setups" / fn)
    s_m3 = _valid_two_shots()
    s_m3[0]["first_frame_rel"] = "assets/setups/CUSTOM_OPENING_BOARD.png"
    s_m3[0]["keyframe_key"] = "SHARED_KFK"
    s_m3[1]["keyframe_key"] = "SHARED_KFK"
    (p2 / "story_bible.json").write_text(json.dumps(_platform_bible(), indent=2), encoding="utf-8")
    (p2 / "scene_packages.json").write_text(json.dumps(_platform_scene_packages(), indent=2), encoding="utf-8")
    (p2 / "authored_shots.json").write_text(json.dumps({"shots": s_m3}, indent=2), encoding="utf-8")
    mfc.compile_authored_contracts(p2)
    planned_m3 = lp.plan(p2, groups=["scenes"], allow_staging=True)
    assert "CUSTOM_OPENING_BOARD" in planned_m3["planned"]
    assert "KF_SHOT_002_CH01" in planned_m3["planned"]

    # MEDIUM 5: dailies_recut resolves relative candidate clip_path & requires 'why' on allow_qc_override!
    takes_d = p2 / "takes"
    takes_d.mkdir(parents=True)
    rel_t2 = takes_d / "T2.mp4"
    shutil_bytes = dummy_mp4.read_bytes()
    rel_t2.write_bytes(shutil_bytes)
    (p2 / "qc_audit_report.json").write_text(
        json.dumps({
            "passed_clips": {},
            "per_shot_qc": {
                "SHOT_001_CH01": {
                    "passed": False,
                    "candidates": [
                        {"take": 2, "clip_path": "takes/T2.mp4", "passed": True, "metrics": {"trim_window": {"trim_in_s": 0.0, "trim_out_s": 4.2}}},
                    ],
                }
            },
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="RECUT_OVERRIDE_MISSING_WHY"):
        dr.apply_scene_recut(p2, {"reviewer": "agent:gpt-6-astra", "selects": {"SHOT_001_CH01": {"selected_take": 2, "allow_qc_override": True}}})
    dr.apply_scene_recut(p2, {"reviewer": "agent:gpt-6-astra", "selects": {"SHOT_001_CH01": {"selected_take": 2, "in_s": 0.1, "out_s": 3.5}}})
    assert (p2 / "verified_clips" / "SHOT_001_CH01.mp4").is_file()

    # MEDIUM 6: Final-shot l_cut_trail_s cannot mask EOF speech clipping in AnimaticBuilder!
    p6 = tmp_path / "proj_m6"
    (p6 / "assets" / "setups").mkdir(parents=True)
    s_m6 = _valid_two_shots()[:1]
    s_m6[0]["duration_s"] = 1.6
    s_m6[0]["target_trim_duration_s"] = 1.4
    s_m6[0]["dialogue"] = "This final spoken sentence is deliberately much too long to fit inside a one point four second final shot without clipping at EOF."
    s_m6[0]["editorial_sound"]["l_cut_trail_s"] = 2.0
    (p6 / "story_bible.json").write_text(json.dumps(_platform_bible(), indent=2), encoding="utf-8")
    (p6 / "shots_manifest.json").write_text(
        json.dumps({
            "project_title": "EOF Clip Check",
            "shots": [
                {
                    "shot_id": "SHOT_001_CH01",
                    "order": 1,
                    "duration_s": 1.6,
                    "target_trim_duration_s": 1.4,
                    "dialogue": s_m6[0]["dialogue"],
                    "speaker": "Elena Vance",
                    "l_cut_trail_s": 2.0,
                    "first_frame_path": str(p6 / "assets" / "setups" / "KF_SHOT_001_CH01.png"),
                }
            ],
        }),
        encoding="utf-8",
    )
    Image.new("RGB", (640, 360), (40, 50, 60)).save(p6 / "assets" / "setups" / "KF_SHOT_001_CH01.png")
    rep_m6 = AnimaticBuilder.build_animatic(p6, scratch_audio=True)
    assert rep_m6["animatic_verdict_tier"] == "PLACEHOLDER_TIMING_ONLY"

