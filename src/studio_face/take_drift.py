"""Take drift gate (``world_rules.take_drift_gate_v1``, JSON ``true`` only, default OFF): does the KEPT part of a take still
frame the shot and light the scene the way the keyframe / plan said?

farmer25_s2 S510: a planned night extreme close-up of hands. The keyframe was right; the raw take zoomed out to a daytime-
looking medium by ~4.5 s, ``AUTO_SETTLE_TRIM [0..4.50s]`` cut the matching head, kept the drifted tail and QC passed it
(``camera_drift_px`` 0.0 - that metric only sees motion inside the kept window). This module judges the kept window against
the KEYFRAME / plan instead of against itself:

* ``TAKE_SIZE_DRIFT`` - the clip is sampled every ``STEP_S`` from t=0 (the keyframe is the start frame). Consecutive
  samples are matched with ORB + a RANSAC similarity transform; the chained scale ``s(t)`` is how much the picture has
  zoomed since the start. ``planned_ladder_step + log-interpolated(s)`` is converted into rungs of the EWS..ECU ladder
  (same centres as ``kf_drift`` / ``muse_studio.core.blocking``); the median over the kept window being ``SIZE_STEPS`` (2)
  or more rungs off the plan is the trip. A direct match to the keyframe is NOT used: legitimate takes lose the keyframe
  match (S520, S612) while a chained pair still tracks.
  A pair with fewer than ``MIN_INLIERS`` inliers keeps the previous scale and marks the reference "lost" from then on:
  lost samples are no evidence. The tracked kept samples (3 or more) can still trip; a PASS needs every kept sample
  tracked, otherwise the size is not judged (never a confident PASS on a partly tracked tail). A plan that lets the camera move (``allow_camera_motion`` / a non-static
  ``camera_motion``) is not size-judged either: the size is meant to change.
* ``TAKE_LIGHT_DRIFT`` - the median luma / dark share of the kept frames against the planned time of day
  (``kf_drift.light_verdict``, same constants) AND at least ``LIGHT_MIN_SHIFT`` luma levels away from the keyframe, so a
  scene that is as bright as its own keyframe never trips on the plan alone.

Origin (``ORIGIN_MODEL`` / ``ORIGIN_PIPELINE``): the drift itself is the generator breaking the instruction (MODEL). When
the trim had dropped a head of at least ``TRIM_MIN_HEAD_S`` and QC would still have kept the drifted tail, the trim / pass
is OUR miss: ``pipeline`` lists ``AUTO_SETTLE_TRIM_KEPT_DRIFT`` with origin PIPELINE (the verdict is REJECT either way: a
trim must never drop a head that matches the keyframe and keep a tail that does not).

Neutral module (no film_pipeline / muse_studio imports). Pure core (`chain_scales`, `judge`) works on injected samples /
frames so tests need no video; cv2 / numpy are imported lazily and an unreadable clip is simply not judged.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import kf_drift

FLAG = kf_drift.FLAG
SIZE_CODE = "TAKE_SIZE_DRIFT"
LIGHT_CODE = "TAKE_LIGHT_DRIFT"
CODES = (SIZE_CODE, LIGHT_CODE)
TRIM_CODE = "AUTO_SETTLE_TRIM_KEPT_DRIFT"
ORIGIN_MODEL = kf_drift.ORIGIN_MODEL
ORIGIN_PIPELINE = kf_drift.ORIGIN_PIPELINE
ORIGINS = {SIZE_CODE: ORIGIN_MODEL, LIGHT_CODE: ORIGIN_MODEL, TRIM_CODE: ORIGIN_PIPELINE}
ANALYSIS_VERSION = "2026-11-27.3"   # the per-shot ``take_drift_gate`` value = part of the QC cache key: bump on any judging change

STEP_S = 0.5               # sampling step
FRAME_W, FRAME_H = 640, 360  # ORB runs on frames resized to this
ORB_FEATURES = 1500
MIN_INLIERS = 15           # a pair with fewer RANSAC inliers has no scale (reference lost from there)
SIZE_STEPS = 2.0           # |median rungs off the plan| at or above this trips (same bar as the keyframe gate)
MIN_KEPT_SAMPLES = 3       # fewer kept samples: not judged
LIGHT_MIN_SHIFT = 25.0     # kept p50 must also differ from the keyframe's p50 by at least this (0-255 luma)
TRIM_MIN_HEAD_S = 0.5      # a trimmed head at least this long makes a kept drifted tail the trim's miss (PIPELINE)
SCALE_CLAMP = (0.02, 50.0)

PARAMS = {"step_s": STEP_S, "min_inliers": MIN_INLIERS, "size_steps": SIZE_STEPS,
          "light_min_shift": LIGHT_MIN_SHIFT, "trim_min_head_s": TRIM_MIN_HEAD_S,
          "night_plan_daylit_p50": kf_drift.NIGHT_PLAN_DAYLIT_P50, "day_plan_dark_p50": kf_drift.DAY_PLAN_DARK_P50,
          "version": ANALYSIS_VERSION}

Frames = Iterable[Tuple[float, Any]]   # (t seconds, BGR uint8 ndarray)
PairFn = Callable[[Any, Any], Tuple[Optional[float], int]]


def enabled(shot_spec: Any) -> bool:
    """The per-shot spec key ``take_drift_gate`` (the analysis version, injected by the CLI from the bible flag so that it is
    part of the QC cache key) is set. Absent = flag OFF = the engine does nothing."""
    return isinstance(shot_spec, Mapping) and bool(shot_spec.get("take_drift_gate"))


# ---- measuring --------------------------------------------------------------------------------------------------------
def _features(im: Any) -> Any:
    import cv2
    g = cv2.cvtColor(cv2.resize(im, (FRAME_W, FRAME_H), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return cv2.ORB_create(ORB_FEATURES).detectAndCompute(g, None)


def orb_pair(f0: Any, f1: Any) -> Tuple[Optional[float], int]:
    """(similarity scale, RANSAC inliers) between two ``_features`` results; (None, 0) when they cannot be matched."""
    import cv2
    import numpy as np
    (k0, d0), (k1, d1) = f0, f1
    if d0 is None or d1 is None or len(k0) < 10 or len(k1) < 10:
        return None, 0
    m = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d0, d1)
    if len(m) < 8:
        return None, 0
    a = np.float32([k0[x.queryIdx].pt for x in m])
    b = np.float32([k1[x.trainIdx].pt for x in m])
    mat, mask = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=3)
    if mat is None:
        return None, 0
    return float(math.hypot(mat[0, 0], mat[1, 0])), int(mask.sum())


def luma_stats(frame: Any) -> Dict[str, float]:
    """``p50`` luma (0-255) and ``dark`` share (< ``kf_drift.DARK_LUMA``) of a 160 px thumbnail of a BGR frame."""
    import cv2
    import numpy as np
    h, w = frame.shape[:2]
    k = kf_drift.THUMB / float(max(h, w))
    a = cv2.resize(frame, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA).astype(np.float32)
    y = 0.114 * a[..., 0] + 0.587 * a[..., 1] + 0.299 * a[..., 2]
    return {"p50": round(float(np.percentile(y, 50)), 1), "dark": round(float((y < kf_drift.DARK_LUMA).mean()), 3)}


def chain_scales(frames: Frames, pair_fn: PairFn = orb_pair, feat_fn: Callable[[Any], Any] = _features,
                 stats_fn: Callable[[Any], Dict[str, float]] = luma_stats) -> List[Dict[str, Any]]:
    """One sample per frame: ``{"t", "scale", "inliers", "broken", "lost", "p50", "dark"}``. ``scale`` is the chained zoom since
    the first frame (1.0 = same size); a pair that cannot be tracked keeps the previous scale and is ``broken``, and every
    sample from then on is ``lost`` (the reference frame is no longer linked: its scale is not evidence)."""
    out: List[Dict[str, Any]] = []
    prev: Any = None
    cum = 1.0
    lost = False   # sticky: after one untrackable pair the link to the first frame is gone, later scales mean nothing
    for t, im in frames:
        ft = feat_fn(im)
        broken, inl = False, 0
        if prev is not None:
            s, inl = pair_fn(prev, ft)
            if s is not None and inl >= MIN_INLIERS and s > 0:
                cum *= s
            else:
                broken = True
                lost = True
        prev = ft
        out.append({"t": round(float(t), 3), "scale": cum, "inliers": int(inl), "broken": broken, "lost": lost,
                    **stats_fn(im)})
    return out


def read_frames(clip: Path, step_s: float = STEP_S) -> Iterable[Tuple[float, Any]]:
    """Frames of ``clip`` every ``step_s`` seconds from t=0 (cv2 seek); nothing when the file cannot be opened."""
    import cv2
    cap = cv2.VideoCapture(str(clip))
    try:
        if not cap.isOpened():
            return
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        dur = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps
        t = 0.0
        while t < dur - 0.05:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, f = cap.read()
            if not ok:
                break
            yield t, f
            t += step_s
    finally:
        cap.release()


def analyse_clip(clip: Path, step_s: float = STEP_S) -> Optional[List[Dict[str, Any]]]:
    """The samples of a clip, or None when it cannot be read / cv2 is missing (= not judged, never a crash)."""
    try:
        samples = chain_scales(read_frames(Path(clip), step_s))
    except Exception:  # noqa: BLE001 - codec / cv2 problems must not break QC
        return None
    return samples or None


# ---- judging ----------------------------------------------------------------------------------------------------------
def _centre(step: float) -> float:
    """Face-height ratio at a (fractional) ladder step: log interpolation of ``kf_drift.SIZE_HR_CENTRES``."""
    c = kf_drift.SIZE_HR_CENTRES
    i = max(0, min(len(c) - 2, int(math.floor(step))))
    f = step - i
    return math.exp(math.log(c[i]) + f * (math.log(c[i + 1]) - math.log(c[i])))


def planned_rung(shot: Mapping[str, Any]) -> Optional[float]:
    """The ladder step the shot plans (``kf_drift.planned_step``; a hands / detail frame without a ladder size = ECU)."""
    p = kf_drift.planned_step(shot.get("framing"))
    if p is None and kf_drift.is_detail_shot(shot) and kf_drift.size_class(shot.get("framing")) in ("INSERT", "UNKNOWN"):
        p = float(kf_drift.SIZE_LADDER.index("ECU"))
    return p


def steps_off_plan(planned: float, scale: float) -> float:
    s = min(max(float(scale), SCALE_CLAMP[0]), SCALE_CLAMP[1])
    return kf_drift.measured_step(_centre(planned) * s) - planned


def _median(xs: Sequence[float]) -> float:
    v = sorted(xs)
    n = len(v)
    return v[n // 2] if n % 2 else 0.5 * (v[n // 2 - 1] + v[n // 2])


def _window(samples: Sequence[Mapping[str, Any]], window: Optional[Tuple[float, float]]) -> List[Mapping[str, Any]]:
    """The samples of the kept window ``[trim_in, trim_out)`` (the QC window is half-open); empty when none lies inside."""
    if not window:
        return list(samples)
    a, b = window
    return [s for s in samples if a - 1e-6 <= s["t"] < b - 1e-6]


def camera_move_planned(shot: Mapping[str, Any]) -> bool:
    """The plan lets the camera move (push-in / pull-out / dolly): the size at the end is meant to differ from the keyframe."""
    if shot.get("allow_camera_motion") is True:
        return True
    mv = str(shot.get("camera_motion") or "").strip().lower()
    return mv not in ("", "static", "locked", "locked-off", "none", "fixed")


LOST_REASON = "reference lost before or inside the kept window"


def _size(shot: Mapping[str, Any], samples: Sequence[Mapping[str, Any]], window: Optional[Tuple[float, float]]
          ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """``(item, None)`` when the size is judged, ``(None, why)`` when it is not. A trip needs only the tracked kept samples
    (they are evidence on their own); a PASS needs every kept sample tracked: drift could hide in the lost part."""
    planned = planned_rung(shot)
    if planned is None:
        return None, "unknown framing"
    if camera_move_planned(shot):
        return None, "camera move planned"
    window_samples = _window(samples, window)
    if len(window_samples) < MIN_KEPT_SAMPLES:
        return None, "too few kept samples"
    kept = [s for s in window_samples if not s.get("lost")]
    if len(kept) < MIN_KEPT_SAMPLES:
        return None, LOST_REASON
    med = _median([steps_off_plan(planned, s["scale"]) for s in kept])
    row = {"planned": str(shot.get("framing") or ""), "planned_step": planned, "steps": round(med, 2),
           "scale_kept": round(_median([s["scale"] for s in kept]), 3), "samples": len(kept),
           "direction": "tighter" if med > 0 else "wider"}
    if abs(med) >= SIZE_STEPS:
        return {"status": "FAIL", "reasons": [SIZE_CODE], "origin": ORIGINS[SIZE_CODE], **row}, None
    if len(kept) < len(window_samples):
        return None, LOST_REASON
    return {"status": "PASS", "reasons": [], **row}, None


def size_item(shot: Mapping[str, Any], samples: Sequence[Mapping[str, Any]], window: Optional[Tuple[float, float]]
              ) -> Optional[Dict[str, Any]]:
    """``{"status", "steps", ...}`` for the kept window, or None when it is not judged (see ``size_skip_reason``)."""
    return _size(shot, samples, window)[0]


def size_skip_reason(shot: Mapping[str, Any], samples: Sequence[Mapping[str, Any]],
                     window: Optional[Tuple[float, float]]) -> Optional[str]:
    """Why the size of the kept window is not judged; None when it is."""
    return _size(shot, samples, window)[1]


def light_item(shot: Mapping[str, Any], samples: Sequence[Mapping[str, Any]], window: Optional[Tuple[float, float]],
               kf_stats: Optional[Mapping[str, float]]) -> Optional[Dict[str, Any]]:
    planned = kf_drift.planned_tod(shot)
    kept = _window(samples, window)
    if planned is None or not kf_stats or len(kept) < MIN_KEPT_SAMPLES:
        return None
    st = {"p50": round(_median([s["p50"] for s in kept]), 1), "dark": round(_median([s["dark"] for s in kept]), 3)}
    shift = round(st["p50"] - float(kf_stats["p50"]), 1)
    row = {"planned": planned, **st, "kf_p50": float(kf_stats["p50"]), "shift": shift}
    v = kf_drift.light_verdict(planned, st)
    if v in ("daylit", "dark") and abs(shift) >= LIGHT_MIN_SHIFT:
        return {"status": "FAIL", "reasons": [LIGHT_CODE], "origin": ORIGINS[LIGHT_CODE],
                "drawn": "day" if v == "daylit" else "night", **row}
    return {"status": "PASS", "reasons": [], **row}


def judge(shot: Mapping[str, Any], samples: Optional[Sequence[Mapping[str, Any]]], window: Optional[Tuple[float, float]],
          kf_stats: Optional[Mapping[str, float]]) -> Dict[str, Any]:
    """The take-drift verdict of one clip: ``status`` PASS / FAIL / NOT_JUDGED, ``reasons`` (TAKE_* codes), ``items``,
    ``origin`` per code and ``pipeline`` (our own misses, e.g. the trim that kept the drifted tail)."""
    base = {"version": ANALYSIS_VERSION, "window": list(window) if window else None}
    if not samples:
        return {**base, "status": "NOT_JUDGED", "reasons": [], "items": {}, "origin": {}, "pipeline": []}
    items: Dict[str, Any] = {}
    reasons: List[str] = []
    for key, item in (("size", size_item(shot, samples, window)), ("light", light_item(shot, samples, window, kf_stats))):
        if item is None:
            continue
        items[key] = item
        reasons += [r for r in item["reasons"] if r not in reasons]
    pipeline: List[Dict[str, Any]] = []
    head = float(window[0]) if window else 0.0
    if reasons and head >= TRIM_MIN_HEAD_S:
        pipeline.append({"code": TRIM_CODE, "origin": ORIGINS[TRIM_CODE], "trim_in_s": round(head, 2),
                         "detail": "the trim dropped the head and kept a tail that no longer matches the plan"})
    status = "FAIL" if reasons else ("PASS" if items else "NOT_JUDGED")
    skipped = size_skip_reason(shot, samples, window)
    return {**base, "status": status, "reasons": reasons, "items": items,
            **({"size_not_judged": skipped} if skipped else {}),
            "origin": {c: ORIGINS[c] for c in reasons}, "pipeline": pipeline}


def defect_text(result: Mapping[str, Any]) -> List[str]:
    """One short line per tripped code (``<CODE>: origin=<MODEL|PIPELINE>; ...``); the QC engine adds ``DEFECT_``."""
    items = result.get("items") or {}
    out: List[str] = []
    size = items.get("size") or {}
    if SIZE_CODE in (size.get("reasons") or []):
        out.append(f"{SIZE_CODE}: origin={ORIGINS[SIZE_CODE]}; kept window is {abs(size['steps']):.1f} rungs {size['direction']} "
                   f"than the planned {size['planned'] or 'framing'} (zoom x{size['scale_kept']} since the first frame)")
    light = items.get("light") or {}
    if LIGHT_CODE in (light.get("reasons") or []):
        out.append(f"{LIGHT_CODE}: origin={ORIGINS[LIGHT_CODE]}; planned {light['planned']}, kept frames look {light['drawn']} "
                   f"(p50 {light['p50']} vs keyframe {light['kf_p50']})")
    return out


def pipeline_text(result: Mapping[str, Any]) -> List[str]:
    """Our own misses (``result["pipeline"]``) as warning lines: ``<CODE> origin=PIPELINE: ...``."""
    return [f"{p['code']} origin={p['origin']}: trim_in {p['trim_in_s']}s - {p['detail']}" for p in result.get("pipeline") or []]


def correction_text(result: Mapping[str, Any]) -> List[str]:
    """English sentences for the next send's prompt: hold the framing / light for the whole clip."""
    items = result.get("items") or {}
    parts: List[str] = []
    size = items.get("size") or {}
    if SIZE_CODE in (size.get("reasons") or []):
        parts.append(f"Keep the camera locked on the planned {size.get('planned') or 'framing'} for the whole clip: no "
                     f"zoom, no pull-back or push-in, the subject stays the same size in frame from the first to the last frame.")
    light = items.get("light") or {}
    if LIGHT_CODE in (light.get("reasons") or []):
        parts.append("Keep the lighting exactly as in the first frame for the whole clip: " +
                     ("night, dark ambient light, only the practical sources lit." if light.get("planned") == "night"
                      else "daylight, bright ambient light."))
    return parts
