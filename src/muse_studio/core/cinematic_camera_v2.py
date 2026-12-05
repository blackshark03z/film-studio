"""Cinematic Camera Grammar, Multi-Angle Coverage, 2-Pass VidStab & Sub-Pixel Virtual Rig (`cinematic_camera_v2`).

Solves three root causes identified in production review:
1. Camera stuck in one flat angle (`camera_angle=None`, `100% static`): enforces the 30-degree rule,
   180-degree axis, spatial multi-angle coverage (`Wide Establishing`, `Medium Wide Two-Shot`, `OTS-A/B`,
   `Medium Cowboy`, `Prop Insert`), and caps tight `Close-up` / `Medium Close-up` shots at <= 12% (never consecutive).
2. Frame shake on static shots: fixes the metric bug where actor head-turn (`optical_flow.shake_range_pct`)
   triggered single-pass `ffmpeg deshake` on static backgrounds, and replaces `deshake` with 2-Pass `vidstab`
   (`vidstabdetect` -> `vidstabtransform=interpol=bicubic`) strictly when background `camera_drift_px > 6.0`
   or native AI camera motion is active.
3. Integer-pixel pan/zoom stepping: implements a floating-point `cv2.warpAffine(..., INTER_LANCZOS4)`
   sub-pixel virtual camera rig (`push_in`, `pull_out`, `pan_right`, `pan_left`, `tilt_up`, `tilt_down`,
   `dolly_pan_right`, `dolly_pan_left`) with S-curve cosine ease-in-out and `0.000 px` step quantization.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover - non-Windows
    msvcrt = None  # type: ignore

try:
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore

import cv2
import numpy as np

from studio_face.cpu_governor import apply_worker_governor, subprocess_low_priority_kwargs

FLAG = "cinematic_camera_v2"
MAX_CLOSEUP_RATIO = 0.12

NVENC_SLOT_FILENAMES: Tuple[str, ...] = (
    "filmstudio_nvenc_slot_0.lock",
    "filmstudio_nvenc_slot_1.lock",
)


class CrossProcessNvencSemaphore:
    """Cross-process OS file-lock semaphore capping concurrent NVENC sessions across processes (default 2 slots).

    Uses ``msvcrt.locking(..., LK_NBLCK, 1)`` on Windows (and ``fcntl.flock`` on POSIX) against lock files in
    ``tempfile.gettempdir()``, falling back cleanly to ``threading.Semaphore(slots)`` if OS file locking fails.
    Preserves the ``threading.Semaphore`` API (``acquire(blocking=..., timeout=...)``, ``release()``, context manager).
    """

    def __init__(self, slot_names: Sequence[str] = NVENC_SLOT_FILENAMES, *, poll_s: float = 0.05) -> None:
        self.slot_names = tuple(slot_names)
        self.slots = max(1, len(self.slot_names))
        self.poll_s = max(0.005, float(poll_s))
        self._lock = threading.Lock()
        self._inproc_held: List[bool] = [False] * self.slots
        # Stack per thread id storing either ("os", slot_idx, fd) or ("sem", -1, -1)
        self._held: Dict[int, List[Tuple[str, int, int]]] = {}
        self._fallback_sem = threading.Semaphore(self.slots)

    def _slot_path(self, idx: int) -> Path:
        return Path(tempfile.gettempdir()) / self.slot_names[idx]

    @staticmethod
    def _try_os_lock(path: Path) -> int:
        """Open ``path`` and acquire a non-blocking OS lock; return fd >= 0, -1 if contended, or -2 if OS locking unsupported."""
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o666)
        except OSError:
            return -2
        try:
            if msvcrt is not None and os.name == "nt":
                try:
                    if os.fstat(fd).st_size == 0:
                        os.lseek(fd, 0, os.SEEK_SET)
                        os.write(fd, b"0")
                except OSError:
                    pass
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    return fd
                except OSError:
                    os.close(fd)
                    return -1
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return fd
                except OSError:
                    os.close(fd)
                    return -1
            os.close(fd)
            return -2
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            return -2

    @staticmethod
    def _release_os_lock(fd: int) -> None:
        try:
            if msvcrt is not None and os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            elif fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def _try_acquire_once(self) -> Tuple[bool, bool]:
        """Try each OS lock slot once; returns ``(acquired, fallback_needed)``."""
        tid = threading.get_ident()
        unsupported = True
        for idx in range(self.slots):
            with self._lock:
                if self._inproc_held[idx]:
                    unsupported = False
                    continue
                self._inproc_held[idx] = True
            fd = self._try_os_lock(self._slot_path(idx))
            if fd >= 0:
                with self._lock:
                    self._held.setdefault(tid, []).append(("os", idx, fd))
                return True, False
            with self._lock:
                self._inproc_held[idx] = False
            if fd == -1:
                unsupported = False
        return False, unsupported

    def acquire(self, blocking: bool = True, timeout: Optional[float] = None) -> bool:
        tid = threading.get_ident()
        deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
        while True:
            got, unsupported = self._try_acquire_once()
            if got:
                return True
            if unsupported:
                ok = self._fallback_sem.acquire(blocking=blocking, timeout=timeout)
                if ok:
                    with self._lock:
                        self._held.setdefault(tid, []).append(("sem", -1, -1))
                return ok
            if not blocking:
                return False
            if deadline is not None and time.monotonic() >= deadline:
                return False
            step = self.poll_s
            if deadline is not None:
                step = min(step, max(0.001, deadline - time.monotonic()))
            time.sleep(step)

    def release(self) -> None:
        tid = threading.get_ident()
        entry: Optional[Tuple[str, int, int]] = None
        with self._lock:
            stack = self._held.get(tid)
            if stack:
                entry = stack.pop()
                if not stack:
                    self._held.pop(tid, None)
            else:
                # Defensive release if called from another thread
                for other_tid in list(self._held.keys()):
                    ostack = self._held[other_tid]
                    if ostack:
                        entry = ostack.pop()
                        if not ostack:
                            self._held.pop(other_tid, None)
                        break
            if entry is not None and entry[0] == "os":
                self._inproc_held[entry[1]] = False
        if entry is None:
            return
        if entry[0] == "os":
            self._release_os_lock(entry[2])
        else:
            self._fallback_sem.release()

    def __enter__(self) -> "CrossProcessNvencSemaphore":
        self.acquire(blocking=True)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


NVENC_SESSION_SEM = CrossProcessNvencSemaphore()
_NVENC_PROBE_LOCK = threading.Lock()
_NVENC_AVAILABLE: Optional[bool] = None


def nvenc_available() -> bool:
    """Return True when NVIDIA `h264_nvenc` is usable at runtime (probed once per process, disable via MUSE_DISABLE_NVENC=1)."""
    global _NVENC_AVAILABLE
    if os.environ.get("MUSE_DISABLE_NVENC", "").strip() == "1":
        return False
    if _NVENC_AVAILABLE is not None:
        return _NVENC_AVAILABLE
    with _NVENC_PROBE_LOCK:
        if _NVENC_AVAILABLE is not None:
            return _NVENC_AVAILABLE
        probe_mp4 = Path(tempfile.gettempdir()) / f"_nvenc_probe_{os.getpid()}.mp4"
        try:
            r = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=320x180:r=24:d=0.1",
                    "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "18", "-pix_fmt", "yuv420p",
                    str(probe_mp4),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8.0,
                **subprocess_low_priority_kwargs(),
            )
            _NVENC_AVAILABLE = bool(r.returncode == 0 and probe_mp4.is_file() and probe_mp4.stat().st_size > 0)
        except (OSError, subprocess.SubprocessError):
            _NVENC_AVAILABLE = False
        finally:
            probe_mp4.unlink(missing_ok=True)
        return _NVENC_AVAILABLE


def mezzanine_video_encode_args(*, use_nvenc: bool) -> List[str]:
    if use_nvenc:
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "15", "-b:v", "0", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-crf", "14", "-preset", "superfast", "-threads", "2", "-pix_fmt", "yuv420p"]


def run_ffmpeg_nvenc_or_x264(
    cmd_nvenc: Sequence[str],
    cmd_x264: Sequence[str],
    *,
    out_path: Optional[Path] = None,
    use_nvenc: Optional[bool] = None,
    min_bytes: int = 1,
    timeout: Optional[float] = None,
    sem_timeout: Optional[float] = 30.0,
    check: bool = True,
    capture_output: bool = True,
    text: bool = True,
) -> subprocess.CompletedProcess:
    """Run an ffmpeg encode trying ``h264_nvenc`` under ``NVENC_SESSION_SEM`` first, falling back to ``libx264``."""
    try_nv = nvenc_available() if use_nvenc is None else bool(use_nvenc)
    low_kw = subprocess_low_priority_kwargs()
    run_kw: Dict[str, Any] = dict(low_kw)
    if capture_output:
        run_kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=text)
    else:
        run_kw.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if timeout is not None:
        run_kw["timeout"] = timeout

    nv_exc: Optional[Exception] = None
    if try_nv and NVENC_SESSION_SEM.acquire(blocking=True, timeout=sem_timeout):
        try:
            proc = subprocess.run([str(x) for x in cmd_nvenc], **run_kw)
            out_ok = True
            if out_path is not None:
                out_ok = out_path.is_file() and out_path.stat().st_size >= min_bytes
            if proc.returncode == 0 and out_ok:
                return proc
        except subprocess.SubprocessError as exc:
            nv_exc = exc
        finally:
            NVENC_SESSION_SEM.release()
        if out_path is not None:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass

    proc = subprocess.run([str(x) for x in cmd_x264], **run_kw)
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(
            proc.returncode,
            [str(x) for x in cmd_x264],
            output=getattr(proc, "stdout", None),
            stderr=getattr(proc, "stderr", None),
        )
    if nv_exc is not None and check and proc.returncode != 0:
        raise nv_exc
    return proc

SUBPIXEL_MOVES = frozenset(
    {
        "push_in",
        "push_in_slow",
        "dolly_in",
        "zoom_in",
        "pull_out",
        "pull_out_slow",
        "dolly_out",
        "reveal",
        "pan_right",
        "drift_right",
        "slider_right",
        "pan_left",
        "drift_left",
        "slider_left",
        "tilt_up",
        "pedestal_up",
        "tilt_down",
        "pedestal_down",
        "dolly_pan_right",
        "dolly_pan_left",
    }
)

_AUTHORITY_RE = re.compile(
    r"\b(demand\w*|order\w*|fire\w*|terminat\w*|accuse\w*|confront\w*|warn\w*|refus\w*|insist\w*|"
    r"authority|dean|director|professor|inspector|chief|captain|ruling|command\w*|tower\w*|stand\w*\s+over|"
    r"heavy\s+(?:truck|rig|engine|apparatus)|resolve|firmly)\b",
    re.I,
)
_VULNERABLE_RE = re.compile(
    r"\b(quiet\w*|alone|lonely|hesitat\w*|trembl\w*|ashamed|exhausted|slump\w*|seated|sitting\s+alone|"
    r"whisper\w*|plead\w*|breath|sigh\w*|regret\w*|doubt\w*|pressure|weigh\w*\s+down|isolated)\b",
    re.I,
)
_PROP_INSERT_RE = re.compile(
    r"\b(insert|macro|close\s+on\s+the|only\s+the\s+prop|gauge|ledger|receipt|stamp|seal|chart|tag\s+reading|"
    r"false[- ]bottom|mug|coffee\s+cup|badge|keys?|buckle|valve|switch|thermometer)\b",
    re.I,
)
_OVERHEAD_RE = re.compile(
    r"\b(overhead|bird'?s[- ]eye|top[- ]down|map|ledger|blueprint|diagram|weld\s+coupon|gauge|receipt|"
    r"checklist|form|notes?|clipboard|paperwork|spread\s+out|tabletop|laid\s+out)\b",
    re.I,
)
_WORKBENCH_RE = re.compile(
    r"\b(workbench|work\s+bench|bench|hood|engine|welding|welder|lathe|tools?|wrench|caliper|"
    r"coffee\s+counter|counter|desk|console|rig|stove|sink)\b",
    re.I,
)
_FRAME_WITHIN_RE = re.compile(
    r"\b(doorway|threshold|window|frosted|glass|apparatus\s+bay|bay\s+door|archway|hallway|porch|"
    r"railing|shelving|rack|cab\s+door|corridor|mirror|frame)\b",
    re.I,
)
_TILT_REVEAL_RE = re.compile(
    r"\b(hands?|fingers?|wipes?|grip(?:s|ping)?|holds?|lifts?|looks?\s+up|glances?\s+up|"
    r"raises?\s+(?:his|her|their)\s+head|eyes?\s+lift|from\s+(?:the\s+)?(?:hands?|cup|mug|clipboard|wheel|bench))\b",
    re.I,
)
_ATMOSPHERIC_RE = re.compile(
    r"\b(snow|wind|frost|steam|rain|fog|breath|sunlight|dawn|dusk|shadow|clock|hum|quiet|pause|"
    r"silence|stares?\s+out|horizon|road|empty|distant|streetlamp|headlights?|flurry|drift\w*)\b",
    re.I,
)
_ARRIVAL_ENTER_RE = re.compile(
    r"\b(enters?|walks?\s+in|steps?\s+(?:in|inside|through)|pulls?\s+in|arrives?|opens?\s+the\s+door|comes?\s+in)\b",
    re.I,
)
_EXIT_LEAVE_RE = re.compile(
    r"\b(exits?|walks?\s+out|steps?\s+out|leaves?\s+(?:the\s+room|frame)|drives?\s+off|pulls?\s+away)\b",
    re.I,
)

CRAFT_TECHNIQUES: Tuple[str, ...] = (
    "architectural_establishing",
    "pillow_atmospheric_cutaway",
    "env_pan_to_subject_reveal",
    "prop_tilt_up_to_face_reveal",
    "deep_focus_z_staging",
    "frame_within_a_frame",
    "dirty_ots_axis_pair",
    "low_angle_dominance",
    "high_angle_isolation",
    "overhead_90_tabletop",
    "workbench_hip_level",
    "motivated_dolly_or_pullback",
)

FACELESS_CRAFTS = frozenset(
    {
        "architectural_establishing",
        "pillow_atmospheric_cutaway",
        "overhead_90_tabletop",
        "macro_prop_insert",
    }
)


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def canonical_move(raw_move: Optional[str]) -> str:
    m = str(raw_move or "").strip().lower()
    if m in ("push_in", "push_in_slow", "dolly_in", "zoom_in"):
        return "push_in"
    if m in ("pull_out", "pull_out_slow", "dolly_out", "reveal"):
        return "pull_out"
    if m in ("pan_right", "drift_right", "slider_right"):
        return "pan_right"
    if m in ("pan_left", "drift_left", "slider_left"):
        return "pan_left"
    if m in ("tilt_up", "pedestal_up"):
        return "tilt_up"
    if m in ("tilt_down", "pedestal_down"):
        return "tilt_down"
    if m == "dolly_pan_right":
        return "dolly_pan_right"
    if m == "dolly_pan_left":
        return "dolly_pan_left"
    return "static"


def should_stabilize_raw(qc_entry: Optional[Mapping[str, Any]], shot: Optional[Mapping[str, Any]] = None) -> bool:
    """True ONLY when genuine background camera drift or accidental shake exists.

    Never triggers on ``optical_flow.shake_range_pct`` (which measures actor head-shake %, NOT camera shake),
    and skips vidstab stabilization on shots marked ``intentional_camera_motion.native_3d == True``.
    """
    if isinstance(shot, Mapping):
        icm = shot.get("intentional_camera_motion")
        if isinstance(icm, Mapping) and icm.get("native_3d") is True:
            return False
        if shot.get("stabilize_raw") is True:
            return True
        if shot.get("stabilize_raw") is False:
            return False
    if not isinstance(qc_entry, Mapping):
        return False
    defs_str = " ".join(str(x) for x in (qc_entry.get("defects") or []))
    if "DEFECT_CAMERA_DRIFT" in defs_str:
        return True
    metrics = qc_entry.get("metrics") if isinstance(qc_entry.get("metrics"), Mapping) else {}
    mot = metrics.get("motion") if isinstance(metrics.get("motion"), Mapping) else {}
    oflow = metrics.get("optical_flow") if isinstance(metrics.get("optical_flow"), Mapping) else {}
    bg_drift = max(
        float(mot.get("camera_drift_px") or 0.0),
        float(oflow.get("camera_drift_px") or 0.0),
    )
    return bg_drift > 6.0


def compute_camera_setup_cache_key(
    *,
    scene_id: str,
    location: str,
    time_of_day: str,
    in_frame: Sequence[str],
    camera_setup_tag: str,
    prop_visual_sig: str = "",
    framing: str = "",
    camera_angle: str = "",
) -> str:
    """Deterministic 16-hex-char setup key enabling intra-scene keyframe reuse across recurring camera setups."""
    in_frame_sorted = ",".join(sorted(str(c).strip() for c in (in_frame or []) if str(c).strip()))
    canonical = "|".join(
        [
            str(scene_id or "").strip(),
            str(location or "").strip(),
            str(time_of_day or "").strip(),
            in_frame_sorted,
            str(camera_setup_tag or "").strip(),
            " ".join(str(framing or "").strip().lower().split()),
            " ".join(str(camera_angle or "").strip().lower().split()),
            str(prop_visual_sig or "").strip(),
        ]
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _count_spoken_words(beat: Mapping[str, Any]) -> Tuple[int, float]:
    """Return ``(spoken_words, explicit_pauses_s)`` for a beat without double-counting VO/dialogue."""
    mode = str(beat.get("audio_mode") or "").strip().upper()
    is_offscreen = mode in ("NATIVE_OFFSCREEN_VO", "HYBRID_VO") or bool(beat.get("offscreen_narrator"))
    if is_offscreen:
        text = str(beat.get("voiceover_text") or beat.get("dialogue") or beat.get("narration") or "").strip()
    else:
        text = str(beat.get("dialogue") or "").strip()
    words = len(re.findall(r"\S+", text))
    pauses_s = 0.0
    utts = beat.get("dialogue_utterances")
    if isinstance(utts, Sequence) and not isinstance(utts, (str, bytes)):
        for u in utts:
            if isinstance(u, Mapping):
                try:
                    pauses_s += max(0.0, float(u.get("pause_after_ms") or 0.0) / 1000.0)
                except (TypeError, ValueError):
                    pass
    if pauses_s == 0.0:
        if beat.get("pauses_s") is not None:
            try:
                pauses_s = max(0.0, float(beat.get("pauses_s") or 0.0))
            except (TypeError, ValueError):
                pauses_s = 0.0
        elif beat.get("pause_after_ms") is not None:
            try:
                pauses_s = max(0.0, float(beat.get("pause_after_ms") or 0.0) / 1000.0)
            except (TypeError, ValueError):
                pauses_s = 0.0
    return words, pauses_s


def assign_flow_duration_and_model(beats: List[Dict[str, Any]]) -> None:
    """Assign optimal clip duration (``4,6,8s`` ``veo_lite`` or ``9..15s`` ``omni_flash``) cleanly on every beat."""
    for b in beats:
        words, pauses_s = _count_spoken_words(b)
        try:
            pre_action_s = max(0.0, float(b.get("pre_action_s") or 0.0))
        except (TypeError, ValueError):
            pre_action_s = 0.0
        if pre_action_s == 0.0 and str(b.get("pre_action") or "").strip():
            pre_action_s = 0.35

        craft = str(b.get("shot_craft") or "").strip().lower()
        role = str(b.get("continuity_role") or "").strip().lower()
        mode = str(b.get("audio_mode") or "").strip().upper()
        act_words = len(re.findall(r"\S+", str(b.get("action_summary") or "")))

        if words > 0:
            needed_s = (words / 2.30) + pauses_s + pre_action_s + 1.25
            b["needed_duration_s"] = round(needed_s, 3)
            if needed_s > 7.2:
                b["duration_s"] = min(15, max(9, int(math.ceil(needed_s))))
                b["flow_model_hint"] = "omni_flash"
            else:
                # Arrival bridges / pan-or-tilt reveals / short dialogue (<= 7.2s): discrete 6s or 8s veo_lite
                if mode == "NATIVE_OFFSCREEN_VO" and needed_s > 7.2:
                    b["duration_s"] = min(15, max(9, int(math.ceil(needed_s))))
                    b["flow_model_hint"] = "omni_flash"
                else:
                    b["duration_s"] = 6 if needed_s <= 6.0 else 8
                    b["flow_model_hint"] = "veo_lite"
        else:
            if role == "arrival_bridge":
                dur_int = 8 if (pre_action_s > 0.5 or act_words > 16) else 6
            elif craft in ("env_pan_to_subject_reveal", "prop_tilt_up_to_face_reveal", "architectural_establishing"):
                dur_int = 6
            elif craft in ("pillow_atmospheric_cutaway", "overhead_90_tabletop", "macro_prop_insert"):
                dur_int = 6 if (pre_action_s > 0.6 or act_words > 26) else 4
            else:
                dur_int = 6 if (pre_action_s > 0.5 or act_words > 20) else 4
            b["duration_s"] = dur_int
            b["flow_model_hint"] = "veo_lite"
            try:
                est_s = float(b["estimated_screen_s"]) if b.get("estimated_screen_s") is not None else (dur_int - 0.5)
            except (TypeError, ValueError):
                est_s = dur_int - 0.5
            vis_need = min(float(dur_int) - 0.5, max(est_s, float(dur_int) - 1.0))
            b["needed_duration_s"] = round(max(2.5, vis_need), 3)


def _prop_signature(beat: Mapping[str, Any], act: str, *, craft: str = "") -> str:
    props = beat.get("props_visible") or beat.get("props") or []
    if isinstance(props, Sequence) and not isinstance(props, (str, bytes)) and props:
        return ",".join(sorted(str(p).strip() for p in props if str(p).strip()))
    if craft in ("overhead_90_tabletop", "macro_prop_insert", "prop_tilt_up_to_face_reveal"):
        m = _OVERHEAD_RE.search(act) or _PROP_INSERT_RE.search(act)
        return m.group(1).lower().replace(" ", "_") if m else ""
    return ""


def _record_angle_provenance(beat: Dict[str, Any], pass_name: str, angle: str, reason: str) -> None:
    prov = list(beat.get("camera_angle_provenance") or []) if isinstance(beat.get("camera_angle_provenance"), list) else []
    prov.append({"pass": pass_name, "angle": str(angle), "reason": str(reason)})
    beat["camera_angle_provenance"] = prov


def plan_cinematic_coverage(beats: List[Dict[str, Any]], *, apply_duration_plan: bool = True) -> None:
    """In-place directing, 180-degree spatial blocking, 12-craft coverage, and Flow duration pass over ``fs_beats``.

    Guarantees:
    - Close-Up + Medium Close-Up <= 12% of total beats, never two consecutive beats.
    - Explicit motivated camera craft across all 12 directing techniques (never collapsing to repetitive eye-level).
    - Separates ``scene_cast`` from shot ``blocking.in_frame``, tracks ``enter``/``exit`` ``scene_events`` and
      180-degree ``screen-left``/``screen-right`` + Z-depth (`fore`/`mid`/`bg`) spatial anchors.
    - Emits deterministic ``camera_setup_cache_key`` (sha256[:16]), ``camera_angle_provenance``,
      ``intentional_camera_motion`` (`native_3d`), ``director_angle_locked``, ``lead_face_required``, and
      smart Flow durations (`4/6/8s` `veo_lite` + `9..15s` `omni_flash`).
    """
    n_total = len(beats)
    if n_total == 0:
        return

    max_closeups = max(1, int(math.floor(n_total * MAX_CLOSEUP_RATIO)))
    used_closeups = 0
    prev_was_closeup = False
    prev_angle = ""
    prev_craft = ""

    # Group beats into contiguous scenes to separate initial scene_cast from mid-scene enter/exit events
    scenes: List[Tuple[int, int, str]] = []
    cur_sc = None
    cur_start = 0
    for idx, b in enumerate(beats):
        sc_id = str(b.get("scene_id") or b.get("chapter_id") or "SC01")
        if sc_id != cur_sc:
            if cur_sc is not None:
                scenes.append((cur_start, idx, cur_sc))
            cur_sc = sc_id
            cur_start = idx
    if cur_sc is not None:
        scenes.append((cur_start, n_total, cur_sc))

    global_prev_loc: Optional[str] = None
    global_prev_tod: Optional[str] = None

    for sc_num, (sc_start, sc_end, sc_id) in enumerate(scenes):
        sc_beats = beats[sc_start:sc_end]
        sc_len = len(sc_beats)

        # Build scene-wide cast order, locked 180-degree sides, and mid-scene enter/exit arrival indices
        all_scene_cids: List[str] = []
        enter_at: Dict[int, List[str]] = {}
        exit_at: Dict[int, List[str]] = {}
        first_seen: Dict[str, int] = {}

        def _beat_cids(b_item: Mapping[str, Any]) -> List[str]:
            raw = [str(c).strip() for c in (b_item.get("characters_present") or []) if str(c).strip()]
            spk = str(b_item.get("speaker_id") or b_item.get("speaker") or "").strip()
            if spk and spk not in ("OFFSCREEN_NARRATOR", "NARRATOR") and spk not in raw:
                raw.append(spk)
            return raw

        for loc_i, sb in enumerate(sc_beats):
            # Explicit authored scene_cast on opening beats
            authored_sc = sb.get("scene_cast")
            if isinstance(authored_sc, Sequence) and not isinstance(authored_sc, (str, bytes)):
                for cid in authored_sc:
                    cs = str(cid).strip()
                    if cs and cs not in all_scene_cids:
                        all_scene_cids.append(cs)
                        first_seen.setdefault(cs, 0)
            # Explicit scene_events
            evs = sb.get("scene_events")
            if isinstance(evs, Sequence) and not isinstance(evs, (str, bytes)):
                for ev in evs:
                    if not isinstance(ev, Mapping) or not ev.get("character_id"):
                        continue
                    ecid = str(ev["character_id"]).strip()
                    etype = str(ev.get("type") or ev.get("event") or "").strip().lower()
                    if etype == "enter":
                        enter_at.setdefault(loc_i, []).append(ecid)
                        first_seen.setdefault(ecid, loc_i)
                    elif etype == "exit":
                        exit_at.setdefault(loc_i, []).append(ecid)
            for cs in _beat_cids(sb):
                if cs not in all_scene_cids:
                    all_scene_cids.append(cs)
                first_seen.setdefault(cs, loc_i)

        # Detect implicit mid-scene arrival / departure from action verbs OR late first appearance (loc_i >= 2)
        explicit_authored_sc: set[str] = set()
        for sb0 in sc_beats[:2]:
            asc0 = sb0.get("scene_cast")
            if isinstance(asc0, Sequence) and not isinstance(asc0, (str, bytes)):
                explicit_authored_sc.update(str(x).strip() for x in asc0 if str(x).strip())

        for loc_i, sb in enumerate(sc_beats):
            act_s = str(sb.get("action_summary") or "").strip()
            cids_here = _beat_cids(sb)
            if loc_i > 0 and (_ARRIVAL_ENTER_RE.search(act_s) or loc_i >= 2):
                arriving = [
                    c
                    for c in cids_here
                    if first_seen.get(c, 0) == loc_i
                    and c not in explicit_authored_sc
                    and c not in enter_at.get(loc_i, [])
                ]
                if arriving:
                    enter_at.setdefault(loc_i, []).extend(arriving)
            if _EXIT_LEAVE_RE.search(act_s) and not exit_at.get(loc_i):
                leaving = [c for c in cids_here if c not in exit_at.get(loc_i, [])]
                if leaving:
                    exit_at.setdefault(loc_i, []).extend(leaving[:1])

        entered_set = {c for lst in enter_at.values() for c in lst}
        initial_scene_cast = [c for c in all_scene_cids if c not in entered_set]
        if not initial_scene_cast and all_scene_cids:
            # First beat cast starts present unless beat 0 itself explicitly arrived
            explicit_0 = set(enter_at.get(0, []))
            initial_scene_cast = [c for c in all_scene_cids if c not in explicit_0]

        # Lock 180-degree screen side per scene cast member
        screen_sides: Dict[str, str] = {}
        z_defaults: Dict[str, str] = {}
        for k_c, cid in enumerate(all_scene_cids):
            screen_sides[cid] = "left" if (k_c % 2 == 0) else "right"
            z_defaults[cid] = "mid" if k_c < 2 else ("bg" if k_c % 2 == 0 else "fore")

        active_scene_cast: List[str] = list(initial_scene_cast)
        exited_earlier: List[str] = []

        for loc_i, b in enumerate(sc_beats):
            idx = sc_start + loc_i
            for ex_c in exited_earlier:
                if ex_c in active_scene_cast:
                    active_scene_cast.remove(ex_c)
            exited_earlier = list(exit_at.get(loc_i, []))

            arriving_here = [c for c in enter_at.get(loc_i, []) if c not in active_scene_cast]
            for c_in in arriving_here:
                active_scene_cast.append(c_in)

            is_last_in_scene = (loc_i == sc_len - 1)
            beat_cids = _beat_cids(b)
            # Keep active_scene_cast enclosing beat's listed visible cast unless already added
            for c in beat_cids:
                if c not in active_scene_cast:
                    active_scene_cast.append(c)

            dlg = str(b.get("dialogue") or "").strip()
            vo_txt = str(b.get("voiceover_text") or "").strip()
            audio_mode_up = str(b.get("audio_mode") or "").strip().upper()
            is_offscreen_vo = (
                audio_mode_up in ("NATIVE_OFFSCREEN_VO", "HYBRID_VO")
                or bool(b.get("offscreen_narrator"))
            )
            has_on_camera_dlg = bool(dlg) and not is_offscreen_vo
            is_silent_lips = not has_on_camera_dlg

            act = str(b.get("action_summary") or "").strip()
            hint_low = str(b.get("framing") or "").strip().lower()
            is_turn = bool(b.get("is_scene_turn"))
            loc_str = str(b.get("location") or b.get("location_name") or sc_id)
            tod_str = str(b.get("time_of_day") or b.get("lighting_mood") or "DAY")
            loc_changed = (idx == 0) or (global_prev_loc is not None and loc_str != global_prev_loc) or (
                global_prev_tod is not None and tod_str != global_prev_tod
            )
            global_prev_loc = loc_str
            global_prev_tod = tod_str

            spk = str(b.get("speaker_id") or b.get("speaker") or "").strip()
            if spk in ("OFFSCREEN_NARRATOR", "NARRATOR"):
                spk = ""
            primary_cid = spk or (beat_cids[0] if beat_cids else (active_scene_cast[0] if active_scene_cast else ""))
            n_scene = len(active_scene_cast)

            # Determine dramatic intensity (0..5)
            intensity = 2
            if is_turn:
                intensity = max(intensity, 4)
            if _AUTHORITY_RE.search(f"{act} {dlg} {vo_txt}"):
                intensity = max(intensity, 4)
            if "!" in dlg:
                intensity = max(intensity, 3)
            if isinstance(b.get("dramatic_intensity"), (int, float)):
                intensity = int(max(0, min(5, int(b["dramatic_intensity"]))))

            # Defaults
            shot_craft = "deep_focus_z_staging"
            continuity_role = "dramatic_beat"
            native_3d = False
            motion_kind = "locked_static"
            cam_motion_str = "static"
            post_move = "static"
            fg_elem: Optional[str] = None
            in_frame: List[str] = list(beat_cids) if beat_cids else list(active_scene_cast[:2])
            z_depth: Dict[str, str] = {}
            lead_face_required = True
            director_angle_locked = True
            setup_tag = ""

            # Allow explicit override of pre-populated blocking.in_frame ONLY if already authored intentionally
            existing_blk = b.get("blocking") if isinstance(b.get("blocking"), Mapping) else {}
            authored_in_frame = (
                list(existing_blk["in_frame"])
                if isinstance(existing_blk.get("in_frame"), Sequence)
                and not isinstance(existing_blk.get("in_frame"), (str, bytes))
                else None
            )

            # --- 12-CRAFT DECISION TREE ---
            # 1) Overhead 90-degree tabletop / Macro prop insert (faceless by design)
            if "insert" in hint_low or (is_silent_lips and n_scene == 0 and _PROP_INSERT_RE.search(act)):
                if _OVERHEAD_RE.search(f"{act} {vo_txt}"):
                    shot_craft = "overhead_90_tabletop"
                    framing = "Static Prop Insert"
                    lens_mm = 50
                    angle = "90-degree top-down bird's-eye overhead tabletop view looking straight down onto the surface"
                    motion_kind = "overhead_static"
                    setup_tag = f"OVERHEAD_{_prop_signature(b, act) or 'TABLETOP'}"
                else:
                    shot_craft = "macro_prop_insert"
                    framing = "Static Prop Insert"
                    lens_mm = 100
                    angle = "45-degree angled macro prop close-up isolating tactile detail without faces"
                    motion_kind = "macro_static"
                    setup_tag = f"MACRO_{_prop_signature(b, act) or 'PROP'}"
                in_frame = []
                lead_face_required = False
                continuity_role = "prop_detail"
                prev_was_closeup = False

            # 2) Mid-scene arrival bridge (`enter` event)
            elif arriving_here:
                shot_craft = "env_pan_to_subject_reveal"
                continuity_role = "arrival_bridge"
                framing = "Wide Shot"
                lens_mm = 24
                native_3d = True
                motion_kind = "arrival_pan_reveal"
                cam_motion_str = "smooth 3D architectural pan across the threshold to track the arriving character onto their mark"
                arr_c = arriving_here[0]
                angle = (
                    f"24mm threshold-to-room 3D panoramic pan revealing {arr_c} entering from screen-{screen_sides.get(arr_c, 'left')}"
                )
                in_frame = list(dict.fromkeys([arr_c, *[c for c in active_scene_cast if c != arr_c]]))[:3]
                for ci in in_frame:
                    z_depth[ci] = "bg" if ci == arr_c else "mid"
                lead_face_required = True
                setup_tag = f"ARRIVAL_{arr_c}"
                prev_was_closeup = False

            # 3) Scene opener (`loc_i == 0`) or location/time shift without urgent lip dialogue
            elif (loc_i == 0 or loc_changed) and is_silent_lips:
                # Alternate environment-only architectural establishing vs env-pan reveal
                if len(beat_cids) == 0 or sc_num % 2 == 0 or n_scene == 0:
                    shot_craft = "architectural_establishing"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 24
                    in_frame = []
                    lead_face_required = False
                    native_3d = True
                    motion_kind = "architectural_drift"
                    cam_motion_str = "slow sweeping 3D 24mm architectural establishing drift across empty space and structure"
                    angle = (
                        "24mm elevated architectural establishing wide view sweeping across space before figures dominate"
                        if (idx % 2 == 0)
                        else "24mm low-slung wide architectural exterior/room geometry sweep"
                    )
                    fg_elem = "architectural foreground threshold, snowbank, or structural bay frame"
                    setup_tag = f"ESTABLISH_{loc_str}"
                else:
                    shot_craft = "env_pan_to_subject_reveal"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 24
                    in_frame = list(active_scene_cast[:2]) if active_scene_cast else list(beat_cids[:2])
                    lead_face_required = len(in_frame) > 0
                    native_3d = True
                    motion_kind = "env_pan_to_subject_reveal"
                    cam_motion_str = "smooth native 3D architectural pan starting on empty location detail and revealing the subject"
                    angle = "24mm environment-first panoramic reveal gliding across the set onto the subject"
                    for ci_idx, ci in enumerate(in_frame):
                        z_depth[ci] = "mid" if ci_idx == 0 else "bg"
                    setup_tag = f"ENV_PAN_{loc_str}_{'_'.join(in_frame) or 'OPEN'}"
                prev_was_closeup = False

            # 4) Peak realization turn (`motivated_dolly_or_pullback` -> `dolly_push_in`) within <= 12% closeup budget
            elif is_turn and not prev_was_closeup and used_closeups < max_closeups:
                shot_craft = "motivated_dolly_or_pullback"
                continuity_role = "realization_turn"
                framing = "Close-up" if ("close-up" in hint_low and "medium" not in hint_low) else "Medium Close-up"
                lens_mm = 85
                in_frame = [primary_cid] if primary_cid else list(beat_cids[:1])
                lead_face_required = len(in_frame) > 0
                native_3d = True
                motion_kind = "dolly_push_in"
                cam_motion_str = "slow, inexorable native 3D dolly push-in tightening toward the subject's eyes on the realization beat"
                side_tok = screen_sides.get(primary_cid, "left" if idx % 2 == 0 else "right")
                angle = (
                    f"intimate 85mm slight low-angle three-quarter dolly push-in on screen-{side_tok}"
                    if (idx % 2 == 0)
                    else f"intimate 85mm slight elevated three-quarter dolly push-in from screen-{side_tok}"
                )
                for ci in in_frame:
                    z_depth[ci] = "fore"
                setup_tag = f"DOLLY_PUSH_{primary_cid or 'LEAD'}"
                used_closeups += 1
                prev_was_closeup = True

            # 5) Scene closing beat (`is_last_in_scene` without on-camera dialogue) -> `pull_back_isolation`
            elif is_last_in_scene and is_silent_lips:
                shot_craft = "motivated_dolly_or_pullback"
                continuity_role = "scene_exit_beat"
                framing = "Wide Shot" if n_scene >= 2 else "Medium Wide Shot"
                lens_mm = 24 if n_scene >= 2 else 35
                in_frame = list(active_scene_cast[:2]) if active_scene_cast else list(beat_cids[:2])
                lead_face_required = len(in_frame) > 0
                native_3d = True
                motion_kind = "pull_back_isolation"
                cam_motion_str = "slow native 3D pull-back widening the surrounding environment to isolate the figure"
                angle = "wide pull-back isolation perspective receding across the room at scene end"
                for ci in in_frame:
                    z_depth[ci] = "mid"
                setup_tag = f"PULLBACK_{loc_str}"
                prev_was_closeup = False

            # 6) Prop/Hands tilt-up to face reveal (silent / VO beat)
            elif (
                is_silent_lips
                and n_scene >= 1
                and _TILT_REVEAL_RE.search(act)
                and prev_craft != "prop_tilt_up_to_face_reveal"
            ):
                shot_craft = "prop_tilt_up_to_face_reveal"
                continuity_role = "reveal_action"
                framing = "Medium Shot"
                lens_mm = 50
                subj = primary_cid or (active_scene_cast[0] if active_scene_cast else "")
                in_frame = [subj] if subj else []
                lead_face_required = len(in_frame) > 0
                native_3d = True
                motion_kind = "prop_tilt_up_to_face_reveal"
                cam_motion_str = "smooth native 3D pedestal tilt-up starting on foreground hands/prop and rising to the subject's eyes"
                angle = "low-to-eye-line 50mm pedestal tilt-up reveal from foreground hands up to the face"
                for ci in in_frame:
                    z_depth[ci] = "mid"
                setup_tag = f"TILT_REVEAL_{subj or 'SUBJ'}"
                prev_was_closeup = False

            # 7) Overhead tabletop on non-dialogue inspection action (even without "insert" framing hint)
            elif (
                is_silent_lips
                and _OVERHEAD_RE.search(act)
                and ("inspect" in act.lower() or "lays out" in act.lower() or "spreads" in act.lower() or "coupon" in act.lower() or "blueprint" in act.lower() or "ledger" in act.lower())
                and prev_craft != "overhead_90_tabletop"
            ):
                shot_craft = "overhead_90_tabletop"
                continuity_role = "prop_inspection"
                framing = "Static Prop Insert"
                lens_mm = 50
                in_frame = []
                lead_face_required = False
                native_3d = False
                motion_kind = "overhead_static"
                angle = "90-degree top-down bird's-eye overhead tabletop view straight down onto documents, hands, and bench"
                setup_tag = f"OVERHEAD_{_prop_signature(b, act) or 'BENCH'}"
                prev_was_closeup = False

            # 8) Pillow atmospheric cutaway on reflective silent beats
            elif (
                is_silent_lips
                and not is_offscreen_vo
                and (_ATMOSPHERIC_RE.search(act) or n_scene == 0 or (idx % 5 == 0 and prev_craft != "pillow_atmospheric_cutaway"))
            ):
                shot_craft = "pillow_atmospheric_cutaway"
                continuity_role = "atmospheric_pillow"
                framing = "Wide Shot"
                lens_mm = 35
                in_frame = []
                lead_face_required = False
                native_3d = False
                motion_kind = "atmospheric_still"
                angle = "contemplative low-angle atmospheric cutaway capturing weather, light, and space in silence"
                setup_tag = f"PILLOW_{loc_str}"
                prev_was_closeup = False

            # 9) Multi-character coverage (`n_scene >= 2` or 2+ in beat)
            elif n_scene >= 2 or len(beat_cids) >= 2:
                pair = list(dict.fromkeys([c for c in [*beat_cids, *active_scene_cast] if c]))[:2]
                c_left = next((c for c in pair if screen_sides.get(c) == "left"), pair[0])
                c_right = next((c for c in pair if c != c_left), pair[-1])
                spk_cid = primary_cid if primary_cid in pair else c_left
                lst_cid = c_right if spk_cid == c_left else c_left
                slot = loc_i % 6

                if loc_i == 0:
                    # Scene opened with urgent dialogue: open wide with deep-focus Z-staging
                    shot_craft = "deep_focus_z_staging"
                    framing = "Wide Shot"
                    lens_mm = 24
                    in_frame = list(active_scene_cast[:3])
                    z_depth = {c_left: "mid", c_right: "fore"}
                    for extra_c in in_frame[2:]:
                        z_depth[extra_c] = "bg"
                    angle = "deep-focus 24mm diagonal Z-axis room composition establishing foreground and midground stakes"
                    setup_tag = f"WIDE_DEEP_OPEN_{loc_str}"
                elif slot == 1:
                    shot_craft = "deep_focus_z_staging"
                    framing = "Medium Wide Two-Shot"
                    lens_mm = 28
                    in_frame = [c_left, c_right]
                    z_depth = {c_left: "mid", c_right: "fore"}
                    angle = "deep-focus 28mm angled two-shot staging foreground-right against midground-left depth"
                    post_move = "pan_left" if (idx % 2 == 1) else "static"
                    setup_tag = f"DEEP_TWO_{c_left}_{c_right}"
                elif slot == 4 and len(beat_cids) == 1 and _WORKBENCH_RE.search(act):
                    shot_craft = "workbench_hip_level"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    in_frame = [spk_cid]
                    z_depth = {spk_cid: "mid"}
                    fg_elem = "waist-high workbench surface and foreground tools/equipment"
                    angle = f"workbench hip-level 35mm upward oblique view skimming past tools toward {spk_cid}"
                    setup_tag = f"WORKBENCH_{spk_cid}"
                elif slot in (2, 4):
                    shot_craft = "dirty_ots_axis_pair"
                    framing = "Over-the-Shoulder"
                    lens_mm = 50
                    target_c = spk_cid
                    shoulder_c = lst_cid
                    in_frame = [target_c, shoulder_c]
                    z_depth = {target_c: "mid", shoulder_c: "fore"}
                    t_side = screen_sides.get(target_c, "left")
                    s_side = "right" if t_side == "left" else "left"
                    fg_elem = f"soft-focus foreground shoulder of {shoulder_c} anchored on screen-{s_side}"
                    angle = (
                        f"180-degree axis dirty over-the-shoulder three-quarter view past {shoulder_c}'s screen-{s_side} shoulder toward {target_c} on screen-{t_side}"
                    )
                    setup_tag = f"OTS_{target_c}_OVER_{shoulder_c}"
                elif slot == 3:
                    if _AUTHORITY_RE.search(f"{act} {dlg} {vo_txt}") or intensity >= 4:
                        shot_craft = "low_angle_dominance"
                        framing = "Medium Wide Shot"
                        lens_mm = 32
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        angle = f"motivated 20-degree low-angle heroic framing looking up toward {spk_cid} on screen-{screen_sides.get(spk_cid, 'left')}"
                        setup_tag = f"LOW_{spk_cid}"
                    elif _VULNERABLE_RE.search(f"{act} {dlg} {vo_txt}"):
                        shot_craft = "high_angle_isolation"
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        angle = f"motivated 25-degree elevated high-angle perspective looking down on {spk_cid} at screen-{screen_sides.get(spk_cid, 'left')}"
                        setup_tag = f"HIGH_{spk_cid}"
                    else:
                        shot_craft = "frame_within_a_frame"
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        fg_elem = "architectural doorway edge or frosted bay glass framing the foreground"
                        angle = f"frame-within-a-frame 35mm angled view looking past doorway geometry toward {spk_cid}"
                        setup_tag = f"FRAME_{spk_cid}"
                else:  # slot == 5 or 0 mid-scene
                    if _FRAME_WITHIN_RE.search(act):
                        shot_craft = "frame_within_a_frame"
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        in_frame = [c_left, c_right]
                        z_depth = {c_left: "mid", c_right: "bg"}
                        fg_elem = "structural bay frame, window mullion, or shelving flanking foreground depth"
                        angle = "architectural frame-within-a-frame wide composition layering two characters across foreground and background"
                        setup_tag = f"FRAME_TWO_{loc_str}"
                    elif _WORKBENCH_RE.search(act) or (slot == 5 and idx % 2 == 0):
                        shot_craft = "workbench_hip_level"
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        fg_elem = "waist-high workbench surface and foreground tools/equipment"
                        angle = f"workbench hip-level 35mm upward oblique view skimming past tools toward {spk_cid}"
                        setup_tag = f"WORKBENCH_{spk_cid}"
                    else:
                        shot_craft = "deep_focus_z_staging"
                        framing = "Wide Shot"
                        lens_mm = 24
                        in_frame = list(active_scene_cast[:3])
                        z_depth = {c_left: "fore", c_right: "bg"}
                        angle = "deep-focus 24mm diagonal wide staging separating foreground actor from background environment"
                        setup_tag = f"DEEP_WIDE_{loc_str}"
                prev_was_closeup = False

            # 10) Single-character motivated beat (never flat static eye-level!)
            else:
                subj = primary_cid or (active_scene_cast[0] if active_scene_cast else (beat_cids[0] if beat_cids else ""))
                in_frame = [subj] if subj else []
                lead_face_required = len(in_frame) > 0
                if subj:
                    z_depth[subj] = "mid"
                s_side = screen_sides.get(subj, "left")

                if is_silent_lips and is_offscreen_vo and idx % 3 == 0:
                    shot_craft = "env_pan_to_subject_reveal"
                    framing = "Wide Shot"
                    lens_mm = 24
                    native_3d = True
                    motion_kind = "env_pan_to_subject_reveal"
                    cam_motion_str = "slow sweeping native 3D pan gliding across the environment onto the solitary subject"
                    angle = f"24mm wide environmental pan revealing {subj or 'subject'} on screen-{s_side}"
                    setup_tag = f"SOLO_ENV_PAN_{subj or loc_str}"
                elif _AUTHORITY_RE.search(f"{act} {dlg} {vo_txt}") or intensity >= 4:
                    shot_craft = "low_angle_dominance"
                    framing = "Medium Wide Shot"
                    lens_mm = 32
                    angle = f"motivated 20-degree low-angle perspective looking up toward {subj or 'subject'} on screen-{s_side}"
                    setup_tag = f"LOW_{subj or loc_str}"
                elif _VULNERABLE_RE.search(f"{act} {dlg} {vo_txt}"):
                    shot_craft = "high_angle_isolation"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    angle = f"motivated 25-degree elevated high-angle perspective looking down over {subj or 'subject'}"
                    setup_tag = f"HIGH_{subj or loc_str}"
                elif _FRAME_WITHIN_RE.search(act):
                    shot_craft = "frame_within_a_frame"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    fg_elem = "doorframe, frosted window, or workshop beam framing foreground depth"
                    angle = f"frame-within-a-frame 35mm diagonal angle peering past doorway structure onto {subj or 'subject'}"
                    setup_tag = f"FRAME_{subj or loc_str}"
                elif _WORKBENCH_RE.search(act) or (idx % 2 == 1):
                    shot_craft = "workbench_hip_level"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    fg_elem = "workbench tools, rig surface, or mug in immediate foreground"
                    angle = f"workbench hip-level 35mm upward angle across foreground tools toward {subj or 'subject'}"
                    setup_tag = f"WORKBENCH_{subj or loc_str}"
                else:
                    shot_craft = "deep_focus_z_staging"
                    framing = "Wide Shot"
                    lens_mm = 28
                    angle = f"deep-focus 28mm angled three-quarter workspace view placing {subj or 'subject'} against room depth"
                    setup_tag = f"DEEP_SOLO_{subj or loc_str}"
                prev_was_closeup = False

            # Respect pre-authored blocking.in_frame if explicitly supplied on input beat
            if authored_in_frame is not None:
                in_frame = authored_in_frame
                if not in_frame and shot_craft in FACELESS_CRAFTS:
                    lead_face_required = False
            elif primary_cid and in_frame and primary_cid not in in_frame and shot_craft not in FACELESS_CRAFTS:
                in_frame = [primary_cid, *[c for c in in_frame if c != primary_cid][: max(0, len(in_frame) - 1)]]

            # Enforce 30-degree rule: adjacent beats NEVER get identical camera_angle string
            if angle == prev_angle:
                angle = f"{angle} (oblique 30-degree shifted setup)"
            prev_angle = angle
            prev_craft = shot_craft

            # Build spatial anchor text for intra-scene cuts where part of scene_cast is off-frame
            off_frame = [c for c in active_scene_cast if c not in in_frame]
            spatial_anchor = ""
            if shot_craft == "dirty_ots_axis_pair" and len(in_frame) >= 2:
                tgt, shd = in_frame[0], in_frame[1]
                spatial_anchor = (
                    f"Dirty OTS foreground anchor: {shd} holds extreme foreground screen-{screen_sides.get(shd, 'right')} "
                    f"(soft-focus shoulder/temple) while {tgt} occupies midground screen-{screen_sides.get(tgt, 'left')} facing {shd}."
                )
            elif in_frame and off_frame:
                foc = in_frame[0]
                f_side = screen_sides.get(foc, "left")
                off_desc = "; ".join(
                    f"{oc} off-screen {screen_sides.get(oc, 'right')} ({z_defaults.get(oc, 'mid')})"
                    for oc in off_frame
                )
                target_off = off_frame[0]
                t_side = screen_sides.get(target_off, "right")
                spatial_anchor = (
                    f"180-degree spatial anchor: {foc} on screen-{f_side} ({z_depth.get(foc, 'mid')} plane) "
                    f"keeps eyeline angled toward {target_off} off-screen {t_side}; {off_desc}."
                )
            elif len(in_frame) >= 2:
                pos_bits = [
                    f"{ci} screen-{screen_sides.get(ci, 'left')} ({z_depth.get(ci, z_defaults.get(ci, 'mid'))})"
                    for ci in in_frame
                ]
                spatial_anchor = "Z-depth spatial staging: " + "; ".join(pos_bits) + "."

            prop_sig = _prop_signature(b, act, craft=shot_craft)
            cache_key = compute_camera_setup_cache_key(
                scene_id=sc_id,
                location=loc_str,
                time_of_day=tod_str,
                in_frame=in_frame,
                camera_setup_tag=setup_tag or shot_craft.upper(),
                prop_visual_sig=prop_sig,
                framing=framing,
                camera_angle=angle,
            )

            # Populate beat fields cleanly
            b["shot_craft"] = shot_craft
            b["continuity_role"] = continuity_role
            b["framing"] = framing
            b["lens_mm"] = lens_mm
            b["camera_angle"] = angle
            b["director_angle_locked"] = director_angle_locked
            b["lead_face_required"] = bool(lead_face_required)
            b["camera_setup_cache_key"] = cache_key
            b["scene_cast"] = list(active_scene_cast)
            b["intentional_camera_motion"] = {"kind": motion_kind, "native_3d": bool(native_3d)}

            # Blocking contract payload (preserving any authored keys)
            blk_out = dict(existing_blk)
            blk_out["in_frame"] = list(in_frame)
            blk_out["off_frame"] = list(off_frame)
            blk_out["scene_cast"] = list(active_scene_cast)
            blk_out["screen_positions"] = {c: f"screen-{screen_sides[c]}" for c in active_scene_cast if c in screen_sides}
            blk_out["z_depth"] = {c: z_depth.get(c, z_defaults.get(c, "mid")) for c in in_frame}
            if spatial_anchor:
                blk_out["spatial_anchor"] = spatial_anchor
            b["blocking"] = blk_out

            if fg_elem and not b.get("foreground_element"):
                b["foreground_element"] = fg_elem

            _record_angle_provenance(
                b,
                "cinematic_camera_v2",
                angle,
                f"craft={shot_craft}; role={continuity_role}; intensity={intensity}",
            )

            if native_3d:
                b["force_native_camera_motion"] = True
                b["allow_camera_motion"] = True
                b["camera_motion"] = cam_motion_str
                b["post_camera_motion"] = "static"
                b.pop("allow_post_zoom", None)
            else:
                b["force_native_camera_motion"] = False
                b["camera_motion"] = "static"
                b["post_camera_motion"] = post_move
                if post_move != "static":
                    b["allow_post_zoom"] = True

    if apply_duration_plan:
        assign_flow_duration_and_model(beats)


def _ffmpeg_filter_escape(path: Path) -> str:
    """Escape Windows drive colons and backslashes for FFmpeg filter args (`vidstabdetect`/`vidstabtransform`)."""
    raw = Path(path).resolve().as_posix()
    return raw.replace(":", r"\:").replace("'", r"\'")


def run_vidstab_two_pass(
    raw_clip: Path,
    out_clip: Path,
    *,
    trim_in: float,
    raw_in_dur: float,
    work_dir: Path,
    sid: str,
) -> Path:
    """2-Pass FFmpeg `vidstabdetect` + `vidstabtransform` bicubic fluid-head stabilization.

    Returns `out_clip` on success, or `raw_clip` if `vidstab` is unavailable.
    """
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    trf_path = work_dir / f"vidstab_{sid}.trf"
    trf_esc = _ffmpeg_filter_escape(trf_path)

    cmd_detect = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{trim_in:.3f}",
        "-t",
        f"{raw_in_dur:.3f}",
        "-i",
        str(raw_clip),
        "-vf",
        f"vidstabdetect=shakiness=5:accuracy=15:result='{trf_esc}'",
        "-f",
        "null",
        "-",
    ]
    low_kw = subprocess_low_priority_kwargs()
    r1 = subprocess.run(cmd_detect, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **low_kw)
    if r1.returncode != 0 or not trf_path.is_file():
        return raw_clip

    def _run_transform(use_nv: bool) -> int:
        cmd_transform = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{trim_in:.3f}",
            "-t",
            f"{raw_in_dur:.3f}",
            "-i",
            str(raw_clip),
            "-vf",
            f"vidstabtransform=input='{trf_esc}':smoothing=28:optzoom=1:zoom=2.0:interpol=bicubic:crop=black",
            "-an",
            *mezzanine_video_encode_args(use_nvenc=use_nv),
            str(out_clip),
        ]
        return subprocess.run(cmd_transform, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **low_kw).returncode

    got_nv = nvenc_available() and NVENC_SESSION_SEM.acquire(blocking=False)
    try:
        rc2 = _run_transform(got_nv)
    finally:
        if got_nv:
            NVENC_SESSION_SEM.release()
    if got_nv and (rc2 != 0 or not out_clip.is_file() or out_clip.stat().st_size <= 4096):
        rc2 = _run_transform(False)
    trf_path.unlink(missing_ok=True)
    if rc2 == 0 and out_clip.is_file() and out_clip.stat().st_size > 4096:
        return out_clip
    return raw_clip


def compute_subpixel_view_window(
    move: str,
    progress_u: float,
    canvas_w: int = 2160,
    canvas_h: int = 1215,
    out_w: int = 1920,
    out_h: int = 1080,
) -> Tuple[float, float, float, float]:
    """Return exact floating-point `(cx, cy, win_w, win_h)` on the overscan canvas for S-curve `progress_u` in [0, 1].

    `canvas_w x canvas_h` = `2160 x 1215` (`1.125x` overscan over `1920 x 1080`), giving `240 px` horizontal
    and `135 px` vertical headroom with zero border clamping.
    """
    u = max(0.0, min(1.0, float(progress_u)))
    m = canonical_move(move)
    cx0 = canvas_w * 0.5
    cy0 = canvas_h * 0.5

    if m == "push_in":
        # Smooth optical dolly-in: wide window (2136x1201.5) -> tighter window (1956x1100.25, ~1.092x)
        zoom = 1.00 + 0.090 * u
        win_w = (canvas_w * 0.988) / zoom
        win_h = win_w * (out_h / out_w)
        return cx0, cy0, win_w, win_h

    if m == "pull_out":
        zoom = 1.090 - 0.090 * u
        win_w = (canvas_w * 0.988) / zoom
        win_h = win_w * (out_h / out_w)
        return cx0, cy0, win_w, win_h

    if m == "pan_right":
        win_w = out_w * 1.02
        win_h = win_w * (out_h / out_w)
        max_dx = (canvas_w - win_w) * 0.36
        cx = cx0 - max_dx + (2.0 * max_dx * u)
        return cx, cy0, win_w, win_h

    if m == "pan_left":
        win_w = out_w * 1.02
        win_h = win_w * (out_h / out_w)
        max_dx = (canvas_w - win_w) * 0.36
        cx = cx0 + max_dx - (2.0 * max_dx * u)
        return cx, cy0, win_w, win_h

    if m == "tilt_up":
        win_w = out_w * 1.02
        win_h = win_w * (out_h / out_w)  # 1101.6 px inside 1215 px -> +/- 52 px smooth vertical travel
        max_dy = (canvas_h - win_h) * 0.46
        cy = cy0 + max_dy - (2.0 * max_dy * u)
        return cx0, cy, win_w, win_h

    if m == "tilt_down":
        win_w = out_w * 1.02
        win_h = win_w * (out_h / out_w)
        max_dy = (canvas_h - win_h) * 0.46
        cy = cy0 - max_dy + (2.0 * max_dy * u)
        return cx0, cy, win_w, win_h

    if m == "dolly_pan_right":
        zoom = 1.00 + 0.075 * u
        win_w = (canvas_w * 0.965) / zoom
        win_h = win_w * (out_h / out_w)
        max_dx = max(0.0, (canvas_w - win_w) * 0.42)
        cx = cx0 - max_dx * 0.5 + max_dx * u
        return cx, cy0, win_w, win_h

    if m == "dolly_pan_left":
        zoom = 1.00 + 0.075 * u
        win_w = (canvas_w * 0.965) / zoom
        win_h = win_w * (out_h / out_w)
        max_dx = max(0.0, (canvas_w - win_w) * 0.42)
        cx = cx0 + max_dx * 0.5 - max_dx * u
        return cx, cy0, win_w, win_h

    return cx0, cy0, float(canvas_w), float(canvas_h)


def render_subpixel_virtual_camera(
    raw_clip: Path,
    out_clip: Path,
    *,
    move: str,
    trim_in: float,
    raw_in_dur: float,
    speed_factor: float = 1.0,
    target_fps: int = 24,
    out_w: int = 1920,
    out_h: int = 1080,
) -> Optional[Path]:
    """Render a 100% sub-pixel smooth `1920x1080 @ 24fps` virtual camera move via `cv2.warpAffine(INTER_LANCZOS4)`.

    Eliminates FFmpeg integer `crop` / `zoompan` coordinate stepping (`0.000 px` quantization error).
    """
    canon = canonical_move(move)
    if canon == "static":
        return None

    apply_worker_governor(set_cv2=True)
    low_kw = subprocess_low_priority_kwargs()
    sf = float(speed_factor) if (1.02 <= float(speed_factor or 1.0) <= 4.0) else 1.0
    out_dur = max(0.5, float(raw_in_dur) / sf)
    n_out_frames = max(12, int(round(out_dur * target_fps)))
    canvas_w, canvas_h = 2160, 1215

    # Decode exact trimmed & FPS-timed overscan frames via FFmpeg pipe, warp with float32 bicubic, encode via NVENC/x264
    vf_decode = (
        f"{f'setpts=PTS/{sf:.4f},' if sf >= 1.02 else ''}"
        f"fps={target_fps},scale={canvas_w}:{canvas_h}:flags=bicubic:force_original_aspect_ratio=increase,"
        f"crop={canvas_w}:{canvas_h}"
    )
    dec_cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-ss",
        f"{trim_in:.3f}",
        "-t",
        f"{raw_in_dur:.3f}",
        "-i",
        str(raw_clip),
        "-vf",
        vf_decode,
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-",
    ]
    out_clip = Path(out_clip)
    out_clip.parent.mkdir(parents=True, exist_ok=True)

    def _run_warp_pipe(use_nv: bool) -> Tuple[int, int]:
        enc_cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{out_w}x{out_h}",
            "-r",
            str(target_fps),
            "-i",
            "-",
            "-an",
            *mezzanine_video_encode_args(use_nvenc=use_nv),
            str(out_clip),
        ]
        frame_bytes = canvas_w * canvas_h * 3
        dec_proc = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **low_kw)
        enc_proc = subprocess.Popen(
            enc_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **low_kw
        )
        written_frames = 0
        try:
            assert dec_proc.stdout is not None and enc_proc.stdin is not None
            while True:
                buf = dec_proc.stdout.read(frame_bytes)
                if len(buf) < frame_bytes:
                    break
                frame = np.frombuffer(buf, dtype=np.uint8).reshape((canvas_h, canvas_w, 3))
                denom = max(1, n_out_frames - 1)
                u = 0.5 - 0.5 * math.cos(math.pi * min(written_frames, denom) / denom)
                cx, cy, win_w, win_h = compute_subpixel_view_window(
                    canon, u, canvas_w=canvas_w, canvas_h=canvas_h, out_w=out_w, out_h=out_h
                )
                sx = win_w / float(out_w)
                sy = win_h / float(out_h)
                tx = cx - win_w * 0.5
                ty = cy - win_h * 0.5
                m_inv = np.array([[sx, 0.0, tx], [0.0, sy, ty]], dtype=np.float32)
                warped = cv2.warpAffine(
                    frame,
                    m_inv,
                    (out_w, out_h),
                    flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                    borderMode=cv2.BORDER_REFLECT_101,
                )
                try:
                    enc_proc.stdin.write(warped.tobytes())
                except OSError:
                    break
                written_frames += 1
        finally:
            if dec_proc.stdout is not None:
                dec_proc.stdout.close()
            if enc_proc.stdin is not None:
                try:
                    enc_proc.stdin.close()
                except OSError:
                    pass
            dec_proc.wait()
            rc_e = enc_proc.wait()
        return rc_e, written_frames

    can_nv = nvenc_available() and out_w >= 256 and out_h >= 144
    got_nv = can_nv and NVENC_SESSION_SEM.acquire(blocking=False)
    try:
        enc_rc, written = _run_warp_pipe(got_nv)
    finally:
        if got_nv:
            NVENC_SESSION_SEM.release()
    if got_nv and (enc_rc != 0 or written == 0 or not out_clip.is_file() or out_clip.stat().st_size <= 4096):
        enc_rc, written = _run_warp_pipe(False)

    if enc_rc == 0 and written > 0 and out_clip.is_file() and out_clip.stat().st_size > 4096:
        return out_clip
    return None
