"""Wardrobe drift of a take: does the character's clothing colour change inside the clip?

Neutral module (no film_pipeline / muse_studio imports). The torso region below the largest tracked face is sampled
every ``STEP_S`` seconds; its median CIE-Lab colour is compared with the colour the track started with. A CHROMA
change (a/b distance, lightness ignored) of at least ``DRIFT_AB`` for ``RUN_S`` seconds, inside the kept window, is
``WARDROBE_DRIFT_REVIEW`` (shirt changing mid-clip, shirt coming off). Clothing colour is a coarse signal: it ignores
texture (a same-colour garment swap passes) and a pose change can move arms/background into the region, so the result is
a REVIEW flag for the agent's eyes, never a rejection (calibration: S08 f540d3 vs the rest of p1_farmer_v2 + farmer25).

Pure core (`track_samples`, `judge`) works on injected ``frames_fn`` / ``faces_fn`` so tests need no models.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable

FLAG_CODE = "WARDROBE_DRIFT_REVIEW"
ANALYSIS_VERSION = "2026-11-25.1"   # part of the QC cache key via QC_ENGINE_VERSION: bump on any judging change

STEP_S = 0.5            # sampling step (same grid as the face gate)
FACE_MIN_SCORE = 0.7    # YuNet score
FACE_MIN_HEIGHT = 0.08  # faces smaller than this share of the frame height give a torso region too small to read
DRIFT_AB = 10.0         # chroma (a,b) distance between a sample's torso colour and the track baseline that counts as a change
RUN_S = 1.0             # ... for at least this long (consecutive samples)
BASELINE_N = 2          # the first N samples of a track define its baseline (median)
MIN_VISIBLE = 0.5       # share of the torso region that must lie inside the frame
CONT_DIST = 1.5         # a face continues a track when it moved less than this x the larger face height ...
CONT_H_RATIO = 0.5      # ... and its height is at least this share of the larger one
POSE_MOVE = 0.4        # a sample whose face moved more than this x face height from the baseline is a pose change, not clothing
POSE_H_RATIO = 0.75     # ... or whose face height fell below this share of the baseline's (leaning, turning, walking away)
MAX_MISS = 2            # consecutive samples a track may lose its face before it is closed

PARAMS = {"step_s": STEP_S, "drift_ab": DRIFT_AB, "run_s": RUN_S, "baseline_n": BASELINE_N,
          "face_min_height": FACE_MIN_HEIGHT, "pose_move": POSE_MOVE, "pose_h_ratio": POSE_H_RATIO, "version": ANALYSIS_VERSION}

Lab = tuple[float, float, float]


def chroma_distance(a: Lab, b: Lab) -> float:
    """Distance in the a/b plane: a shirt turning skin-coloured moves it, a lighting change (lightness) does not."""
    return math.hypot(a[1] - b[1], a[2] - b[2])


def torso_box(face: dict[str, Any], frame_h: int, frame_w: int) -> tuple[int, int, int, int] | None:
    """(x0, y0, x1, y1) of the torso region under a face ``{"box": (cx, cy, h)}`` or None when mostly outside the frame."""
    cx, cy, h = face["box"]
    x0, x1 = cx - 0.9 * h, cx + 0.9 * h
    y0, y1 = cy + 0.75 * h, cy + 1.75 * h            # chin is at cy + 0.5 h
    full = max(1.0, (x1 - x0) * (y1 - y0))
    cx0, cx1, cy0, cy1 = max(0.0, x0), min(float(frame_w), x1), max(0.0, y0), min(float(frame_h), y1)
    if cx1 - cx0 < 4 or cy1 - cy0 < 4 or (cx1 - cx0) * (cy1 - cy0) / full < MIN_VISIBLE:
        return None
    return int(cx0), int(cy0), int(cx1), int(cy1)


def torso_lab(frame: Any, face: dict[str, Any]) -> Lab | None:
    """Median Lab colour (cv2 8-bit Lab rescaled to L 0..100, a/b centred) of the torso region under ``face``."""
    import cv2
    import numpy as np
    box = torso_box(face, frame.shape[0], frame.shape[1])
    if box is None:
        return None
    x0, y0, x1, y1 = box
    patch = frame[y0:y1, x0:x1]
    lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    med = np.median(lab, axis=0)
    return (float(med[0]) * 100.0 / 255.0, float(med[1]) - 128.0, float(med[2]) - 128.0)


def _continues(prev: tuple[float, float, float] | None, box: tuple[float, float, float]) -> bool:
    if prev is None:
        return False
    big, small = max(prev[2], box[2]), min(prev[2], box[2])
    return big > 0 and small >= CONT_H_RATIO * big and math.hypot(box[0] - prev[0], box[1] - prev[1]) <= CONT_DIST * big


def real_faces(frame: Any) -> list[dict[str, Any]]:
    from studio_face.backend import detect_faces
    return [{"hr": b.height_ratio, "score": b.score, "box": (b.x + b.w / 2, b.y + b.h / 2, b.h)}
            for b in detect_faces(frame, min_score=FACE_MIN_SCORE)]


def track_samples(frames: list[tuple[float, Any]], faces_fn: Callable[[Any], list[dict[str, Any]]] | None = None,
                  lab_fn: Callable[[Any, dict[str, Any]], Lab | None] | None = None) -> list[dict[str, Any]]:
    """Follow the largest face (spatially continuous) through ``frames`` and sample its torso colour.

    Returns ``[{"t", "track", "lab"}]``; a new track id starts when the largest face no longer continues the previous
    one (cut, another person), so colours of different people are never compared."""
    detect = faces_fn or real_faces
    lab_of = lab_fn or torso_lab
    out: list[dict[str, Any]] = []
    track, prev_box, miss = 0, None, 0
    for t, frame in frames:
        cands = [f for f in detect(frame) if float(f.get("score", 1.0)) >= FACE_MIN_SCORE and float(f.get("hr", 1.0)) >= FACE_MIN_HEIGHT]
        face = None
        if cands:
            near = [f for f in cands if _continues(prev_box, f["box"])]
            face = max(near or cands, key=lambda f: f["box"][2])
            if prev_box is not None and not near:
                track += 1                      # a different face took over
            prev_box, miss = face["box"], 0
        else:
            miss += 1
            if miss > MAX_MISS and prev_box is not None:
                track += 1
                prev_box = None
            continue
        lab = lab_of(frame, face)
        if lab is not None:
            out.append({"t": round(float(t), 3), "track": track, "lab": [round(v, 2) for v in lab],
                        "box": [round(float(v), 1) for v in face["box"]]})
    return out


def analyse_clip(clip: Path, kf_frame: Any | None = None, *, step_s: float = STEP_S,
                 frames_fn: Callable[..., list] | None = None,
                 faces_fn: Callable[[Any], list[dict[str, Any]]] | None = None,
                 lab_fn: Callable[[Any, dict[str, Any]], Lab | None] | None = None) -> dict[str, Any]:
    """Torso-colour samples of ``clip`` (+ the keyframe's, when a keyframe image is given)."""
    from studio_face import face_identity as _fid
    frames = (frames_fn or _fid.real_frames)(clip, step_s)
    samples = track_samples(frames, faces_fn, lab_fn)
    kf_lab = None
    if kf_frame is not None:
        kf = track_samples([(0.0, kf_frame)], faces_fn, lab_fn)
        kf_lab = kf[0]["lab"] if kf else None
    return {"params": PARAMS, "samples": samples, "keyframe_lab": kf_lab, "frames": len(frames)}


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    return s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2


def _median_box(rows: list[dict[str, Any]]) -> tuple[float, float, float] | None:
    boxes = [r["box"] for r in rows if r.get("box")]
    return tuple(_median([b[i] for b in boxes]) for i in range(3)) if boxes else None   # type: ignore[return-value]


def _pose_changed(box: Any, base: tuple[float, float, float] | None) -> bool:
    """True when the face moved/shrank so much against the baseline that the torso region shows arms, skin or
    background instead of the same garment (S524 leaning, S418 turning); such samples cannot vouch for clothing."""
    if not box or base is None or base[2] <= 0:
        return False
    return (math.hypot(box[0] - base[0], box[1] - base[1]) > POSE_MOVE * base[2]
            or box[2] < POSE_H_RATIO * base[2])


def judge(analysis: dict[str, Any], *, from_s: float = 0.0, to_s: float | None = None, step_s: float = STEP_S) -> dict[str, Any]:
    """Judge samples inside ``[from_s, to_s)``; a pure function of the stored analysis so it re-judges after a trim.

    ``status``: PASS | REVIEW | NOT_RUN (no face/torso samples in the window). On REVIEW ``drift_start_s`` is the first
    sample of the run that left the baseline and ``last_clean_s`` the sample before it."""
    to_s = float("inf") if to_s is None else float(to_s)
    kept = [s for s in analysis.get("samples", []) if from_s <= s["t"] < to_s]
    if not kept:
        return {"status": "NOT_RUN", "reason": "no torso samples in the kept window"}
    by_track: dict[int, list[dict[str, Any]]] = {}
    for s in kept:
        by_track.setdefault(int(s["track"]), []).append(s)
    need = max(2, int(round(RUN_S / step_s)))
    worst: dict[str, Any] | None = None
    max_ab = 0.0
    for tid, rows in by_track.items():
        rows.sort(key=lambda r: r["t"])
        if len(rows) < BASELINE_N + 1:
            continue
        base = tuple(_median([r["lab"][i] for r in rows[:BASELINE_N]]) for i in range(3))
        base_box = _median_box(rows[:BASELINE_N])
        dist = [0.0 if _pose_changed(r.get("box"), base_box) else chroma_distance(tuple(r["lab"]), base)  # type: ignore[arg-type]
                for r in rows]
        max_ab = max(max_ab, max(dist[BASELINE_N:], default=0.0))
        for i in range(BASELINE_N, len(rows) - need + 1):
            if all(d >= DRIFT_AB for d in dist[i:i + need]):
                cand = {"track": tid, "drift_start_s": rows[i]["t"], "max_ab": round(max(dist[i:]), 1),
                        "last_clean_s": rows[i - 1]["t"]}
                if worst is None or cand["drift_start_s"] < worst["drift_start_s"]:
                    worst = cand
                break
    kf_ab = None
    kf = analysis.get("keyframe_lab")
    first = next(iter(sorted(kept, key=lambda r: r["t"])), None)
    if kf and first:
        kf_ab = round(chroma_distance(tuple(first["lab"]), tuple(kf)), 1)    # type: ignore[arg-type]
    res: dict[str, Any] = {"status": "PASS", "max_ab": round(max_ab, 1), "keyframe_ab": kf_ab, "samples": len(kept)}
    if worst is not None:
        res.update(status="REVIEW", **worst)
        res["reason"] = (f"torso colour shifts by {worst['max_ab']} (a/b) from t={worst['drift_start_s']}s "
                         f"(threshold {DRIFT_AB}, run {RUN_S}s)")
    return res


def flag_message(res: dict[str, Any]) -> str:
    return f"{FLAG_CODE}: clothing colour may change inside the take ({res.get('reason')}); check the frames."
