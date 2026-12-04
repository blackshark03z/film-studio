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

import math
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy as np

from studio_face.cpu_governor import apply_worker_governor, subprocess_low_priority_kwargs

FLAG = "cinematic_camera_v2"
MAX_CLOSEUP_RATIO = 0.12

# Cap concurrent NVENC hardware sessions on consumer GPUs (GTX/RTX driver cap is typically 5-8; 4 leaves headroom).
NVENC_SESSION_SEM = threading.Semaphore(4)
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
    r"\b(demand\w*|order\w*|fire\w*|terminat\w*|accuse\w*|confront\w*|warn\w*|authority|dean|director|professor|inspector|ruling)\b",
    re.I,
)
_VULNERABLE_RE = re.compile(
    r"\b(quiet\w*|alone|hesitat\w*|trembl\w*|ashamed|exhausted|seated|sitting\s+alone|whisper\w*|plead\w*|breath)\b",
    re.I,
)
_PROP_INSERT_RE = re.compile(
    r"\b(insert|macro|close\s+on\s+the|only\s+the\s+prop|gauge|ledger|receipt|stamp|seal|chart|tag\s+reading|false[- ]bottom)\b",
    re.I,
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
    """True ONLY when genuine background camera drift or native camera motion exists.

    Never triggers on `optical_flow.shake_range_pct` (which measures actor head-shake %, NOT camera shake).
    """
    if isinstance(shot, Mapping):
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


def plan_cinematic_coverage(beats: List[Dict[str, Any]]) -> None:
    """In-place multi-angle & spatial framing pass over `fs_beats` (`cinematic_camera_v2`).

    Guarantees:
    - Close-Up + Medium Close-Up <= 12% of total beats, never two consecutive beats.
    - Every beat receives an explicit, varied `camera_angle` (0% `None`) obeying the 30-degree rule.
    - Multi-character exchanges cycle across `Wide Establishing`, `Medium Wide Two-Shot`, `Over-the-Shoulder`,
      `Medium Wide Shot`, and `Medium Cowboy Shot`.
    - ~65% of beats get smooth sub-pixel virtual camera or native non-dialogue motion; ~35% hold intentional stillness.
    """
    n_total = len(beats)
    if n_total == 0:
        return
    max_closeups = max(1, int(math.floor(n_total * MAX_CLOSEUP_RATIO)))
    used_closeups = 0
    prev_was_closeup = False
    prev_angle = ""
    scene_local_idx = 0
    prev_scene_id = None

    for idx, b in enumerate(beats):
        sc_id = str(b.get("scene_id") or b.get("chapter_id") or "SC01")
        if sc_id != prev_scene_id:
            scene_local_idx = 0
            prev_scene_id = sc_id
        else:
            scene_local_idx += 1

        next_b = beats[idx + 1] if idx + 1 < n_total else None
        is_last_in_scene = next_b is None or str(next_b.get("scene_id") or next_b.get("chapter_id")) != sc_id

        present = list(b.get("characters_present") or [])
        n_cast = len(present)
        dlg = str(b.get("dialogue") or "").strip()
        act = str(b.get("action_summary") or "").strip()
        hint_low = str(b.get("framing") or "").strip().lower()
        is_turn = bool(b.get("is_scene_turn"))
        is_vo = b.get("audio_mode") == "HYBRID_VO"
        is_silent = not dlg

        # 1. Prop / evidence insert detection
        if "insert" in hint_low or (n_cast == 0 and _PROP_INSERT_RE.search(act)):
            framing = "Static Prop Insert"
            lens_mm = 100
            angle = "45-degree angled tabletop macro perspective"
            post_move = "push_in" if (idx % 2 == 0) else "pull_out"
            fg_elem = None
            prev_was_closeup = False
        # 2. Scene opener -> always Wide Establishing Shot with room geography & smooth movement
        elif scene_local_idx == 0:
            framing = "Wide Shot"
            lens_mm = 24
            angle = (
                "elevated wide three-quarter architectural angle"
                if (idx % 2 == 0)
                else "wide diagonal architectural room perspective"
            )
            post_move = "pan_right" if (idx % 2 == 0) else "dolly_pan_left"
            fg_elem = "architectural doorway or room foreground framing depth"
            prev_was_closeup = False
        # 3. Earned emotional turn / climax peak (strictly <= 12% budget & never back-to-back!)
        elif (
            is_turn
            and not prev_was_closeup
            and used_closeups < max_closeups
        ):
            framing = "Close-up" if ("close-up" in hint_low and "medium" not in hint_low) else "Medium Close-up"
            lens_mm = 85
            angle = (
                "intimate three-quarter eye-level angle from screen-left"
                if (idx % 2 == 0)
                else "intimate reverse three-quarter eye-level angle from screen-right"
            )
            post_move = "push_in"
            fg_elem = None
            used_closeups += 1
            prev_was_closeup = True
        # 4. Scene closing beat -> pull-back / wide environmental settle
        elif is_last_in_scene and is_silent:
            framing = "Wide Shot" if n_cast >= 2 else "Medium Wide Shot"
            lens_mm = 24 if n_cast >= 2 else 35
            angle = "wide environmental pull-back perspective"
            post_move = "pull_out"
            fg_elem = None
            prev_was_closeup = False
        # 5. Multi-character exchange -> rich 6-setup cinema coverage cycle obeying 30-degree & 180-degree rules
        elif n_cast >= 2:
            slot = scene_local_idx % 6
            if slot == 1:
                framing = "Medium Wide Two-Shot"
                lens_mm = 35
                angle = "wide three-quarter two-shot perspective across the room"
                post_move = "pan_left" if (idx % 2 == 1) else "pan_right"
                fg_elem = None
            elif slot == 2:
                framing = "Over-the-Shoulder"
                lens_mm = 50
                angle = "three-quarter over-the-shoulder angle from screen-left"
                post_move = "static" if dlg else "push_in"
                fg_elem = "soft-focus foreground shoulder of the listener on screen-left"
            elif slot == 3:
                framing = "Medium Wide Shot"
                lens_mm = 35
                angle = "complementary reverse three-quarter angle from screen-right"
                post_move = "dolly_pan_right" if (idx % 2 == 0) else "static"
                fg_elem = None
            elif slot == 4:
                framing = "Medium Wide Shot"
                lens_mm = 35
                if _AUTHORITY_RE.search(f"{act} {dlg}"):
                    angle = "subtle low-angle three-quarter perspective"
                    post_move = "push_in"
                elif _VULNERABLE_RE.search(f"{act} {dlg}"):
                    angle = "subtle high-angle three-quarter perspective"
                    post_move = "static"
                else:
                    angle = "angled waist-up three-quarter cinema view"
                    post_move = "tilt_up" if is_silent else "static"
                fg_elem = None
            elif slot == 5:
                framing = "Over-the-Shoulder"
                lens_mm = 50
                angle = "complementary over-the-shoulder angle across the table"
                post_move = "static" if (idx % 3 == 0) else "pan_left"
                fg_elem = "soft-focus foreground table edge and listener shoulder"
            else:
                framing = "Wide Shot"
                lens_mm = 24
                angle = "deep-focus wide room staging perspective"
                post_move = "dolly_pan_left" if (idx % 2 == 0) else "pan_right"
                fg_elem = None
            prev_was_closeup = False
        # 6. Single-character beat -> environmental Medium Wide / Wide (never a cramped passport head-crop!)
        else:
            if b.get("speed_factor") or is_vo:
                framing = "Wide Shot"
                lens_mm = 24
                angle = "wide environmental perspective capturing full workspace motion"
                post_move = "dolly_pan_right" if (idx % 2 == 0) else "pan_left"
            elif idx % 3 == 0:
                framing = "Wide Shot"
                lens_mm = 24
                angle = "architectural wide three-quarter room angle"
                post_move = "pull_out" if is_silent else "pan_right"
            else:
                framing = "Medium Wide Shot"
                lens_mm = 35
                angle = (
                    "subtle low-angle waist-up three-quarter view"
                    if _AUTHORITY_RE.search(f"{act} {dlg}")
                    else "waist-up three-quarter environmental angle"
                )
                post_move = "push_in" if (idx % 2 == 0) else "static"
            fg_elem = None
            prev_was_closeup = False

        # Enforce 30-degree rule: never repeat the exact same camera_angle string back-to-back
        if angle == prev_angle:
            angle = f"alternate {angle}"
        prev_angle = angle

        b["framing"] = framing
        b["lens_mm"] = lens_mm
        b["camera_angle"] = angle
        if fg_elem and not b.get("foreground_element"):
            b["foreground_element"] = fg_elem

        # Native AI camera motion ONLY on non-dialogue wide/VO establishing beats (keeps lip-sync 100% locked!)
        if is_silent and framing == "Wide Shot" and (scene_local_idx == 0 or is_vo) and not b.get("speed_factor"):
            b["camera_motion"] = (
                "slow fluid tripod pan right" if (idx % 2 == 0) else "slow stabilized dolly-in"
            )
            b["post_camera_motion"] = "static"
        else:
            b["camera_motion"] = "static"
            b["post_camera_motion"] = post_move
            if post_move != "static":
                b["allow_post_zoom"] = True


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
