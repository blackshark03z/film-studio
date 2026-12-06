"""Cinema Reference Telemetry & Contact-Sheet Analyzer (`cinema_reference_analyzer.py`).

Extracts quantitative cinematography, blocking, camera motion, editorial rhythm (ASL),
lighting/color contrast, and dialogue-coupling metrics from live-action reference films
(frame sequences, contact-sheet grids, or video clips) to train FilmStudio's directing rules.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy as np


def _load_cascades() -> Tuple[Optional[cv2.CascadeClassifier], Optional[cv2.CascadeClassifier]]:
    base = getattr(cv2.data, "haarcascades", "")
    frontal_p = Path(base) / "haarcascade_frontalface_default.xml"
    profile_p = Path(base) / "haarcascade_profileface.xml"
    frontal = cv2.CascadeClassifier(str(frontal_p)) if frontal_p.exists() else None
    profile = cv2.CascadeClassifier(str(profile_p)) if profile_p.exists() else None
    if frontal is not None and frontal.empty():
        frontal = None
    if profile is not None and profile.empty():
        profile = None
    return frontal, profile


_FRONTAL_CASCADE, _PROFILE_CASCADE = _load_cascades()


def detect_active_video_roi(
    frames: Sequence[np.ndarray],
    *,
    explicit_roi: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[int, int, int, int]:
    """Detect the active 16:9 / widescreen video player box inside browser viewport screenshots."""
    h, w = frames[0].shape[:2]
    if explicit_roi is not None:
        rx, ry, rw, rh = explicit_roi
        rx = max(0, min(w - 16, int(rx)))
        ry = max(0, min(h - 16, int(ry)))
        rw = max(16, min(w - rx, int(rw)))
        rh = max(16, min(h - ry, int(rh)))
        return (rx, ry, rw, rh)

    if len(frames) >= 3:
        sample = frames[:: max(1, len(frames) // 8)][:10]
        stack = np.stack(sample, axis=0).astype(np.float32)
        t_std = np.mean(np.std(stack, axis=0), axis=2)
        row_act = np.percentile(t_std, 82, axis=1)
        col_act = np.percentile(t_std, 82, axis=0)
        ys = np.where(row_act > 2.2)[0]
        xs = np.where(col_act > 2.2)[0]
        if len(ys) >= int(h * 0.40) and len(xs) >= int(w * 0.40):
            y0, y1 = int(ys[0]) + 2, int(ys[-1]) - 1
            x0, x1 = int(xs[0]) + 2, int(xs[-1]) - 1
            if (y1 - y0) >= int(h * 0.45) and (x1 - x0) >= int(w * 0.45):
                sub = frames[len(frames) // 2][y0:y1, x0:x1]
                _, inner = crop_active_picture(sub)
                ix, iy, iw, ih = inner
                return (x0 + ix, y0 + iy, iw, ih)

    _, box = crop_active_picture(frames[len(frames) // 2])
    return box


def crop_active_picture(frame: np.ndarray) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
    """Trim pure black letterbox/pillarbox bars while keeping >= 70% of frame area."""
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    row_p90 = np.percentile(gray, 90, axis=1)
    col_p90 = np.percentile(gray, 90, axis=0)

    top = 0
    while top < int(h * 0.18) and row_p90[top] < 14:
        top += 1
    bottom = h
    while bottom > int(h * 0.82) and row_p90[bottom - 1] < 14:
        bottom -= 1
    left = 0
    while left < int(w * 0.18) and col_p90[left] < 14:
        left += 1
    right = w
    while right > int(w * 0.82) and col_p90[right - 1] < 14:
        right -= 1

    if (bottom - top) < int(h * 0.65) or (right - left) < int(w * 0.65):
        return frame, (0, 0, w, h)
    return frame[top:bottom, left:right], (left, top, right - left, bottom - top)


def build_clean_analysis_mask(h: int, w: int, *, mask_subtitles: bool = True) -> np.ndarray:
    """Mask out bottom burned-in subtitle band and top corner watermarks for clean CV metrics."""
    mask = np.full((h, w), 255, dtype=np.uint8)
    if mask_subtitles:
        sub_y0 = int(round(h * 0.80))
        mask[sub_y0:h, :] = 0
    # Mask top-left / top-right corner watermark badges
    wm_h = int(round(h * 0.12))
    wm_w = int(round(w * 0.22))
    mask[0:wm_h, 0:wm_w] = 0
    mask[0:wm_h, w - wm_w : w] = 0
    return mask


def detect_burned_subtitle_activity(frame: np.ndarray) -> Dict[str, Any]:
    """Detect burned-in white/yellow high-contrast subtitle strokes in bottom center band."""
    h, w = frame.shape[:2]
    y0, y1 = int(round(h * 0.81)), int(round(h * 0.96))
    x0, x1 = int(round(w * 0.16)), int(round(w * 0.84))
    if y1 <= y0 + 4 or x1 <= x0 + 8:
        return {"speech_active": False, "stroke_density": 0.0, "band_signature": []}

    band = frame[y0:y1, x0:x1]
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    bright = gray >= 212
    dark_dilated = cv2.dilate((gray <= 62).astype(np.uint8), np.ones((5, 5), dtype=np.uint8)) > 0
    outlined_text = bright & dark_dilated
    density = float(np.mean(outlined_text))

    # Compact 16-bin horizontal profile to detect when subtitle line changes across frames
    cols = np.array_split(outlined_text, 16, axis=1)
    sig = [round(float(np.mean(c)), 4) for c in cols]
    return {
        "speech_active": bool(density >= 0.0085),
        "stroke_density": round(density, 5),
        "band_signature": sig,
    }


def _frame_cut_features(frame: np.ndarray, mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], mask, [12, 8, 8], [0, 180, 0, 256, 0, 256])
    cv2.normalize(hist, hist)

    # 4x4 spatial LAB grid on upper 80% active area (catches same-room OTS reverse cuts)
    h, w = frame.shape[:2]
    upper = frame[0 : int(round(h * 0.80)), :]
    lab_small = cv2.resize(cv2.cvtColor(upper, cv2.COLOR_BGR2LAB), (8, 6), interpolation=cv2.INTER_AREA)

    gray_upper = cv2.cvtColor(upper, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray_upper, (3, 3), 0), 50, 140)
    edge_small = cv2.resize(edges, (16, 9), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    # Normalized spatial luminance cross-correlation (catches low-key dark cuts where HSV/LAB amplitude is compressed)
    g_a = cv2.resize(cv2.cvtColor(frame[0 : int(round(h * 0.80)), :], cv2.COLOR_BGR2GRAY), (24, 14), interpolation=cv2.INTER_AREA).astype(np.float32)
    g_mean, g_std = float(np.mean(g_a)), float(np.std(g_a))
    g_norm = (g_a - g_mean) / max(3.5, g_std)
    return hist, lab_small.astype(np.float32), edge_small, g_norm, g_mean


def _pair_cut_distance(
    feat_a: Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float],
    feat_b: Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float],
) -> Tuple[float, Dict[str, float]]:
    hist_a, lab_a, edge_a, gn_a, luma_a = feat_a
    hist_b, lab_b, edge_b, gn_b, luma_b = feat_b

    d_hist = float(cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_BHATTACHARYYA))
    d_grid = float(min(1.0, np.mean(np.abs(lab_a - lab_b)) / 64.0))
    d_edge = float(min(1.0, np.mean(np.abs(edge_a - edge_b)) * 2.2))
    corr = float(np.mean(gn_a * gn_b))
    d_struct = float(min(1.0, max(0.0, (1.0 - corr) * 0.5)))

    dark_scene = min(luma_a, luma_b) < 42.0
    if dark_scene:
        score = 0.42 * d_hist + 0.20 * d_grid + 0.13 * d_edge + 0.25 * d_struct
    else:
        score = 0.40 * d_hist + 0.30 * d_grid + 0.12 * d_edge + 0.18 * d_struct
    return score, {
        "d_hist": round(d_hist, 4),
        "d_grid": round(d_grid, 4),
        "d_edge": round(d_edge, 4),
        "d_struct": round(d_struct, 4),
        "score": round(score, 4),
    }


def detect_shot_cuts(
    frames: Sequence[np.ndarray],
    *,
    dt_s: float,
    cut_threshold: float = 0.295,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Detect shot boundaries and return `(shots, transition_scores)`."""
    n = len(frames)
    if n == 0:
        return [], []
    h, w = frames[0].shape[:2]
    mask = build_clean_analysis_mask(h, w, mask_subtitles=True)
    feats = [_frame_cut_features(f, mask) for f in frames]

    transitions: List[Dict[str, Any]] = []
    raw_cuts: List[int] = []
    scores: List[float] = []
    for i in range(1, n):
        sc, detail = _pair_cut_distance(feats[i - 1], feats[i])
        scores.append(sc)
        transitions.append({"from_idx": i - 1, "to_idx": i, "time_s": round(i * dt_s, 3), **detail})

    flash_frames: set[int] = set()
    for idx_s, sc in enumerate(scores):
        frame_i = idx_s + 1
        if sc < cut_threshold:
            continue
        # Exiting a single-frame flash back into the same shot (frame_i - 1 was a flash between frame_i - 2 and frame_i)
        if (frame_i - 1) in flash_frames and frame_i - 2 >= 0:
            bridge_back, _ = _pair_cut_distance(feats[frame_i - 2], feats[frame_i])
            if bridge_back < cut_threshold * 0.72:
                transitions[idx_s]["flash_suppressed"] = True
                continue
        # Entering a single-frame camera/gunshot flash if frame_i - 1 and frame_i + 1 belong to the same shot
        if frame_i + 1 < n:
            bridge_sc, _ = _pair_cut_distance(feats[frame_i - 1], feats[frame_i + 1])
            if bridge_sc < cut_threshold * 0.72 and sc > bridge_sc * 1.65:
                flash_frames.add(frame_i)
                transitions[idx_s]["flash_suppressed"] = True
                continue
        raw_cuts.append(frame_i)

    boundaries = [0, *raw_cuts, n]
    shots: List[Dict[str, Any]] = []
    for s_idx in range(len(boundaries) - 1):
        a, b = boundaries[s_idx], boundaries[s_idx + 1]
        dur = max(dt_s, (b - a) * dt_s)
        shots.append(
            {
                "shot_index": s_idx + 1,
                "start_frame": a,
                "end_frame": b - 1,
                "frame_count": b - a,
                "start_s": round(a * dt_s, 3),
                "end_s": round(b * dt_s, 3),
                "duration_s": round(dur, 3),
            }
        )
    return shots, transitions


