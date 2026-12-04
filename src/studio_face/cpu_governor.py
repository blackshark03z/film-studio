"""Lightweight CPU priority and thread-pool governor for background workers (neutral: stdlib + optional cv2).

Prevents concurrent QC / OpenCV / Whisper / FFmpeg background workers from spawning N_cores^2 threads or
starving foreground Windows desktop responsiveness (`dwm`, mouse, IDE).
"""
from __future__ import annotations

import os
import sys
import threading
from typing import Any, Dict

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
NORMAL_PRIORITY_CLASS = 0x00000020

_LOCK = threading.Lock()
_APPLIED = False
_LAST_REPORT: Dict[str, Any] = {}


def _env_threads(default: int = 2) -> int:
    raw = os.environ.get("MUSE_WORKER_THREADS", "").strip()
    if raw:
        try:
            return max(1, min(16, int(raw)))
        except ValueError:
            pass
    return max(1, int(default))


def bg_priority_enabled() -> bool:
    return os.environ.get("MUSE_BG_PRIORITY", "below_normal").strip().lower() not in ("normal", "0", "false", "off")


def subprocess_low_priority_kwargs() -> Dict[str, Any]:
    """Subprocess kwargs (`creationflags`) to launch child FFmpeg / worker processes at BelowNormal on Windows."""
    if os.name == "nt" and bg_priority_enabled():
        return {"creationflags": BELOW_NORMAL_PRIORITY_CLASS}
    return {}


def apply_worker_governor(*, max_threads: int = 2, below_normal: bool = True, set_cv2: bool = False) -> Dict[str, Any]:
    """Idempotently cap BLAS/OpenMP/OpenCV thread pools and lower Windows process priority to BelowNormal."""
    global _APPLIED, _LAST_REPORT
    threads = _env_threads(max_threads)
    t_str = str(threads)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, t_str)

    cv2_applied = False
    if set_cv2 or "cv2" in sys.modules:
        try:
            import cv2  # type: ignore

            cv2.setNumThreads(threads)
            cv2_applied = True
        except Exception:
            pass

    with _LOCK:
        if _APPLIED:
            if cv2_applied:
                _LAST_REPORT["cv2_threads"] = threads
            return dict(_LAST_REPORT)

        prio_changed = False
        if os.name == "nt" and below_normal and bg_priority_enabled():
            try:
                import ctypes

                kernel32 = ctypes.windll.kernel32
                handle = kernel32.GetCurrentProcess()
                cur_prio = int(kernel32.GetPriorityClass(handle))
                # Only step down from Normal / AboveNormal / High; never raise an Idle process.
                if cur_prio == NORMAL_PRIORITY_CLASS or cur_prio > BELOW_NORMAL_PRIORITY_CLASS:
                    prio_changed = bool(kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
            except Exception:
                prio_changed = False

        _APPLIED = True
        _LAST_REPORT = {
            "threads": threads,
            "cv2_threads": threads if cv2_applied else None,
            "below_normal_applied": prio_changed,
        }
        return dict(_LAST_REPORT)
