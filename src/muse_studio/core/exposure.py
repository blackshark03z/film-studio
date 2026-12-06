"""Exposure helpers (lesson L68, "film too dark"): day/night key, exposure floor lift, EXPOSURE_LOW check.

All luma numbers in this module are LIMITED-range Y code values (16..235) so they match what ffmpeg
``signalstats`` reports and what the Owner-facing investigation (`luma_stages.py`) measures. Full-range
(0..255 RGB-derived) values are converted with `full_to_limited`.

Pure helpers only: nothing here touches project state, a provider or a browser.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Mean-Y targets the grade lifts a clip to when it would otherwise land below them.
EXPOSURE_FLOOR_NIGHT_Y = 75.0
EXPOSURE_FLOOR_DAY_Y = 95.0
# A clip or master whose mean Y is below this gets an EXPOSURE_LOW warning.
EXPOSURE_LOW_Y = 60.0
# Keyframe still whose mean Y (same measure, limited range) is below this gets KF_EXPOSURE_LOW: calibrated read-only on
# 311 keyframe/take pairs (farmer25 + p1_farmer_v2): take_Y = 0.94 * kf_Y + 0.12 (r = 0.979), so a still at 63.7 gives
# takes at EXPOSURE_LOW_Y; 64 catches ~96 % of the takes that land below 60 at ~92 % precision.
KF_EXPOSURE_LOW_Y = 64.0
# Upper bound of the mid-tone gamma lift (beyond this the picture goes grey/noisy instead of brighter).
EXPOSURE_MAX_GAMMA = 2.2
# Blacks below this normalised level are left (almost) untouched by the lift.
EXPOSURE_BLACK_PROTECT = 0.20

NIGHT_MOOD_KEYWORDS: Tuple[str, ...] = ("night", "dusk", "dim", "dark", "evening", "twilight", "moonlit")

DAY_MOOD_KEYWORDS: Tuple[str, ...] = ("day", "daytime", "noon", "midday", "morning", "sunny", "overcast", "afternoon")
_NIGHT_MOOD_RE = re.compile(r"\b(?:" + "|".join(NIGHT_MOOD_KEYWORDS) + r")\b")
_DAY_MOOD_RE = re.compile(r"\b(?:" + "|".join(DAY_MOOD_KEYWORDS) + r")\b")

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def is_night_mood(mood: Optional[str]) -> Optional[bool]:
    """True for a night/dim lighting mood, False for day, None when the mood is missing."""
    text = (mood or "").strip().lower()
    if not text:
        return None
    # Whole words only; an explicit day word wins ("dark clouds, overcast day" is a day shot).
    if _DAY_MOOD_RE.search(text):
        return False
    return bool(_NIGHT_MOOD_RE.search(text))


def exposure_floor_y(mood: Optional[str]) -> float:
    """Mean-Y floor for a shot's lighting mood. Missing mood -> the (safer) night floor."""
    return EXPOSURE_FLOOR_DAY_Y if is_night_mood(mood) is False else EXPOSURE_FLOOR_NIGHT_Y


def scene_color_key(shot: Dict[str, Any]) -> Tuple[str, ...]:
    """Key of the colour-match median: (chapter, location, 'night'|'day'); old 2-part key when the mood is missing."""
    base = (str(shot.get("chapter_id") or "CH01"), str(shot.get("location") or "LOC"))
    night = is_night_mood(shot.get("lighting_mood"))
    if night is None:
        return base
    return base + ("night" if night else "day",)


def full_to_limited(y_full: float) -> float:
    """0..255 full-range luma -> limited-range code value."""
    return 16.0 + float(y_full) * 219.0 / 255.0


def limited_to_full(y_lim: float) -> float:
    return (float(y_lim) - 16.0) * 255.0 / 219.0


# ---------- mid-tone lift curve ----------

def _smoothstep(x: float, edge: float) -> float:
    t = max(0.0, min(1.0, x / edge))
    return t * t * (3.0 - 2.0 * t)


def lift_curve(x: float, gamma: float) -> float:
    """Gamma lift on normalised 0..1 luma with the blacks protected (identity near 0) and 1 fixed at 1."""
    x = max(0.0, min(1.0, x))
    if gamma <= 1.0:
        return x
    s = _smoothstep(x, EXPOSURE_BLACK_PROTECT)
    return x + (x ** (1.0 / gamma) - x) * s


def solve_lift_gamma(mean_norm: float, target_norm: float) -> float:
    """Gamma (1..EXPOSURE_MAX_GAMMA) whose curve maps `mean_norm` to `target_norm`; 1.0 when already there."""
    mean_norm = max(1e-3, min(1.0, mean_norm))
    if target_norm <= mean_norm:
        return 1.0
    lo, hi = 1.0, EXPOSURE_MAX_GAMMA
    if lift_curve(mean_norm, hi) < target_norm:
        return hi
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if lift_curve(mean_norm, mid) < target_norm:
            lo = mid
        else:
            hi = mid
    return round(hi, 4)


