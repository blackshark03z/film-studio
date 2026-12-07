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


def system_memory_status() -> Dict[str, int]:
    """Return ``{"total_mb", "avail_mb", "load_pct"}`` using zero external dependencies."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return {
                    "total_mb": int(stat.ullTotalPhys // (1024 * 1024)),
                    "avail_mb": int(stat.ullAvailPhys // (1024 * 1024)),
                    "load_pct": int(stat.dwMemoryLoad),
                }
        except Exception:
            pass
    else:
        try:
            info: Dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split(":")
                    if len(parts) == 2:
                        val_kb = int(parts[1].strip().split()[0])
                        info[parts[0].strip()] = val_kb // 1024
            tot = info.get("MemTotal", 0)
            av = info.get("MemAvailable", info.get("MemFree", 0))
            if tot > 0:
                return {"total_mb": tot, "avail_mb": av, "load_pct": int(round(100.0 * (tot - av) / tot))}
        except Exception:
            pass
    return {"total_mb": 16384, "avail_mb": 8192, "load_pct": 50}


def adaptive_worker_cap(
    desired: int,
    *,
    per_worker_mb: int = 450,
    reserve_mb: int = 2048,
    half_cpu: bool = True,
) -> int:
    """Cap concurrent worker count using live available physical RAM and desktop CPU headroom."""
    req = max(1, int(desired))
    env_max = os.environ.get("MUSE_MAX_WORKERS", "").strip()
    if env_max:
        try:
            req = min(req, max(1, int(env_max)))
        except ValueError:
            pass
    if half_cpu:
        ncpu = max(2, os.cpu_count() or 4)
        req = min(req, max(2, ncpu // 2))
    mem = system_memory_status()
    avail = int(mem.get("avail_mb") or 8192)
    headroom = max(0, avail - max(512, int(reserve_mb)))
    ram_slots = max(1, headroom // max(64, int(per_worker_mb)))
    return max(1, min(req, ram_slots))


def trim_process_working_set() -> bool:
    """Run Python GC and ask the OS to reclaim unused working-set pages immediately after heavy RAM phases."""
    import gc

    gc.collect()
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetCurrentProcess()
            return bool(kernel32.SetProcessWorkingSetSize(handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1)))
        except Exception:
            return False
    return True


def ffmpeg_governed_cmd(cmd: Any, *, default_threads: int = 2) -> Any:
    """Inject bounded `-filter_threads`, `-filter_complex_threads`, and `-threads` into FFmpeg commands.

    Prevents FFmpeg `filter_complex` (`amix`, `loudnorm`, `ebur128`, `curves`, `noise`) from defaulting to all
    logical CPUs and starving foreground desktop responsiveness or concurrent Chromium workers.
    """
    if not isinstance(cmd, (list, tuple)) or len(cmd) < 2:
        return cmd
    exe = os.path.basename(str(cmd[0])).lower()
    if exe not in ("ffmpeg", "ffmpeg.exe"):
        return cmd
    args = [str(x) for x in cmd]
    if args[1] in ("-version", "-h", "-help", "-encoders", "-decoders", "-filters"):
        return cmd
    t_str = str(_env_threads(default_threads))
    inject: list[str] = []
    if "-filter_threads" not in args:
        inject.extend(["-filter_threads", t_str])
    if "-filter_complex_threads" not in args:
        inject.extend(["-filter_complex_threads", t_str])
    if "-threads" not in args:
        inject.extend(["-threads", t_str])
    if not inject:
        return cmd
    return [args[0], *inject, *args[1:]]


def run_governed_subprocess(
    cmd: Any,
    *,
    run_fn: Any = None,
    default_threads: int = 2,
    **kwargs: Any,
) -> Any:
    """Run subprocess at `BelowNormal` on Windows with bounded FFmpeg threads, preserving monkeypatched `run_fn`."""
    import subprocess as _sp

    fn = run_fn if run_fn is not None else _sp.run
    if getattr(fn, "__module__", "") != "subprocess":
        return fn(cmd, **kwargs)
    gov_cmd = ffmpeg_governed_cmd(cmd, default_threads=default_threads)
    call_kw = dict(kwargs)
    if "creationflags" not in call_kw:
        call_kw.update(subprocess_low_priority_kwargs())
    return fn(gov_cmd, **call_kw)