def _detect_faces_neural_or_haar(
    bgr_frame: np.ndarray,
) -> List[Dict[str, Any]]:
    """Use FilmStudio's YuNet ONNX detector (with 5-point eyeline landmarks) when available, else Haar fallback."""
    h, w = bgr_frame.shape[:2]
    try:
        from studio_face import backend as _sf_backend

        if _sf_backend.models_available():
            raw_boxes = _sf_backend.detect_faces(bgr_frame, min_score=0.52)
            if raw_boxes:
                results: List[Dict[str, Any]] = []
                for fb in sorted(raw_boxes, key=lambda b: b.w * b.h, reverse=True):
                    lm = fb.landmarks
                    eyeline = "unknown"
                    yaw_score = 0.0
                    if len(lm) >= 6:
                        # YuNet landmarks: [right_eye_x, y, left_eye_x, y, nose_x, y, ...] in viewer image coords
                        # Wait: in image x-coords, min(lm[0], lm[2]) is viewer-left eye, max(lm[0], lm[2]) is viewer-right eye
                        ex_left = min(float(lm[0]), float(lm[2]))
                        ex_right = max(float(lm[0]), float(lm[2]))
                        nx = float(lm[4])
                        eye_span = max(2.0, ex_right - ex_left)
                        # Positive yaw -> nose closer to viewer-right eye -> actor looking screen-right!
                        yaw_score = ((nx - ex_left) - (ex_right - nx)) / eye_span
                        if yaw_score >= 0.18:
                            eyeline = "looking_right"
                        elif yaw_score <= -0.18:
                            eyeline = "looking_left"
                        else:
                            eyeline = "frontal"
                    results.append(
                        {
                            "bbox": (int(round(fb.x)), int(round(fb.y)), int(round(fb.w)), int(round(fb.h))),
                            "score": round(float(fb.score), 3),
                            "eyeline": eyeline,
                            "yaw_score": round(yaw_score, 3),
                        }
                    )
                return results
    except Exception:
        pass

    gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY) if bgr_frame.ndim == 3 else bgr_frame
    min_sz = max(16, int(round(min(h, w) * 0.06)))
    boxes: List[Tuple[int, int, int, int]] = []

    if _FRONTAL_CASCADE is not None:
        det = _FRONTAL_CASCADE.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=4, minSize=(min_sz, min_sz))
        for x, y, bw, bh in det:
            boxes.append((int(x), int(y), int(bw), int(bh)))

    if _PROFILE_CASCADE is not None:
        det_p = _PROFILE_CASCADE.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=4, minSize=(min_sz, min_sz))
        for x, y, bw, bh in det_p:
            boxes.append((int(x), int(y), int(bw), int(bh)))
        flipped = cv2.flip(gray, 1)
        det_pf = _PROFILE_CASCADE.detectMultiScale(flipped, scaleFactor=1.12, minNeighbors=4, minSize=(min_sz, min_sz))
        for x, y, bw, bh in det_pf:
            boxes.append((int(w - x - bw), int(y), int(bw), int(bh)))

    dedup: List[Dict[str, Any]] = []
    for bx in sorted(boxes, key=lambda b: b[2] * b[3], reverse=True):
        x, y, bw, bh = bx
        keep = True
        for item in dedup:
            ex, ey, ew, eh = item["bbox"]
            ix0, iy0 = max(x, ex), max(y, ey)
            ix1, iy1 = min(x + bw, ex + ew), min(y + bh, ey + eh)
            inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
            union = bw * bh + ew * eh - inter
            if union > 0 and (inter / union) > 0.35:
                keep = False
                break
        if keep:
            dedup.append({"bbox": bx, "score": 0.6, "eyeline": "unknown", "yaw_score": 0.0})
    return dedup


