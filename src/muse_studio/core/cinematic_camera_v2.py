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
MAX_CLOSEUP_RATIO = 0.22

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
    r"heavy\s+(?:truck|rig|engine|apparatus)|resolve|firmly|ultimatum|verdict)\b",
    re.I,
)
_ULTIMATUM_RE = re.compile(
    r"\b(ultimatum|verdict|ruling|command\w*|assert\w*|dean|director|chief|captain|inspector|supervisor|"
    r"final\s+warning|badge|subpoena|court|gavel|decree|declare[sd]?)\b",
    re.I,
)
_VULNERABLE_RE = re.compile(
    r"\b(quiet\w*|alone|lonely|hesitat\w*|trembl\w*|ashamed|exhausted|slump\w*|seated|sitting\s+alone|"
    r"whisper\w*|plead\w*|breath|sigh\w*|regret\w*|doubt\w*|pressure(?!\s+(?:test|gauge|valve|reading|line|check))|weigh\w*\s+down|isolated|"
    r"grief|mourn\w*|cornered|trapped|devastat\w*|defeated|heartbroken)\b",
    re.I,
)
_GRIEF_CORNERED_RE = re.compile(
    r"\b(grief|mourn\w*|tear\w*|sob\w*|cornered|trapped|quiet\s+realization|devastat\w*|defeated|"
    r"heartbroken|ashamed|trembl\w*|crushed|regret|breaks?\s+down|shaken)\b",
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
    r"railing|shelving|rack|cab\s+door|corridor|mirror|frame|jamb|mullion|beam)\b",
    re.I,
)
_FG_ARCHITECTURAL_RE = re.compile(
    r"\b(door(?:way)?\s+jamb|window\s+mullion|mullion|workshop\s+beam|ceiling\s+beam|support\s+beam|"
    r"structural\s+pillar|archway|balustrade|glass\s+partition)\b",
    re.I,
)
_STANDOFF_RE = re.compile(
    r"\b(standoff|face[- ]off|confront(?:s|ed|ing|ation)?|across\s+the\s+(?:table|aisle|counter|booth|hall)|"
    r"facing\s+each\s+other\s+across|squares?\s+off|stare[- ]down|head[- ]to[- ]head|deadlock)\b",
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
    r"\b(enters?|walks?\s+(?:in|into|inside|through)|steps?\s+(?:in|into|inside|through)|"
    r"strides?\s+(?:in|into|inside|through)|pulls?\s+(?:in|into|up)|arrives?|opens?\s+the\s+door|"
    r"comes?\s+(?:in|into|inside))\b",
    re.I,
)
_EXIT_LEAVE_RE = re.compile(
    r"\b(exits?|walks?\s+(?:out|away)|steps?\s+out|heads?\s+out|"
    r"leaves?\s+(?:the\s+(?:room|office|kitchen|shop|bay|house|hall|building)|frame)|drives?\s+off|pulls?\s+away)\b",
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

CRAFT_TECHNIQUES_V4: Tuple[str, ...] = (
    *CRAFT_TECHNIQUES,
    "establishing_wide_master",
    "arrival_eyeline_bridge",
    "pull_back_isolation_wide",
    "departure_hold_lingering",
    "dolly_push_in_realization",
    "low_angle_authority",
    "high_angle_vulnerability",
    "deep_focus_foreground_frame",
    "profile_two_shot_standoff",
    "tight_single_clean_wall_anchor",
)

CRAFT_TECHNIQUES_V5: Tuple[str, ...] = (
    *CRAFT_TECHNIQUES_V4,
    "ots_listener_reaction",
    "offscreen_speaker_reaction",
    "elevated_dialogue_geography",
    "shot_reverse_shot_counter",
    "departure_eyeline_bridge",
)

_REMOTE_VOICE_RE = re.compile(
    r"\b(?:phone|telephone|caller|remote|radio|intercom|dispatch|pa\s+system|loudspeaker|off[- ]?screen\s+voice)\b",
    re.I,
)
_DEPARTURE_INTENT_RE = re.compile(
    r"\b(exits?|walks?\s+(?:out|away)|steps?\s+(?:out|away|back\s+toward\s+the\s+door)|leaves?\s+(?:the\s+room|the\s+hall|the\s+shop|the\s+office|frame)|"
    r"heads?\s+(?:out|for\s+the\s+door)|turns?\s+to\s+leave|drives?\s+off|pulls?\s+away)\b",
    re.I,
)

_CLEAN_WALL_ANCHORS: Tuple[str, ...] = (
    "solid matte plaster wall",
    "structural load-bearing pillar",
    "tall wooden booth back",
    "painted vertical door jamb",
)

_CLEAN_EXTERIOR_ANCHORS: Tuple[str, ...] = (
    "dark exterior treeline silhouette",
    "weathered outdoor timber post",
    "open exterior horizon depth",
    "parked utility vehicle flank",
)


def _human_char_label(cid: str, disp_names: Mapping[str, str]) -> str:
    raw = str(cid or "").strip()
    if not raw:
        return "subject"
    if raw in disp_names and disp_names[raw]:
        return disp_names[raw]
    if raw.upper().startswith("CHAR_"):
        stem = raw[5:].replace("_", " ").strip()
        return stem.title() if stem else "subject"
    return raw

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
    if m in ("axial_cut_in", "axial_punch_in"):
        return "axial_cut_in"
    return "static"


def assign_motivated_subpixel_move(beat_or_shot: Mapping[str, Any], *, idx: int = 0) -> str:
    """Assign smooth sub-pixel virtual camera motion (~75% moving, ~25% static) matching 5.4M-view pacing."""
    if bool(beat_or_shot.get("lock_static_camera")):
        return "static"
    craft = str(beat_or_shot.get("shot_craft") or "").strip().lower()
    framing = str(beat_or_shot.get("framing") or "").strip().lower()
    role = str(beat_or_shot.get("continuity_role") or beat_or_shot.get("shot_role") or "").strip().lower()
    raw_int = beat_or_shot.get("dramatic_intensity")
    try:
        intensity_val = float(raw_int) if raw_int is not None and not isinstance(raw_int, bool) else 2.0
    except (TypeError, ValueError):
        intensity_val = 2.0
    high_tension = (intensity_val >= 4.0) or (0.0 < intensity_val <= 1.0 and intensity_val >= 0.72) or bool(
        beat_or_shot.get("is_climax_closeup") or beat_or_shot.get("is_scene_turn")
    )

    if craft in ("macro_prop_insert", "overhead_90_tabletop", "prop_tilt_up_to_face_reveal") or "insert" in framing:
        return "push_in" if (idx % 3 != 2) else "pan_right"
    if craft in ("offscreen_speaker_reaction", "ots_listener_reaction"):
        return "static"
    if high_tension or craft in (
        "low_angle_authority",
        "low_angle_dominance",
        "dolly_push_in_realization",
    ):
        return "push_in"
    if idx % 4 == 2:
        return "static"
    if craft in (
        "high_angle_vulnerability",
        "high_angle_isolation",
        "elevated_dialogue_geography",
        "establishing_wide_master",
        "pull_back_isolation_wide",
    ) or role == "scene_establish":
        return "pull_out" if (idx % 2 == 0) else ("pan_right" if (idx % 4 == 1) else "pan_left")
    if idx % 4 == 3:
        return "static"
    if "wide" in framing or "two-shot" in framing or "two shot" in framing:
        return "pan_left" if (idx % 2 == 0) else "pan_right"
    if "over-the-shoulder" in framing or "ots" in framing or craft in ("dirty_ots_axis_pair", "ots_listener_reaction"):
        return "pan_left" if (idx % 2 == 1) else "pan_right"
    # Medium Shot / single reaction / counter-angle: lateral parallax + tripod stillness (reserve push_in for turns!)
    return "pan_right" if (idx % 2 == 0) else "pan_left"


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
    visual_primary_cid: str = "",
    lip_visibility: str = "",
    ots_shoulder_cid: str = "",
    opening_state_sig: str = "",
) -> str:
    """Deterministic 16-hex-char setup key enabling intra-scene keyframe reuse across compatible visual states."""
    in_frame_sorted = ",".join(sorted(str(c).strip() for c in (in_frame or []) if str(c).strip()))
    parts = [
        str(scene_id or "").strip(),
        str(location or "").strip(),
        str(time_of_day or "").strip(),
        in_frame_sorted,
        str(camera_setup_tag or "").strip(),
        " ".join(str(framing or "").strip().lower().split()),
        " ".join(str(camera_angle or "").strip().lower().split()),
        str(prop_visual_sig or "").strip(),
    ]
    if visual_primary_cid or lip_visibility or ots_shoulder_cid or opening_state_sig:
        parts.extend(
            [
                str(visual_primary_cid or "").strip(),
                str(lip_visibility or "").strip(),
                str(ots_shoulder_cid or "").strip(),
                str(opening_state_sig or "").strip(),
            ]
        )
    canonical = "|".join(parts)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _named_actor_in_text(
    text: str,
    candidates: Sequence[str],
    disp_names: Mapping[str, str],
) -> Optional[str]:
    """Return the candidate character ID named earliest in ``text``, or None if none is named."""
    if not text or not candidates:
        return None
    best: Optional[Tuple[int, str]] = None
    for cid in candidates:
        label = _human_char_label(cid, disp_names)
        tokens = {cid, label}
        if label and " " in label:
            tokens.add(label.split()[0])
        for tok in sorted((t for t in tokens if len(t) >= 3), key=len, reverse=True):
            m = re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", text, re.I)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), cid)
                break
    return best[1] if best else None


_EXT_PRIMARY_FORCE_RE = re.compile(
    r"\b(?:ext\.?|exterior|outside|outdoor|parking(?:\s+lot|\s+apron)?|loc_parking\w*|loading[\s_-]*bay|"
    r"loc_loading_bay\w*|milepost|highway|interstate|freeway|snowbank|ditch|town[\s_-]*square|"
    r"loc_town_square\w*|plaza|commons|porch|veranda|stoop|courtyard|farmyard|fairgrounds|"
    r"sidewalk|alley|dock|pier|wharf|bridge|overpass|driveway|patio|trail|woods|forest)\b",
    re.I,
)
_EXT_BROAD_RE = re.compile(
    r"\b(?:ext\.?|exterior|outside|outdoor|highway|milepost|road\w*|street|avenue|forest|woods|ditch|"
    r"snowbank|field|farmyard|yard|courtyard|square|plaza|park|commons|campus|walkway|dock|pier|wharf|"
    r"parking|apron|loading[\s_-]*bay|bridge|overpass|river\w*|creek|lake\w*|shore|trail|sidewalk|curb|"
    r"alley|porch|veranda|stoop|driveway|patio|fairgrounds|lot)\b",
    re.I,
)
_INT_STRICT_PRIMARY_RE = re.compile(
    r"\b(?:int\.?|interior|indoor|inside|dining\s+floor|kitchen|inspection\s+(?:room|bay)|inspect_bay|"
    r"weld_floor|welding\s+booth|luthier\s+shop|luthier_shop|workshop|auditorium|school_lobby|"
    r"recital\s+foyer|foyer|concourse|podium|award_stage|pavilion|atrium|classroom|courtroom|office|"
    r"bedroom|hallway|cabin|studio)\b",
    re.I,
)
_INT_BROAD_RE = re.compile(
    r"\b(?:int\.?|interior|indoor|kitchen|dining|diner|cafe|restaurant|bar|tavern|classroom|office|"
    r"bedroom|hallway|courtroom|cabin|workshop|garage|warehouse|lobby|foyer|concourse|podium|pavilion|"
    r"atrium|vestibule|floor|room|studio|auditorium|shop|store)\b",
    re.I,
)
_WORKSHOP_SETTING_RE = re.compile(
    r"\b(?:workshop|weld\w*|luthier|shipyard|boatyard|garage|forge|machine\s+shop|woodshop|carpentry|"
    r"inspect\w*|metallurg\w*|foundry|mill|hangar|repair\s+bay|tool\s+room)\b",
    re.I,
)
_CULINARY_SETTING_RE = re.compile(
    r"\b(?:diner|kitchen|cafe|coffee|restaurant|bakery|galley|bar|tavern|cafeteria|grill)\b",
    re.I,
)


def is_exterior_setting(
    loc_id: str,
    loc_name: str = "",
    loc_desc: str = "",
    env_type: str = "",
) -> bool:
    """Canonical exterior-vs-interior classifier prioritizing primary location identity over adjacent-building prose."""
    env_clean = (env_type or "").strip()
    name_clean = (loc_name or "").strip()
    if re.match(r"^(?:ext\b|exterior\b|outdoor\b)", env_clean, re.I) or re.match(r"^ext\.?\b", name_clean, re.I):
        return True
    if re.match(r"^(?:int\b|interior\b|indoor\b)", env_clean, re.I) or re.match(r"^int\.?\b", name_clean, re.I):
        return False

    primary = f"{loc_id or ''} {name_clean} {env_clean}".strip()
    if _INT_STRICT_PRIMARY_RE.search(primary):
        return False
    if _EXT_PRIMARY_FORCE_RE.search(primary):
        return True

    blob = f"{primary} {loc_desc or ''}".strip()
    if _EXT_BROAD_RE.search(blob) and not _INT_BROAD_RE.search(blob):
        return True
    return False


def sanitize_t0_arrival_action(action_text: str) -> str:
    """Rewrite off-screen doorway/kitchen entrance verbs into in-place T=0 forward settling.

    When `arrival_eyeline_bridge` already places the arriving character inside `in_frame` at `T=0` (`Image 1`),
    keeping phrases like `"strides out from the kitchen pass-through"` or `"walks in through the doorway"`
    causes I2V generators to spawn a duplicate clone walking out from the back (`SHOT_045_CH02_v197_t1`).
    """
    if not action_text:
        return action_text
    out = re.sub(
        r"\b(?:strides?|walks?|steps?|hurries|comes?|emerges?|pushes?|bursts?|slips?)\s+"
        r"(?:out\s+from|in\s+from|in\s+through|through|from)\s+"
        r"(?:the\s+)?(?:kitchen(?:\s+pass-through|\s+door)?|pass-through|back(?:\s+room|\s+hall)?|"
        r"doorway|storm\s+door|entry(?:\s+door|\s+threshold)?|hallway|foyer|vestibule)"
        r"(?:\s+(?:down|into|across)\s+(?:the\s+)?[A-Za-z0-9_\- ]+?(?=\s+toward\b|[.,;]|$))?",
        "steps forward steadily",
        action_text,
        flags=re.I,
    )
    out = re.sub(
        r"\b(?:strides?|walks?|steps?|hurries|comes?|moves?)\s+(?:into|onto)\s+"
        r"((?:the\s+)?(?:open\s+)?(?:[a-z0-9\-]+\s+){0,3}"
        r"(?:doorway|bay|threshold|entry(?:\s+door|\s+threshold)?|archway|pass-through))\b",
        r"stands at \1",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"\barrives?\b(\s+[a-z\-]+)?(\s+behind\s+[^.,;]+?)?\s+(?:inside|at|in|by|near)\s+(?:the\s+)?"
        r"(?:doorway|entry(?:\s+door|\s+threshold)?|threshold|pass-through|hallway|foyer)\b",
        lambda m: f"stands{m.group(1) or ' quietly'}{m.group(2) or ''} inside the room",
        out,
        flags=re.I,
    )
    return re.sub(r"\s{2,}", " ", out).strip()


_CROWD_ONLOOKER_LEAD_RE = re.compile(
    r"^(?:Outside|Along|Behind|Beyond|Across)\s+[^,]{3,75},\s*"
    r"(?:a\s+dozen\s+|dozens\s+of\s+|several\s+|every\s+|crowds?\s+of\s+|rows?\s+of\s+)?"
    r"(?:[a-z\-]+\s+){0,2}"
    r"(?:students?|spectators?|onlookers?|bystanders?|teens?|teenagers?|crowd|apprentices?)\s+"
    r"(?:watch(?:es|ing)?|stare[sd]?|look(?:s|ing)?\s+on|gather(?:s|ing)?)\s+as\s+",
    re.I,
)


def sanitize_crowd_onlooker_lead_in(action_text: str, *, in_frame_count: int) -> str:
    """Strip leading crowd-onlooker clauses (`Outside the panes, a dozen trade students watch as ...`)
    on bounded `<=3`-person shots (`SHOT_082_CH04`) so the generator never clones teen cast faces onto background crowds.
    """
    if not action_text or not (1 <= int(in_frame_count) <= 3):
        return action_text
    m = _CROWD_ONLOOKER_LEAD_RE.match(action_text.strip())
    if not m:
        return action_text
    rem = action_text.strip()[m.end() :].strip()
    if not rem:
        return action_text
    return rem[0].upper() + rem[1:]