_CURVE_XS: Sequence[float] = (0.0, 0.02, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


def lift_curves_filter(gamma: float) -> str:
    """ffmpeg `curves` filter applying the mid-tone lift (empty string for gamma <= 1)."""
    if gamma <= 1.0005:
        return ""
    pts = " ".join(f"{x:.3f}/{lift_curve(x, gamma):.4f}" for x in _CURVE_XS)
    return f"curves=all='{pts}'"


def predict_post_match_mean_full(y_clip_full: float, brightness_shift: float) -> float:
    """Mean full-range Y after the colour-match `eq=brightness` shift (shift in 0..1 units)."""
    return max(0.0, min(255.0, y_clip_full + brightness_shift * 255.0))


# ---------- measurement ----------

_MEAN_LUMA_CACHE: Dict[Tuple[str, int, int, str, float], float] = {}
_MEAN_LUMA_CACHE_MAX = 1024


def _file_head_tail_sig(path: Path, size: int) -> str:
    h = hashlib.blake2b(digest_size=8)
    with path.open("rb") as fh:
        h.update(fh.read(4096))
        if size > 4096:
            fh.seek(max(0, size - 4096))
            h.update(fh.read(4096))
    return h.hexdigest()


def _luma_from_ffmpeg(
    path: Path,
    ss: Optional[float],
    t: Optional[float],
    fps: int = 4,
    *,
    fast: bool = False,
) -> Optional[float]:
    cmd = ["ffmpeg", "-v", "error"]
    if fast:
        cmd += ["-threads", "2"]
    if ss is not None and t is not None:
        cmd += ["-ss", f"{ss:.3f}", "-t", f"{t:.3f}"]
    cmd += ["-i", str(path)]
    if fast:
        cmd += ["-an"]
    cmd += ["-vf", f"fps={fps},signalstats,metadata=mode=print:file=-", "-f", "null", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    vals = [float(v) for v in re.findall(r"signalstats\.YAVG=([\d.]+)", out)]
    return sum(vals) / len(vals) if vals else None


def _probe_duration(path: Path) -> float:
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        return float(res.stdout.strip() or 0.0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def mean_luma_limited(
    path: Path | str,
    edge_skip_s: float = 0.5,
    known_dur: Optional[float] = None,
    fast: bool = False,
) -> Optional[float]:
    """Mean limited-range Y of an image (PIL) or a video (ffmpeg signalstats @4 fps, fades at the ends skipped).

    Reusable by the keyframe review. Returns None when the media cannot be read.
    When ``fast=True`` (``assemble_fast_v1``), skips ``ffprobe`` when ``known_dur`` is positive, runs ffmpeg with
    ``-threads 2 -an``, and memoizes results by file stat + head/tail signature; ``fast=False`` preserves exact
    legacy subprocess calls for golden equivalence.
    """
    p = Path(path)
    if not p.exists():
        return None
    cache_key: Optional[Tuple[str, int, int, str, float]] = None
    is_img = p.suffix.lower() in _IMAGE_SUFFIXES
    if is_img or fast:
        try:
            st = p.stat()
            cache_key = (
                str(p.resolve()),
                int(st.st_size),
                int(st.st_mtime_ns),
                _file_head_tail_sig(p, int(st.st_size)),
                round(float(edge_skip_s), 3),
            )
            if cache_key in _MEAN_LUMA_CACHE:
                return _MEAN_LUMA_CACHE[cache_key]
        except OSError:
            cache_key = None
    if is_img:
        try:
            from PIL import Image

            with Image.open(p) as im:
                hist = im.convert("L").histogram()
        except Exception:
            return None
        n = sum(hist)
        if not n:
            return None
        res_val = round(full_to_limited(sum(i * c for i, c in enumerate(hist)) / n), 1)
        if cache_key is not None:
            if len(_MEAN_LUMA_CACHE) >= _MEAN_LUMA_CACHE_MAX:
                _MEAN_LUMA_CACHE.clear()
            _MEAN_LUMA_CACHE[cache_key] = res_val
        return res_val
    dur = float(known_dur) if (fast and known_dur is not None and float(known_dur) > 0.0) else _probe_duration(p)
    if dur > 2 * edge_skip_s + 0.8:
        y = _luma_from_ffmpeg(p, edge_skip_s, dur - 2 * edge_skip_s, fast=fast)
    else:
        y = _luma_from_ffmpeg(p, None, None, fast=fast)
    if y is None:
        return None
    res_v = round(y, 1)
    if cache_key is not None:
        if len(_MEAN_LUMA_CACHE) >= _MEAN_LUMA_CACHE_MAX:
            _MEAN_LUMA_CACHE.clear()
        _MEAN_LUMA_CACHE[cache_key] = res_v
    return res_v


def exposure_warning(
    mean_y: Optional[float],
    scope: str,
    ident: str,
    threshold: float = EXPOSURE_LOW_Y,
    code: str = "EXPOSURE_LOW",
) -> Optional[Dict[str, Any]]:
    """EXPOSURE_LOW warning dict when `mean_y` (limited range) is below `threshold`, else None."""
    if mean_y is None or mean_y >= threshold:
        return None
    return {
        "code": code,
        "scope": scope,
        "id": ident,
        "mean_y": round(float(mean_y), 1),
        "threshold": float(threshold),
    }


def exposure_report(
    clip_means: Dict[str, Optional[float]],
    durations: Dict[str, float],
    threshold: float = EXPOSURE_LOW_Y,
) -> Dict[str, Any]:
    """Per-clip + duration-weighted master exposure summary with EXPOSURE_LOW warnings."""
    warnings: List[Dict[str, Any]] = []
    num = den = 0.0
    for sid, y in clip_means.items():
        if y is None:
            continue
        w = max(0.01, float(durations.get(sid, 1.0)))
        num += y * w
        den += w
        warn = exposure_warning(y, "clip", sid, threshold)
        if warn:
            warnings.append(warn)
    master = round(num / den, 1) if den else None
    warn = exposure_warning(master, "master", "master", threshold)
    if warn:
        warnings.append(warn)
    return {
        "threshold_y": float(threshold),
        "master_mean_y": master,
        "clip_mean_y": {k: (None if v is None else round(v, 1)) for k, v in clip_means.items()},
        "warnings": warnings,
    }