def analyze_shot_camera_motion(
    shot_frames: Sequence[np.ndarray],
    *,
    face_boxes: Sequence[Tuple[int, int, int, int]] = (),
    dt_s: float = 0.5,
) -> Dict[str, Any]:
    """Classify background camera movement within one shot via LK optical flow + affine RANSAC."""
    if len(shot_frames) < 2:
        return {
            "camera_move": "single_sample",
            "speed_pct_per_s": 0.0,
            "net_tx_pct": 0.0,
            "net_ty_pct": 0.0,
            "net_scale_pct": 0.0,
            "coherence": 1.0,
            "subject_motion_energy": 0.0,
        }

    h, w = shot_frames[0].shape[:2]
    bg_mask = build_clean_analysis_mask(h, w, mask_subtitles=True)
    for fx, fy, fw, fh in face_boxes:
        # Mask expanded body/head region around detected faces so actor movement doesn't spoof camera rig
        mx0 = max(0, int(fx - fw * 0.45))
        mx1 = min(w, int(fx + fw * 1.45))
        my0 = max(0, int(fy - fh * 0.25))
        my1 = min(h, int(fy + fh * 2.4))
        bg_mask[my0:my1, mx0:mx1] = 0

    step_tx: List[float] = []
    step_ty: List[float] = []
    step_sc: List[float] = []
    subj_energies: List[float] = []

    # Filter out single-frame extreme exposure flashes before optical-flow tracking (LK requires brightness constancy)
    usable_frames: List[np.ndarray] = []
    if len(shot_frames) >= 3:
        med_luma = statistics.median(float(np.mean(f[: int(h * 0.80), :])) for f in shot_frames)
        for f in shot_frames:
            if abs(float(np.mean(f[: int(h * 0.80), :])) - med_luma) <= 45.0:
                usable_frames.append(f)
    if len(usable_frames) < 2:
        usable_frames = list(shot_frames)

    for i in range(len(usable_frames) - 1):
        g0 = cv2.cvtColor(usable_frames[i], cv2.COLOR_BGR2GRAY)
        g1 = cv2.cvtColor(usable_frames[i + 1], cv2.COLOR_BGR2GRAY)

        # Subject / full-frame active energy (upper 80%)
        u0 = g0[0 : int(h * 0.80), :]
        u1 = g1[0 : int(h * 0.80), :]
        subj_energies.append(float(np.mean(cv2.absdiff(u0, u1))) / 255.0)

        pts0 = cv2.goodFeaturesToTrack(g0, maxCorners=180, qualityLevel=0.02, minDistance=8, mask=bg_mask)
        if pts0 is None or len(pts0) < 8:
            pts0 = cv2.goodFeaturesToTrack(
                g0,
                maxCorners=180,
                qualityLevel=0.02,
                minDistance=8,
                mask=build_clean_analysis_mask(h, w, mask_subtitles=True),
            )
        if pts0 is None or len(pts0) < 6:
            continue

        pts1, st, _ = cv2.calcOpticalFlowPyrLK(g0, g1, pts0, None, winSize=(21, 21), maxLevel=3)
        if pts1 is None or st is None:
            continue
        good = st.ravel() == 1
        if int(np.sum(good)) < 6:
            continue
        p0 = pts0[good].reshape(-1, 2)
        p1 = pts1[good].reshape(-1, 2)
        mat, inliers = cv2.estimateAffinePartial2D(p0, p1, method=cv2.RANSAC, ransacReprojThreshold=2.5)
        inlier_ratio = (float(np.sum(inliers)) / len(p0)) if (inliers is not None and len(p0) > 0) else 0.0
        if mat is None or inlier_ratio < 0.45:
            disp = p1 - p0
            step_tx.append(float(np.median(disp[:, 0])) / max(1.0, float(w)))
            step_ty.append(float(np.median(disp[:, 1])) / max(1.0, float(h)))
            step_sc.append(0.0)
            continue

        scale = math.hypot(float(mat[0, 0]), float(mat[1, 0]))
        # Compute translation at optical center so pure zoom doesn't masquerade as top-left translation!
        cx, cy = w * 0.5, h * 0.5
        cx1 = float(mat[0, 0]) * cx + float(mat[0, 1]) * cy + float(mat[0, 2])
        cy1 = float(mat[1, 0]) * cx + float(mat[1, 1]) * cy + float(mat[1, 2])
        step_tx.append((cx1 - cx) / max(1.0, float(w)))
        step_ty.append((cy1 - cy) / max(1.0, float(h)))
        step_sc.append(scale - 1.0)

    if not step_tx:
        return {
            "camera_move": "lock_off",
            "speed_pct_per_s": 0.0,
            "net_tx_pct": 0.0,
            "net_ty_pct": 0.0,
            "net_scale_pct": 0.0,
            "coherence": 1.0,
            "subject_motion_energy": round(float(np.mean(subj_energies)) if subj_energies else 0.0, 4),
        }

    net_tx = float(sum(step_tx))
    net_ty = float(sum(step_ty))
    net_sc = float(sum(step_sc))
    step_dists = [math.hypot(dx, dy) for dx, dy in zip(step_tx, step_ty)]
    path_len = float(sum(step_dists))
    net_disp = math.hypot(net_tx, net_ty)
    coherence = (net_disp / path_len) if path_len > 1e-5 else 1.0
    speed_pct_s = (float(np.median(step_dists)) * 100.0) / max(0.05, dt_s)

    # Note: image translation +tx means background pixels moved RIGHT -> camera panned LEFT!
    if speed_pct_s < 0.85 and abs(net_sc) < 0.016 and net_disp < 0.015:
        move = "lock_off"
    elif abs(net_sc) >= 0.022 and abs(net_sc) >= net_disp * 0.75:
        move = "push_in" if net_sc > 0 else "pull_out"
    elif coherence >= 0.62 and net_disp >= 0.020:
        if abs(net_tx) >= abs(net_ty) * 1.25:
            move = "pan_left" if net_tx > 0 else "pan_right"
        elif abs(net_ty) >= abs(net_tx) * 1.25:
            move = "tilt_up" if net_ty > 0 else "tilt_down"
        else:
            move = "tracking_diagonal"
    else:
        move = "handheld_kinetic" if speed_pct_s >= 1.15 else "subtle_breathing_drift"

    return {
        "camera_move": move,
        "speed_pct_per_s": round(speed_pct_s, 3),
        "net_tx_pct": round(net_tx * 100.0, 3),
        "net_ty_pct": round(net_ty * 100.0, 3),
        "net_scale_pct": round(net_sc * 100.0, 3),
        "coherence": round(coherence, 3),
        "subject_motion_energy": round(float(np.mean(subj_energies)) if subj_energies else 0.0, 4),
    }