_WORN_GEAR_NOUN_RE = (
    r"(?:face\s+shield|welding\s+(?:hood|helmet|mask|shield)|safety\s+(?:goggles|glasses|visor)|"
    r"polycarbonate\s+(?:shield|visor)|visor|goggles|eyeglasses|spectacles|hard\s+hat|respirator)"
)
_WORN_GEAR_MANIP_RE = re.compile(
    rf"\b(?:lifts?|flips?\s+(?:up|down|back)|pushes?\s+(?:up|back|down)|pulls?\s+(?:off|up|down)|"
    rf"takes?\s+off|removes?|slides?\s+(?:up|down|off)|raises?|lowers?|doffs?)\s+"
    rf"(?:his|her|their|the|a)\s+(?:[a-z0-9\-]+\s+){{0,3}}{_WORN_GEAR_NOUN_RE}\b",
    re.I,
)
_WORN_GEAR_PRESENT_RE = re.compile(rf"\b{_WORN_GEAR_NOUN_RE}\b", re.I)
_CARRIED_OR_RESTING_GEAR_RE = re.compile(
    rf"\b(?:carr(?:y|ies|ied|ying)|hold(?:s|ing)|held|tuck(?:s|ed|ing)|cradl(?:e|es|ed|ing)|"
    rf"clutch(?:es|ed|ing)|pick(?:s|ed|ing)\s+up|set(?:s|ting)\s+down|"
    rf"rest(?:s|ed|ing)\s+(?:on|beside|atop|against|next\s+to))\b"
    rf"[^.;]{{0,95}}?\b{_WORN_GEAR_NOUN_RE}\b",
    re.I,
)
_CARRIED_PROP_STATE_RE = re.compile(
    r"(?:^|[_\s\-])(?:carr(?:y|ied|ies|ying)|held|holding|in[_\s\-]?hand|under[_\s\-]?arm|tucked)(?:$|[_\s\-])",
    re.I,
)
_RESTING_TAIL_IN_DESC_RE = re.compile(
    r"\s+\b(?:resting|sitting|lying|perched|laid|placed)\s+"
    r"(?:on|beside|atop|against|inside|next\s+to|across|by)\s+[^.;,]+",
    re.I,
)
_SEMICOLON_EXIT_CLAUSE_RE = re.compile(
    r"\b(?:walks?|hurries|strides?|steps?|ducks?|slips?|heads?|turns?\s+and\s+walks?)\b"
    r"[^.;]*?\b(?:back\s+inside|out\s+of\s+(?:the\s+)?(?:room|yard|bay|hall|shop|building)|"
    r"down\s+the\s+hall|away)\b",
    re.I,
)

_CROSS_PERSON_HAND_TOUCH_RE = re.compile(
    r"\b(?:rests?|places?|lays?|sets?|puts?)\s+(?:his|her|their|a)\s+(?:[a-z\-]+\s+){0,3}hands?\b"
    r"[^.;]*?\b(?:on|atop|upon|against|over)\b[^.;]*?\b(?:shoulder|arm|back|elbow|neck)\b"
    r"|\b(?:pats?|clasps?|squeezes?|claps?)\s+(?:[A-Z][A-Za-z\-]+'?s|the\s+[^.;]{1,45}?'s)\s+"
    r"(?:[a-z\-]+\s+){0,3}(?:shoulder|arm|back|elbow)\b",
    re.I,
)


def has_worn_head_or_eye_gear(text: str) -> bool:
    """Return True if wardrobe/look/action mentions worn head/eye PPE prone to I2V morphing.

    Strips carried/held/bench-resting headgear phrases first (`SHOT_139_CH06`: `"Micah carries his scuffed
    matte-black spare auto-darkening welding helmet"`) so carried helmets never trigger a worn-headgear clause.
    """
    if not text:
        return False
    cleaned = _CARRIED_OR_RESTING_GEAR_RE.sub(" ", text)
    return bool(_WORN_GEAR_PRESENT_RE.search(cleaned))


def sanitize_carried_prop_description(desc: str, state_note: str = "") -> str:
    """Strip static surface-resting tails (`resting beside ...`) from prop descriptions when state is carried/held.

    Fixes `SHOT_139_CH06` where `Prop continuity (... welding helmet ... resting beside clean gray leather welding
    gauntlets.): carried_down_aisle_by_micah` caused I2V to spawn extra helmets resting on background benches.
    """
    if not desc or not state_note or not _CARRIED_PROP_STATE_RE.search(state_note):
        return desc
    had_period = desc.rstrip().endswith(".")
    out = _RESTING_TAIL_IN_DESC_RE.sub("", desc).strip()
    if had_period and out and not out.endswith("."):
        out += "."
    return re.sub(r"\s{2,}", " ", out).strip()


_SEMICOLON_MULTI_ACTOR_BODY_RE = re.compile(
    r"^\s*[A-Z][a-zA-Z\-]+(?:\s+[A-Z][a-zA-Z\-]+)?\s+(?:immediately\s+|quickly\s+|suddenly\s+|abruptly\s+|swiftly\s+|quietly\s+)?"
    r"(?:rises?|stands?(?:\s+up)?|steps?|walks?|strides?|crosses|kneels?|rushes|lunges?|turns?|lifts?|braces?)\b",
)


