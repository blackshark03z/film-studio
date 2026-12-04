"""Tests for `cinematic_camera_v2`: multi-angle framing balance, false-positive shake fix,
2-Pass `vidstab` stabilization, and sub-pixel `cv2.warpAffine` virtual camera smoothness."""
from __future__ import annotations

from pathlib import Path
import subprocess

import cv2
import numpy as np

from muse_studio.core import cinematic_camera_v2 as C2
from muse_studio.core.master_assembler import MasterAssembler


def _make_fiducial_mp4(path: Path, n_frames: int = 48, fps: int = 24, jitter_px: float = 0.0) -> Path:
    w, h = 1280, 720
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-an", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", str(path),
    ]
    rng = np.random.default_rng(42)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    base = np.full((h, w, 3), 38, dtype=np.uint8)
    for gx in range(80, w, 120):
        cv2.line(base, (gx, 0), (gx, h), (110, 120, 130), 2)
    for gy in range(60, h, 100):
        cv2.line(base, (0, gy), (w, gy), (110, 120, 130), 2)
    cv2.circle(base, (w // 2, h // 2), 65, (235, 240, 245), -1)

    for _ in range(n_frames):
        if jitter_px > 0:
            dx = float(rng.uniform(-jitter_px, jitter_px))
            dy = float(rng.uniform(-jitter_px, jitter_px))
            m = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]], dtype=np.float32)
            frm = cv2.warpAffine(base, m, (w, h), borderMode=cv2.BORDER_REFLECT_101)
        else:
            frm = base
        proc.stdin.write(frm.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0
    return path


def _measure_frame_shifts(mp4_path: Path) -> list[float]:
    cap = cv2.VideoCapture(str(mp4_path))
    prev_g = None
    dxs: list[float] = []
    while True:
        ok, frm = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(frm, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if prev_g is not None:
            (dx, _dy), _ = cv2.phaseCorrelate(prev_g, g)
            dxs.append(float(dx))
        prev_g = g
    cap.release()
    return dxs


def test_coverage_caps_closeups_and_enforces_30deg_angles():
    beats = []
    for i in range(50):
        beats.append(
            {
                "beat_id": f"B{i+1:03d}",
                "scene_id": f"SC{(i // 8) + 1:02d}",
                "chapter_id": f"CH{(i // 16) + 1:02d}",
                "characters_present": ["CHAR_A", "CHAR_B"] if (i % 4 != 3) else ["CHAR_A"],
                "dialogue": "We need to check the ledger right now." if (i % 3 != 0) else "",
                "action_summary": "They face each other across the maple workbench.",
                "framing": "Close-up",  # stress test: every input beat asks for Close-up
                "is_scene_turn": (i in (7, 15, 23, 31, 39, 47)),
                "audio_mode": "NATIVE_DIALOGUE" if (i % 3 != 0) else "SILENT_ACTION",
            }
        )
    C2.plan_cinematic_coverage(beats)

    closeups = [b for b in beats if "close" in b["framing"].lower()]
    assert len(closeups) <= int(50 * C2.MAX_CLOSEUP_RATIO)
    # Never two consecutive closeups
    for a, b in zip(beats, beats[1:]):
        assert not ("close" in a["framing"].lower() and "close" in b["framing"].lower())
        # Never identical camera angle on adjacent beats (30-degree rule)
        assert a["camera_angle"] != b["camera_angle"]
    # Zero None camera_angle
    assert all(b.get("camera_angle") for b in beats)
    # Must include spatial variety
    framings = {b["framing"] for b in beats}
    assert {"Wide Shot", "Medium Wide Two-Shot", "Over-the-Shoulder", "Medium Wide Shot"} <= framings


def test_should_stabilize_raw_ignores_actor_head_shake():
    # Actor shakes head (shake_range_pct = 24.5%) while background tripod is dead steady (camera_drift_px = 0.0)
    qc_head_turn = {
        "defects": [],
        "metrics": {"optical_flow": {"camera_drift_px": 0.0, "shake_range_pct": 24.5, "nod_range_pct": 18.0}},
    }
    assert C2.should_stabilize_raw(qc_head_turn, {"allow_camera_motion": False}) is False

    # Actual background camera drift > 6.0 px -> stabilize!
    qc_bg_drift = {
        "defects": [],
        "metrics": {"optical_flow": {"camera_drift_px": 14.2, "shake_range_pct": 1.2}},
    }
    assert C2.should_stabilize_raw(qc_bg_drift, {"allow_camera_motion": False}) is True
    assert C2.should_stabilize_raw({"defects": ["DEFECT_CAMERA_DRIFT: 32px"]}, {}) is True


def _measure_circle_centroids_x(mp4_path: Path) -> list[float]:
    cap = cv2.VideoCapture(str(mp4_path))
    cxs: list[float] = []
    while True:
        ok, frm = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(frm, cv2.COLOR_BGR2GRAY)
        mask = (g > 200).astype(np.float32)
        m = cv2.moments(mask)
        if m["m00"] > 0:
            cxs.append(float(m["m10"] / m["m00"]))
    cap.release()
    return cxs


def test_subpixel_pan_has_zero_integer_stepping_and_vidstab_reduces_jitter(tmp_path: Path):
    src = _make_fiducial_mp4(tmp_path / "static_src.mp4", n_frames=72)
    panned = C2.render_subpixel_virtual_camera(
        src, tmp_path / "pan_right.mp4", move="pan_right", trim_in=0.0, raw_in_dur=3.0
    )
    assert panned is not None and panned.is_file()
    cxs = _measure_circle_centroids_x(panned)
    assert len(cxs) >= 68
    # Fit smooth S-curve x(i) = x0 + dx_total * 0.5*(1 - cos(pi*i/(N-1))): residual error is pure sub-pixel (< 0.25 px)!
    n_pts = len(cxs)
    x0, x1 = cxs[0], cxs[-1]
    assert abs(x1 - x0) > 80.0
    residuals = [
        abs(cxs[i] - (x0 + (x1 - x0) * (0.5 - 0.5 * np.cos(np.pi * i / (n_pts - 1)))))
        for i in range(n_pts)
    ]
    assert max(residuals) < 0.25, f"Sub-pixel pan deviated from ideal S-curve by {max(residuals)} px"

    # 2-Pass vidstab reduces high-frequency random camera shake
    shaky = _make_fiducial_mp4(tmp_path / "shaky_src.mp4", n_frames=48, jitter_px=8.0)
    before_std = float(np.std(_measure_frame_shifts(shaky)))
    stab = C2.run_vidstab_two_pass(
        shaky, tmp_path / "stab_out.mp4", trim_in=0.0, raw_in_dur=2.0, work_dir=tmp_path, sid="S01"
    )
    assert stab.is_file()
    after_std = float(np.std(_measure_frame_shifts(stab)))
    assert after_std < before_std * 0.55, f"vidstab did not reduce shake: before={before_std}, after={after_std}"


def test_master_assembler_end_to_end_with_cinematic_camera_v2(tmp_path: Path):
    c1 = _make_fiducial_mp4(tmp_path / "SHOT_001.mp4", n_frames=72)
    c2 = _make_fiducial_mp4(tmp_path / "SHOT_002.mp4", n_frames=72, jitter_px=7.0)
    bible = {
        "film_title": "Camera V2 Smoke",
        "world_rules": {
            "camera_stabilize_v1": True,
            "cinematic_camera_v2": True,
            "name_tag_text_only_v1": True,
            "assemble_fast_v1": True,
        },
        "characters": [{"id": "CHAR_A", "name": "Evelyn Porter", "role": "Lead", "look_verbatim": "Adult woman."}],
        "locations": [{"id": "LOC_SHOP", "name": "Woodshop", "look_verbatim": "Cedar woodshop."}],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_001",
                "order": 1,
                "beat_id": "B001",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "location_name": "Woodshop",
                "characters_present": ["CHAR_A"],
                "primary_character_id": "CHAR_A",
                "duration_s": 3.0,
                "target_trim_duration_s": 2.5,
                "framing": "Wide Shot",
                "camera_angle": "elevated wide three-quarter architectural angle",
                "camera_motion": "static",
                "post_camera_motion": "pan_right",
                "allow_post_zoom": True,
                "allow_camera_motion": False,
                "audio_mode": "SILENT_ACTION",
            },
            {
                "shot_id": "SHOT_002",
                "order": 2,
                "beat_id": "B002",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "location_name": "Woodshop",
                "characters_present": ["CHAR_A"],
                "primary_character_id": "CHAR_A",
                "duration_s": 3.0,
                "target_trim_duration_s": 2.5,
                "framing": "Medium Wide Shot",
                "camera_angle": "complementary three-quarter angle",
                "camera_motion": "static",
                "post_camera_motion": "push_in",
                "allow_post_zoom": True,
                "allow_camera_motion": False,
                "audio_mode": "SILENT_ACTION",
            },
        ]
    }
    qc = {
        "SHOT_001": {"metrics": {"optical_flow": {"camera_drift_px": 0.0, "shake_range_pct": 22.0}}},
        "SHOT_002": {"metrics": {"optical_flow": {"camera_drift_px": 12.5, "shake_range_pct": 1.0}}},
    }
    out_mp4 = tmp_path / "MASTER_OUTPUT" / "master.mp4"
    res = MasterAssembler.assemble_project(
        shots_manifest=manifest,
        clip_paths_by_shot={"SHOT_001": c1, "SHOT_002": c2},
        qc_reports=qc,
        output_mp4=out_mp4,
        story_bible=bible,
        with_titles=False,
        export_stems=False,
        build_promo_kit=False,
        project_dir=tmp_path,
    )
    assert res.get("master_lock") and out_mp4.is_file()