def analyze_shot_composition(shot_frames: Sequence[np.ndarray]) -> Tuple[Dict[str, Any], List[Tuple[int, int, int, int]]]:
    """Estimate shot scale, subject coordinates, eyeline vector, rule-of-thirds, and foreground OTS occlusion."""
    # Check mid frame first, then other frames in the shot if mid frame had motion blur
    mid_idx = len(shot_frames) // 2
    mid = shot_frames[mid_idx]
    h, w = mid.shape[:2]
    active_h = int(round(h * 0.84))
    clean_bgr = mid[:active_h, :]
    gray = cv2.cvtColor(mid, cv2.COLOR_BGR2GRAY)
    gray_clean = gray[:active_h, :]

    face_objs = _detect_faces_neural_or_haar(clean_bgr)
    if not face_objs and len(shot_frames) >= 2:
        for alt_i in (0, len(shot_frames) - 1):
            if alt_i != mid_idx:
                face_objs = _detect_faces_neural_or_haar(shot_frames[alt_i][:active_h, :])
                if face_objs:
                    break
    faces = [fo["bbox"] for fo in face_objs]

    lap = cv2.Laplacian(gray_clean, cv2.CV_64F)
    lap_abs = np.abs(lap)

    # Sharpness distribution across left / center / right columns
    c_w = max(1, w // 3)
    sharp_left = float(np.mean(lap_abs[:, 0:c_w]))
    sharp_mid = float(np.mean(lap_abs[:, c_w : 2 * c_w]))
    sharp_right = float(np.mean(lap_abs[:, 2 * c_w : w]))
    sharp_max = max(sharp_left, sharp_mid, sharp_right, 1e-5)

    # Compare peak 3x3 grid cell sharpness against softest upper-corner background cell (true shallow-DOF ratio!)
    gh, gw = max(1, active_h // 3), max(1, w // 3)
    cell_sharps = [
        float(np.mean(lap_abs[r * gh : (r + 1) * gh, c * gw : (c + 1) * gw]))
        for r in range(3)
        for c in range(3)
    ]
    bg_corners = [cell_sharps[0], cell_sharps[2]]
    dof_separation = max(cell_sharps) / max(0.8, min(bg_corners))

    eyeline_dir = "unknown"
    yaw_score = 0.0
    blurred_fg_head = False
    if face_objs:
        # Rank candidate faces by sharpness * sqrt(area) so blurred Dirty-OTS foreground heads never hijack the sharp subject!
        scored_faces: List[Tuple[float, float, Dict[str, Any]]] = []
        for fo in face_objs:
            bx, by, bw, bh = fo["bbox"]
            x0, y0 = max(0, bx), max(0, by)
            x1, y1 = min(w, bx + bw), min(active_h, by + bh)
            f_sharp = float(np.mean(lap_abs[y0:y1, x0:x1])) if (x1 > x0 + 3 and y1 > y0 + 3) else 1.0
            area_norm = (bw * bh) / max(1.0, float(w * h))
            scored_faces.append((f_sharp * math.sqrt(max(1e-5, area_norm)), f_sharp, fo))
        scored_faces.sort(key=lambda t: t[0], reverse=True)
        primary = scored_faces[0][2]
        primary_sharp = scored_faces[0][1]
        for _, sh_other, fo_other in scored_faces[1:]:
            obx, _, obw, obh = fo_other["bbox"]
            ocx = (obx + obw * 0.5) / max(1.0, float(w))
            if sh_other < 0.55 * primary_sharp and (ocx <= 0.30 or ocx >= 0.70) and (obh / max(1.0, float(h))) >= 0.22:
                blurred_fg_head = True

        fx, fy, fw, fh = primary["bbox"]
        eyeline_dir = str(primary.get("eyeline") or "unknown")
        yaw_score = float(primary.get("yaw_score") or 0.0)
        # Normalize tilted/reclining head bounding boxes via aspect cap (`fh <= 1.48 * fw`) and frame clipping
        visible_fh = max(1.0, float(min(h, fy + fh) - max(0, fy)))
        eff_fh = min(visible_fh, float(fw) * 1.48)
        face_h_ratio = eff_fh / max(1.0, float(h))
        subj_x = (fx + fw * 0.5) / max(1.0, float(w))
        subj_y = (max(0, fy) + visible_fh * 0.45) / max(1.0, float(h))
        headroom = max(0.0, float(fy)) / max(1.0, float(h))

        # Calibrated 16:9 live-action YuNet forehead-to-chin scale thresholds
        if face_h_ratio >= 0.86:
            scale = "ECU"
        elif face_h_ratio >= 0.70:
            scale = "TIGHT_CU"
        elif face_h_ratio >= 0.54:
            scale = "CU"
        elif face_h_ratio >= 0.28:
            scale = "MCU"
        elif face_h_ratio >= 0.14:
            scale = "MS"
        elif face_h_ratio >= 0.06:
            scale = "MWS"
        else:
            scale = "WS" if len(faces) <= 1 else "GROUP_WS"

        if len(faces) >= 3 and scale in ("MWS", "MS", "MCU"):
            scale = f"GROUP_{scale}"
        elif len(faces) == 2 and not blurred_fg_head and scale in ("MWS", "MS", "MCU"):
            f2_h = scored_faces[1][2]["bbox"][3] / max(1.0, float(h))
            if f2_h >= face_h_ratio * 0.52:
                scale = f"TWO_SHOT_{scale}"
    else:
        weights = lap_abs + 1e-3
        ys, xs = np.indices(weights.shape)
        total_w = float(np.sum(weights))
        subj_x = float(np.sum(xs * weights)) / (total_w * max(1.0, float(w)))
        subj_y = float(np.sum(ys * weights)) / (total_w * max(1.0, float(h)))
        headroom = max(0.0, subj_y - 0.18)
        face_h_ratio = 0.0
        # Distinguish tactile hand/prop inserts (high center/lower-mid edge contrast vs outer frame) from wide shots
        mid_band_sharp = float(np.mean(lap_abs[int(active_h * 0.22) : active_h, int(w * 0.20) : int(w * 0.80)]))
        outer_top_sharp = float(np.mean(lap_abs[0 : int(active_h * 0.25), :]))
        if dof_separation >= 2.85 or (mid_band_sharp >= 1.85 * max(1.0, outer_top_sharp) and subj_y >= 0.48):
            scale = "INSERT_PROP_OR_HAND"
        elif dof_separation >= 1.85:
            scale = "MS_OTS_OR_BACK_FIGURE"
        else:
            scale = "WS_ESTABLISHING"

    # Dirty OTS / foreground architectural occlusion: require genuine foreground mass (not a dark shadow wall!)
    left_luma = float(np.mean(gray_clean[:, : int(w * 0.24)]))
    mid_luma = float(np.mean(gray_clean[:, int(w * 0.30) : int(w * 0.70)]))
    right_luma = float(np.mean(gray_clean[:, int(w * 0.76) :]))
    fg_left_mass = (
        sharp_left < 0.44 * max(sharp_mid, sharp_right)
        and left_luma >= max(24.0, 0.58 * mid_luma)
        and (sharp_right >= 0.72 * sharp_max or subj_x >= 0.53)
    )
    fg_right_mass = (
        sharp_right < 0.44 * max(sharp_mid, sharp_left)
        and right_luma >= max(24.0, 0.58 * mid_luma)
        and (sharp_left >= 0.72 * sharp_max or subj_x <= 0.47)
    )
    has_fg_occlusion = bool(blurred_fg_head or fg_left_mass or fg_right_mass)

    thirds_dist = min(abs(subj_x - 1.0 / 3.0), abs(subj_x - 2.0 / 3.0))
    if thirds_dist <= 0.09:
        horiz_placement = "rule_of_thirds"
    elif abs(subj_x - 0.5) <= 0.08:
        horiz_placement = "center_anchored"
    else:
        horiz_placement = "extreme_edge_tension"

    screen_side = "left" if subj_x < 0.46 else ("right" if subj_x > 0.54 else "center")

    # Lead-room / look-room check: in classical cinema, a left-placed subject looks screen-right ("open look-room"),
    # while looking toward the near edge ("short-sided") signals psychological entrapment/isolation.
    look_room = "neutral"
    if eyeline_dir == "looking_right":
        look_room = "open_lead_room" if subj_x <= 0.52 else "short_sided_tension"
    elif eyeline_dir == "looking_left":
        look_room = "open_lead_room" if subj_x >= 0.48 else "short_sided_tension"

    return (
        {
            "shot_scale": scale,
            "face_count": len(faces),
            "primary_face_h_ratio": round(face_h_ratio, 4),
            "eyeline_direction": eyeline_dir,
            "head_yaw_score": round(yaw_score, 3),
            "look_room_grammar": look_room,
            "subject_x_norm": round(subj_x, 3),
            "subject_y_norm": round(subj_y, 3),
            "headroom_norm": round(headroom, 3),
            "screen_side": screen_side,
            "horizontal_placement": horiz_placement,
            "dof_peak_to_bg_ratio": round(dof_separation, 3),
            "has_foreground_occlusion": has_fg_occlusion,
            "fg_occlusion_side": (
                "ots_foreground_head"
                if blurred_fg_head
                else ("left" if fg_left_mass else ("right" if fg_right_mass else "none"))
            ),
            "side_luma_balance": round((left_luma - right_luma) / 255.0, 3),
        },
        faces,
    )


def analyze_shot_lighting_color(shot_frames: Sequence[np.ndarray]) -> Dict[str, Any]:
    """Measure luminance contrast ratio, low-key shadow density, key-light side, and LAB color mood."""
    mid = shot_frames[len(shot_frames) // 2]
    h, _ = mid.shape[:2]
    clean = mid[: int(round(h * 0.82)), :]
    lab = cv2.cvtColor(clean, cv2.COLOR_BGR2LAB)
    hsv = cv2.cvtColor(clean, cv2.COLOR_BGR2HSV)

    l_chan = lab[:, :, 0].astype(np.float32) * (100.0 / 255.0)
    a_chan = lab[:, :, 1].astype(np.float32) - 128.0
    b_chan = lab[:, :, 2].astype(np.float32) - 128.0
    sat = hsv[:, :, 1].astype(np.float32) / 255.0

    p10, p50, p90 = [float(x) for x in np.percentile(l_chan, [10, 50, 90])]
    contrast_ratio = (p90 + 5.0) / (p10 + 5.0)
    shadow_ratio = float(np.mean(l_chan < 22.0))
    highlight_ratio = float(np.mean(l_chan > 82.0))
    warm_cool_b = float(np.mean(b_chan))
    sat_mean = float(np.mean(sat))

    if shadow_ratio >= 0.38 and contrast_ratio >= 3.2:
        lighting_style = "low_key_chiaroscuro"
    elif p50 >= 62.0 and contrast_ratio < 2.6:
        lighting_style = "high_key_even"
    elif contrast_ratio >= 3.0:
        lighting_style = "dramatic_split_contrast"
    else:
        lighting_style = "natural_motivated_midkey"

    if warm_cool_b <= -4.0:
        color_palette = "cold_steel_cyan"
    elif warm_cool_b >= 6.0:
        color_palette = "warm_amber_tungsten"
    elif sat_mean <= 0.18:
        color_palette = "desaturated_tactical_neutral"
    else:
        color_palette = "balanced_skin_natural"

    return {
        "luma_p10": round(p10, 2),
        "luma_median": round(p50, 2),
        "luma_p90": round(p90, 2),
        "contrast_ratio": round(contrast_ratio, 3),
        "shadow_ratio": round(shadow_ratio, 3),
        "highlight_ratio": round(highlight_ratio, 3),
        "warm_cool_b_shift": round(warm_cool_b, 2),
        "tint_a_shift": round(float(np.mean(a_chan)), 2),
        "saturation_mean": round(sat_mean, 3),
        "lighting_style": lighting_style,
        "color_palette": color_palette,
    }


def classify_scene_archetype(
    shots: Sequence[Dict[str, Any]],
    *,
    speech_ratio: float,
    asl_s: float,
) -> str:
    """Infer dominant dramatic archetype of a sampled sequence from multimodal CV metrics."""
    if not shots:
        return "unknown"
    kinetic_pct = sum(
        1
        for s in shots
        if s["motion"]["camera_move"] in ("handheld_kinetic", "pan_left", "pan_right", "tilt_up", "tilt_down", "tracking_diagonal")
        or s["motion"]["subject_motion_energy"] >= 0.065
    ) / len(shots)
    mean_energy = statistics.mean(s["motion"]["subject_motion_energy"] for s in shots)
    wide_pct = sum(1 for s in shots if str(s["composition"]["shot_scale"]).startswith("WS")) / len(shots)
    tight_pct = sum(
        1
        for s in shots
        if s["composition"]["shot_scale"] in ("ECU", "TIGHT_CU", "CU", "MCU", "TWO_SHOT_MCU", "INSERT_PROP_OR_HAND")
    ) / len(shots)

    if (asl_s <= 2.4 and mean_energy >= 0.055) or (kinetic_pct >= 0.55 and mean_energy >= 0.050 and speech_ratio <= 0.45):
        return "action_combat_or_chase"
    if speech_ratio >= 0.35 and len(shots) >= 2:
        low_key_pct = sum(1 for s in shots if s["lighting"]["contrast_ratio"] >= 3.0) / len(shots)
        if low_key_pct >= 0.5 or tight_pct >= 0.55:
            return "dialogue_power_confrontation"
        return "dialogue_exchange"
    if wide_pct >= 0.55 and speech_ratio < 0.25:
        return "establishing_or_transition"
    if speech_ratio < 0.35 and (kinetic_pct >= 0.35 or asl_s <= 3.5):
        return "tactical_suspense_or_stalking"
    return "emotional_or_reaction_beat"


def render_contact_sheet(
    frames: Sequence[np.ndarray],
    out_path: Path,
    *,
    dt_s: float,
    start_time_s: float = 0.0,
    cols: int = 4,
    max_long_side: int = 1280,
    cut_frame_indices: Sequence[int] = (),
) -> Path:
    """Render a <=1280px contact sheet PNG with subtle timecode + CUT badges for visual review."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = len(frames)
    if n == 0:
        raise ValueError("Cannot render contact sheet from empty frame sequence")
    rows = int(math.ceil(n / max(1, cols)))
    src_h, src_w = frames[0].shape[:2]
    cell_w = max(160, max_long_side // cols)
    cell_h = max(90, int(round(cell_w * (src_h / max(1.0, float(src_w))))))
    if rows * cell_h > max_long_side:
        cell_h = max(90, max_long_side // rows)
        cell_w = max(160, int(round(cell_h * (src_w / max(1.0, float(src_h))))))

    cut_set = set(cut_frame_indices)
    grid = np.zeros((rows * cell_h, cols * cell_w, 3), dtype=np.uint8)
    for idx, frm in enumerate(frames):
        r, c = divmod(idx, cols)
        resized = cv2.resize(frm, (cell_w, cell_h), interpolation=cv2.INTER_AREA)
        t_abs = start_time_s + idx * dt_s
        mm, ss = int(t_abs // 60), t_abs % 60.0
        label = f"f{idx + 1:02d} {mm:02d}:{ss:04.1f}"
        # Dark pill behind label top-left
        cv2.rectangle(resized, (4, 4), (min(cell_w - 4, 128), 22), (12, 12, 12), -1)
        cv2.putText(resized, label, (7, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (235, 235, 235), 1, cv2.LINE_AA)
        if idx in cut_set and idx > 0:
            cv2.rectangle(resized, (0, 0), (cell_w - 1, cell_h - 1), (40, 195, 255), 2)
            cv2.rectangle(resized, (cell_w - 46, 4), (cell_w - 4, 22), (20, 110, 220), -1)
            cv2.putText(resized, "CUT", (cell_w - 41, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1, cv2.LINE_AA)
        y0, x0 = r * cell_h, c * cell_w
        grid[y0 : y0 + cell_h, x0 : x0 + cell_w] = resized

    cv2.imwrite(str(out_path), grid)
    return out_path


def slice_grid_image(grid_img: np.ndarray, *, cols: int, rows: int, count: Optional[int] = None) -> List[np.ndarray]:
    """Slice a C x R contact sheet back into ordered individual frames."""
    gh, gw = grid_img.shape[:2]
    cw, ch = gw // cols, gh // rows
    total = count if count is not None else (cols * rows)
    frames: List[np.ndarray] = []
    for idx in range(min(total, cols * rows)):
        r, c = divmod(idx, cols)
        cell = grid_img[r * ch : (r + 1) * ch, c * cw : (c + 1) * cw].copy()
        frames.append(cell)
    return frames


def analyze_frame_sequence(
    frames: Sequence[np.ndarray],
    *,
    dt_s: float,
    sequence_id: str = "seq_01",
    episode: str = "",
    start_time_s: float = 0.0,
    explicit_roi: Optional[Tuple[int, int, int, int]] = None,
    metadata: Optional[Mapping[str, Any]] = None,
    contact_sheet_out: Optional[Path] = None,
) -> Dict[str, Any]:
    """Full quantitative filmmaking analysis of one continuous sampled sequence."""
    if not frames:
        raise ValueError("frames must be non-empty")

    cropped_frames: List[np.ndarray] = []
    crop_box = detect_active_video_roi(frames, explicit_roi=explicit_roi)
    cx, cy, cw, ch = crop_box
    for f in frames:
        cropped_frames.append(f[cy : cy + ch, cx : cx + cw])

    sub_infos = [detect_burned_subtitle_activity(f) for f in cropped_frames]
    speech_flags = [bool(s["speech_active"]) for s in sub_infos]
    speech_ratio = sum(1 for x in speech_flags if x) / len(speech_flags)

    shots_raw, transitions = detect_shot_cuts(cropped_frames, dt_s=dt_s)
    cut_indices = [s["start_frame"] for s in shots_raw if s["start_frame"] > 0]

    enriched_shots: List[Dict[str, Any]] = []
    axis_flips_preserved = 0
    axis_pairs_checked = 0
    cut_on_motion_count = 0

    for idx_s, sh in enumerate(shots_raw):
        a, b = sh["start_frame"], sh["end_frame"]
        sub_frames = cropped_frames[a : b + 1]
        comp, faces = analyze_shot_composition(sub_frames)
        mot = analyze_shot_camera_motion(sub_frames, face_boxes=faces, dt_s=dt_s)
        light = analyze_shot_lighting_color(sub_frames)
        sh_speech = speech_flags[a : b + 1]
        sh_speech_ratio = sum(1 for x in sh_speech if x) / max(1, len(sh_speech))
        is_silent_reaction = (sh_speech_ratio < 0.25) and (speech_ratio >= 0.30)

        # Check if cut entered on active motion inertia (last frame of prev shot or first frame of new shot high energy)
        if idx_s > 0 and mot["subject_motion_energy"] >= 0.042:
            cut_on_motion_count += 1

        if idx_s > 0:
            prev_side = enriched_shots[-1]["composition"]["screen_side"]
            cur_side = comp["screen_side"]
            if prev_side in ("left", "right") and cur_side in ("left", "right"):
                axis_pairs_checked += 1
                if prev_side != cur_side:
                    axis_flips_preserved += 1

        enriched_shots.append(
            {
                **sh,
                "abs_start_s": round(start_time_s + sh["start_s"], 2),
                "abs_end_s": round(start_time_s + sh["end_s"], 2),
                "speech_ratio": round(sh_speech_ratio, 3),
                "is_silent_reaction_or_insert": bool(is_silent_reaction),
                "composition": comp,
                "motion": mot,
                "lighting": light,
            }
        )

    total_dur_s = round(len(cropped_frames) * dt_s, 3)
    durations = [s["duration_s"] for s in enriched_shots]
    asl_s = round(statistics.mean(durations), 3) if durations else total_dur_s
    archetype = classify_scene_archetype(enriched_shots, speech_ratio=speech_ratio, asl_s=asl_s)

    sheet_str = ""
    if contact_sheet_out is not None:
        cols = 5 if len(cropped_frames) >= 17 else 4
        render_contact_sheet(
            cropped_frames,
            contact_sheet_out,
            dt_s=dt_s,
            start_time_s=start_time_s,
            cols=cols,
            cut_frame_indices=cut_indices,
        )
        sheet_str = str(contact_sheet_out)

    move_counts: Dict[str, int] = {}
    scale_counts: Dict[str, int] = {}
    for s in enriched_shots:
        mv = s["motion"]["camera_move"]
        sc = s["composition"]["shot_scale"]
        move_counts[mv] = move_counts.get(mv, 0) + 1
        scale_counts[sc] = scale_counts.get(sc, 0) + 1

    within_scene_luma_std = (
        round(statistics.pstdev(s["lighting"]["luma_median"] for s in enriched_shots), 2)
        if len(enriched_shots) >= 2
        else 0.0
    )

    return {
        "sequence_id": sequence_id,
        "episode": episode,
        "start_time_s": round(start_time_s, 2),
        "sample_dt_s": dt_s,
        "frame_count": len(cropped_frames),
        "window_duration_s": total_dur_s,
        "active_crop_box": list(crop_box),
        "scene_archetype": archetype,
        "shot_count": len(enriched_shots),
        "cut_count": len(cut_indices),
        "asl_s": asl_s,
        "cuts_per_min": round((len(cut_indices) / max(1.0, total_dur_s)) * 60.0, 2),
        "speech_frame_ratio": round(speech_ratio, 3),
        "silent_reaction_shot_ratio": round(
            sum(1 for s in enriched_shots if s["is_silent_reaction_or_insert"]) / max(1, len(enriched_shots)),
            3,
        ),
        "cut_on_motion_ratio": round(cut_on_motion_count / max(1, len(cut_indices)), 3) if cut_indices else 0.0,
        "complementary_eyeline_alternation_ratio": (
            round(axis_flips_preserved / axis_pairs_checked, 3) if axis_pairs_checked > 0 else None
        ),
        "foreground_occlusion_shot_ratio": round(
            sum(1 for s in enriched_shots if s["composition"]["has_foreground_occlusion"]) / max(1, len(enriched_shots)),
            3,
        ),
        "thirds_placement_ratio": round(
            sum(1 for s in enriched_shots if s["composition"]["horizontal_placement"] == "rule_of_thirds")
            / max(1, len(enriched_shots)),
            3,
        ),
        "within_scene_luma_std": within_scene_luma_std,
        "camera_move_counts": move_counts,
        "shot_scale_counts": scale_counts,
        "contact_sheet_path": sheet_str,
        "metadata": dict(metadata or {}),
        "shots": enriched_shots,
        "transitions": transitions,
    }


def aggregate_corpus_reports(reports: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Aggregate multi-episode sequence telemetry into empirical grammar rules by archetype."""
    if not reports:
        return {"sequence_count": 0, "total_shots": 0, "by_archetype": {}, "global": {}}

    all_shots: List[Mapping[str, Any]] = []
    by_arch: Dict[str, List[Mapping[str, Any]]] = {}
    episodes_seen: set[str] = set()

    for rep in reports:
        ep = str(rep.get("episode") or "").strip()
        if ep:
            episodes_seen.add(ep)
        arch = str(rep.get("scene_archetype") or "unknown")
        by_arch.setdefault(arch, []).append(rep)
        for sh in rep.get("shots") or []:
            if isinstance(sh, Mapping):
                all_shots.append(sh)

    def _summarize_group(group_reps: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        g_shots = [sh for r in group_reps for sh in (r.get("shots") or []) if isinstance(sh, Mapping)]
        if not g_shots:
            return {}
        durs = [float(s["duration_s"]) for s in g_shots]
        moves: Dict[str, int] = {}
        scales: Dict[str, int] = {}
        styles: Dict[str, int] = {}
        palettes: Dict[str, int] = {}
        for s in g_shots:
            mv = str(s["motion"]["camera_move"])
            sc = str(s["composition"]["shot_scale"])
            st = str(s["lighting"]["lighting_style"])
            pl = str(s["lighting"]["color_palette"])
            moves[mv] = moves.get(mv, 0) + 1
            scales[sc] = scales.get(sc, 0) + 1
            styles[st] = styles.get(st, 0) + 1
            palettes[pl] = palettes.get(pl, 0) + 1

        n_s = len(g_shots)
        lock_cnt = moves.get("lock_off", 0) + moves.get("single_sample", 0)
        return {
            "sequence_count": len(group_reps),
            "shot_count": n_s,
            "total_duration_s": round(sum(float(r.get("window_duration_s") or 0.0) for r in group_reps), 2),
            "asl_mean_s": round(statistics.mean(durs), 3),
            "asl_median_s": round(statistics.median(durs), 3),
            "cuts_per_min_mean": round(statistics.mean(float(r.get("cuts_per_min") or 0.0) for r in group_reps), 2),
            "speech_ratio_mean": round(statistics.mean(float(r.get("speech_frame_ratio") or 0.0) for r in group_reps), 3),
            "silent_reaction_ratio_mean": round(
                statistics.mean(float(r.get("silent_reaction_shot_ratio") or 0.0) for r in group_reps), 3
            ),
            "lock_off_ratio": round(lock_cnt / n_s, 3),
            "moving_camera_ratio": round(1.0 - (lock_cnt / n_s), 3),
            "foreground_occlusion_ratio": round(
                sum(1 for s in g_shots if s["composition"].get("has_foreground_occlusion")) / n_s, 3
            ),
            "thirds_placement_ratio": round(
                sum(1 for s in g_shots if s["composition"].get("horizontal_placement") == "rule_of_thirds") / n_s, 3
            ),
            "contrast_ratio_mean": round(statistics.mean(float(s["lighting"]["contrast_ratio"]) for s in g_shots), 3),
            "within_scene_luma_std_mean": round(
                statistics.mean(float(r.get("within_scene_luma_std") or 0.0) for r in group_reps), 3
            ),
            "camera_move_distribution": {k: round(v / n_s, 3) for k, v in sorted(moves.items(), key=lambda kv: -kv[1])},
            "shot_scale_distribution": {k: round(v / n_s, 3) for k, v in sorted(scales.items(), key=lambda kv: -kv[1])},
            "lighting_style_distribution": {k: round(v / n_s, 3) for k, v in sorted(styles.items(), key=lambda kv: -kv[1])},
            "color_palette_distribution": {k: round(v / n_s, 3) for k, v in sorted(palettes.items(), key=lambda kv: -kv[1])},
        }

    return {
        "episodes_sampled": sorted(episodes_seen),
        "episode_count": len(episodes_seen),
        "sequence_count": len(reports),
        "total_shots": len(all_shots),
        "global": _summarize_group(reports),
        "by_archetype": {arch: _summarize_group(reps) for arch, reps in sorted(by_arch.items())},
    }


def _cli() -> int:
    ap = argparse.ArgumentParser(description="Analyze live-action film frame sequences or contact sheets.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_seq = sub.add_parser("analyze", help="Analyze a folder of sequential frames or a grid contact sheet")
    p_seq.add_argument("--frames-dir", type=Path, help="Directory of ordered frame images (*.png / *.jpg)")
    p_seq.add_argument("--grid-sheet", type=Path, help="Single C x R grid image captured from video")
    p_seq.add_argument("--grid-cols", type=int, default=4)
    p_seq.add_argument("--grid-rows", type=int, default=4)
    p_seq.add_argument("--grid-count", type=int, default=0)
    p_seq.add_argument("--dt-s", type=float, required=True, help="Sampling interval in seconds between consecutive frames")
    p_seq.add_argument("--sequence-id", type=str, default="seq_01")
    p_seq.add_argument("--episode", type=str, default="")
    p_seq.add_argument("--start-time-s", type=float, default=0.0)
    p_seq.add_argument("--contact-sheet-out", type=Path, default=None)
    p_seq.add_argument("--out-json", type=Path, required=True)

    p_agg = sub.add_parser("aggregate", help="Aggregate multiple sequence JSON reports into a corpus summary")
    p_agg.add_argument("--reports-dir", type=Path, required=True)
    p_agg.add_argument("--out-json", type=Path, required=True)

    args = ap.parse_args()
    if args.cmd == "analyze":
        frames: List[np.ndarray] = []
        if args.grid_sheet is not None:
            grid = cv2.imread(str(args.grid_sheet))
            if grid is None:
                raise SystemExit(f"Could not read grid sheet: {args.grid_sheet}")
            cnt = args.grid_count if args.grid_count > 0 else None
            frames = slice_grid_image(grid, cols=args.grid_cols, rows=args.grid_rows, count=cnt)
        elif args.frames_dir is not None:
            paths = sorted(
                p for p in args.frames_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            )
            for p in paths:
                img = cv2.imread(str(p))
                if img is not None:
                    frames.append(img)
        else:
            raise SystemExit("Pass either --frames-dir or --grid-sheet")

        rep = analyze_frame_sequence(
            frames,
            dt_s=args.dt_s,
            sequence_id=args.sequence_id,
            episode=args.episode,
            start_time_s=args.start_time_s,
            contact_sheet_out=args.contact_sheet_out,
        )
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
        print(
            json.dumps(
                {
                    "sequence_id": rep["sequence_id"],
                    "episode": rep["episode"],
                    "archetype": rep["scene_archetype"],
                    "shots": rep["shot_count"],
                    "asl_s": rep["asl_s"],
                    "speech_ratio": rep["speech_frame_ratio"],
                },
                ensure_ascii=False,
            )
        )
        return 0

    if args.cmd == "aggregate":
        reps: List[Dict[str, Any]] = []
        for p in sorted(args.reports_dir.glob("*.json")):
            if p.resolve() == args.out_json.resolve():
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "shots" in data:
                reps.append(data)
        summary = aggregate_corpus_reports(reps)
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        print(
            json.dumps(
                {
                    "episodes": summary["episode_count"],
                    "sequences": summary["sequence_count"],
                    "total_shots": summary["total_shots"],
                },
                ensure_ascii=False,
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
