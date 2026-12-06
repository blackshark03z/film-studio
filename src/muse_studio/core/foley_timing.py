"""foley_on_action_v1: foley hits placed on the shot's own action instead of evenly spaced (default OFF).

Flag off, `CinemaAudioEngine.detect_foley_events` spreads a shot's foley kinds evenly over its duration. With
``world_rules.foley_on_action_v1: true`` the assembler measures a motion-energy profile of the kept window of the
raw take (frame difference at ``SAMPLE_FPS``, the same signal Muse QC gates 2/3 use) and puts the hits on the
strongest motion onsets, in the order the action text names them. When the take has no usable motion peak the
shot falls back to the existing even spacing, hit for hit.

The picking is pure (`pick_onsets`, `kinds_in_text_order`, `place_events`) and unit-tested on synthetic profiles.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, List, Mapping, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore

try:
    from .cinema_audio_engine import CinemaAudioEngine
except ImportError:  # pragma: no cover
    from core.cinema_audio_engine import CinemaAudioEngine

FLAG = "foley_on_action_v1"
SAMPLE_FPS = 8.0
MIN_GAP_S = 0.40          # two foley hits never closer than this (a footstep burst is 1.35 s long on its own)
MIN_ENERGY = 0.8          # mean absolute grey difference below this is noise / compression shimmer, not an action
MAD_K = 3.0               # an onset stands this many robust sigmas above the shot's own baseline
EDGE_S = 0.15             # no hit inside the first / last stretch of the window

_PROFILE_LOCK = threading.Lock()
_MAX_PROFILE_CACHE = 128
_MOTION_PROFILE_CACHE: dict[tuple[str, int, int, float, float, float, int], List[Tuple[float, float]]] = {}


def clear_caches() -> None:
    with _PROFILE_LOCK:
        _MOTION_PROFILE_CACHE.clear()


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules")
    return isinstance(rules, dict) and rules.get(FLAG) is True   # only JSON true


def motion_profile(clip: Path, trim_in: float, window_s: float, fps: float = SAMPLE_FPS) -> List[Tuple[float, float]]:
    """[(seconds from the window start, mean |grey frame difference|)] over the kept window; [] if unreadable."""
    if cv2 is None:
        return []
    clip_p = Path(clip)
    pkey = None
    try:
        st = clip_p.stat()
        pkey = (
            os.path.normcase(str(clip_p.resolve())),
            int(st.st_mtime_ns),
            int(st.st_size),
            round(float(trim_in), 3),
            round(float(window_s), 3),
            round(float(fps), 2),
            id(cv2.VideoCapture),
        )
    except OSError:
        pkey = None
    if pkey is not None:
        with _PROFILE_LOCK:
            cached = _MOTION_PROFILE_CACHE.get(pkey)
            if cached is not None:
                return list(cached)

    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        return []
    out: List[Tuple[float, float]] = []
    try:
        src_fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        step = max(1, int(round(src_fps / fps)))
        first = max(0, int(round(float(trim_in) * src_fps)))
        last = first + int(round(float(window_s) * src_fps))
        if first:
            cap.set(cv2.CAP_PROP_POS_FRAMES, first)
        idx, prev = first, None
        while idx < last and cap.grab():
            if (idx - first) % step == 0:
                ok, bgr = cap.retrieve()
                if ok and bgr is not None:
                    g = cv2.cvtColor(cv2.resize(bgr, (160, 90), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
                    if prev is not None:
                        out.append((round((idx - first) / src_fps, 3), float(cv2.mean(cv2.absdiff(g, prev))[0])))
                    prev = g
            idx += 1
    finally:
        cap.release()
    if pkey is not None and out:
        with _PROFILE_LOCK:
            if len(_MOTION_PROFILE_CACHE) >= _MAX_PROFILE_CACHE:
                _MOTION_PROFILE_CACHE.pop(next(iter(_MOTION_PROFILE_CACHE)))
            _MOTION_PROFILE_CACHE[pkey] = list(out)
    return out


def pick_onsets(profile: Sequence[Tuple[float, float]], n: int, window_s: float) -> List[float]:
    """Up to ``n`` action times (seconds from the window start): local energy peaks standing out of the shot's own
    baseline, strongest first kept, at least MIN_GAP_S apart, returned in time order."""
    if n <= 0 or len(profile) < 3:
        return []
    t = np.asarray([p[0] for p in profile], dtype=np.float64)
    e = np.asarray([p[1] for p in profile], dtype=np.float64)
    med = float(np.median(e))
    sigma = 1.4826 * float(np.median(np.abs(e - med)))
    thr = max(MIN_ENERGY, med + MAD_K * sigma, 1.5 * med)
    cand = [
        i for i in range(len(e))
        if e[i] >= thr and (i == 0 or e[i] >= e[i - 1]) and (i == len(e) - 1 or e[i] > e[i + 1])
        and EDGE_S <= t[i] <= float(window_s) - EDGE_S
    ]
    kept: List[int] = []
    for i in sorted(cand, key=lambda k: -e[k]):
        if all(abs(t[i] - t[j]) >= MIN_GAP_S for j in kept):
            kept.append(i)
        if len(kept) == n:
            break
    return sorted(round(float(t[i]), 3) for i in kept)


def kinds_in_text_order(action_text: str) -> List[str]:
    """The foley kinds `foley_kinds_for_text` fires, ordered by where the action text first names them."""
    low = f" {CinemaAudioEngine._action_only_text(action_text or '').lower()} "
    ranked: List[Tuple[int, int, str]] = []
    for rule_i, (kind, patterns) in enumerate(CinemaAudioEngine.FOLEY_RULES):
        pos = [m.start() for p in patterns for m in [re.search(p, low)] if m]
        if pos:
            ranked.append((min(pos), rule_i, kind))
    return [k for _p, _r, k in sorted(ranked)]


def place_events(
    action_text: str, start_s: float, duration_s: float, onsets: Sequence[float]
) -> Optional[List[Tuple[float, str]]]:
    """Foley events on the action onsets; None when there is nothing to place (caller keeps the even spacing).
    Kinds beyond the number of onsets keep their legacy slot; fall back if that would reverse the action order."""
    kinds = kinds_in_text_order(action_text)
    if not kinds or not onsets:
        return None
    legacy_slots = {kind: t - float(start_s) for t, kind in CinemaAudioEngine.detect_foley_events(
        action_text, start_s=start_s, duration_s=duration_s
    )}
    events: List[Tuple[float, str]] = []
    for i, kind in enumerate(kinds, start=1):
        if i <= len(onsets):
            t_rel = float(onsets[i - 1])
        else:
            t_rel = legacy_slots[kind]
        events.append((round(float(start_s) + min(float(duration_s) - 0.15, t_rel), 3), kind))
    if len(onsets) < len(kinds) and any(a[0] >= b[0] for a, b in zip(events, events[1:])):
        return None
    return events


def events_for_shot(
    action_text: str, start_s: float, duration_s: float, clip: Path, trim_in: float
) -> Tuple[List[Tuple[float, str]], str]:
    """(events, "motion" | "even"): motion-placed when the take shows action peaks, else the legacy even spacing."""
    kinds = kinds_in_text_order(action_text)
    if kinds:
        onsets = pick_onsets(motion_profile(clip, trim_in, duration_s), len(kinds), duration_s)
        placed = place_events(action_text, start_s, duration_s, onsets)
        if placed is not None:
            return placed, "motion"
    return CinemaAudioEngine.detect_foley_events(action_text, start_s=start_s, duration_s=duration_s), "even"
