"""Tests for Human–Machine Causality, Cross-Artifact Hash Sync, Receipt Integrity & Moving-Camera Object QC (`L-PREVIEW-002`)."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from muse_studio.core import flow_film_bridge as ffb
from muse_studio.core import machine_causality as mc
from muse_studio.core.film_qc_engine import FilmQCEngine


def _write_moving_camera_vehicle_video(
    out_path: Path,
    *,
    vehicle_moves_independently: bool,
    n_frames: int = 72,
    fps: float = 24.0,
) -> Path:
    """Render a 640x360 synthetic lateral-track video past a parked tractor (static vs independently rolling)."""
    rng = np.random.default_rng(20261211)
    W, H = 640, 360
    cw, ch = 960, 540
    canvas = np.full((ch, cw, 3), 85, dtype=np.uint8)
    for x in range(16, cw, 44):
        cv2.line(canvas, (x, 0), (x, ch), (135, 130, 122), 2)
    for y in range(16, ch, 44):
        cv2.line(canvas, (0, y), (cw, y), (128, 124, 118), 2)
    for _ in range(160):
        px = int(rng.integers(24, cw - 24))
        py = int(rng.integers(24, ch - 24))
        rad = int(rng.integers(5, 14))
        col = tuple(int(c) for c in rng.integers(45, 220, size=3))
        cv2.rectangle(canvas, (px - rad, py - rad), (px + rad, py + rad), col, -1)

    # Parked red tractor body drawn onto background canvas if stationary, or overlaid translating independently
    tract_x0, tract_y0, tw, th = 420, 210, 140, 90
    if not vehicle_moves_independently:
        cv2.rectangle(canvas, (tract_x0, tract_y0), (tract_x0 + tw, tract_y0 + th), (30, 40, 200), -1)
        cv2.circle(canvas, (tract_x0 + 30, tract_y0 + th), 22, (20, 20, 20), -1)
        cv2.circle(canvas, (tract_x0 + tw - 25, tract_y0 + th), 16, (20, 20, 20), -1)

    vw = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (W, H))
    assert vw.isOpened()
    ox0, oy0 = (cw - W) // 2, (ch - H) // 2
    try:
        for fi in range(n_frames):
            u = fi / float(max(1, n_frames - 1))
            dx_cam = int(round(u * 96.0))
            frm = canvas[oy0 : oy0 + H, ox0 + dx_cam : ox0 + dx_cam + W].copy()
            if vehicle_moves_independently:
                # Tractor rolls forward independently across the yard starting mid-clip
                roll_dx = int(round(max(0.0, (u - 0.30) / 0.70) * 165.0))
                fx = (tract_x0 - (ox0 + dx_cam)) + roll_dx
                fy = tract_y0 - oy0
                cv2.rectangle(frm, (fx, fy), (fx + tw, fy + th), (30, 40, 200), -1)
                cv2.rectangle(frm, (fx + 10, fy + 10), (fx + tw - 10, fy + th - 10), (245, 245, 245), 3)
                cv2.circle(frm, (fx + 30, fy + th), 22, (15, 15, 15), -1)
                cv2.circle(frm, (fx + tw - 25, fy + th), 16, (15, 15, 15), -1)
            vw.write(frm)
    finally:
        vw.release()
    return out_path


def test_reproduces_aq195_ch01_006_counterexample_in_preflight_and_flow_validator() -> None:
    """Exact AQ195_CH01_006.a1 counterexample (cinema_staging_v2=False, still_continuity=False, allow_camera_motion=True)
    must now be blocked by BOTH FilmQCEngine.validate_manifest_preflight and flow_film_bridge.validate_flow_effective_request."""
    prompt_006_a1 = (
        "Ten-second continuous live-action Southern drama, 16:9. Begin exactly from the supplied frame: at dawn Andre "
        "is already wearing his worn muted-earth plaid flannel, grey undershirt, dark work jeans and dusty lace-up boots "
        "on the lower farmhouse steps. The old red tractor idles roughly in the yard with its headlights on. Preserve the "
        "actor, porch, tree, woodpile, tractor, split-rail fence and soybean fields. A real slow lateral track from the "
        "tractor path follows Andre as he steps down into the yard and turns toward the tractor. Its engine coughs once "
        "and dies. Andre pauses, looks from the silent tractor toward the fields, then stands facing the land, resolved "
        "to keep working. End in the yard with the tractor silent."
    )
    shot_006 = {
        "shot_id": "AQ195_CH01_006",
        "chapter_id": "CH01",
        "scene_id": "S02",
        "location": "LOC_FARMYARD",
        "allow_camera_motion": True,
        "opening_state": "At dawn Andre is already wearing his work boots on the lower farmhouse steps; the old red tractor idles roughly in the yard, headlights on.",
        "action_summary": "Andre steps down from the lower steps into the yard and turns toward the tractor as its engine coughs and dies.",
        "compiled_prompt": prompt_006_a1,
    }
    bible_minimal = {"world_rules": {"cinema_staging_v2": False, "still_continuity_v1": False}, "characters": []}

    ok_pf, pf_findings = FilmQCEngine.validate_manifest_preflight({"shots": [shot_006]}, bible=bible_minimal)
    assert ok_pf is False
    pf_errors = " | ".join(str(f.get("error") or "") for f in pf_findings)
    assert "MACHINE_UNMOTIVATED_OPERATION" in pf_errors, pf_findings
    assert "MACHINE_PARKED_WHEEL_LOCK_MISSING" in pf_errors, pf_findings

    eff_findings = ffb.validate_flow_effective_request(
        shot_006,
        model="Omni 1.2 Flash",
        duration_s=10,
        effective_prompt=prompt_006_a1,
        story_bible=bible_minimal,
    )
    eff_codes = {f["code"] for f in eff_findings}
    assert "MACHINE_UNMOTIVATED_OPERATION" in eff_codes, eff_findings
    assert "MACHINE_PARKED_WHEEL_LOCK_MISSING" in eff_codes, eff_findings

    # Opening-vs-action contradiction (old CH01_screenplay.md: opening idles + action starts)
    shot_conflict = {
        "shot_id": "AQ195_CH01_006_OLD",
        "chapter_id": "CH01",
        "scene_id": "S02",
        "opening_state": "Half-broken tractor idles; Andre is at the farmhouse steps.",
        "action_summary": "Andre starts a balking tractor, then abandons it.",
    }
    conf_codes = {f["code"] for f in mc.audit_shot_machine_causality(shot_conflict)}
    assert "MACHINE_CONFLICTING_OPENING_VS_ACTION" in conf_codes, conf_codes

    # Reaction-before-operator ordering contradiction (machine sputters BEFORE operator turns starter)
    shot_order_bad = {
        "shot_id": "AQ195_CH01_006_ORDER",
        "chapter_id": "CH01",
        "scene_id": "S02",
        "opening_state": "Andre sits in the operator seat of the parked red tractor, engine off, wheels locked.",
        "action_summary": "The engine coughs and idles loudly, then Andre turns the starter key while wheels remain stationary.",
    }
    order_codes = {f["code"] for f in mc.audit_shot_machine_causality(shot_order_bad)}
    assert "MACHINE_REACTION_BEFORE_OPERATOR" in order_codes, order_codes

    # Copula/adverb active forms ("is already running", "is still running") and prompt-only opening-active + later climb
    copula_codes = {
        f["code"]
        for f in mc.audit_shot_machine_causality(
            {
                "shot_id": "COPULA_1",
                "opening_state": "The old red tractor is already running in the yard.",
                "action_summary": "Andre looks across the fence.",
            }
        )
    }
    assert "MACHINE_UNMOTIVATED_OPERATION" in copula_codes

    gen_codes = {
        f["code"]
        for f in mc.audit_shot_machine_causality(
            {
                "shot_id": "COPULA_2",
                "opening_state": "The generator is still running inside the barn.",
                "action_summary": "Andre stands outside.",
            }
        )
    }
    assert "MACHINE_UNMOTIVATED_OPERATION" in gen_codes

    prompt_only_codes = {
        f["code"]
        for f in mc.audit_shot_machine_causality(
            {
                "shot_id": "PROMPT_ONLY_CLIMB",
                "compiled_prompt": (
                    "Andre stands on the lower farmhouse steps. The old red tractor idles roughly in the yard. "
                    "Later Andre climbs onto the tractor."
                ),
            }
        )
    }
    assert "MACHINE_UNMOTIVATED_OPERATION" in prompt_only_codes, prompt_only_codes

    # Also verify against the real on-disk rejected receipt when present on this machine
    real_receipt = Path(
        r"E:\FilmStudio-Production\andre_quinn_stable195_opening30_20261211\FLOW_JOBS\receipts\AQ195_CH01_006.a1.json"
    )
    if real_receipt.is_file():
        rec = json.loads(real_receipt.read_text(encoding="utf-8"))
        real_f = ffb.validate_flow_effective_request(
            {"shot_id": rec["shot_id"], "allow_camera_motion": True},
            model=rec["model"],
            duration_s=int(rec["duration_s"]),
            effective_prompt=rec["prompt"],
        )
        assert any(f["code"] == "MACHINE_UNMOTIVATED_OPERATION" for f in real_f), real_f


def test_machine_causality_valid_cases_avoid_overblocking() -> None:
    """Valid cases (established running in prior shot, autonomous/background machine, parked vehicle + camera move,
    and fixed 006.a2 operator-at-controls failed start) must produce zero causality findings."""
    # 1. Established running from prior shot in same scene
    sh_prev = {
        "shot_id": "S_PREV",
        "chapter_id": "CH01",
        "scene_id": "S03",
        "opening_state": "Andre sits behind the wheel driving the black pickup up the gravel drive.",
        "action_summary": "Andre pulls up beside the barn and leaves the pickup engine idling.",
    }
    sh_next = {
        "shot_id": "S_NEXT",
        "chapter_id": "CH01",
        "scene_id": "S03",
        "opening_state": "Andre steps down from the pickup while the parked pickup idles with wheels locked and stationary.",
        "action_summary": "Andre walks to the fence while the parked pickup remains stationary with wheels not turning.",
    }
    assert mc.audit_machine_causality([sh_prev, sh_next]) == []

    # 2. Script-explicit autonomous / background systems
    sh_auto_1 = {
        "shot_id": "S_AUTO1",
        "opening_state": "Quiet hospital room; the bedside vitals monitor hums softly and HVAC runs overhead.",
        "action_summary": "Walter sits calmly while the automatic irrigation sprinkler runs outside.",
    }
    sh_auto_2 = {
        "shot_id": "S_AUTO2",
        "autonomous_machine": True,
        "opening_state": "The farm backup generator idles automatically on its timer in the shed.",
        "action_summary": "Lights hold steady across the barn.",
    }
    assert mc.audit_machine_causality([sh_auto_1, sh_auto_2]) == []

    # 3. Camera movement past a parked stationary vehicle (engine off, wheels stationary)
    sh_cam_parked = {
        "shot_id": "S_CAM_PARKED",
        "allow_camera_motion": True,
        "opening_state": "At dawn the old red tractor sits parked stationary in the yard, engine off, headlights dark, wheels locked.",
        "action_summary": "Slow lateral track follows Andre across the yard past the parked stationary tractor; wheels stay motionless.",
    }
    assert mc.audit_shot_machine_causality(sh_cam_parked) == []

    # 4. Fixed 006.a2 design: Andre seated in operator seat, engine off -> turns starter -> coughs/dies, wheels stay still
    sh_006_a2 = {
        "shot_id": "AQ195_CH01_006_A2",
        "allow_camera_motion": True,
        "opening_state": "At dawn Andre sits in the operator seat of the parked red tractor, engine off, headlights dark, exhaust clear, wheels stationary.",
        "action_summary": "Andre turns the starter key once for a single failed starting attempt; the engine coughs and dies while the tractor and wheels remain completely stationary and locked.",
    }
    assert mc.audit_shot_machine_causality(sh_006_a2) == []

    # 5. Valid causal subordination ("after") and non-machine camera equipment ("fluid tripod rig") / backdrop ("tractor path")
    sh_subord = {
        "shot_id": "S_SUBORD",
        "opening_state": "Andre sits in the tractor seat, engine off, wheels locked.",
        "action_summary": "The engine stalls right after Andre shifts into gear while the tractor remains parked stationary.",
    }
    assert mc.audit_shot_machine_causality(sh_subord) == []

    sh_rig_and_path = {
        "shot_id": "S_PORCH_RIG",
        "allow_camera_motion": True,
        "opening_state": "Andre stands on the porch looking down the old tractor path.",
        "compiled_prompt": "Fluid tripod rig holds steady. Set layout lock: red tractor parked far down the yard by the barn.",
    }
    assert mc.audit_shot_machine_causality(sh_rig_and_path) == []

    # 6. Prior established running shot in scene does NOT require repeating wheel-lock boilerplate
    sh_prior_no_lock = {
        "shot_id": "S_PRIOR_OK",
        "established_running": True,
        "opening_state": "Andre steps down from the pickup while the engine idles.",
        "action_summary": "Andre walks to the porch.",
    }
    assert mc.audit_shot_machine_causality(sh_prior_no_lock) == []


def test_cross_artifact_hash_sync_and_stale_approval_invalidation(tmp_path: Path) -> None:
    """Post-approval edits to a beat or first-frame image immediately invalidate prior approval and block stale sends."""
    img = tmp_path / "shot006.png"
    img.write_bytes(b"PNG_V1_BYTES_ORIGINAL")
    beat_v1 = {
        "beat_id": "AQ195_CH01_006",
        "shot_id": "AQ195_CH01_006",
        "location": "LOC_FARMYARD",
        "opening_state": "Andre sits in the operator seat of the parked tractor, engine off, wheels stationary.",
        "action_summary": "Andre turns the starter key once; engine coughs and fails while wheels stay still.",
        "characters_present": ["CHAR_ANDRE"],
    }
    shot_v1 = {
        **beat_v1,
        "first_frame_path": str(img),
        "compiled_prompt": "Andre turns the starter key once on the parked tractor.",
    }
    h1 = mc.compute_artifact_bundle_hashes(beat=beat_v1, shot=shot_v1, effective_prompt=shot_v1["compiled_prompt"])
    good_receipt = {
        "AQ195_CH01_006": {
            "shot_id": "AQ195_CH01_006",
            "status": "PASS",
            "image_sha256": h1["first_frame_sha256"],
            "beat_sha256": h1["beat_sha256"],
            "manifest_sha256": h1["manifest_sha256"],
        }
    }
    good_eff = {
        "AQ195_CH01_006": {
            "prompt": shot_v1["compiled_prompt"],
            "prompt_sha256": h1["effective_prompt_sha256"],
            "beat_sha256": h1["beat_sha256"],
            "manifest_sha256": h1["manifest_sha256"],
            "inputs": [{"role": "EXACT_FIRST_FRAME", "path": str(img), "sha256": h1["first_frame_sha256"]}],
        }
    }
    res_ok = mc.verify_artifact_sync(
        beats=[beat_v1], manifest_shots=[shot_v1], approval_receipts=good_receipt, effective_requests=good_eff
    )
    assert res_ok["ok"] is True and res_ok["stale_shots"] == []

    # Case A: Beat edited after compile & approval -> both beat-manifest drift & stale approval fire
    beat_v2 = {**beat_v1, "opening_state": "Andre stands on the steps while the tractor idles."}
    res_beat_drift = mc.verify_artifact_sync(
        beats=[beat_v2], manifest_shots=[shot_v1], approval_receipts=good_receipt, effective_requests=good_eff
    )
    codes_a = {f["code"] for f in res_beat_drift["findings"]}
    assert res_beat_drift["ok"] is False
    assert "ARTIFACT_BEAT_MANIFEST_DRIFT" in codes_a
    assert "ARTIFACT_STALE_APPROVAL_DRIFT" in codes_a
    assert "ARTIFACT_EFFECTIVE_REQUEST_STALE" in codes_a

    # Case B: Image replaced on disk after approval -> stale approval & stale effective request fire
    img.write_bytes(b"PNG_V2_REPLACED_IMAGE_BYTES")
    res_img_drift = mc.verify_artifact_sync(
        beats=[beat_v1], manifest_shots=[shot_v1], approval_receipts=good_receipt, effective_requests=good_eff
    )
    codes_b = {f["code"] for f in res_img_drift["findings"]}
    assert res_img_drift["ok"] is False
    assert "ARTIFACT_STALE_APPROVAL_DRIFT" in codes_b
    assert "ARTIFACT_EFFECTIVE_REQUEST_STALE" in codes_b

    # Case C: Effective request with source citation only (no beat_sha256/manifest_sha256) fails binding
    unbound_eff = {"AQ195_CH01_006": {"prompt": shot_v1["compiled_prompt"], "source_reference": "SRT L0027-L0030"}}
    res_unbound = mc.verify_artifact_sync(beats=[beat_v1], manifest_shots=[shot_v1], effective_requests=unbound_eff)
    assert any(f["code"] == "ARTIFACT_UNBOUND_EFFECTIVE_REQUEST" for f in res_unbound["findings"])

    # Case C2: Clearing a field in beat after compile (e.g. clearing opening_state to "") must still trigger drift
    beat_cleared = {**beat_v1, "opening_state": ""}
    res_cleared = mc.verify_artifact_sync(beats=[beat_cleared], manifest_shots=[shot_v1])
    assert res_cleared["ok"] is False
    assert any(f["code"] == "ARTIFACT_BEAT_MANIFEST_DRIFT" for f in res_cleared["findings"])

    # Case D: Wired production entrypoints (validate_manifest_preflight & validate_flow_effective_request) enforce sync
    ok_pf_drift, pf_drift = FilmQCEngine.validate_manifest_preflight(
        {"shots": [shot_v1]},
        beats=[beat_v2],
        approval_receipts=good_receipt,
    )
    assert ok_pf_drift is False
    pf_drift_txt = " | ".join(str(f.get("error") or "") for f in pf_drift)
    assert "ARTIFACT_BEAT_MANIFEST_DRIFT" in pf_drift_txt
    assert "ARTIFACT_STALE_APPROVAL_DRIFT" in pf_drift_txt

    eff_drift = ffb.validate_flow_effective_request(
        shot_v1,
        model="Omni 1.2 Flash",
        duration_s=10,
        effective_prompt=shot_v1["compiled_prompt"],
        beat=beat_v2,
        approval_receipt=good_receipt["AQ195_CH01_006"],
        effective_request_binding=unbound_eff["AQ195_CH01_006"],
    )
    eff_drift_codes = {f["code"] for f in eff_drift}
    assert "ARTIFACT_BEAT_MANIFEST_DRIFT" in eff_drift_codes
    assert "ARTIFACT_STALE_APPROVAL_DRIFT" in eff_drift_codes
    assert "ARTIFACT_UNBOUND_EFFECTIVE_REQUEST" in eff_drift_codes


def test_review_receipt_rejects_boilerplate_loops_missing_criteria_and_missing_media(tmp_path: Path) -> None:
    """Per-shot receipt validator catches loop-generated boilerplate PASS, missing causality answers, and missing media."""
    imgs = []
    for i in range(1, 4):
        p = tmp_path / f"s00{i}.png"
        p.write_bytes(f"STILL_BYTES_{i}".encode("utf-8"))
        imgs.append((f"CH01_00{i}", p, mc.file_sha256(p)))

    # 1. Loop-generated identical evidence string across 3 shots -> REJECTED
    loop_receipts = [
        {
            "shot_id": sid,
            "kind": "still",
            "verdict": "PASS_AS_SCENE_INPUT",
            "image_path": str(p),
            "image_sha256": sha,
            "evidence": "Matches chapter look and clean composition for wave CH01.",
        }
        for sid, p, sha in imgs
    ]
    r_loop = mc.validate_review_receipts(loop_receipts)
    assert r_loop["ok"] is False
    assert any(f["code"] == "RECEIPT_BOILERPLATE_LOOP_DETECTED" for f in r_loop["findings"]), r_loop

    # 2. Machine shot missing structured causality criteria -> REJECTED
    shot_006_map = {
        "CH01_006": {
            "shot_id": "CH01_006",
            "opening_state": "Andre sits in the operator seat of the parked red tractor, engine off.",
            "action_summary": "Andre turns the starter key once; wheels remain stationary.",
        }
    }
    p6 = tmp_path / "s006.png"
    p6.write_bytes(b"S006_BYTES")
    r_no_crit = mc.validate_review_receipts(
        [
            {
                "shot_id": "CH01_006",
                "kind": "still",
                "verdict": "PASS",
                "image_path": str(p6),
                "image_sha256": mc.file_sha256(p6),
                "evidence": "Tractor looks clean in the yard.",
            }
        ],
        shots_by_id=shot_006_map,
    )
    assert any(f["code"] == "RECEIPT_MISSING_CAUSALITY_CRITERIA" for f in r_no_crit["findings"]), r_no_crit

    # 3. Missing video take marked PASS -> REJECTED
    r_miss_vid = mc.validate_review_receipts(
        [
            {
                "shot_id": "CH01_006",
                "kind": "take",
                "verdict": "PASS",
                "clip_path": str(tmp_path / "missing_take.mp4"),
                "evidence": "Looks fine from UI preview.",
            }
        ]
    )
    assert any(f["code"] == "RECEIPT_MISSING_MEDIA_MARKED_PASS" for f in r_miss_vid["findings"]), r_miss_vid

    # 4. Properly answered, unique, hash-bound receipt -> PASS
    r_good = mc.validate_review_receipts(
        [
            {
                "shot_id": "CH01_006",
                "kind": "still",
                "verdict": "PASS",
                "image_path": str(p6),
                "image_sha256": mc.file_sha256(p6),
                "evidence": "Andre seated on red tractor controls, headlights dark, exhaust clear, front/rear tires planted.",
                "criteria": {
                    "operator_state": "Andre seated at controls",
                    "engine_state": "off, headlights dark, no exhaust",
                    "wheel_lock": "parked stationary on dirt yard",
                    "causality_ok": True,
                },
            }
        ],
        shots_by_id=shot_006_map,
    )
    assert r_good["ok"] is True, r_good

    # 5. Take receipt on machine shot must prove full window + operator-before-machine + stationary wheels + start-end continuity
    take_mp4 = tmp_path / "take006.mp4"
    take_mp4.write_bytes(b"FAKE_MP4_BYTES_FOR_HASH_CHECK")
    r_take_incomplete = mc.validate_review_receipts(
        [
            {
                "shot_id": "CH01_006",
                "kind": "take",
                "verdict": "PASS",
                "clip_path": str(take_mp4),
                "clip_sha256": mc.file_sha256(take_mp4),
                "evidence": "Single frame looked okay.",
                "criteria": {
                    "operator_state": "Andre seated",
                    "engine_state": "coughs once",
                    "wheel_lock": "still",
                    "causality_ok": True,
                },
            }
        ],
        shots_by_id=shot_006_map,
    )
    assert r_take_incomplete["ok"] is False
    assert any(f["code"] == "RECEIPT_MISSING_CAUSALITY_CRITERIA" for f in r_take_incomplete["findings"]), r_take_incomplete

    r_take_good = mc.validate_review_receipts(
        [
            {
                "shot_id": "CH01_006",
                "kind": "take",
                "verdict": "PASS",
                "clip_path": str(take_mp4),
                "clip_sha256": mc.file_sha256(take_mp4),
                "window_s": [0.0, 6.0],
                "evidence": "Full 0-6s window checked: Andre turns key at 1.4s, engine coughs at 2.1s, wheels fixed.",
                "criteria": {
                    "operator_state": "Andre seated at controls",
                    "engine_state": "off -> single cough -> silent",
                    "wheel_lock": "zero wheel rotation across 0-6s",
                    "causality_ok": True,
                    "operator_before_machine": True,
                    "wheel_stationary_ok": True,
                    "start_end_continuity_ok": True,
                },
            }
        ],
        shots_by_id=shot_006_map,
    )
    assert r_take_good["ok"] is True, r_take_good

    # 6. Wired validate_manifest_preflight rejects boilerplate loop receipts
    ok_rec_pf, rec_pf_findings = FilmQCEngine.validate_manifest_preflight(
        {"shots": list(shot_006_map.values())},
        review_receipts=loop_receipts,
    )
    assert ok_rec_pf is False
    assert any("RECEIPT_BOILERPLATE_LOOP_DETECTED" in str(f.get("error") or "") for f in rec_pf_findings)

    # 7. Fabricated PASS receipt omitting media_path completely must fail (cannot bypass hash check)
    r_no_path = mc.validate_review_receipts(
        [{"shot_id": "CH01_009", "kind": "take", "verdict": "PASS", "clip_sha256": "deadbeef", "evidence": "No path provided."}]
    )
    assert r_no_path["ok"] is False
    assert any(f["code"] == "RECEIPT_MISSING_MEDIA_PATH" for f in r_no_path["findings"]), r_no_path

    # 8. Production receipt aliases ("image" + "sha256") verify on-disk hash cleanly
    r_alias = mc.validate_review_receipts(
        [
            {
                "shot_id": "CH01_006",
                "verdict": "PASS",
                "image": str(p6),
                "sha256": mc.file_sha256(p6),
                "evidence": "Andre seated on red tractor controls, headlights off, tires planted.",
                "criteria": {
                    "operator_state": "seated at controls",
                    "engine_state": "off",
                    "wheel_lock": "stationary",
                    "causality_ok": True,
                },
            }
        ],
        shots_by_id=shot_006_map,
    )
    assert r_alias["ok"] is True, r_alias


def test_moving_camera_object_motion_qc_detects_self_rolling_vehicle_without_banning_camera_moves(tmp_path: Path) -> None:
    """Homography-compensated object QC passes a camera move past a parked stationary tractor, rejects an
    independently rolling tractor during the same camera move, and returns NOT_RUN when local media is missing."""
    shot_parked = {
        "shot_id": "AQ195_CH01_006_CAM",
        "allow_camera_motion": True,
        "opening_state": "Parked red tractor in yard, engine off, wheels stationary.",
        "action_summary": "Slow lateral track past the parked stationary tractor while wheels stay motionless.",
    }
    assert mc.requires_stationary_object_qc(shot_parked) is True

    # Missing media -> explicit NOT_RUN (never silent PASS)
    r_missing = FilmQCEngine.analyze_moving_camera_object_motion(tmp_path / "absent.mp4", shot_parked)
    assert r_missing["status"] == "NOT_RUN" and r_missing["reason"] == "LOCAL_MEDIA_MISSING"
    assert r_missing["not_a_creative_pass"] is True

    # Valid lateral camera track past genuinely stationary parked tractor -> PASS
    p_static_veh = _write_moving_camera_vehicle_video(tmp_path / "cam_move_parked_ok.mp4", vehicle_moves_independently=False)
    r_ok = FilmQCEngine.analyze_moving_camera_object_motion(p_static_veh, shot_parked, min_t=0.0, max_t=3.0)
    assert r_ok["status"] == "PASS" and r_ok["defects"] == [], r_ok

    # Same lateral camera track, but parked tractor rolls independently mid-clip -> REJECT
    p_rolling_veh = _write_moving_camera_vehicle_video(tmp_path / "cam_move_rolling_bad.mp4", vehicle_moves_independently=True)
    r_bad = FilmQCEngine.analyze_moving_camera_object_motion(p_rolling_veh, shot_parked, min_t=0.0, max_t=3.0)
    assert r_bad["status"] == "REJECT"
    assert any("DEFECT_MOVING_CAM_UNATTENDED_OBJECT_MOTION" in d for d in r_bad["defects"]), r_bad

    # 3D midground parallax probe: genuinely stationary parked tractor on closer plane (1.8x parallax speed) -> PASS
    p_mid = tmp_path / "cam_move_midground_parallax_1_8x.mp4"
    rng = np.random.default_rng(7)
    W, H, cw, ch = 640, 360, 1200, 540
    bg = np.full((ch, cw, 3), 85, dtype=np.uint8)
    for x in range(16, cw, 40):
        cv2.line(bg, (x, 0), (x, ch), (135, 130, 122), 2)
    for _ in range(200):
        px, py = int(rng.integers(20, cw - 20)), int(rng.integers(20, ch - 20))
        cv2.rectangle(bg, (px - 8, py - 8), (px + 8, py + 8), tuple(int(c) for c in rng.integers(40, 220, 3)), -1)
    vw = cv2.VideoWriter(str(p_mid), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (W, H))
    assert vw.isOpened()
    try:
        ox0, oy0, tx0, ty0, tw, th = 200, 90, 360, 150, 140, 90
        for fi in range(72):
            dx_bg = int(round((fi / 71.0) * 90.0))
            frm = bg[oy0 : oy0 + H, ox0 + dx_bg : ox0 + dx_bg + W].copy()
            fx = tx0 - int(round(1.8 * dx_bg))
            cv2.rectangle(frm, (fx, ty0), (fx + tw, ty0 + th), (30, 40, 200), -1)
            for rx in range(12, tw - 12, 22):
                cv2.rectangle(frm, (fx + rx, ty0 + 14), (fx + rx + 10, ty0 + th - 14), (235, 235, 235), -1)
            cv2.circle(frm, (fx + 30, ty0 + th), 22, (20, 20, 20), -1)
            cv2.circle(frm, (fx + tw - 25, ty0 + th), 16, (20, 20, 20), -1)
            vw.write(frm)
    finally:
        vw.release()
    r_mid = FilmQCEngine.analyze_moving_camera_object_motion(p_mid, shot_parked, min_t=0.0, max_t=3.0)
    assert r_mid["status"] == "PASS" and r_mid["defects"] == [], r_mid