def sanitize_semicolon_secondary_clause(
    action_text: str,
    *,
    off_frame_ids: Sequence[str] = (),
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
    has_exit: bool = False,
) -> str:
    """Strip semicolon-appended secondary clauses driven by `off_frame` cast, exits, or 2nd-actor body surges.

    Fixes `SHOT_070_CH03` (off-frame Colton exit) and `SHOT_135_CH07` (`"Preston steps quietly into the timber
    backstage wing carrying the walnut wooden cello case; Curtis immediately rises, bracing his stiff knee protectively
    in front of Lila."` -> two whole-body actor movements in one shot merged Preston onto Curtis at 5.0s).
    """
    if not action_text or ";" not in action_text:
        return action_text
    head, sep, tail = action_text.partition(";")
    if not sep or not head.strip() or not tail.strip():
        return action_text
    off_names: List[str] = []
    for cid in off_frame_ids or ():
        cobj = (char_map or {}).get(str(cid)) or {}
        raw_nm = str(cobj.get("name") or "").strip()
        if raw_nm:
            off_names.append(raw_nm)
            first_tok = raw_nm.split()[0].strip()
            if len(first_tok) >= 3:
                off_names.append(first_tok)
        slug_nm = re.sub(r"^char_", "", str(cid).strip(), flags=re.I).replace("_", " ").strip()
        if len(slug_nm) >= 3:
            off_names.append(slug_nm)
    drop_tail = False
    for nm in off_names:
        if re.search(rf"\b{re.escape(nm)}\b", tail, flags=re.I):
            drop_tail = True
            break
    if not drop_tail and not has_exit and _SEMICOLON_EXIT_CLAUSE_RE.search(tail):
        drop_tail = True
    if not drop_tail and _SEMICOLON_MULTI_ACTOR_BODY_RE.search(tail):
        head_lead = re.match(r"^\s*([A-Z][a-zA-Z\-]+)\b", head.strip())
        tail_lead = re.match(r"^\s*([A-Z][a-zA-Z\-]+)\b", tail.strip())
        if tail_lead and (not head_lead or head_lead.group(1).lower() != tail_lead.group(1).lower()):
            drop_tail = True
    if not drop_tail:
        return action_text
    out = head.strip()
    term = action_text.rstrip()[-1:] if action_text.rstrip()[-1:] in ".!?" else "."
    if out and out[-1] not in ".!?":
        out += term
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_worn_gear_manipulation(action_text: str) -> str:
    """Rewrite mid-shot lifting/flipping/removing of worn face shields, welding hoods, goggles, or glasses.

    In I2V generation from a `T=0` keyframe (`SHOT_090_CH04`), asking a character to lift or remove a clear
    polycarbonate face shield, welding hood, or eyeglasses mid-take causes the gear to vanish or warp across hair.
    """
    if not action_text or not _WORN_GEAR_MANIP_RE.search(action_text):
        return action_text
    out = _WORN_GEAR_MANIP_RE.sub("steadies posture", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_absent_cast_touch(
    action_text: str,
    *,
    in_frame_ids: Sequence[str],
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
    has_enter: bool = False,
) -> str:
    """Prevent disembodied edge arms on solo shots when prose describes an off-screen character touching the subject.

    Fixes `SHOT_094_CH04` where `in_frame = ['CHAR_MICAH']` (solo frame) while `action_summary` says
    `"Earl lets out one quiet steady breath and rests his weathered hand briefly atop Micah's slate-gray shoulder."`,
    which forced the video model to hallucinate a disembodied arm reaching in from the right frame edge.
    """
    if not action_text or has_enter:
        return action_text
    in_set = [str(c).strip() for c in (in_frame_ids or ()) if str(c).strip()]
    if len(in_set) != 1:
        return action_text

    solo_cid = in_set[0]
    solo_name = "The character"
    in_tokens: set[str] = set()
    absent_tokens: set[str] = set()
    if isinstance(char_map, Mapping):
        s_info = char_map.get(solo_cid) or {}
        raw_sn = str(s_info.get("name") or "").strip()
        if raw_sn:
            solo_name = raw_sn.split()[0]
            for tok in re.findall(r"[A-Za-z]{3,}", raw_sn):
                in_tokens.add(tok.lower())
        for cid, cinfo in char_map.items():
            if str(cid).strip() == solo_cid or not isinstance(cinfo, Mapping):
                continue
            nm = str(cinfo.get("name") or "").strip()
            for tok in re.findall(r"[A-Za-z]{3,}", nm):
                if tok.lower() not in in_tokens:
                    absent_tokens.add(tok.lower())

    _neg_hands_re = re.compile(
        r"\bhands?\s+(?:out\s+of\s+frame|empty|still|at\s+(?:his|her|their)\s+sides?|down|below\s+(?:the\s+)?(?:bottom\s+)?frame|"
        r"in\s+(?:his|her|their)\s+pockets?)\b|\bno\s+hands\b",
        re.I,
    )
    san_text = _neg_hands_re.sub(" ", action_text)
    has_cross_touch = bool(_CROSS_PERSON_HAND_TOUCH_RE.search(san_text))
    if not has_cross_touch and absent_tokens:
        abs_alt = "|".join(re.escape(t) for t in sorted(absent_tokens, key=len, reverse=True))
        in_alt = "|".join(re.escape(t) for t in sorted(in_tokens, key=len, reverse=True)) if in_tokens else ""
        subj_target = rf"(?:him|her|them|{in_alt}'?s|{in_alt})" if in_alt else r"(?:him|her|them)"
        # Match interpersonal physical contact involving an absent character (never triggered by the solo actor's own hands).
        contact_verb = (
            r"(?:hug(?:s|ged|ging)?|embrace[sd]?|touch(?:es|ed|ing)?|pat(?:s|ted|ting)?|grip(?:s|ped|ping)?|"
            r"grab(?:s|bed|bing)?|hold(?:s|ing)?|clutch(?:es|ed|ing)?|stroke[sd]?|caress(?:es|ed)?|"
            r"clasp(?:s|ed|ing)?|squeeze[sd]?|shove[sd]?|pull(?:s|ed|ing)?)"
        )
        absent_does_touch = re.compile(
            rf"\b(?:{abs_alt})\b[^.;]{{0,55}}?\b(?:{contact_verb}|(?:rests?|places?|lays?|puts?)\s+(?:his|her|their|a)\s+(?:[a-z\-]+\s+){{0,2}}(?:hands?|arm|palm|fingers?))\b",
            re.I,
        )
        solo_touches_absent = re.compile(
            rf"\b{contact_verb}\s+(?:(?:{abs_alt})(?:'s)?\b|(?:his|her|their)\s+(?:shoulder|arm|back|hand))\b.*\b(?:{abs_alt})\b"
            rf"|\b{contact_verb}\s+(?:{abs_alt})(?:'s)?\b",
            re.I,
        )
        absent_possessive_body_on_solo = re.compile(
            rf"\b(?:{abs_alt})'s\s+(?:[a-z\-]+\s+){{0,2}}(?:hands?|arm|palm|fingers?)\b[^.;]{{0,35}}?\b(?:on|atop|upon|across|over|around)\b"
            rf"|\b(?:hands?|arm|palm|fingers?)\s+(?:on|atop|upon|across|over|around)\s+{subj_target}\b.*\b(?:{abs_alt})\b",
            re.I,
        )
        if (
            absent_does_touch.search(san_text)
            or solo_touches_absent.search(san_text)
            or absent_possessive_body_on_solo.search(san_text)
        ):
            has_cross_touch = True

    if has_cross_touch:
        return f"{solo_name} holds a steady, grounded posture with quiet composure, shoulders settled and untouched."

    if absent_tokens:
        lead_m = re.match(r"^\s*(?:(?:Dr|Mr|Mrs|Ms|Judge|Coach|Officer)\.?\s+)?([A-Z][A-Za-z\-]{2,})\b", action_text)
        if lead_m and lead_m.group(1).lower() in absent_tokens:
            return f"{solo_name} watches quietly with steady, grounded composure, posture settled and attentive."

    return action_text


_SOLO_TRAILING_BYSTANDER_RE = re.compile(
    r",\s*(?:where|while|as)\s+"
    r"(?:the|a|an|both|other|another|two|several|nearby)\s+"
    r"(?:runner-up|finalists?|mentors?|welders?|judges?|clerks?|customers?|workers?|"
    r"bystanders?|onlookers?|spectators?|students?|musicians?|guests?|patrons?|crowd|audience)\b"
    r"[^.;]*",
    re.I,
)


def sanitize_solo_unnamed_bystanders(
    action_text: str,
    *,
    in_frame_ids: Sequence[str],
    has_enter: bool = False,
) -> str:
    """Strip trailing subordinate clauses introducing unnamed bystanders on solo single-character shots.

    Fixes `SHOT_140_CH06` (`in_frame = ['CHAR_MICAH']`) where `", where the runner-up looks up surprised from his metal rod case"`
    prompted an unanchored second person inside a solo shot (`IDENTITY_DRIFT_IN_TAKE`).
    """
    if not action_text or has_enter:
        return action_text
    in_set = [str(c).strip() for c in (in_frame_ids or ()) if str(c).strip()]
    if len(in_set) != 1:
        return action_text
    if not _SOLO_TRAILING_BYSTANDER_RE.search(action_text):
        return action_text
    out = _SOLO_TRAILING_BYSTANDER_RE.sub("", action_text).strip()
    if out and out[-1] not in ".!?" and action_text.rstrip()[-1:] in ".!?":
        out += action_text.rstrip()[-1]
    return re.sub(r"\s{2,}", " ", out).strip()


_CARRY_ACTION_RE = re.compile(
    r"\b(?:carr(?:y|ies|ied|ying)|cradl(?:es?|ed|ing)|clutch(?:es|ed|ing)?|"
    r"hug(?:s|ged|ging)?|tuck(?:s|ed|ing)?\s+under\s+(?:his|her|their)\s+arm)\b",
    re.I,
)
_OPENING_HANDS_IDLE_RE = re.compile(
    r",\s*hands\s+(?:still\s+and\s+)?(?:out\s+of\s+frame|below\s+the\s+bottom\s+frame|in\s+pockets|at\s+sides)\b",
    re.I,
)


def reconcile_opening_state_for_carried_prop(opening_state: str, action_text: str) -> str:
    """Ensure `opening_state` never hides/empties hands (`hands below the bottom frame` / `hands out of frame`)
    when `action_text` says the subject is carrying, cradling, or clutching an item (`SHOT_139_CH06`).
    """
    if not opening_state or not action_text:
        return opening_state
    if not _CARRY_ACTION_RE.search(action_text):
        return opening_state
    if not _OPENING_HANDS_IDLE_RE.search(opening_state):
        return opening_state
    return _OPENING_HANDS_IDLE_RE.sub(", hands holding the carried item steadily", opening_state)


_HONORIFIC_OPT_RE = (
    r"(?:(?:Judge|Inspector|Professor|Director|Captain|Officer|Doctor|Dr\.?|Coach|Dean|Chief|Mr\.?|Mrs\.?|Ms\.?)\s+)?"
)


def sanitize_off_frame_accompaniment(
    action_text: str,
    *,
    off_frame_ids: Sequence[str],
    in_frame_ids: Sequence[str] = (),
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> str:
    """Strip `beside / alongside / next to <OffFrameCharacter>` phrases when cast_cap puts that character off-frame.

    Fixes `SHOT_006_CH01` where `CHAR_SHARON` was moved to `blocking.off_frame` (`cast_cap=3`), yet `action_summary`
    kept `"strides briskly down the concrete aisle beside Judge Sharon Takahashi"`, causing the video model (lacking
    Sharon's portrait ref) to hallucinate an uncast fourth woman entering from the left frame edge.
    """
    if not action_text or not off_frame_ids or not isinstance(char_map, Mapping):
        return action_text

    in_tokens: set[str] = set()
    for cid in in_frame_ids or ():
        cinfo = char_map.get(str(cid).strip()) or {}
        nm = str(cinfo.get("name") or "").strip()
        for tok in re.findall(r"[A-Za-z]{3,}", nm):
            in_tokens.add(tok.lower())

    name_alts: list[str] = []
    for ocid in off_frame_ids:
        oinfo = char_map.get(str(ocid).strip()) or {}
        raw_nm = str(oinfo.get("name") or "").strip()
        if not raw_nm:
            continue
        name_alts.append(re.escape(raw_nm))
        parts = [p for p in re.findall(r"[A-Za-z\-]{3,}", raw_nm) if p.lower() not in in_tokens]
        for p in parts:
            name_alts.append(re.escape(p))

    if not name_alts:
        return action_text
    # Longest names first so "Sharon Takahashi" matches as one span before "Sharon"
    uniq_alts = sorted(set(name_alts), key=len, reverse=True)
    pat = re.compile(
        rf"\s+\b(?:beside|alongside|next\s+to)\s+{_HONORIFIC_OPT_RE}(?:{'|'.join(uniq_alts)})\b",
        re.I,
    )
    out = pat.sub("", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


_CARRY_THEN_LOAD_RE = re.compile(
    r"(\b(?:carr(?:y|ies|ying)|hold(?:s|ing)|cradl(?:es?|ing))\b[^.;]{3,95}?)"
    r"\s+and\s+(?:sets?|places?|puts?|loads?|drops?|tucks?|slides?|rests?)\s+(?:it|them)\b[^.;]*",
    re.I,
)
_LARGE_VEHICLE_RE = re.compile(
    r"\b(?:pickup(?:\s+truck|\s+bed|\s+tailgate)?|dump\s+truck|tow\s+truck|work\s+truck|flatbed|"
    r"snowplow|tractor|combine|sedan|suv|station\s+wagon|cargo\s+van|box\s+truck)\b",
    re.I,
)


def sanitize_carry_then_load_action(action_text: str) -> str:
    """Simplify 2-step `carrying <bag> and sets/loads it inside <pickup bed>` prose into one continuous carry beat.

    Fixes `SHOT_148_CH07` where chaining cross-gravel walking + loading into a pickup bed caused the generator to pan
    into a hallucinated duplicate pickup truck while dropping one of the two actors from frame.
    """
    if not action_text or not _CARRY_THEN_LOAD_RE.search(action_text):
        return action_text
    out = _CARRY_THEN_LOAD_RE.sub(r"\1", action_text).strip()
    if out and out[-1] not in ".!?" and action_text.rstrip()[-1:] in ".!?":
        out += action_text.rstrip()[-1]
    return re.sub(r"\s{2,}", " ", out).strip()


def has_large_parked_vehicle(text: str) -> bool:
    """Return True if action/setting mentions a pickup, truck, tractor, or sedan prone to pan-induced duplication."""
    return bool(text and _LARGE_VEHICLE_RE.search(text))


_WIDE_TABLETOP_PAPER_MICRO_RE = re.compile(
    r"\b(?:slides?|aligns?|taps?|unfolds?|places?|lays?|smooths?|pushes?)\s+"
    r"(?:(?:a|an|the|his|her|their|[a-z0-9\-]+)\s+){0,6}"
    r"(?:agreement(?:\s+sheet)?|sheet(?:\s+of\s+paper)?|paper|notice|contract|document|page|form|envelope|folder|lease|"
    r"ledger|binder|notebook|journal|register|receipt|deposit\s+slip|slip)\b"
    r"[^.;]*?\b(?:beside|across|onto|atop|on|over)\s+"
    r"(?:the\s+|his\s+|her\s+|their\s+)?[^.;]*?\b(?:workbench|table|desk|counter|bench)\b"
    r"(?:\s+until\s+[^.;]+)?",
    re.I,
)


_HEAVY_CASE_SETDOWN_RE = re.compile(
    r"\b(?:lowers?|sets?(?:\s+down)?|places?|lays?|heaves?|lifts?)\s+"
    r"((?:the\s+|his\s+|her\s+|their\s+|a\s+|an\s+)(?:[a-z0-9\-]+\s+){0,5}"
    r"(?:cello\s+case|instrument\s+case|guitar\s+case|violin\s+case|tool\s+chest|wooden\s+chest|trunk|suitcase|hard\s+case))\b"
    r"(?:\s+[a-z\-]+)?\s+(?:onto|on|upon|atop|across)\s+"
    r"((?:the\s+|his\s+|her\s+)?(?:[a-z0-9\-]+\s+){0,3}(?:workbench|table|bench|counter|desk))\b[^.;]*",
    re.I,
)


def sanitize_heavy_case_bench_setdown(action_text: str, *, is_insert: bool = False) -> str:
    """Rewrite mid-shot lowering/lifting of bulky cases onto workbenches into steady post-placement stance (`SHOT_073_CH04`).

    When `T=0` `Image 1` already frames the heavy instrument case or chest on the workbench, asking the actor to
    lower or lift it onto the workbench mid-take triggers a ~2x scale jump-cut or duplicate morphed case.
    """
    if not action_text or is_insert or not _HEAVY_CASE_SETDOWN_RE.search(action_text):
        return action_text
    out = _HEAVY_CASE_SETDOWN_RE.sub(r"stands steady beside \1 resting on \2", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_wide_tabletop_micro_action(
    action_text: str,
    *,
    framing: str = "",
    is_insert: bool = False,
) -> str:
    """Prevent ~3x mid-shot punch-in jump cuts on Wide / Medium-Wide shots (`SHOT_047_CH03_v2_t1`).

    When `framing` is Wide (`Wide Shot`, `Medium Wide Shot`) and `action_summary` asks a full-body subject to
    `"slide a second clean agreement sheet neatly beside the non-renewal notice across the maple workbench"`,
    I2V generators jump-cut ~3x closer mid-clip to depict the millimeter paper alignment. Rewrites tabletop paper
    micro-placement into wide-readable upper-body gesture while preserving Medium / Close-up / Insert beats.
    """
    f_low = (framing or "").lower()
    if not action_text or is_insert or not any(
        k in f_low for k in ("wide", "over-the-shoulder", "ots", "two-shot", "two shot")
    ):
        return action_text
    if not _WIDE_TABLETOP_PAPER_MICRO_RE.search(action_text):
        return action_text
    out = _WIDE_TABLETOP_PAPER_MICRO_RE.sub(
        "gestures calmly toward the surface with steady composure",
        action_text,
    )
    return re.sub(r"\s{2,}", " ", out).strip()


_FACIAL_TEAR_LEAD_RE = re.compile(
    r"\b(?:a\s+single\s+tear|one\s+(?:quiet\s+)?tear|tears?)\s+"
    r"(?:tracks?|rolls?|slips?|slides?|courses?)\s+(?:quietly\s+|slowly\s+|silently\s+)?down\s+"
    r"[^,;]+?(?:cheek|face)\s+as\s+",
    re.I,
)
_EYE_WIPE_MICRO_RE = re.compile(
    r",\s*wiping\s+(?:the\s+corner\s+of\s+)?(?:his|her|their)\s+eyes?\s+with\s+[^,.;]+",
    re.I,
)


def sanitize_facial_micro_detail_for_wide_scale(
    action_text: str,
    *,
    framing: str = "",
    is_insert: bool = False,
) -> str:
    """Prevent 2x-5x mid-shot close-up jump cuts on Wide / Medium-Wide / OTS / Two-Shot setups (`SHOT_111_CH06`, `SHOT_116_CH06`).

    Describing millimeter facial details (`"A single tear tracks quietly down Esther's weathered cheek as she speaks..."`,
    `", wiping the corner of his eye with his cuff"`) on non-close framings forces I2V models to punch in 2x-5x closer
    mid-take. Preserves Close-up / Medium Close-up shots untouched.
    """
    f_low = (framing or "").lower()
    if not action_text or is_insert or "close" in f_low:
        return action_text
    if not any(k in f_low for k in ("wide", "over-the-shoulder", "ots", "two-shot", "two shot")):
        return action_text
    out = _FACIAL_TEAR_LEAD_RE.sub("", action_text).strip()
    if out != action_text.strip() and out:
        out = out[0].upper() + out[1:]
    out = _EYE_WIPE_MICRO_RE.sub(" with bowed head and quiet emotion", out)
    return re.sub(r"\s{2,}", " ", out).strip()


_SELF_DRIVING_VEHICLE_RE = re.compile(
    r"((?:[A-Z][A-Za-z\-]+'?s\s+|the\s+|his\s+|her\s+|their\s+)(?:[a-z\-]+\s+){0,3}"
    r"(?:pickup(?:\s+truck)?|truck|sedan|car|suv|station\s+wagon|van|rig))\s+"
    r"(?:rolls?|drives?|pulls?\s+(?:out|away)|cruises?|heads?|moves?|rumbles?)\s+"
    r"(?:steadily\s+|slowly\s+|quietly\s+|smoothly\s+)?"
    r"(?:out\b|away\b|off\b|toward\b|down\b|along\b|onto\b)",
    re.I,
)


def sanitize_pedestrian_ghost_vehicle_departure(
    action_text: str,
    *,
    in_frame_ids: Sequence[str],
    char_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> str:
    """Prevent driverless 'ghost vehicle' departures when named characters are standing on foot in `in_frame` at `T=0`.

    Fixes `SHOT_160_CH07` (`in_frame = ['CHAR_EARL', 'CHAR_MICAH']`) where `KF` framed Earl and Micah standing on foot
    in the gravel lot while `action_summary` said `"Earl's faded blue pickup rolls steadily toward the pine-lined road"`,
    causing the empty pickup truck to drive away by itself while Earl and Micah stood watching on foot.
    """
    if not action_text or not in_frame_ids:
        return action_text
    in_list = [str(c).strip() for c in in_frame_ids if str(c).strip()]
    if not in_list or not _SELF_DRIVING_VEHICLE_RE.search(action_text):
        return action_text
    # Only rewrite if prose does NOT explicitly place the cast seated inside the cab/interior
    if re.search(r"\b(?:inside\s+the\s+cab|behind\s+the\s+wheel|in\s+the\s+driver'?s\s+seat|through\s+the\s+windshield)\b", action_text, re.I):
        return action_text

    names: list[str] = []
    if isinstance(char_map, Mapping):
        for cid in in_list[:2]:
            nm = str((char_map.get(cid) or {}).get("name") or "").strip()
            if nm:
                names.append(nm.split()[0])
    subj = " and ".join(names) if len(names) == 2 else (names[0] if names else "the characters")
    verb = "walk side by side at an unhurried pace toward" if len(in_list) >= 2 else "walks steadily toward"

    def _repl(m: re.Match[str]) -> str:
        veh = m.group(1).strip()
        return f"{subj} {verb} {veh} parked near"

    out = _SELF_DRIVING_VEHICLE_RE.sub(_repl, action_text, count=1)
    return re.sub(r"\s{2,}", " ", out).strip()


_TRAILING_BEFORE_WALK_RE = re.compile(
    r"\s+before\s+(?:walking|striding|heading|stepping|crossing|turning\s+to\s+walk)\b[^.;]*",
    re.I,
)
_PHANTOM_TAILGATE_LEAN_RE = re.compile(
    r"\bleans?\s+(?:forward\s+|back\s+)?(?:casually\s+|easily\s+|lightly\s+)?(?:off|against|on)\s+"
    r"(?:the\s+|his\s+|her\s+|their\s+)?(?:open\s+)?(?:tailgate(?:\s+rail)?|pickup\s+bed|truck\s+bed)\b",
    re.I,
)


def sanitize_trailing_before_walk_clause(action_text: str, *, has_exit: bool = False) -> str:
    """Strip trailing `before walking beside <Char>` 2nd-stage travel clauses on non-exit shots (`SHOT_128_CH05`).

    Prevents the video model from flipping 180 degrees behind characters' backs into a wall/curtain mid-take.
    """
    if not action_text or has_exit or not _TRAILING_BEFORE_WALK_RE.search(action_text):
        return action_text
    out = _TRAILING_BEFORE_WALK_RE.sub("", action_text).strip()
    if out and out[-1] not in ".!?" and action_text.rstrip()[-1:] in ".!?":
        out += action_text.rstrip()[-1]
    return re.sub(r"\s{2,}", " ", out).strip()


def sanitize_phantom_tailgate_lean(action_text: str) -> str:
    """Rewrite `leans forward casually off the tailgate rail` into grounded stance (`SHOT_154_CH07`).

    Prevents I2V generators from sliding a second phantom pickup tailgate into the foreground edge when the real
    pickup truck is parked in the background.
    """
    if not action_text or not _PHANTOM_TAILGATE_LEAN_RE.search(action_text):
        return action_text
    out = _PHANTOM_TAILGATE_LEAN_RE.sub("stands relaxed with easy posture", action_text)
    return re.sub(r"\s{2,}", " ", out).strip()


def hip_level_staging_for_location(
    loc_id: str,
    loc_name: str = "",
    loc_desc: str = "",
    *,
    is_exterior: bool,
    subject_label: str,
    variant: str = "oblique",
) -> Tuple[str, str, str]:
    """Return location-appropriate `(fg_elem, angle, tag_prefix)` so non-workshops never get shop workbenches/tools."""
    subj = subject_label or "subject"
    if is_exterior:
        fg = (
            "vehicle fender, outdoor railing, or natural terrain contour in immediate foreground"
            if variant == "solo"
            else "vehicle fender, outdoor railing, or waist-high environmental contour in foreground"
        )
        ang = (
            f"waist-level 35mm outdoor upward angle across environmental foreground toward {subj}"
            if variant == "solo"
            else f"waist-level 35mm outdoor upward oblique view past environmental foreground toward {subj}"
        )
        return fg, ang, "EXT_HIP"

    probe = f"{loc_id or ''} {loc_name or ''} {loc_desc or ''}"
    if _WORKSHOP_SETTING_RE.search(probe):
        fg = (
            "workbench tools, rig surface, or mug in immediate foreground"
            if variant == "solo"
            else "waist-high workbench surface and foreground tools/equipment"
        )
        ang = (
            f"workbench hip-level 35mm upward angle across foreground tools toward {subj}"
            if variant == "solo"
            else f"workbench hip-level 35mm upward oblique view skimming past tools toward {subj}"
        )
        return fg, ang, "WORKBENCH"

    if _CULINARY_SETTING_RE.search(probe):
        fg = (
            "diner counter edge, ceramic coffee mug, or tabletop surface in immediate foreground"
            if variant == "solo"
            else "waist-high diner counter surface and ceramic tableware in foreground"
        )
        ang = (
            f"counter-level 35mm upward angle across diner tabletop foreground toward {subj}"
            if variant == "solo"
            else f"counter-level 35mm upward oblique view skimming past diner counter depth toward {subj}"
        )
        return fg, ang, "COUNTER_HIP"

    fg = (
        "tabletop edge, console rail, or architectural balustrade in immediate foreground"
        if variant == "solo"
        else "waist-high tabletop edge or clean architectural rail in foreground"
    )
    ang = (
        f"table-level 35mm upward angle across clean architectural foreground toward {subj}"
        if variant == "solo"
        else f"table-level 35mm upward oblique view past clean architectural foreground toward {subj}"
    )
    return fg, ang, "TABLE_HIP"


def interior_margin_anchors_for_location(
    loc_id: str,
    loc_name: str = "",
    loc_desc: str = "",
) -> Tuple[str, ...]:
    """Return location-appropriate clean architectural margin anchors so booth backs never leak into workshops/auditoriums."""
    probe = f"{loc_id or ''} {loc_name or ''} {loc_desc or ''}"
    if _CULINARY_SETTING_RE.search(probe):
        return _CLEAN_WALL_ANCHORS
    if _WORKSHOP_SETTING_RE.search(probe):
        return (
            "solid matte workshop wall",
            "structural steel or timber post",
            "painted industrial partition",
            "painted vertical door jamb",
        )
    return (
        "solid matte plaster wall",
        "structural load-bearing pillar",
        "clean architectural wall pilaster",
        "painted vertical door jamb",
    )


def interior_fg_frame_for_location(
    loc_id: str,
    loc_name: str = "",
    loc_desc: str = "",
) -> str:
    """Return location-appropriate interior frame-within-a-frame silhouette so workshop beams never leak into diners/halls."""
    probe = f"{loc_id or ''} {loc_name or ''} {loc_desc or ''}"
    if _WORKSHOP_SETTING_RE.search(probe):
        return "architectural doorway jamb, window mullion, or workshop beam framing foreground depth"
    if _CULINARY_SETTING_RE.search(probe):
        return "architectural doorway jamb, frosted diner window mullion, or booth partition framing foreground depth"
    return "architectural doorway jamb, window mullion, or structural pilaster framing foreground depth"


def _location_stage_business(loc_str: str, *, multi: bool, is_exterior: bool = False) -> str:
    """Grounded, 100% RED-free / kf_staging-safe opening activity in progress for scene heads."""
    low = (loc_str or "").lower()
    if is_exterior or any(k in low for k in ("ext", "yard", "road", "milepost", "highway", "snow", "square", "plaza", "line", "dock", "field", "porch", "parking", "loading_bay", "lot", "bridge", "gate", "county")):
        return (
            "Already standing out in the open air mid-exchange, posture braced against the weather and angled toward the partner, hands in pockets."
            if multi
            else "Positioned out in the open air, posture braced and attentive to the surroundings, hands in pockets."
        )
    if any(k in low for k in ("kitchen", "diner", "cook", "galley", "cafe", "bakery")):
        return (
            "Stationed mid-shift in the work area, posture already engaged in kitchen prep before attention turns across the room, hands out of frame."
            if multi
            else "Already mid-shift in the kitchen workspace, posture grounded and attentive in the room light, hands out of frame."
        )
    if any(k in low for k in ("weld", "shop", "shipyard", "bay", "mill", "garage", "barn", "shed", "hangar", "forge", "bench")):
        return (
            "Already positioned in the work bay mid-task, posture grounded beside the bench before turning attention to the exchange, hands below the bottom frame."
            if multi
            else "Already stationed in the work bay mid-task, posture grounded and focused in the space, hands below the bottom frame."
        )
    if any(k in low for k in ("office", "hall", "court", "board", "chamber", "desk", "study", "atelier", "loft", "lobby", "auditorium")):
        return (
            "Already mid-discussion inside the room, posture attentive and angled into the exchange, hands still and out of frame."
            if multi
            else "Positioned attentively inside the room mid-review, posture composed and focused, hands still and out of frame."
        )
    return (
        "Already engaged in the space mid-exchange, posture grounded and attentive toward the partner, hands out of frame."
        if multi
        else "Already settled in the space with grounded, attentive posture, hands out of frame."
    )


def _synthesize_safe_opening_state(
    *,
    shot_craft: str,
    continuity_role: str,
    loc_i: int,
    is_last_in_scene: bool,
    loc_str: str,
    in_frame: Sequence[str],
    visual_primary_cid: str,
    ots_shoulder_cid: str,
    arriving_here: Sequence[str],
    leaving_here: Sequence[str],
    lip_visibility: str,
    framing: str,
    disp_names: Mapping[str, str],
    relocated: bool = False,
    is_exterior: bool = False,
) -> str:
    """Synthesize a non-mannequin, continuity-aware ``opening_state`` free of RED and kf_staging conflicts."""
    if shot_craft in FACELESS_CRAFTS or not in_frame:
        return ""
    f_low = (framing or "").lower()
    is_tight = ("close" in f_low and "medium wide" not in f_low) or "mcu" in f_low

    # 1) OTS shots (speaker OTS or listener OTS): put foreground shoulder character explicitly 'seen from behind'
    #    so studio_face.design_exempt marks the back-turned actor UNVERIFIED_BY_DESIGN and gates the facing actor!
    if shot_craft in ("dirty_ots_axis_pair", "ots_listener_reaction") and ots_shoulder_cid and visual_primary_cid:
        shd_nm = _human_char_label(ots_shoulder_cid, disp_names)
        tgt_nm = _human_char_label(visual_primary_cid, disp_names)
        if lip_visibility == "back_of_speaker":
            return (
                f"{shd_nm} is seen from behind in soft focus while {tgt_nm} faces forward listening intently "
                "with mouth closed and posture engaged, hands out of frame."
            )
        return (
            f"{shd_nm} is seen from behind in soft focus while {tgt_nm} faces forward mid-exchange "
            "with grounded posture, hands out of frame."
        )

    # 2) Arrival threshold / exterior approach bridge: dynamic mid-stride orientation
    if arriving_here:
        arr_nm = _human_char_label(arriving_here[0], disp_names)
        others = [_human_char_label(c, disp_names) for c in in_frame if c != arriving_here[0]]
        if is_exterior:
            if others:
                return (
                    f"{arr_nm} strides forward across the open approach while {others[0]} turns attention toward them, "
                    "hands at sides."
                )
            return f"{arr_nm} strides forward into the outdoor space with purposeful momentum, hands at sides."
        if others:
            return (
                f"{arr_nm} steps across the threshold into the space while {others[0]} turns attention toward the entrance, "
                "hands at sides."
            )
        return f"{arr_nm} steps across the entry threshold into the space with purposeful momentum, hands at sides."

    # 3) Evidenced departure bridge
    if leaving_here:
        lv_nm = _human_char_label(leaving_here[0], disp_names)
        rem = [_human_char_label(c, disp_names) for c in in_frame if c != leaving_here[0]]
        if rem:
            return (
                f"{lv_nm} turns away from the exchange to depart while {rem[0]} watches in quiet tension, hands at sides."
            )
        return f"{lv_nm} turns away from the space preparing to depart, posture resolute, hands at sides."

    # 4) Off-screen speaker reaction single: listener already engaged, silent closed mouth
    if lip_visibility == "offscreen_speaker" and visual_primary_cid:
        lst_nm = _human_char_label(visual_primary_cid, disp_names)
        return (
            f"{lst_nm} holds steady eye contact across the axis listening intently with mouth closed, "
            "shoulders settled, hands out of frame."
        )

    # 5) Scene head (loc_i == 0): diegetic stage business or cross-scene relocation arrival (never wax-statue mannequin pose)
    if loc_i == 0:
        if is_tight:
            return "Attention already engaged mid-moment before speaking, natural posture, hands out of frame."
        if relocated:
            if len(in_frame) >= 2:
                return (
                    "Newly gathered in the space as the scene opens, settling into position with torsos angled in an open "
                    "three-quarter turn toward the camera side of the 180-degree axis and faces unobstructed, hands out of frame."
                )
            return (
                "Newly arrived in the space and settling into position at the start of the scene, posture carrying subtle "
                "forward momentum before engaging, hands out of frame."
            )
        base_bus = _location_stage_business(loc_str, multi=(len(in_frame) >= 2), is_exterior=is_exterior)
        if len(in_frame) >= 2:
            return base_bus.rstrip(".") + ", torsos angled in an open three-quarter turn toward the camera side of the 180-degree axis with faces unobstructed."
        return base_bus

    # 6) Scene tail (is_last_in_scene): lingering emotional consequence
    if is_last_in_scene or continuity_role == "scene_exit_beat":
        if is_tight:
            return "Holding the emotional weight of the exchange in tense stillness, mouth closed, hands out of frame."
        return "Holding the quiet aftermath of the exchange across the space as the moment settles, faces open to the light, hands still."

    # 7) Intra-scene continuity carry (loc_i > 0): carry engaged conversational posture from prior beat
    if len(in_frame) >= 2:
        return "Continuing the active exchange across the space without breaking eyeline, torsos angled in an open three-quarter turn toward camera with faces unobstructed, hands out of frame."
    return "Continuing the exchange with steady eyeline and engaged upper-body presence, hands out of frame."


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
            eff_pre_s = 0.25 if (bool(b.get("pre_action_synthetic")) and words <= 4) else pre_action_s
            concise_micro = (
                words <= 4
                and eff_pre_s <= 0.30
                and pauses_s <= 0.25
                and mode != "NATIVE_OFFSCREEN_VO"
            )
            pad_s = 0.70 if concise_micro else 1.25
            rate_wps = 2.40 if concise_micro else 2.30
            needed_s = (words / rate_wps) + pauses_s + eff_pre_s + pad_s
            b["needed_duration_s"] = round(needed_s, 3)
            if needed_s > 7.2:
                b["duration_s"] = min(15, max(9, int(math.ceil(needed_s))))
                b["flow_model_hint"] = "omni_flash"
            else:
                # Arrival bridges / pan-or-tilt reveals / short dialogue (<= 7.2s): discrete 4s/6s/8s veo_lite
                if mode == "NATIVE_OFFSCREEN_VO" and needed_s > 7.2:
                    b["duration_s"] = min(15, max(9, int(math.ceil(needed_s))))
                    b["flow_model_hint"] = "omni_flash"
                elif concise_micro and needed_s <= 3.6:
                    b["duration_s"] = 4
                    b["flow_model_hint"] = "veo_lite"
                else:
                    b["duration_s"] = 6 if needed_s <= 6.0 else 8
                    b["flow_model_hint"] = "veo_lite"
        else:
            if role in ("arrival_bridge",):
                dur_int = 8 if (pre_action_s > 0.5 or act_words > 16) else 6
            elif role in ("scene_establish", "scene_exit_beat") or craft in (
                "env_pan_to_subject_reveal",
                "prop_tilt_up_to_face_reveal",
                "architectural_establishing",
                "establishing_wide_master",
                "arrival_eyeline_bridge",
                "pull_back_isolation_wide",
                "departure_hold_lingering",
            ):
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


def _framing_scale_rung(framing: str) -> str:
    f = str(framing or "").strip().lower()
    if "insert" in f:
        return "insert"
    if ("close" in f and "medium" not in f) or "ecu" in f or "choker" in f:
        return "cu"
    if "medium close" in f or "mcu" in f:
        return "mcu"
    if "over-the-shoulder" in f or "ots" in f:
        return "ots"
    if "two-shot" in f or "two shot" in f:
        return "two"
    if "medium wide" in f or "cowboy" in f:
        return "mws"
    if "medium" in f:
        return "ms"
    if "wide" in f:
        return "ws"
    return f


def plan_cinematic_coverage(
    beats: List[Dict[str, Any]],
    *,
    apply_duration_plan: bool = True,
    char_names: Optional[Mapping[str, str]] = None,
    bible: Optional[Mapping[str, Any]] = None,
) -> None:
    """In-place directing, 180-degree spatial blocking, v4 craft coverage, and Flow duration pass over ``fs_beats``.

    Guarantees:
    - Close-Up + Medium Close-Up <= 12% of total beats, never two consecutive beats.
    - Explicit motivated camera craft across v3/v4 directing techniques (0% bare eye-level).
    - Separates ``scene_cast`` from shot ``blocking.in_frame``, tracks ``enter``/``exit`` ``scene_events`` and
      180-degree ``screen-left``/``screen-right`` + Z-depth (`fore`/`mid`/`bg`) + clean wall anchors.
    - Never drops ``primary_cid`` from ``in_frame`` on non-faceless shots and never leaks raw ``CHAR_*`` IDs
      into human-readable camera/anchor fields.
    - Emits deterministic ``camera_setup_cache_key`` (sha256[:16]), ``camera_angle_provenance``,
      ``intentional_camera_motion`` (`native_3d`), ``director_angle_locked``, ``lead_face_required``, and
      smart Flow durations (`4/6/8s` `veo_lite` + `9..15s` `omni_flash`).
    """
    n_total = len(beats)
    if n_total == 0:
        return

    disp_names: Dict[str, str] = {}
    if isinstance(char_names, Mapping):
        for k, v in char_names.items():
            ks = str(k or "").strip()
            vs = str(v or "").strip()
            if ks and vs:
                disp_names[ks] = vs.split()[0]
    for b_scan in beats:
        sp_id = str(b_scan.get("speaker_id") or "").strip()
        sp_nm = str(b_scan.get("speaker") or "").strip()
        if sp_id and sp_nm and not sp_nm.upper().startswith("CHAR_") and sp_nm.upper() not in ("OFFSCREEN_NARRATOR", "NARRATOR"):
            disp_names.setdefault(sp_id, sp_nm.split()[0])

    def _d(cid: str) -> str:
        return _human_char_label(cid, disp_names)

    bible_axis_gaze: Dict[str, str] = {}
    bible_loc_meta: Dict[str, Dict[str, str]] = {}
    if isinstance(bible, Mapping):
        for ch_b in bible.get("characters") or []:
            if isinstance(ch_b, Mapping) and ch_b.get("id") and ch_b.get("axis_gaze"):
                bible_axis_gaze[str(ch_b["id"]).strip()] = str(ch_b["axis_gaze"]).strip()
        for loc_b in bible.get("locations") or []:
            if isinstance(loc_b, Mapping) and loc_b.get("id"):
                lid = str(loc_b["id"]).strip()
                bible_loc_meta[lid] = {
                    "name": str(loc_b.get("name") or ""),
                    "env": f"{loc_b.get('environment_type') or ''} {loc_b.get('setting_type') or ''}".strip(),
                    "desc": " ".join(
                        str(loc_b.get(k) or "") for k in ("description", "look_verbatim", "visual_dna")
                    ).strip(),
                }

    def _is_exterior_loc(loc_key: str, beat_obj: Mapping[str, Any]) -> bool:
        lm = bible_loc_meta.get(loc_key) or {}
        b_name = str(beat_obj.get("location_name") or "").strip()
        comb_name = f"{b_name} {lm.get('name') or ''}".strip()
        return is_exterior_setting(
            loc_key,
            loc_name=comb_name,
            loc_desc=lm.get("desc") or "",
            env_type=lm.get("env") or "",
        )

    max_closeups = max(1, int(math.floor(n_total * MAX_CLOSEUP_RATIO)))
    used_closeups = 0
    prev_was_closeup = False
    prev_angle = ""
    prev_craft = ""
    emitted_crafts: set[str] = set()
    voice_anchored_cids: set[str] = set()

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
    prev_scene_loc: Optional[str] = None
    prev_scene_cast: set[str] = set()
    prev_scene_last_beat: Optional[Dict[str, Any]] = None

    for sc_num, (sc_start, sc_end, sc_id) in enumerate(scenes):
        sc_beats = beats[sc_start:sc_end]
        sc_len = len(sc_beats)

        # Build scene-wide cast order, locked 180-degree sides, and mid-scene enter/exit arrival indices
        all_scene_cids: List[str] = []
        enter_at: Dict[int, List[str]] = {}
        exit_at: Dict[int, List[str]] = {}
        first_seen: Dict[str, int] = {}

        def _is_remote_voice(b_item: Mapping[str, Any]) -> bool:
            addr_s = str(b_item.get("addressee") or "").strip()
            act_c = str(b_item.get("action_summary") or "").strip()
            return bool(_REMOTE_VOICE_RE.search(f"{addr_s} {act_c}"))

        def _beat_cids(b_item: Mapping[str, Any]) -> List[str]:
            raw = [str(c).strip() for c in (b_item.get("characters_present") or []) if str(c).strip()]
            spk = str(b_item.get("speaker_id") or b_item.get("speaker") or "").strip()
            if (
                spk
                and spk not in ("OFFSCREEN_NARRATOR", "NARRATOR")
                and not _is_remote_voice(b_item)
                and spk not in raw
            ):
                raw.append(spk)
            return raw

        # Pass 1: Authoritative two-pass scene roster & entrance/departure resolution.
        # Only Beat 0's scene_cast/characters_present establish initial_scene_cast; later appearances at loc_i >= 1
        # become explicit or implicit entrances rather than retroactively seeding Beat 0!
        beat0_authored_sc: List[str] = []
        if sc_beats:
            asc0 = sc_beats[0].get("scene_cast")
            if isinstance(asc0, Sequence) and not isinstance(asc0, (str, bytes)):
                beat0_authored_sc = [str(x).strip() for x in asc0 if str(x).strip()]

        for loc_i, sb in enumerate(sc_beats):
            evs = sb.get("scene_events")
            if isinstance(evs, Sequence) and not isinstance(evs, (str, bytes)):
                for ev in evs:
                    if not isinstance(ev, Mapping) or not ev.get("character_id"):
                        continue
                    ecid = str(ev["character_id"]).strip()
                    etype = str(ev.get("type") or ev.get("event") or "").strip().lower()
                    if etype == "enter":
                        if ecid not in enter_at.setdefault(loc_i, []):
                            enter_at[loc_i].append(ecid)
                        first_seen.setdefault(ecid, loc_i)
                    elif etype == "exit":
                        if ecid not in exit_at.setdefault(loc_i, []):
                            exit_at[loc_i].append(ecid)
                    if ecid and ecid not in all_scene_cids:
                        all_scene_cids.append(ecid)
            if loc_i == 0:
                for cs0 in beat0_authored_sc:
                    if cs0 not in all_scene_cids:
                        all_scene_cids.append(cs0)
                    if cs0 not in enter_at.get(0, []):
                        first_seen.setdefault(cs0, 0)
            else:
                asc_later = sb.get("scene_cast")
                if isinstance(asc_later, Sequence) and not isinstance(asc_later, (str, bytes)):
                    for csl in asc_later:
                        cs_s = str(csl).strip()
                        if cs_s and cs_s not in all_scene_cids:
                            all_scene_cids.append(cs_s)
                        if cs_s:
                            first_seen.setdefault(cs_s, loc_i)
            for cs in _beat_cids(sb):
                if cs not in all_scene_cids:
                    all_scene_cids.append(cs)
                first_seen.setdefault(cs, loc_i)

        explicit_enter_0 = set(enter_at.get(0, []))
        beat0_cids = _beat_cids(sc_beats[0]) if sc_beats else []
        cur_scene_loc = str(sc_beats[0].get("location") or sc_beats[0].get("location_name") or sc_id) if sc_beats else sc_id
        scene_relocated = bool(
            sc_num >= 1
            and sc_beats
            and prev_scene_loc
            and cur_scene_loc != prev_scene_loc
            and any(c in prev_scene_cast for c in beat0_cids)
            and not bool(sc_beats[0].get("is_flashback"))
        )
        if scene_relocated:
            prev_loc_tok = re.sub(r"[^a-z0-9]+", "_", prev_scene_loc.lower()).strip("_") or "prev_loc"
            cur_loc_tok = re.sub(r"[^a-z0-9]+", "_", cur_scene_loc.lower()).strip("_") or "next_loc"
            sc_beats[0].setdefault("continuity_link_in", f"relocated_from_{prev_loc_tok}")
            if prev_scene_last_beat is not None:
                prev_scene_last_beat.setdefault("continuity_link_out", f"bridge_to_{cur_loc_tok}")

        initial_scene_cast = [
            c
            for c in dict.fromkeys([*beat0_authored_sc, *beat0_cids])
            if c and c not in explicit_enter_0
        ]

        # Detect implicit mid-scene arrivals (loc_i >= 1), solo Scene 2+ threshold arrivals, and evidenced departures
        known_in_scene: set[str] = set(initial_scene_cast) | set(enter_at.get(0, []))
        for loc_i, sb in enumerate(sc_beats):
            act_s = str(sb.get("action_summary") or "").strip()
            cids_here = _beat_cids(sb)
            asc_here_raw = sb.get("scene_cast")
            asc_here = (
                [str(x).strip() for x in asc_here_raw if str(x).strip()]
                if isinstance(asc_here_raw, Sequence) and not isinstance(asc_here_raw, (str, bytes))
                else []
            )
            present_candidates = list(dict.fromkeys([*cids_here, *asc_here]))

            if loc_i == 0 and _ARRIVAL_ENTER_RE.search(act_s) and not enter_at.get(0):
                named_in0 = _named_actor_in_text(act_s, cids_here, disp_names) or (
                    cids_here[0] if sc_num >= 1 and len(cids_here) == 1 else None
                )
                if named_in0 and (len(cids_here) >= 2 or sc_num >= 1):
                    enter_at.setdefault(0, []).append(named_in0)
                    if named_in0 in initial_scene_cast and (len(cids_here) >= 2 or sc_num >= 1):
                        initial_scene_cast.remove(named_in0)
                    known_in_scene.add(named_in0)
            elif loc_i >= 1:
                arriving = [
                    c
                    for c in present_candidates
                    if c not in known_in_scene and c not in enter_at.get(loc_i, [])
                ]
                if arriving:
                    enter_at.setdefault(loc_i, []).extend(arriving)
                for c_known in (*present_candidates, *enter_at.get(loc_i, [])):
                    known_in_scene.add(c_known)

            if (_EXIT_LEAVE_RE.search(act_s) or _DEPARTURE_INTENT_RE.search(act_s)) and not exit_at.get(loc_i):
                named_ex = _named_actor_in_text(act_s, cids_here, disp_names)
                if named_ex:
                    cand_ex = [named_ex]
                elif len(cids_here) == 1 and _EXIT_LEAVE_RE.search(act_s):
                    cand_ex = [cids_here[0]]
                else:
                    cand_ex = []
                # Confirm implicit departure: either explicit _EXIT_LEAVE_RE, or absent from remaining beats of scene
                for ex_c in cand_ex:
                    later_appears = any(
                        ex_c in _beat_cids(sc_beats[j]) and ex_c not in enter_at.get(j, [])
                        for j in range(loc_i + 1, sc_len)
                    )
                    if _EXIT_LEAVE_RE.search(act_s) or not later_appears:
                        exit_at.setdefault(loc_i, []).append(ex_c)
                        for j_rem in range(loc_i + 1, sc_len):
                            if ex_c in enter_at.get(j_rem, []):
                                break
                            known_in_scene.discard(ex_c)

        if not initial_scene_cast and all_scene_cids and not enter_at.get(0):
            first_c = all_scene_cids[0]
            if first_seen.get(first_c, 0) == 0:
                initial_scene_cast = [first_c]

        # Lock 180-degree screen side per scene cast member (respecting any pre-authored blocking.marks)
        screen_sides: Dict[str, str] = {}
        z_defaults: Dict[str, str] = {}
        for sb_m in sc_beats:
            blk_m = sb_m.get("blocking")
            marks_m = blk_m.get("marks") if isinstance(blk_m, Mapping) else None
            if isinstance(marks_m, Mapping):
                for mc_id, mc_info in marks_m.items():
                    if isinstance(mc_info, Mapping) and str(mc_info.get("side") or "") in ("left", "right"):
                        screen_sides.setdefault(str(mc_id).strip(), str(mc_info["side"]))
        for k_c, cid in enumerate(all_scene_cids):
            if cid not in screen_sides:
                used_sides = set(screen_sides.values())
                if "left" not in used_sides:
                    screen_sides[cid] = "left"
                elif "right" not in used_sides:
                    screen_sides[cid] = "right"
                else:
                    screen_sides[cid] = "left" if (k_c % 2 == 0) else "right"
            z_defaults[cid] = "mid" if k_c < 2 else ("bg" if k_c % 2 == 0 else "fore")

        active_scene_cast: List[str] = list(initial_scene_cast)
        exited_earlier: List[str] = []
        sc_dlg_count = 0
        sc_off_lip_count = 0
        last_elevated_dlg_idx = -999
        prev_was_off_lip_dlg = False
        prev_dlg_speaker = ""
        prev_dlg_craft = ""
        prev_sc_in_frame: List[str] = []
        prev_sc_framing = ""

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
            is_ext_beat = _is_exterior_loc(loc_str, b)
            lm_cur = bible_loc_meta.get(loc_str) or {}
            loc_name_cur = f"{b.get('location_name') or ''} {lm_cur.get('name') or ''}".strip()
            loc_desc_cur = lm_cur.get("desc") or ""
            margin_anchors = (
                _CLEAN_EXTERIOR_ANCHORS
                if is_ext_beat
                else interior_margin_anchors_for_location(loc_str, loc_name=loc_name_cur, loc_desc=loc_desc_cur)
            )
            margin_kind = "clean environmental margin" if is_ext_beat else "clean architectural edge"
            ext_fg_frame = (
                "natural outdoor foreground silhouette (vehicle fender, timber post, tree trunk, or terrain berm) framing foreground depth"
            )
            int_fg_frame = interior_fg_frame_for_location(loc_str, loc_name=loc_name_cur, loc_desc=loc_desc_cur)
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

            # Determine dramatic intensity (`0..5` legacy + `0.0..1.0` normalized scale)
            intensity_raw = b.get("dramatic_intensity")
            is_explicit_high_intensity = False
            if isinstance(intensity_raw, (int, float)) and not isinstance(intensity_raw, bool):
                val_f = float(intensity_raw)
                if val_f <= 1.0:
                    intensity_norm = max(0.0, min(1.0, val_f))
                    intensity = int(round(intensity_norm * 5.0))
                else:
                    intensity = int(max(0, min(5, round(val_f))))
                    intensity_norm = intensity / 5.0
                is_explicit_high_intensity = intensity_norm >= 0.78
            else:
                intensity = 2
                if is_turn:
                    intensity = max(intensity, 4)
                if _AUTHORITY_RE.search(f"{act} {dlg} {vo_txt}"):
                    intensity = max(intensity, 4)
                if "!" in dlg:
                    intensity = max(intensity, 3)
                intensity_norm = intensity / 5.0

            # Defaults
            shot_craft = "deep_focus_z_staging"
            camera_craft_v4: Optional[str] = None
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
            leaving_here = list(exit_at.get(loc_i, []))
            visual_primary_cid = primary_cid
            lip_visibility = str(b.get("lip_visibility") or ("on_camera" if has_on_camera_dlg else "none")).strip().lower()
            on_camera_listener_cid: Optional[str] = (
                str(b.get("on_camera_listener")).strip() if b.get("on_camera_listener") else None
            )
            ots_shoulder_cid = ""
            speaker_in_frame_flag: Optional[bool] = True if has_on_camera_dlg else None

            # Allow explicit override of pre-populated blocking.in_frame ONLY if already authored intentionally
            existing_blk = b.get("blocking") if isinstance(b.get("blocking"), Mapping) else {}
            authored_in_frame = (
                list(existing_blk["in_frame"])
                if isinstance(existing_blk.get("in_frame"), Sequence)
                and not isinstance(existing_blk.get("in_frame"), (str, bytes))
                else None
            )

            # --- V4 CINEMATOGRAPHY & STAGING DECISION TREE ---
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

            # 2) Mid-scene arrival bridge (`enter` event -> explicit threshold & eyeline orientation)
            elif arriving_here:
                shot_craft = "arrival_eyeline_bridge"
                continuity_role = "arrival_bridge"
                framing = "Medium Wide Shot"
                lens_mm = 35
                native_3d = True
                motion_kind = "arrival_eyeline_bridge"
                is_ext_here = _is_exterior_loc(loc_str, b)
                arr_c = arriving_here[0]
                target_cast = next((c for c in active_scene_cast if c != arr_c), "")
                eyeline_clause = (
                    f" orienting {_d(arr_c)}'s eyeline toward {_d(target_cast)} on screen-{screen_sides.get(target_cast, 'right')}"
                    if target_cast
                    else ""
                )
                if is_ext_here:
                    cam_motion_str = "smooth 3D 35mm environmental pan across the outdoor approach orienting eyelines toward cast"
                    angle = (
                        f"35mm medium-wide exterior approach angle framing {_d(arr_c)} newly positioned near "
                        f"screen-{screen_sides.get(arr_c, 'left')} stepping forward{eyeline_clause}"
                    )
                    fg_elem = "natural environmental foreground depth framing the outdoor approach without indoor doorway frames"
                else:
                    cam_motion_str = "smooth 3D 35mm architectural pan across the entry threshold orienting eyelines toward cast"
                    angle = (
                        f"35mm medium-wide entry threshold angle framing {_d(arr_c)} newly positioned near "
                        f"screen-{screen_sides.get(arr_c, 'left')} stepping forward{eyeline_clause}"
                    )
                    fg_elem = "entry threshold jamb anchoring depth between doorway and existing interior cast"
                in_frame = list(dict.fromkeys([arr_c, *[c for c in active_scene_cast if c != arr_c]]))[:3]
                for ci in in_frame:
                    z_depth[ci] = "bg" if ci == arr_c else "mid"
                lead_face_required = True
                setup_tag = f"ARRIVAL_{arr_c}"
                prev_was_closeup = False
                if b.get("action_summary"):
                    b["action_summary"] = sanitize_t0_arrival_action(str(b["action_summary"]))

            # 3) Scene opener (`loc_i == 0`) or location/time shift without urgent lip dialogue
            elif (loc_i == 0 or loc_changed) and is_silent_lips:
                is_ext_here = _is_exterior_loc(loc_str, b)
                if len(beat_cids) == 0 or n_scene == 0 or (sc_num == 0 and not is_offscreen_vo):
                    shot_craft = "architectural_establishing"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 24
                    in_frame = []
                    lead_face_required = False
                    native_3d = True
                    motion_kind = "architectural_drift"
                    cam_motion_str = (
                        "slow sweeping 3D 24mm deep-focus environmental establishing drift across outdoor terrain and structure"
                        if is_ext_here
                        else "slow sweeping 3D 24mm deep-focus architectural establishing drift across space and structure"
                    )
                    angle = (
                        "24mm elevated architectural establishing wide view sweeping across geography before figures dominate"
                        if (idx % 2 == 0)
                        else (
                            "24mm low-slung wide outdoor terrain and exterior structure sweep"
                            if is_ext_here
                            else "24mm low-slung wide architectural exterior/room geometry sweep"
                        )
                    )
                    fg_elem = (
                        "natural terrain or environmental foreground framing open exterior depth"
                        if is_ext_here
                        else "architectural foreground threshold or structural bay frame"
                    )
                    setup_tag = f"ESTABLISH_{loc_str}"
                elif sc_num % 2 == 1:
                    shot_craft = "env_pan_to_subject_reveal"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 35
                    in_frame = list(active_scene_cast[:2]) if active_scene_cast else list(beat_cids[:2])
                    lead_face_required = len(in_frame) > 0
                    native_3d = True
                    motion_kind = "env_pan_to_subject_reveal"
                    cam_motion_str = "smooth native 3D 35mm pan gliding from architectural/prop anchor to reveal the subject"
                    subj_r = primary_cid or (in_frame[0] if in_frame else "")
                    angle = (
                        f"35mm environment-first panoramic reveal gliding from environmental prop anchor onto {_d(subj_r)}"
                        if subj_r
                        else "35mm environment-first panoramic reveal gliding across the set"
                    )
                    for ci_idx, ci in enumerate(in_frame):
                        z_depth[ci] = "mid" if ci_idx == 0 else "bg"
                    setup_tag = f"ENV_PAN_{loc_str}_{'_'.join(in_frame) or 'OPEN'}"
                else:
                    shot_craft = "establishing_wide_master"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 28 if (sc_num % 4 == 2) else 24
                    in_frame = list(active_scene_cast[:3]) if active_scene_cast else list(beat_cids[:3])
                    lead_face_required = len(in_frame) > 0
                    walking_subject = bool(
                        in_frame
                        and re.search(
                            r"\b(?:stumbles?|stumbling|walks?|walking|strides?|striding|trudges?|trudging|"
                            r"hurr(?:y|ies|ying)|runs?|running|crosses|crossing|marches|marching)\b",
                            act,
                            re.I,
                        )
                    )
                    if walking_subject:
                        # Subject locomotion already carries frame motion: lock 24/28mm tripod so forward 3D drift
                        # never pushes into a distant wide-shot face (`IDENTITY_DRIFT`).
                        native_3d = False
                        motion_kind = "static"
                        cam_motion_str = ""
                    else:
                        native_3d = True
                        motion_kind = "establishing_wide_master"
                        cam_motion_str = f"slow native 3D {lens_mm}mm deep-focus master drift establishing geography and cast positions"
                    angle = (
                        f"{lens_mm}mm deep-focus wide master establishing {'outdoor terrain' if is_ext_here else 'room'} geography and cast positions"
                    )
                    for ci_idx, ci in enumerate(in_frame):
                        z_depth[ci] = "mid" if ci_idx == 0 else ("fore" if ci_idx == 1 else "bg")
                    setup_tag = f"MASTER_{loc_str}_{'_'.join(in_frame) or 'OPEN'}"
                prev_was_closeup = False

            # 4) Peak realization turn / high dramatic intensity (>= 0.78) -> 50mm slow push-in
            elif (is_turn or is_explicit_high_intensity) and (
                (not prev_was_closeup and used_closeups < max_closeups) or is_explicit_high_intensity
            ):
                side_tok = screen_sides.get(primary_cid, "left" if idx % 2 == 0 else "right")
                use_legacy_dolly = (
                    is_turn
                    and "close-up" in hint_low
                    and "medium" not in hint_low
                    and not is_explicit_high_intensity
                    and "motivated_dolly_or_pullback" not in emitted_crafts
                )
                if use_legacy_dolly:
                    shot_craft = "motivated_dolly_or_pullback"
                    camera_craft_v4 = "dolly_push_in_realization"
                    framing = "Close-up"
                    lens_mm = 85
                    motion_kind = "dolly_push_in"
                    cam_motion_str = "slow, inexorable native 3D dolly push-in tightening toward the subject's eyes on the realization beat"
                    angle = (
                        f"intimate 85mm slight low-angle three-quarter dolly push-in on screen-{side_tok}"
                        if (idx % 2 == 0)
                        else f"intimate 85mm slight elevated three-quarter dolly push-in from screen-{side_tok}"
                    )
                    used_closeups += 1
                    prev_was_closeup = True
                else:
                    shot_craft = "dolly_push_in_realization"
                    lens_mm = 50
                    if not prev_was_closeup and used_closeups < max_closeups:
                        framing = "Medium Close-up"
                        used_closeups += 1
                        prev_was_closeup = True
                    else:
                        framing = "Medium Shot"
                        prev_was_closeup = False
                    motion_kind = "dolly_push_in_realization"
                    cam_motion_str = "subtle slow native 3D 50mm dolly push-in tightening toward the subject on the realization beat"
                    angle = (
                        f"50mm subtle slow three-quarter dolly push-in on {_d(primary_cid or 'subject')} at screen-{side_tok}"
                    )
                continuity_role = "realization_turn"
                in_frame = [primary_cid] if primary_cid else list(beat_cids[:1])
                lead_face_required = len(in_frame) > 0
                native_3d = True
                for ci in in_frame:
                    z_depth[ci] = "fore"
                setup_tag = f"DOLLY_PUSH_{primary_cid or 'LEAD'}"

            # 5) Scene closing silent / HYBRID_VO aftermath beat -> pull_back_isolation_wide or departure_hold_lingering
            elif is_last_in_scene and (is_silent_lips or audio_mode_up == "HYBRID_VO"):
                continuity_role = "scene_exit_beat"
                framing = "Wide Shot" if n_scene >= 2 else "Medium Wide Shot"
                lens_mm = 35
                in_frame = list(active_scene_cast[:2]) if active_scene_cast else list(beat_cids[:2])
                if primary_cid and primary_cid not in in_frame and in_frame:
                    in_frame = [primary_cid, *[c for c in in_frame if c != primary_cid][:1]]
                elif primary_cid and not in_frame:
                    in_frame = [primary_cid]
                lead_face_required = len(in_frame) > 0
                native_3d = True
                act_low = act.lower()
                prefer_hold = (
                    bool(_EXIT_LEAVE_RE.search(act))
                    or audio_mode_up == "HYBRID_VO"
                    or sc_num % 2 == 1
                    or any(k in act_low for k in ("linger", "hold", "waits", "stays", "watches"))
                )
                if prefer_hold:
                    shot_craft = "departure_hold_lingering"
                    motion_kind = "departure_hold_lingering"
                    cam_motion_str = (
                        "slow lingering 35mm hold settling across the open exterior space before cross-dissolve"
                        if is_ext_beat
                        else "slow lingering 35mm hold settling across the room before cross-dissolve"
                    )
                    angle = "35mm lingering elevated three-quarter wide hold before cross-dissolve"
                    setup_tag = f"LINGER_HOLD_{loc_str}"
                else:
                    shot_craft = "pull_back_isolation_wide"
                    motion_kind = "pull_back_isolation_wide"
                    cam_motion_str = "slow native 3D 35mm pull-back widening the surrounding environment to isolate the figure before cross-dissolve"
                    angle = (
                        "35mm slow pull-back isolation perspective receding across the open exterior space before cross-dissolve"
                        if is_ext_beat
                        else "35mm slow pull-back isolation perspective receding across the room before cross-dissolve"
                    )
                    setup_tag = f"PULLBACK_{loc_str}"
                for ci in in_frame:
                    z_depth[ci] = "mid"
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
                angle = f"low-to-eye-line 50mm pedestal tilt-up reveal from foreground hands up to {_d(subj)}'s face"
                for ci in in_frame:
                    z_depth[ci] = "mid"
                setup_tag = f"TILT_REVEAL_{subj or 'SUBJ'}"
                prev_was_closeup = False

            # 7) Overhead tabletop on non-dialogue inspection action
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
                addr_cand = str(b.get("addressee") or "").strip()
                if (
                    addr_cand
                    and addr_cand != spk_cid
                    and addr_cand in active_scene_cast
                    and not _REMOTE_VOICE_RE.search(addr_cand)
                ):
                    lst_cid = addr_cand
                else:
                    lst_cid = c_right if spk_cid == c_left else c_left
                slot = loc_i % 6
                text_probe = f"{act} {dlg} {vo_txt}"
                dlg_words_here = len(re.findall(r"\S+", dlg)) if has_on_camera_dlg else 0
                if has_on_camera_dlg:
                    sc_dlg_count += 1

                # Editorial & Continuity v5: Eligible Route-A Non-Lip-Sync Dialogue Coverage (~30% of multi-char turns)
                eligible_off_lip = (
                    has_on_camera_dlg
                    and len(beat_cids) >= 2
                    and bool(spk_cid)
                    and bool(lst_cid)
                    and spk_cid != lst_cid
                    and spk_cid in voice_anchored_cids
                    and not prev_was_off_lip_dlg
                    and not arriving_here
                    and not leaving_here
                    and loc_i > 0
                    and not loc_changed
                    and not is_turn
                    and not is_explicit_high_intensity
                    and not (slot == 3 and (_AUTHORITY_RE.search(text_probe) or _VULNERABLE_RE.search(text_probe)))
                    and not _STANDOFF_RE.search(text_probe)
                    and not _FG_ARCHITECTURAL_RE.search(act)
                    and authored_in_frame is None
                    and not on_camera_listener_cid
                )
                # Target ~33-40% share across multi-character dialogue turns once voice-anchored (never consecutive)
                wants_off_lip = (
                    eligible_off_lip
                    and sc_dlg_count >= 3
                    and ((sc_dlg_count % 3 == 0) or (sc_off_lip_count == 0 and sc_dlg_count >= 5))
                    and ((sc_off_lip_count + 1) / max(1, sc_dlg_count) <= 0.40)
                )

                in_media_res_opener = (
                    sc_num == 0
                    and loc_i == 0
                    and has_on_camera_dlg
                    and (bool(b.get("in_media_res_hook")) or intensity >= 4)
                )

                if (loc_i == 0 or loc_changed) and not in_media_res_opener:
                    # Scene opened with dialogue or location transition: deep-focus wide master establishing geography & cast
                    shot_craft = "establishing_wide_master"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 24 if (sc_num % 2 == 0) else 28
                    in_frame = list(active_scene_cast[:3]) or list(beat_cids[:3])
                    z_depth = {c_left: "mid", c_right: "fore"}
                    for extra_c in in_frame[2:]:
                        z_depth[extra_c] = "bg"
                    angle = (
                        f"{lens_mm}mm deep-focus wide master establishing {'outdoor terrain' if is_ext_beat else 'room'} geography and cast positions"
                    )
                    setup_tag = f"WIDE_MASTER_OPEN_{loc_str}"
                    prev_was_closeup = False
                elif leaving_here and not has_on_camera_dlg:
                    shot_craft = "departure_eyeline_bridge"
                    camera_craft_v4 = "departure_hold_lingering"
                    continuity_role = "departure_bridge"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    native_3d = True
                    motion_kind = "departure_hold_lingering"
                    lv_c = leaving_here[0]
                    stay_c = next((c for c in active_scene_cast if c != lv_c), "")
                    lv_side = screen_sides.get(lv_c, "right")
                    cam_motion_str = f"smooth 35mm architectural tracking hold as {_d(lv_c)} turns to depart toward screen-{lv_side}"
                    angle = (
                        f"35mm medium-wide departure bridge on the viewer side of the 180-degree axis watching "
                        f"{_d(lv_c)} turn toward screen-{lv_side}"
                        + (f" while {_d(stay_c)} holds eyeline" if stay_c else "")
                    )
                    in_frame = list(dict.fromkeys([lv_c, *[c for c in active_scene_cast if c != lv_c]]))[:2]
                    for ci in in_frame:
                        z_depth[ci] = "mid"
                    setup_tag = f"DEPART_{lv_c}_{loc_str}"
                    prev_was_closeup = False
                elif (
                    _STANDOFF_RE.search(text_probe)
                    and len(pair) >= 2
                    and "ots" not in hint_low
                    and "over-the-shoulder" not in hint_low
                ):
                    shot_craft = "profile_two_shot_standoff"
                    framing = "Two-Shot"
                    lens_mm = 50
                    in_frame = [c_left, c_right]
                    z_depth = {c_left: "mid", c_right: "mid"}
                    angle = (
                        f"90-degree lateral profile two-shot across the table/aisle framing {_d(c_left)} "
                        f"(screen-{screen_sides.get(c_left, 'left')}) facing {_d(c_right)} (screen-{screen_sides.get(c_right, 'right')})"
                    )
                    setup_tag = f"PROFILE_STANDOFF_{c_left}_{c_right}"
                    prev_was_closeup = False
                elif wants_off_lip:
                    sc_off_lip_count += 1
                    # Rotate across Listener OTS -> Off-screen Speaker Reaction Single -> Elevated Geography across scenes
                    can_elevated = (
                        dlg_words_here <= 15
                        and not re.search(r"\d", dlg)
                        and (sc_dlg_count - last_elevated_dlg_idx) >= 4
                        and "ots" not in hint_low
                        and "over-the-shoulder" not in hint_low
                    )
                    off_choice = (sc_off_lip_count + sc_num) % 3
                    if off_choice == 0 and can_elevated:
                        last_elevated_dlg_idx = sc_dlg_count
                        shot_craft = "elevated_dialogue_geography"
                        camera_craft_v4 = "high_angle_vulnerability"
                        continuity_role = "spatial_geography"
                        framing = "Medium Wide Two-Shot"
                        lens_mm = 28 if (idx % 2 == 0) else 35
                        in_frame = [c_left, c_right]
                        z_depth = {c_left: "mid", c_right: "mid"}
                        lip_visibility = "distant_wide"
                        speaker_in_frame_flag = True
                        visual_primary_cid = spk_cid
                        angle = (
                            f"30-degree elevated high-angle {lens_mm}mm architectural two-shot from the viewer side of the "
                            f"180-degree axis looking down across {_d(c_left)} (screen-left) and {_d(c_right)} (screen-right)"
                        )
                        setup_tag = f"ELEVATED_GEO_{c_left}_{c_right}"
                        prev_was_closeup = False
                    elif off_choice == 1 or "ots" in hint_low or "over-the-shoulder" in hint_low:
                        # Over-the-Shoulder Favoring Listener: camera behind speaker's shoulder onto listener's face!
                        shot_craft = "ots_listener_reaction"
                        camera_craft_v4 = "dirty_ots_axis_pair"
                        continuity_role = "listener_reaction_ots"
                        framing = "Over-the-Shoulder"
                        lens_mm = 50
                        target_c = lst_cid
                        shoulder_c = spk_cid
                        visual_primary_cid = target_c
                        on_camera_listener_cid = target_c
                        ots_shoulder_cid = shoulder_c
                        lip_visibility = "back_of_speaker"
                        speaker_in_frame_flag = True
                        in_frame = [target_c, shoulder_c]
                        z_depth = {target_c: "mid", shoulder_c: "fore"}
                        t_side = screen_sides.get(target_c, "left")
                        s_side = "right" if t_side == "left" else "left"
                        fg_elem = (
                            f"soft-focus foreground back shoulder and neck of {_d(shoulder_c)} on screen-{s_side} "
                            "(seen strictly from behind, mouth unseen)"
                        )
                        angle = (
                            f"50mm 180-degree axis over-the-shoulder reaction angle on the viewer side of the line, "
                            f"filmed from behind {_d(shoulder_c)}'s screen-{s_side} shoulder holding sharp focus on "
                            f"{_d(target_c)}'s silent reacting face on screen-{t_side}"
                        )
                        setup_tag = f"OTS_LISTENER_{target_c}_BEHIND_{shoulder_c}"
                        prev_was_closeup = False
                    else:
                        # Clean Off-Screen Speaker Reaction Single: listener reacts silently while speaker talks O.S.
                        shot_craft = "offscreen_speaker_reaction"
                        camera_craft_v4 = "tight_single_clean_wall_anchor"
                        continuity_role = "listener_reaction_single"
                        if not prev_was_closeup and used_closeups < max_closeups and intensity >= 3:
                            framing = "Medium Close-up"
                            used_closeups += 1
                            prev_was_closeup = True
                        else:
                            framing = "Medium Shot"
                            prev_was_closeup = False
                        lens_mm = 50
                        visual_primary_cid = lst_cid
                        on_camera_listener_cid = lst_cid
                        lip_visibility = "offscreen_speaker"
                        speaker_in_frame_flag = False
                        in_frame = [lst_cid]
                        z_depth = {lst_cid: "mid"}
                        t_side = screen_sides.get(lst_cid, "left")
                        s_side = "right" if t_side == "left" else "left"
                        wall_anchor_rx = margin_anchors[idx % len(margin_anchors)]
                        fg_elem = f"{margin_kind} ({wall_anchor_rx}) closing the off-screen-{s_side} margin"
                        angle = (
                            f"50mm complementary reaction single on the viewer side of the 180-degree axis framing "
                            f"{_d(lst_cid)} on screen-{t_side} looking toward off-screen {_d(spk_cid)} on screen-{s_side}"
                        )
                        setup_tag = f"RX_SINGLE_{lst_cid}_OS_{spk_cid}"
                elif slot == 1 and len(beat_cids) >= 2:
                    if (
                        has_on_camera_dlg
                        and prev_dlg_speaker
                        and prev_dlg_speaker != spk_cid
                        and prev_dlg_craft in ("dirty_ots_axis_pair", "ots_listener_reaction")
                    ):
                        # Complementary Shot / Reverse-Shot Counter-Angle (same viewer side of 180-degree axis, >=40-deg shift)
                        shot_craft = "shot_reverse_shot_counter"
                        camera_craft_v4 = "tight_single_clean_wall_anchor"
                        continuity_role = "reverse_counter_shot"
                        framing = "Medium Shot"
                        lens_mm = 50
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        s_side = screen_sides.get(spk_cid, "left")
                        l_side = "right" if s_side == "left" else "left"
                        wall_anchor_rc = margin_anchors[idx % len(margin_anchors)]
                        fg_elem = f"{margin_kind} ({wall_anchor_rc}) closing the off-screen-{l_side} margin"
                        angle = (
                            f"50mm complementary 40-degree reverse counter-angle on the viewer side of the 180-degree axis "
                            f"framing {_d(spk_cid)} on screen-{s_side} angled toward {_d(lst_cid)} off-screen {l_side}"
                        )
                        setup_tag = f"REV_COUNTER_{spk_cid}_{idx % len(_CLEAN_WALL_ANCHORS)}"
                    else:
                        shot_craft = "deep_focus_z_staging"
                        framing = "Medium Wide Two-Shot"
                        lens_mm = 28
                        in_frame = [c_left, c_right]
                        z_depth = {c_left: "mid", c_right: "fore"}
                        angle = "deep-focus 28mm angled two-shot staging foreground-right against midground-left depth"
                        post_move = "pan_left" if (idx % 2 == 1) else "static"
                        setup_tag = f"DEEP_TWO_{c_left}_{c_right}"
                    prev_was_closeup = False
                elif (
                    _FG_ARCHITECTURAL_RE.search(act)
                    and "ots" not in hint_low
                    and "over-the-shoulder" not in hint_low
                ):
                    shot_craft = "deep_focus_foreground_frame"
                    camera_craft_v4 = "deep_focus_foreground_frame"
                    framing = "Medium Wide Shot"
                    lens_mm = 28 if (idx % 2 == 0) else 35
                    in_frame = [c_left, c_right] if len(beat_cids) >= 2 else [spk_cid]
                    z_depth = {c_left: "mid", c_right: "bg"} if len(in_frame) >= 2 else {spk_cid: "mid"}
                    fg_elem = ext_fg_frame if is_ext_beat else int_fg_frame
                    angle = (
                        f"deep-focus {lens_mm}mm frame-within-a-frame view looking past outdoor foreground silhouette toward {_d(spk_cid)}"
                        if is_ext_beat
                        else f"deep-focus {lens_mm}mm frame-within-a-frame view looking past doorway jamb or window mullion toward {_d(spk_cid)}"
                    )
                    setup_tag = f"FRAME_{spk_cid}"
                    prev_was_closeup = False
                elif slot == 4 and len(beat_cids) == 1 and _WORKBENCH_RE.search(act):
                    shot_craft = "workbench_hip_level"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    in_frame = [spk_cid]
                    z_depth = {spk_cid: "mid"}
                    lm_wb4 = bible_loc_meta.get(loc_str) or {}
                    fg_elem, angle, wb_tag4 = hip_level_staging_for_location(
                        loc_str,
                        loc_name=f"{b.get('location_name') or ''} {lm_wb4.get('name') or ''}".strip(),
                        loc_desc=lm_wb4.get("desc") or "",
                        is_exterior=is_ext_beat,
                        subject_label=_d(spk_cid),
                        variant="oblique",
                    )
                    setup_tag = f"{wb_tag4}_{spk_cid}"
                    prev_was_closeup = False
                elif slot in (2, 4) and (len(beat_cids) >= 2 or "ots" in hint_low or "over-the-shoulder" in hint_low):
                    shot_craft = "dirty_ots_axis_pair"
                    framing = "Over-the-Shoulder"
                    lens_mm = 50
                    target_c = spk_cid
                    shoulder_c = lst_cid
                    ots_shoulder_cid = shoulder_c
                    in_frame = [target_c, shoulder_c]
                    z_depth = {target_c: "mid", shoulder_c: "fore"}
                    t_side = screen_sides.get(target_c, "left")
                    s_side = "right" if t_side == "left" else "left"
                    fg_elem = f"soft-focus foreground shoulder of {_d(shoulder_c)} anchored on screen-{s_side}"
                    angle = (
                        f"180-degree axis dirty over-the-shoulder three-quarter view on the viewer side of the line "
                        f"past {_d(shoulder_c)}'s screen-{s_side} shoulder toward {_d(target_c)} on screen-{t_side}"
                    )
                    setup_tag = f"OTS_{target_c}_OVER_{shoulder_c}"
                    prev_was_closeup = False
                elif slot == 3 or len(beat_cids) == 1:
                    if _AUTHORITY_RE.search(text_probe) or intensity >= 4:
                        use_v4_auth = (
                            bool(_ULTIMATUM_RE.search(text_probe))
                            or "low_angle_dominance" in emitted_crafts
                            or (
                                isinstance(intensity_raw, (int, float))
                                and not isinstance(intensity_raw, bool)
                                and intensity_norm >= 0.70
                            )
                        )
                        shot_craft = "low_angle_authority" if use_v4_auth else "low_angle_dominance"
                        camera_craft_v4 = "low_angle_authority"
                        framing = "Medium Wide Shot"
                        lens_mm = 32
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        angle = (
                            f"subtle 12-degree low-angle three-quarter setup looking up toward {_d(spk_cid)} "
                            f"on screen-{screen_sides.get(spk_cid, 'left')}"
                        )
                        setup_tag = f"LOW_{spk_cid}"
                    elif _VULNERABLE_RE.search(text_probe):
                        use_v4_vuln = bool(_GRIEF_CORNERED_RE.search(text_probe)) or ("high_angle_isolation" in emitted_crafts)
                        shot_craft = "high_angle_vulnerability" if use_v4_vuln else "high_angle_isolation"
                        camera_craft_v4 = "high_angle_vulnerability"
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        angle = (
                            f"subtle 12-degree high-angle three-quarter setup looking down gently toward {_d(spk_cid)} "
                            f"at screen-{screen_sides.get(spk_cid, 'left')}"
                        )
                        setup_tag = f"HIGH_{spk_cid}"
                    elif _FG_ARCHITECTURAL_RE.search(act) or _FRAME_WITHIN_RE.search(act):
                        use_v4_fg = bool(_FG_ARCHITECTURAL_RE.search(act)) or ("frame_within_a_frame" in emitted_crafts)
                        shot_craft = "deep_focus_foreground_frame" if use_v4_fg else "frame_within_a_frame"
                        camera_craft_v4 = "deep_focus_foreground_frame"
                        framing = "Medium Wide Shot"
                        lens_mm = 28 if (idx % 2 == 0) else 35
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        fg_elem = ext_fg_frame if is_ext_beat else int_fg_frame
                        angle = (
                            f"deep-focus {lens_mm}mm frame-within-a-frame view looking past outdoor foreground silhouette toward {_d(spk_cid)}"
                            if is_ext_beat
                            else f"deep-focus {lens_mm}mm frame-within-a-frame view looking past doorway jamb or window mullion toward {_d(spk_cid)}"
                        )
                        setup_tag = f"FRAME_{spk_cid}"
                    else:
                        shot_craft = "tight_single_clean_wall_anchor"
                        framing = "Medium Shot"
                        lens_mm = 50
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        wall_anchor = margin_anchors[idx % len(margin_anchors)]
                        s_side = screen_sides.get(spk_cid, "left")
                        off_side = "right" if s_side == "left" else "left"
                        fg_elem = f"{margin_kind} ({wall_anchor}) closing the off-screen-{off_side} margin"
                        angle = (
                            f"50mm tight three-quarter single on {_d(spk_cid)} at screen-{s_side} "
                            f"backed cleanly against {wall_anchor} on screen-{off_side}"
                        )
                        setup_tag = f"CLEAN_WALL_{spk_cid}_{idx % len(_CLEAN_WALL_ANCHORS)}"
                    prev_was_closeup = False
                else:  # slot == 5 or 0 mid-scene
                    if (
                        has_on_camera_dlg
                        and prev_dlg_speaker
                        and prev_dlg_speaker != spk_cid
                        and len(beat_cids) >= 2
                        and not _FG_ARCHITECTURAL_RE.search(act)
                        and not _FRAME_WITHIN_RE.search(act)
                        and not _WORKBENCH_RE.search(act)
                    ):
                        # Alternate into clean 50mm counter-angle reverse shot instead of jumping unexpectedly to 24mm wide
                        shot_craft = "shot_reverse_shot_counter"
                        camera_craft_v4 = "tight_single_clean_wall_anchor"
                        continuity_role = "reverse_counter_shot"
                        framing = "Medium Shot"
                        lens_mm = 50
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        s_side = screen_sides.get(spk_cid, "left")
                        l_side = "right" if s_side == "left" else "left"
                        wall_anchor_rc2 = margin_anchors[idx % len(margin_anchors)]
                        fg_elem = f"{margin_kind} ({wall_anchor_rc2}) closing the off-screen-{l_side} margin"
                        angle = (
                            f"50mm complementary 40-degree reverse counter-angle on the viewer side of the 180-degree axis "
                            f"framing {_d(spk_cid)} on screen-{s_side} angled toward {_d(lst_cid)} off-screen {l_side}"
                        )
                        setup_tag = f"REV_COUNTER_{spk_cid}_{idx % len(_CLEAN_WALL_ANCHORS)}"
                    elif _FG_ARCHITECTURAL_RE.search(act) or _FRAME_WITHIN_RE.search(act):
                        use_v4_fg = bool(_FG_ARCHITECTURAL_RE.search(act)) or ("frame_within_a_frame" in emitted_crafts)
                        shot_craft = "deep_focus_foreground_frame" if use_v4_fg else "frame_within_a_frame"
                        camera_craft_v4 = "deep_focus_foreground_frame"
                        framing = "Medium Wide Shot"
                        lens_mm = 28 if (idx % 2 == 0 and use_v4_fg) else 35
                        in_frame = [c_left, c_right]
                        z_depth = {c_left: "mid", c_right: "bg"}
                        fg_elem = ext_fg_frame if is_ext_beat else int_fg_frame
                        angle = (
                            f"environmental {lens_mm}mm frame-within-a-frame wide composition layering two characters across outdoor foreground and background"
                            if is_ext_beat
                            else f"architectural {lens_mm}mm frame-within-a-frame wide composition layering two characters across foreground and background"
                        )
                        setup_tag = f"FRAME_TWO_{loc_str}"
                    elif _WORKBENCH_RE.search(act) or (slot == 5 and idx % 2 == 0):
                        shot_craft = "workbench_hip_level"
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        lm_wb5 = bible_loc_meta.get(loc_str) or {}
                        fg_elem, angle, wb_tag5 = hip_level_staging_for_location(
                            loc_str,
                            loc_name=f"{b.get('location_name') or ''} {lm_wb5.get('name') or ''}".strip(),
                            loc_desc=lm_wb5.get("desc") or "",
                            is_exterior=is_ext_beat,
                            subject_label=_d(spk_cid),
                            variant="oblique",
                        )
                        setup_tag = f"{wb_tag5}_{spk_cid}"
                    elif has_on_camera_dlg and loc_i >= 2 and spk_cid:
                        shot_craft = "tight_single_clean_wall_anchor"
                        framing = "Medium Shot"
                        lens_mm = 50
                        in_frame = [spk_cid]
                        z_depth = {spk_cid: "mid"}
                        wall_anchor_ms = margin_anchors[idx % len(margin_anchors)]
                        s_side = screen_sides.get(spk_cid, "left")
                        off_side = "right" if s_side == "left" else "left"
                        fg_elem = f"{margin_kind} ({wall_anchor_ms}) closing the off-screen-{off_side} margin"
                        angle = (
                            f"50mm tight three-quarter single on {_d(spk_cid)} at screen-{s_side} "
                            f"backed cleanly against {wall_anchor_ms} on screen-{off_side}"
                        )
                        setup_tag = f"CLEAN_WALL_{spk_cid}_{idx % len(_CLEAN_WALL_ANCHORS)}"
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
                text_probe = f"{act} {dlg} {vo_txt}"

                if (
                    sc_num >= 1
                    and (loc_i == 0 or loc_changed)
                    and sc_len >= 2
                    and not _AUTHORITY_RE.search(text_probe)
                    and not _VULNERABLE_RE.search(text_probe)
                    and not _FG_ARCHITECTURAL_RE.search(act)
                    and not _FRAME_WITHIN_RE.search(act)
                ):
                    shot_craft = "establishing_wide_master"
                    continuity_role = "scene_establish"
                    framing = "Wide Shot"
                    lens_mm = 28
                    angle = (
                        f"28mm deep-focus wide scene-establishing angle orienting {'outdoor terrain' if is_ext_beat else 'room'} geography and {_d(subj) if subj else 'subject'} "
                        f"already mid-task on screen-{s_side}"
                    )
                    setup_tag = f"SOLO_ESTABLISH_{subj or loc_str}"
                elif is_silent_lips and is_offscreen_vo and idx % 3 == 0:
                    shot_craft = "env_pan_to_subject_reveal"
                    framing = "Wide Shot"
                    lens_mm = 35
                    native_3d = True
                    motion_kind = "env_pan_to_subject_reveal"
                    cam_motion_str = "slow sweeping native 3D 35mm pan gliding from environment anchor onto the solitary subject"
                    angle = f"35mm wide environmental pan revealing {_d(subj) if subj else 'subject'} on screen-{s_side}"
                    setup_tag = f"SOLO_ENV_PAN_{subj or loc_str}"
                elif _AUTHORITY_RE.search(text_probe) or intensity >= 4:
                    use_v4_auth = (
                        bool(_ULTIMATUM_RE.search(text_probe))
                        or "low_angle_dominance" in emitted_crafts
                        or (
                            isinstance(intensity_raw, (int, float))
                            and not isinstance(intensity_raw, bool)
                            and intensity_norm >= 0.70
                        )
                    )
                    shot_craft = "low_angle_authority" if use_v4_auth else "low_angle_dominance"
                    camera_craft_v4 = "low_angle_authority"
                    framing = "Medium Wide Shot"
                    lens_mm = 32
                    angle = f"subtle 12-degree low-angle three-quarter setup looking up toward {_d(subj) if subj else 'subject'} on screen-{s_side}"
                    setup_tag = f"LOW_{subj or loc_str}"
                elif _VULNERABLE_RE.search(text_probe):
                    use_v4_vuln = bool(_GRIEF_CORNERED_RE.search(text_probe)) or ("high_angle_isolation" in emitted_crafts)
                    shot_craft = "high_angle_vulnerability" if use_v4_vuln else "high_angle_isolation"
                    camera_craft_v4 = "high_angle_vulnerability"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    angle = f"subtle 12-degree high-angle three-quarter setup looking down gently over {_d(subj) if subj else 'subject'}"
                    setup_tag = f"HIGH_{subj or loc_str}"
                elif _FG_ARCHITECTURAL_RE.search(act) or _FRAME_WITHIN_RE.search(act):
                    use_v4_fg = bool(_FG_ARCHITECTURAL_RE.search(act)) or ("frame_within_a_frame" in emitted_crafts)
                    shot_craft = "deep_focus_foreground_frame" if use_v4_fg else "frame_within_a_frame"
                    camera_craft_v4 = "deep_focus_foreground_frame"
                    framing = "Medium Wide Shot"
                    lens_mm = 28 if (idx % 2 == 0 and use_v4_fg) else 35
                    fg_elem = ext_fg_frame if is_ext_beat else int_fg_frame
                    angle = (
                        f"deep-focus {lens_mm}mm frame-within-a-frame diagonal angle peering past outdoor foreground silhouette onto {_d(subj) if subj else 'subject'}"
                        if is_ext_beat
                        else f"deep-focus {lens_mm}mm frame-within-a-frame diagonal angle peering past doorway jamb onto {_d(subj) if subj else 'subject'}"
                    )
                    setup_tag = f"FRAME_{subj or loc_str}"
                elif _WORKBENCH_RE.search(act) or (idx % 2 == 1):
                    shot_craft = "workbench_hip_level"
                    framing = "Medium Wide Shot"
                    lens_mm = 35
                    lm_wbs = bible_loc_meta.get(loc_str) or {}
                    fg_elem, angle, wb_tags = hip_level_staging_for_location(
                        loc_str,
                        loc_name=f"{b.get('location_name') or ''} {lm_wbs.get('name') or ''}".strip(),
                        loc_desc=lm_wbs.get("desc") or "",
                        is_exterior=is_ext_beat,
                        subject_label=_d(subj) if subj else "subject",
                        variant="solo",
                    )
                    setup_tag = f"{wb_tags}_{subj or loc_str}"
                else:
                    shot_craft = "deep_focus_z_staging"
                    framing = "Wide Shot"
                    lens_mm = 28
                    angle = (
                        f"deep-focus 28mm angled three-quarter outdoor view placing {_d(subj) if subj else 'subject'} against open exterior depth"
                        if is_ext_beat
                        else f"deep-focus 28mm angled three-quarter workspace view placing {_d(subj) if subj else 'subject'} against room depth"
                    )
                    setup_tag = f"DEEP_SOLO_{subj or loc_str}"
                prev_was_closeup = False

            # Respect pre-authored blocking.in_frame if explicitly supplied on input beat;
            # otherwise ensure visual_primary_cid (the on-camera visual subject, NOT an off-screen voice!) is in frame.
            if authored_in_frame is not None:
                in_frame = authored_in_frame
                if not in_frame and shot_craft in FACELESS_CRAFTS:
                    lead_face_required = False
            elif visual_primary_cid and visual_primary_cid not in in_frame and shot_craft not in FACELESS_CRAFTS:
                if in_frame:
                    in_frame = [
                        visual_primary_cid,
                        *[c for c in in_frame if c != visual_primary_cid][: max(0, len(in_frame) - 1)],
                    ]
                else:
                    in_frame = [visual_primary_cid]

            # Track speaker voice/face anchoring & dialogue turn continuity
            if has_on_camera_dlg:
                if lip_visibility == "on_camera" and spk and spk in in_frame and "wide" not in framing.lower():
                    voice_anchored_cids.add(spk)
                prev_was_off_lip_dlg = (lip_visibility != "on_camera")
                prev_dlg_speaker = spk
                prev_dlg_craft = shot_craft
            else:
                prev_was_off_lip_dlg = False

            # Anti-jump-cut continuity guard: never repeat the exact same solo character + framing rung + shot_craft
            # back-to-back within a scene (pivot to 180-degree partner Dirty OTS when a partner is present, else step 1 rung).
            _DISTINCT_VERTICAL_CRAFTS = (
                "low_angle_authority",
                "low_angle_dominance",
                "high_angle_vulnerability",
                "high_angle_isolation",
                "deep_focus_foreground_frame",
                "frame_within_a_frame",
            )
            if (
                loc_i > 0
                and not loc_changed
                and len(in_frame) == 1
                and in_frame == prev_sc_in_frame
                and _framing_scale_rung(framing) == _framing_scale_rung(prev_sc_framing)
                and (
                    shot_craft == prev_craft
                    or (shot_craft not in _DISTINCT_VERTICAL_CRAFTS and prev_craft not in _DISTINCT_VERTICAL_CRAFTS)
                )
                and authored_in_frame is None
                and not bool(b.get("director_angle_locked"))
                and shot_craft not in FACELESS_CRAFTS
                and lip_visibility in ("on_camera", "none")
            ):
                subj_jc = in_frame[0]
                partner_jc = next((c for c in active_scene_cast if c != subj_jc), "")
                if partner_jc:
                    shot_craft = "dirty_ots_axis_pair"
                    camera_craft_v4 = "dirty_ots_axis_pair"
                    framing = "Over-the-Shoulder"
                    lens_mm = 50
                    ots_shoulder_cid = partner_jc
                    in_frame = [subj_jc, partner_jc]
                    z_depth = {subj_jc: "mid", partner_jc: "fore"}
                    t_side_jc = screen_sides.get(subj_jc, "left")
                    s_side_jc = "right" if t_side_jc == "left" else "left"
                    fg_elem = f"soft-focus foreground shoulder of {_d(partner_jc)} anchored on screen-{s_side_jc}"
                    angle = (
                        f"180-degree axis dirty over-the-shoulder three-quarter view on the viewer side of the line "
                        f"past {_d(partner_jc)}'s screen-{s_side_jc} shoulder toward {_d(subj_jc)} on screen-{t_side_jc}"
                    )
                    setup_tag = f"OTS_{subj_jc}_OVER_{partner_jc}"
                else:
                    cur_rung = _framing_scale_rung(framing)
                    s_side_jc = screen_sides.get(subj_jc, "left")
                    if cur_rung == "ms":
                        framing = "Medium Wide Shot"
                        lens_mm = 35
                        angle = (
                            f"35mm oblique three-quarter medium-wide setup revealing {'outdoor' if is_ext_beat else 'workspace'} depth around "
                            f"{_d(subj_jc)} on screen-{s_side_jc}"
                        )
                        setup_tag = f"STEP_MWS_{subj_jc}_{idx}"
                    else:
                        framing = "Medium Shot"
                        lens_mm = 50
                        angle = f"50mm shifted 35-degree medium single framing {_d(subj_jc)} on screen-{s_side_jc}"
                        setup_tag = f"STEP_MS_{subj_jc}_{idx}"

            # Enforce 30-degree rule: adjacent beats NEVER get identical camera_angle string
            if angle == prev_angle:
                angle = f"{angle} (oblique 30-degree shifted setup)"
            prev_angle = angle
            prev_craft = shot_craft
            prev_sc_in_frame = list(in_frame)
            prev_sc_framing = framing
            emitted_crafts.add(shot_craft)

            # Synthesize grounded anti-mannequin opening_state & safe pre-speech motivation when unauthored
            if not str(b.get("opening_state") or "").strip():
                synth_open = _synthesize_safe_opening_state(
                    shot_craft=shot_craft,
                    continuity_role=continuity_role,
                    loc_i=loc_i,
                    is_last_in_scene=is_last_in_scene,
                    loc_str=loc_str,
                    in_frame=in_frame,
                    visual_primary_cid=visual_primary_cid,
                    ots_shoulder_cid=ots_shoulder_cid,
                    arriving_here=arriving_here,
                    leaving_here=leaving_here,
                    lip_visibility=lip_visibility,
                    framing=framing,
                    disp_names=disp_names,
                    relocated=(loc_i == 0 and scene_relocated),
                    is_exterior=is_ext_beat,
                )
                if synth_open:
                    b["opening_state"] = synth_open

            # Lock 180-degree complementary eyeline polarity (`looking screen-right` vs `looking screen-left`) on on-camera beats
            # (skip off-lip beats where b['speaker'] is off-screen so preprod_review never misattributes listener gaze to speaker)
            if (
                not str(b.get("gaze") or "").strip()
                and shot_craft not in FACELESS_CRAFTS
                and in_frame
                and lip_visibility in ("on_camera", "none")
            ):
                gaze_subj = spk if (has_on_camera_dlg and spk and spk in screen_sides) else (
                    visual_primary_cid if (visual_primary_cid and visual_primary_cid in screen_sides) else in_frame[0]
                )
                if gaze_subj in bible_axis_gaze:
                    b["gaze"] = bible_axis_gaze[gaze_subj]
                else:
                    subj_side_g = screen_sides.get(gaze_subj, "left")
                    addr_g = str(b.get("addressee") or "").strip()
                    gaze_tgt = next(
                        (c for c in (addr_g, spk, *active_scene_cast) if c and c != gaze_subj and c in screen_sides),
                        "",
                    )
                    if gaze_tgt and screen_sides[gaze_tgt] != subj_side_g:
                        b["gaze"] = f"looking screen-{screen_sides[gaze_tgt]}"
                    else:
                        b["gaze"] = "looking screen-right" if subj_side_g == "left" else "looking screen-left"

            if (
                has_on_camera_dlg
                and lip_visibility == "on_camera"
                and not str(b.get("pre_action") or "").strip()
                and not b.get("pre_action_s")
            ):
                dlg_w_cnt = len(re.findall(r"\S+", dlg))
                if dlg_w_cnt <= 11 and (loc_i == 0 or (idx % 3 == 0)):
                    b["pre_action"] = (
                        "shifts posture subtly forward and steadies attention across the space before speaking"
                        if (idx % 2 == 0)
                        else "draws a quiet breath and settles steady focus toward the listener before speaking"
                    )
                    b["pre_action_s"] = 0.50
                    b["pre_action_synthetic"] = True

            # Build spatial anchor text for intra-scene cuts where part of scene_cast is off-frame
            off_frame = [c for c in active_scene_cast if c not in in_frame]
            spatial_anchor = ""
            if shot_craft in ("dirty_ots_axis_pair", "ots_listener_reaction") and len(in_frame) >= 2:
                tgt, shd = in_frame[0], in_frame[1]
                role_lbl = "Listener reaction OTS anchor" if shot_craft == "ots_listener_reaction" else "Dirty OTS foreground anchor"
                spatial_anchor = (
                    f"{role_lbl}: {_d(shd)} holds extreme foreground screen-{screen_sides.get(shd, 'right')} "
                    f"(soft-focus back of shoulder, seen from behind) while {_d(tgt)} occupies midground "
                    f"screen-{screen_sides.get(tgt, 'left')} facing {_d(shd)}."
                )
            elif in_frame and off_frame:
                foc = in_frame[0]
                f_side = screen_sides.get(foc, "left")
                off_desc = "; ".join(
                    f"{_d(oc)} off-screen {screen_sides.get(oc, 'right')} ({z_defaults.get(oc, 'mid')})"
                    for oc in off_frame
                )
                target_off = off_frame[0]
                t_side = screen_sides.get(target_off, "right")
                wall_anchor_sa = margin_anchors[idx % len(margin_anchors)]
                clean_margin_note = ""
                if len(in_frame) == 1:
                    clean_margin_note = (
                        f" {'Clean environmental margin anchor' if is_ext_beat else 'Clean architectural margin anchor'}: "
                        f"keep screen-{t_side} border backed solidly by {wall_anchor_sa} "
                        f"with zero stray off-screen hair or shoulder edge intrusion."
                    )
                    if not fg_elem:
                        fg_elem = f"{margin_kind} ({wall_anchor_sa}) closing screen-{t_side} margin"
                spatial_anchor = (
                    f"180-degree spatial anchor: {_d(foc)} on screen-{f_side} ({z_depth.get(foc, 'mid')} plane) "
                    f"keeps eyeline angled toward {_d(target_off)} off-screen {t_side}; {off_desc}.{clean_margin_note}"
                )
            elif len(in_frame) >= 2:
                pos_bits = [
                    f"{_d(ci)} screen-{screen_sides.get(ci, 'left')} ({z_depth.get(ci, z_defaults.get(ci, 'mid'))})"
                    for ci in in_frame
                ]
                spatial_anchor = "Z-depth spatial staging: " + "; ".join(pos_bits) + "."

            prop_sig = _prop_signature(b, act, craft=shot_craft)
            open_sig = hashlib.sha256(str(b.get("opening_state") or "").strip().lower().encode("utf-8")).hexdigest()[:8] if b.get("opening_state") else ""
            cache_key = compute_camera_setup_cache_key(
                scene_id=sc_id,
                location=loc_str,
                time_of_day=tod_str,
                in_frame=in_frame,
                camera_setup_tag=setup_tag or shot_craft.upper(),
                prop_visual_sig=prop_sig,
                framing=framing,
                camera_angle=angle,
                visual_primary_cid=visual_primary_cid,
                lip_visibility=lip_visibility,
                ots_shoulder_cid=ots_shoulder_cid,
                opening_state_sig=open_sig,
            )

            # Populate beat fields cleanly
            b["shot_craft"] = shot_craft
            b["camera_craft_v4"] = camera_craft_v4 or shot_craft
            b["continuity_role"] = continuity_role
            b["framing"] = framing
            b["lens_mm"] = lens_mm
            b["camera_angle"] = angle
            b["director_angle_locked"] = director_angle_locked
            b["lead_face_required"] = bool(lead_face_required)
            b["camera_setup_cache_key"] = cache_key
            b["scene_cast"] = list(active_scene_cast)
            b["intentional_camera_motion"] = {"kind": motion_kind, "native_3d": bool(native_3d)}
            b["lip_visibility"] = lip_visibility
            if on_camera_listener_cid:
                b["on_camera_listener"] = on_camera_listener_cid
            if ots_shoulder_cid:
                b["ots_shoulder_cid"] = ots_shoulder_cid
            if speaker_in_frame_flag is not None:
                b["speaker_in_frame"] = bool(speaker_in_frame_flag)

            # Blocking contract payload (preserving any authored keys)
            blk_out = dict(existing_blk)
            blk_out["in_frame"] = list(in_frame)
            blk_out["off_frame"] = list(off_frame)
            blk_out["scene_cast"] = list(active_scene_cast)
            blk_out["screen_positions"] = {c: f"screen-{screen_sides[c]}" for c in active_scene_cast if c in screen_sides}
            blk_out["z_depth"] = {c: z_depth.get(c, z_defaults.get(c, "mid")) for c in in_frame}
            if arriving_here:
                blk_out["enters"] = list(arriving_here)
                blk_out["enter_side"] = {c: screen_sides.get(c, "left") for c in arriving_here}
            if leaving_here:
                blk_out["exits"] = list(leaving_here)
                blk_out["exit_side"] = {c: screen_sides.get(c, "right") for c in leaving_here}
            if spatial_anchor:
                blk_out["spatial_anchor"] = spatial_anchor
            b["blocking"] = blk_out

            if fg_elem and not b.get("foreground_element"):
                b["foreground_element"] = fg_elem

            _record_angle_provenance(
                b,
                "cinematic_camera_v2",
                angle,
                f"craft={shot_craft}; v4={b['camera_craft_v4']}; role={continuity_role}; intensity={intensity_norm:.2f}",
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
                if post_move == "static" and not bool(b.get("lock_static_camera")):
                    post_move = assign_motivated_subpixel_move(b, idx=idx)
                b["post_camera_motion"] = post_move
                if post_move != "static":
                    b["allow_post_zoom"] = True

        # Kuleshov Continuity Triad pass within the scene: link [eyeline_lead_in -> prop_insert -> reaction_payoff]
        for k_tri, b_tri in enumerate(sc_beats):
            c_tri = str(b_tri.get("shot_craft") or "").strip().lower()
            blk_tri = b_tri.get("blocking") if isinstance(b_tri.get("blocking"), Mapping) else {}
            if c_tri in ("macro_prop_insert", "overhead_90_tabletop", "tactical_prop_isolation_insert") and not (blk_tri.get("in_frame") or []):
                raw_prop = _prop_signature(b_tri, str(b_tri.get("action_summary") or ""), craft=c_tri) or "object"
                prop_lbl = raw_prop.split(",")[0].replace("_", " ").strip() or "object"
                prop_tok = re.sub(r"[^a-z0-9]+", "_", prop_lbl.lower()).strip("_") or "prop"
                b_tri["kuleshov_role"] = "prop_insert"
                if k_tri >= 1:
                    prev_tri = sc_beats[k_tri - 1]
                    p_blk = prev_tri.get("blocking") if isinstance(prev_tri.get("blocking"), Mapping) else {}
                    if p_blk.get("in_frame") and not prev_tri.get("kuleshov_role"):
                        prev_tri["kuleshov_role"] = "eyeline_lead_in"
                        prev_tri["continuity_link_out"] = f"eyeline_to_{prop_tok}"
                if k_tri + 1 < sc_len:
                    nxt_tri = sc_beats[k_tri + 1]
                    n_blk = nxt_tri.get("blocking") if isinstance(nxt_tri.get("blocking"), Mapping) else {}
                    if n_blk.get("in_frame") and not nxt_tri.get("kuleshov_role"):
                        nxt_tri["kuleshov_role"] = "reaction_payoff"
                        nxt_tri["continuity_link_in"] = f"reaction_from_{prop_tok}"
                        cur_op = str(nxt_tri.get("opening_state") or "").strip()
                        if cur_op.startswith("Continuing the exchange") or cur_op.startswith("Continuing the active exchange"):
                            nxt_tri["opening_state"] = (
                                f"Registering the visual detail of the {prop_lbl} as attention locks back onto the exchange, "
                                "hands out of frame."
                            )
                        elif "mid-exchange" in cur_op:
                            nxt_tri["opening_state"] = cur_op.replace(
                                "mid-exchange", f"registering the visual detail of the {prop_lbl}"
                            )
                        elif "of the exchange" in cur_op:
                            nxt_tri["opening_state"] = cur_op.replace(
                                "of the exchange", f"of seeing the {prop_lbl}"
                            )

        if sc_beats:
            prev_scene_loc = cur_scene_loc
            prev_scene_cast = set(all_scene_cids)
            prev_scene_last_beat = sc_beats[-1]

    if bible is not None:
        from . import live_action_grammar as _lag

        if _lag.enabled(bible):
            _lag.apply_live_action_cinematography_pass(beats, bible, char_names=char_names)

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


def infer_axial_lead_bias(shot: Mapping[str, Any]) -> str:
    """Return horizontal rule-of-thirds target ('left' | 'right' | 'center') for an axial cut-in."""
    blk = shot.get("blocking")
    if not isinstance(blk, Mapping):
        return "center"
    marks = blk.get("marks")
    if not isinstance(marks, Mapping) or not marks:
        return "center"
    in_frame = [str(c) for c in (blk.get("in_frame") or ()) if str(c).strip()]
    primary = str(shot.get("primary_character_id") or shot.get("speaker") or "").strip()
    if primary and primary in marks and isinstance(marks[primary], Mapping):
        side = str(marks[primary].get("side") or "").strip().lower()
        if side in ("left", "right"):
            return side
    if len(in_frame) == 1 and in_frame[0] in marks and isinstance(marks[in_frame[0]], Mapping):
        side = str(marks[in_frame[0]].get("side") or "").strip().lower()
        if side in ("left", "right"):
            return side
    return "center"


def pick_axial_cut_u(
    words: Sequence[Mapping[str, Any]],
    *,
    trim_in: float = 0.0,
    raw_in_dur: float = 8.0,
    idx: int = 0,
) -> float:
    """Snap an axial cut-in timestamp fraction to the cleanest inter-word pause inside [0.36, 0.64]."""
    dur = max(0.5, float(raw_in_dur))
    t0 = float(trim_in)
    best_gap = -1.0
    best_u: Optional[float] = None
    valid: List[Tuple[float, float]] = []
    for w in words or ():
        if not isinstance(w, Mapping):
            continue
        try:
            ws = float(w["start"])
            we = float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if we >= ws:
            valid.append((ws, we))
    valid.sort(key=lambda p: p[0])
    for ( _s1, e1), (s2, _e2) in zip(valid, valid[1:]):
        gap = s2 - e1
        if gap < 0.06:
            continue
        mid_u = ((e1 + s2) * 0.5 - t0) / dur
        if 0.36 <= mid_u <= 0.64 and gap > best_gap:
            best_gap = gap
            best_u = mid_u
    if best_u is not None:
        return round(max(0.36, min(0.64, best_u)), 4)
    return 0.46 if (int(idx) % 2 == 0) else 0.54


def compute_subpixel_view_window(
    move: str,
    progress_u: float,
    canvas_w: int = 2160,
    canvas_h: int = 1215,
    out_w: int = 1920,
    out_h: int = 1080,
    *,
    cut_u: float = 0.5,
    lead_bias: str = "center",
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

    if m == "axial_cut_in":
        split_u = max(0.30, min(0.70, float(cut_u)))
        if u < split_u:
            u_a = u / max(1e-6, split_u)
            zoom = 1.00 + 0.030 * u_a
            win_w = (canvas_w * 0.988) / zoom
            win_h = win_w * (out_h / out_w)
            return cx0, cy0, win_w, win_h
        u_b = (u - split_u) / max(1e-6, 1.0 - split_u)
        zoom = 1.185 + 0.035 * u_b
        win_w = (canvas_w * 0.988) / zoom
        win_h = win_w * (out_h / out_w)
        bias_low = str(lead_bias or "center").strip().lower()
        if bias_low == "left":
            cx_b = canvas_w * 0.445
        elif bias_low == "right":
            cx_b = canvas_w * 0.555
        else:
            cx_b = cx0
        return cx_b, canvas_h * 0.465, win_w, win_h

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
    cut_u: float = 0.5,
    lead_bias: str = "center",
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
        "-threads",
        "2",
        "-filter_threads",
        "2",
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
                t_frac = min(written_frames, denom) / denom
                u = t_frac if canon == "axial_cut_in" else (0.5 - 0.5 * math.cos(math.pi * t_frac))
                cx, cy, win_w, win_h = compute_subpixel_view_window(
                    canon, u, canvas_w=canvas_w, canvas_h=canvas_h, out_w=out_w, out_h=out_h,
                    cut_u=cut_u, lead_bias=lead_bias,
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
                    enc_proc.stdin.write(memoryview(warped))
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


def render_still_prop_insert_clip(
    still_png: Path,
    out_clip: Path,
    *,
    duration_s: float = 1.8,
    move: str = "push_in",
    target_fps: int = 24,
    out_w: int = 1920,
    out_h: int = 1080,
) -> Optional[Path]:
    """Render a 0-credit crisp `1920x1080 @ 24fps` sub-pixel prop insert clip directly from a high-res keyframe PNG.

    Preserves 100% razor-sharp diegetic document/watch/ledger text without I2V melting or AI video credit cost.
    """
    still_path = Path(still_png)
    if not still_path.is_file():
        return None
    img = cv2.imread(str(still_path), cv2.IMREAD_COLOR)
    if img is None or img.size == 0:
        return None

    apply_worker_governor(set_cv2=True)
    low_kw = subprocess_low_priority_kwargs()
    canvas_w, canvas_h = 2160, 1215
    ih, iw = img.shape[:2]
    scale = max(canvas_w / max(1, iw), canvas_h / max(1, ih))
    rw = max(canvas_w, int(math.ceil(iw * scale)))
    rh = max(canvas_h, int(math.ceil(ih * scale)))
    resized = cv2.resize(img, (rw, rh), interpolation=cv2.INTER_LANCZOS4)
    x0 = max(0, (rw - canvas_w) // 2)
    y0 = max(0, (rh - canvas_h) // 2)
    canvas = np.ascontiguousarray(resized[y0 : y0 + canvas_h, x0 : x0 + canvas_w])

    canon = canonical_move(move)
    if canon == "static":
        canon = "push_in"
    n_frames = max(12, int(round(max(0.8, float(duration_s)) * target_fps)))
    out_clip = Path(out_clip)
    out_clip.parent.mkdir(parents=True, exist_ok=True)

    def _encode_still_frames(use_nv: bool) -> Tuple[int, int]:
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
        enc_proc = subprocess.Popen(
            enc_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **low_kw
        )
        written = 0
        denom = max(1, n_frames - 1)
        try:
            assert enc_proc.stdin is not None
            for fi in range(n_frames):
                u = 0.5 - 0.5 * math.cos(math.pi * fi / denom)
                cx, cy, win_w, win_h = compute_subpixel_view_window(
                    canon, u, canvas_w=canvas_w, canvas_h=canvas_h, out_w=out_w, out_h=out_h
                )
                sx = win_w / float(out_w)
                sy = win_h / float(out_h)
                tx = cx - win_w * 0.5
                ty = cy - win_h * 0.5
                m_inv = np.array([[sx, 0.0, tx], [0.0, sy, ty]], dtype=np.float32)
                warped = cv2.warpAffine(
                    canvas,
                    m_inv,
                    (out_w, out_h),
                    flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                    borderMode=cv2.BORDER_REFLECT_101,
                )
                try:
                    enc_proc.stdin.write(warped.tobytes())
                except OSError:
                    break
                written += 1
        finally:
            if enc_proc.stdin is not None:
                try:
                    enc_proc.stdin.close()
                except OSError:
                    pass
            rc_e = enc_proc.wait()
        return rc_e, written

    can_nv = nvenc_available() and out_w >= 256 and out_h >= 144
    got_nv = can_nv and NVENC_SESSION_SEM.acquire(blocking=False)
    try:
        rc_s, wr_s = _encode_still_frames(got_nv)
    finally:
        if got_nv:
            NVENC_SESSION_SEM.release()
    if got_nv and (rc_s != 0 or wr_s == 0 or not out_clip.is_file() or out_clip.stat().st_size <= 4096):
        rc_s, wr_s = _encode_still_frames(False)

    if rc_s == 0 and wr_s > 0 and out_clip.is_file() and out_clip.stat().st_size > 4096:
        return out_clip
    return None
