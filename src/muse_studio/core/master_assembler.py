"""
Master Film Assembler & Cinema v4 Post-Production Engine (Khâu 6 -> Khâu 7)
- Cắt 2 đầu theo Faster-Whisper (`trim_in_s -> trim_out_s`) + micro-fade chống tiếng bụp.
- DI Color Match liên cảnh (Luma + RGB White-Balance ±0.08) + Mood Color Grade + 35mm Film Grain.
- Nâng chuẩn 1920x1080 @ 24fps (Lanczos + unsharp) + Slow Push-in 4% cho cảnh cao trào.
- Tag nhân vật Glassmorphism thông minh tránh khuôn mặt (Face-Aware) xuất hiện ĐÚNG 1 LẦN toàn phim.
- Dialogue Denoise/EQ/Comp + Voice Timbre Consistency Lock theo nhân vật + J/L-Cut êm ái.
- Hòa âm 4 Tầng (Dialogue/VO + Location Ambience + 12-Class Foley + Dynamic Mood Score Auto-Ducking).
- Chuẩn hóa EBU R128 2-Pass (-16.0 LUFS, True Peak <= -1.5 dBTP, Stereo 48kHz 192kbps),
  xuất kèm M&E Stem, Dialogue Stem, Netflix-Spec `.srt`, `.i18n_template.json`, FFMETADATA Chapters,
  CapCut Desktop Draft Project và Commercial Promo Delivery Kit.
- Toàn bộ PNG overlay và file âm thanh truyền qua `-i` (không nhúng đường dẫn Windows vào filter).
"""

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Collection, Dict, Iterator, List, Optional, Sequence, Set, Tuple

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageStat


def _run_subproc(cmd: Any, **kwargs: Any) -> Any:
    try:
        from studio_face.cpu_governor import run_governed_subprocess

        return run_governed_subprocess(cmd, run_fn=subprocess.run, **kwargs)
    except ImportError:  # pragma: no cover
        return subprocess.run(cmd, **kwargs)

try:
    from .cinema_audio_engine import CinemaAudioEngine, VoiceTimbreMatcher
    from .delivery_packager import DeliveryPackager, PromoGateError
    from . import exposure as exposure_mod
    from . import jl_speech as jl_speech_mod
    from . import foley_timing as foley_timing_mod
    from . import scene_grade as scene_grade_mod
    from . import otio_export
    from . import trim_quality as trim_quality_mod
    from .native_audio import clip_speech
    from .srt_export import publish_delivered_srt
except ImportError:
    from core.cinema_audio_engine import CinemaAudioEngine, VoiceTimbreMatcher
    from core.delivery_packager import DeliveryPackager, PromoGateError
    from core import exposure as exposure_mod
    from core import jl_speech as jl_speech_mod
    from core import foley_timing as foley_timing_mod
    from core import scene_grade as scene_grade_mod
    from core import otio_export
    from core import trim_quality as trim_quality_mod
    from core.native_audio import clip_speech
    from core.srt_export import publish_delivered_srt


_log = logging.getLogger(__name__)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _lock_matches(lock: Optional[Dict[str, Any]], master: Path) -> bool:
    """True when ``master`` is the very file (name, size and content hash) the lock recorded."""
    if not lock:
        return False
    try:
        master = Path(master)
        if not (master.is_file() and master.name == lock.get("master_mp4")):
            return False
        if master.stat().st_size != int(lock.get("size_bytes", -1)):
            return False
        return _file_sha256(master) == lock.get("sha256")
    except Exception:
        return False


class MasterAssembler:
    """Bộ hậu kỳ điện ảnh hoàn chỉnh từ clips đã qua 5-Gate QC -> Final 1080p Master."""

    # A normalised clip counts as missing its exposure floor when it is more than this many Y below it.
    EXPOSURE_TOLERANCE_Y = 2.5

    ROLE_COLORS = {
        "CAPTAIN": (234, 179, 8, 255),     # Vàng kim phi công
        "FIRST OFFICER": (234, 179, 8, 255),
        "ATTENDANT": (220, 38, 38, 255),   # Đỏ cảnh báo
        "POLICE": (59, 130, 246, 255),     # Xanh cảnh sát
        "DIRECTOR": (59, 130, 246, 255),
        "JUDGE": (168, 85, 247, 255),
        "CEO": (148, 163, 184, 255),
        "REPORTER": (14, 165, 233, 255),
        "MOTHER": (245, 158, 11, 255),
        "SUPERVISOR": (148, 163, 184, 255),  # Xám điều phối
    }

    @staticmethod
    def format_srt_time(seconds: float) -> str:
        return DeliveryPackager.format_srt_time(seconds)

    @staticmethod
    def _place_narration_lane(lane_items: List[Dict[str, Any]], narration_vo: Dict[str, Tuple[Path, float]],
                              shot_timeline: List[Dict[str, Any]], usable_shots: List[Dict[str, Any]],
                              dialogue_seg_specs: List[Dict[str, Any]], srt_shot_specs: List[Dict[str, Any]],
                              sdh_shot_specs: List[Dict[str, Any]], *, film_end_s: float,
                              qc_warnings: List[str]) -> Dict[str, Any]:
        """trim_by_quality_v1: put each HYBRID_VO voice-over on the narration lane (core/trim_quality.py).

        Adds one dialogue-stem segment per VO at its lane start, moves the VO's narration cue there, and warns when a VO
        runs past the last shot or over a spoken line of another shot."""
        plan = trim_quality_mod.plan_narration_lane(lane_items, film_end_s=film_end_s)
        placed = {p["shot_id"]: p for p in plan["placements"]}
        for p in plan["placements"]:
            wav, dur = narration_vo[p["shot_id"]]
            dialogue_seg_specs.append({"wav_path": wav, "start_s": p["start_s"], "duration_s": dur,
                                       "pre_lap_wav": None, "post_lap_wav": None})
        spoken = {str(s["shot_id"]) for s in usable_shots if clip_speech(s)[1]}
        overlaps: List[str] = []
        for p in plan["placements"]:
            for row in shot_timeline:
                if row["shot_id"] in spoken and row["shot_id"] != p["shot_id"] and (
                        p["start_s"] < row["start_s"] + row["duration_s"] and p["end_s"] > row["start_s"]):
                    overlaps.append(f"{p['shot_id']}->{row['shot_id']}")
        for spec in list(srt_shot_specs) + list(sdh_shot_specs):
            p = placed.get(spec.get("shot_id"))
            if p is None or spec.get("shot_id") in spoken or not spec.get("text"):
                continue
            spec.update({"timeline_start_s": p["start_s"], "seg_dur_s": round(p["end_s"] - p["start_s"], 3),
                         "trim_in_s": 0.0, "words": []})
        if plan["overrun_s"] > 0:
            qc_warnings.append(f"narration_overrun:{plan['overrun_s']:.2f}s past the last shot")
        for o in overlaps:
            qc_warnings.append(f"narration_overlaps_dialogue:{o}")
        return {**plan, "dialogue_overlaps": overlaps}

    @staticmethod
    def _probe_duration(media_path: Path) -> float:
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ]
        out = subprocess.check_output(cmd, text=True).strip()
        return float(out) if out else 0.0

    FADE_WORDS = frozenset({
        "fade", "fade_in", "fadein", "fade_from_black", "fade_to_black", "fade_out", "fadeout",
        "fade_through_black", "dip_to_black",
    })
    DIP_BLACK_FAST_WORDS = frozenset({"dip_black_fast", "fast_dip", "hard_dip_black"})
    DIP_BLACK_FAST_S = 0.10
    DISSOLVE_WORDS = frozenset({"dissolve", "cross_dissolve", "crossdissolve", "crossfade", "cross_fade", "xfade"})
    # Default length of a real cross-dissolve; clamped to 40% of the shorter neighbouring clip.
    DISSOLVE_S = 0.5

    @classmethod
    def transition_kind(cls, raw: Any) -> str:
        """Maps a manifest ``transition_in`` / ``transition_out`` value to ``cut`` | ``fade`` | ``dip_black_fast`` | ``dissolve``.

        ``fade`` (and ``fade_in`` / ``fade_out`` / dip to black) goes through black; ``dip_black_fast`` is a crisp
        2-3 frame (`0.10s`) dip to/from black on chapter leaps; ``dissolve`` is a real cross-dissolve; anything else is ``cut``.
        """
        key = re.sub(r"[\s\-]+", "_", str(raw or "").strip().lower())
        if key in cls.DISSOLVE_WORDS:
            return "dissolve"
        if key in cls.DIP_BLACK_FAST_WORDS:
            return "dip_black_fast"
        if key in cls.FADE_WORDS:
            return "fade"
        return "cut"

    @classmethod
    def _is_dissolve_boundary(cls, prev_shot: Optional[Dict[str, Any]], shot: Optional[Dict[str, Any]]) -> bool:
        """True when the cut between two adjacent shots is a cross-dissolve (asked for by either side)."""
        if prev_shot is None or shot is None:
            return False
        return (
            cls.transition_kind(shot.get("transition_in")) == "dissolve"
            or cls.transition_kind(prev_shot.get("transition_out")) == "dissolve"
        )

    @classmethod
    def _wants_fade_in(cls, shot: Dict[str, Any], prev_shot: Optional[Dict[str, Any]]) -> bool:
        """Fade in (from black) only where the cut really enters something new.

        A flashback fades in once, on the shot that enters it; the following flashback shots are hard cuts inside
        the same sequence (before this, every flashback shot opened on 2 black frames: P1 S15-S23).
        ``transition_in: fade`` (not only ``fade_in``) fades in. A ``dissolve`` between two shots is a real
        cross-dissolve, not a fade from black; a dissolve on the first shot has nothing to blend with and fades in.
        """
        if cls._is_dissolve_boundary(prev_shot, shot):
            return False
        if cls.transition_kind(shot.get("transition_in")) in ("fade", "dip_black_fast", "dissolve"):
            return True
        if prev_shot is not None and cls.transition_kind(prev_shot.get("transition_out")) == "dip_black_fast":
            return True
        if shot.get("is_flashback"):
            return prev_shot is None or not bool(prev_shot.get("is_flashback"))
        return False

    @staticmethod
    def _starts_black(media_path: Path, start_s: float = 0.0, window_s: float = 0.25) -> bool:
        """True when the video is black from its first frame (ffmpeg blackdetect over a short window)."""
        cmd = [
            "ffmpeg", "-hide_banner", "-nostats",
            "-ss", f"{max(0.0, start_s):.3f}", "-t", f"{window_s:.3f}", "-i", str(media_path),
            "-vf", "blackdetect=d=0.02:pix_th=0.10", "-an", "-f", "null", "-",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        for m in re.finditer(r"black_start:\s*(-?[0-9.]+)", res.stderr or ""):
            if float(m.group(1)) <= 0.001:
                return True
        return False

    @staticmethod
    def _starts_black_checked(media_path: Path, start_s: float = 0.0, window_s: float = 0.25) -> Optional[bool]:
        """``_starts_black`` (same command) but ``None`` when ffmpeg failed, so a decoder error is not a verdict."""
        cmd = [
            "ffmpeg", "-hide_banner", "-nostats",
            "-ss", f"{max(0.0, start_s):.3f}", "-t", f"{window_s:.3f}", "-i", str(media_path),
            "-vf", "blackdetect=d=0.02:pix_th=0.10", "-an", "-f", "null", "-",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            return None
        hits = re.finditer(r"black_start:\s*(-?[0-9.]+)", res.stderr or "")
        return any(float(m.group(1)) <= 0.001 for m in hits)

    @classmethod
    def _fast_unwanted_black_start(
        cls, norm_path: Path, raw_clip: Path, trim_in_s: float, fade_in_requested: bool
    ) -> Optional[bool]:
        """``_unwanted_black_start``'s rule; ``None`` when a probe it needed failed (assemble_fast_v1: not cached)."""
        if fade_in_requested:
            return False
        norm_black = cls._starts_black_checked(norm_path)
        if not norm_black:
            return norm_black
        raw_black = cls._starts_black_checked(raw_clip, start_s=trim_in_s)
        return None if raw_black is None else not raw_black

    @classmethod
    def _unwanted_black_start(
        cls, norm_path: Path, raw_clip: Path, trim_in_s: float, fade_in_requested: bool
    ) -> bool:
        """Normalised clip opens on black although no fade-in was asked for and the source frame is not black."""
        if fade_in_requested or not cls._starts_black(norm_path):
            return False
        return not cls._starts_black(raw_clip, start_s=trim_in_s)

    @staticmethod
    def _probe_has_audio(media_path: Path) -> bool:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_type",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        return bool(res.stdout.strip())

    @staticmethod
    def _probe_clip_meta_fast(media_path: Path) -> Tuple[float, bool]:
        """Single-spawn ffprobe returning ``(duration_s, has_audio)`` for ``assemble_fast_v1``."""
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type",
            "-of", "json",
            str(media_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not res.stdout.strip():
            return MasterAssembler._probe_duration(media_path), MasterAssembler._probe_has_audio(media_path)
        try:
            data = json.loads(res.stdout)
        except ValueError:
            return MasterAssembler._probe_duration(media_path), MasterAssembler._probe_has_audio(media_path)
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        streams = data.get("streams") or []
        has_audio = any(s.get("codec_type") == "audio" for s in streams if isinstance(s, dict))
        return dur, has_audio

    @staticmethod
    def _measure_clip_color_stats(clip_path: Path) -> Tuple[float, float, float, float]:
        """Đo trung bình (Y, R, G, B) trong dải 0..255 trên 3 khung hình đại diện của clip (in-memory OpenCV ưu tiên, fallback FFmpeg)."""
        return MasterAssembler._measure_clip_color_samples(clip_path)[0]

    @staticmethod
    def _measure_clip_color_samples(
        clip_path: Path, *, dur: Optional[float] = None
    ) -> Tuple[Tuple[float, float, float, float], bool]:
        """``_measure_clip_color_stats`` plus whether every planned sample frame was read (``False``: partial or
        fallback measurement, which assemble_fast_v1 never caches)."""
        dur = max(1.0, float(dur) if dur is not None else MasterAssembler._probe_duration(clip_path))
        samples = sorted([0.3, dur * 0.5, max(0.4, dur - 0.3)])
        ys: List[float] = []
        rs: List[float] = []
        gs: List[float] = []
        bs: List[float] = []

        if cv2 is not None:
            cap = cv2.VideoCapture(str(clip_path))
            if cap.isOpened():
                try:
                    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
                    if dur <= 15.0:
                        targets = [max(0, int(round(ts * fps))) for ts in samples]
                        t_ptr = 0
                        f_idx = 0
                        while t_ptr < len(targets) and cap.grab():
                            if f_idx >= targets[t_ptr]:
                                ok, frame = cap.retrieve()
                                if ok and frame is not None:
                                    small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
                                    # OpenCV BGR -> B, G, R
                                    b_m = float(small[:, :, 0].mean())
                                    g_m = float(small[:, :, 1].mean())
                                    r_m = float(small[:, :, 2].mean())
                                    y_m = 0.299 * r_m + 0.587 * g_m + 0.114 * b_m
                                    while t_ptr < len(targets) and f_idx >= targets[t_ptr]:
                                        ys.append(y_m)
                                        rs.append(r_m)
                                        gs.append(g_m)
                                        bs.append(b_m)
                                        t_ptr += 1
                            f_idx += 1
                    else:
                        for ts in samples:
                            cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
                            ok, frame = cap.read()
                            if ok and frame is not None:
                                small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
                                b_m = float(small[:, :, 0].mean())
                                g_m = float(small[:, :, 1].mean())
                                r_m = float(small[:, :, 2].mean())
                                y_m = 0.299 * r_m + 0.587 * g_m + 0.114 * b_m
                                ys.append(y_m)
                                rs.append(r_m)
                                gs.append(g_m)
                                bs.append(b_m)
                finally:
                    cap.release()

        if not ys:
            with tempfile.TemporaryDirectory() as td:
                for idx, ts in enumerate(samples):
                    fp = Path(td) / f"s_{idx}.png"
                    subprocess.run(
                        ["ffmpeg", "-y", "-ss", f"{ts:.2f}", "-i", str(clip_path), "-vframes", "1", str(fp)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if fp.exists() and fp.stat().st_size > 0:
                        with Image.open(fp) as im:
                            rgb_im = im.convert("RGB")
                            r_m, g_m, b_m = ImageStat.Stat(rgb_im).mean[:3]
                            y_m = float(ImageStat.Stat(rgb_im.convert("L")).mean[0])
                            ys.append(y_m)
                            rs.append(float(r_m))
                            gs.append(float(g_m))
                            bs.append(float(b_m))

        if not ys:
            return (110.0, 110.0, 110.0, 110.0), False
        n = float(len(ys))
        return (sum(ys) / n, sum(rs) / n, sum(gs) / n, sum(bs) / n), len(ys) == len(samples)

    @classmethod
    def _measure_clip_luma(cls, clip_path: Path) -> float:
        """Đo độ sáng trung bình Y (0..255) trên 3 khung hình đại diện của clip."""
        return cls._measure_clip_color_stats(clip_path)[0]

    @staticmethod
    def _swap_filter_in_cmd(cmd: List[str], old_vf: str, new_vf: str) -> Optional[List[str]]:
        """Copy of `cmd` with `old_vf` replaced by `new_vf` in -filter_complex; None when `old_vf` is not found verbatim."""
        out = list(cmd)
        try:
            fc_idx = out.index("-filter_complex") + 1
        except ValueError:
            return None
        if fc_idx >= len(out) or old_vf not in out[fc_idx]:
            return None
        out[fc_idx] = out[fc_idx].replace(old_vf, new_vf, 1)
        return out

    # ------------------------------------------------------------------ assemble_fast_v1 (speed WP S1)
    # Bump when anything that decides a cached normalised clip changes outside its command line
    # (exposure rule, probe window, relift maths, sidecar layout).
    FAST_NORM_CACHE_VERSION = "assemble_fast_v1.3"
    # Normalise x264 settings with the flag ON. Measured on real normalise graphs against a lossless encode of the
    # same graph: "faster" at CRF 17 gives SSIM/PSNR equal to or above "medium" at CRF 18 (0.98442 vs 0.98415,
    # 0.97139 vs 0.97134) in ~0.55x the encode time, ~6 % larger. OFF keeps medium/18.
    FAST_NORM_X264 = ("-preset", "faster", "-crf", "17")
    _NORM_X264_OFF = ("-preset", "medium", "-crf", "18")
    FAST_NORM_NVENC = ("-c:v", "h264_nvenc", "-profile:v", "high", "-preset", "p4", "-cq", "18", "-b:v", "0")
    _NORM_X264_BLOCK_OFF = ("-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "18", "-threads", "2")
    _NORM_X264_BLOCK_FAST = ("-c:v", "libx264", "-profile:v", "high", "-preset", "faster", "-crf", "17", "-threads", "2")

    @classmethod
    def _fast_encode_settings(cls, cmd: List[str], *, nvenc: bool = False) -> List[str]:
        """``cmd`` with the OFF normalise x264 preset/CRF swapped for ``FAST_NORM_X264`` (or ``FAST_NORM_NVENC`` when ``nvenc=True``)."""
        out = [str(a) for a in cmd]
        if nvenc:
            nb = len(cls._NORM_X264_BLOCK_OFF)
            for i in range(len(out) - nb + 1):
                if tuple(out[i:i + nb]) == cls._NORM_X264_BLOCK_OFF:
                    out[i:i + nb] = list(cls.FAST_NORM_NVENC)
                    return out
        n = len(cls._NORM_X264_OFF)
        for i in range(len(out) - n + 1):
            if tuple(out[i:i + n]) == cls._NORM_X264_OFF:
                out[i:i + n] = list(cls.FAST_NORM_X264)
                break
        return out

    @classmethod
    def _nvenc_to_x264_fallback(cls, cmd: List[str]) -> List[str]:
        out = [str(a) for a in cmd]
        nb = len(cls.FAST_NORM_NVENC)
        for i in range(len(out) - nb + 1):
            if tuple(out[i:i + nb]) == cls.FAST_NORM_NVENC:
                out[i:i + nb] = list(cls._NORM_X264_BLOCK_FAST)
                break
        return out

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _ffmpeg_version_line() -> str:
        try:
            res = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=30)
            return (res.stdout or "").splitlines()[0] if res.stdout else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    @classmethod
    def _fast_norm_cache_key(
        cls,
        job: Dict[str, Any],
        scene_grade_on: bool,
        ffmpeg_version: str,
        sha_fn: Optional[Any] = None,
    ) -> str:
        """Content key of one normalised clip: the pre-probe command with every input file replaced by its sha256
        and the output path dropped, plus everything the exposure relift reads. Same key = same encode."""
        hash_file = sha_fn or cls._file_sha256
        cmd = [str(a) for a in job["cmd_norm"]]
        norm_cmd: List[str] = []
        for i, a in enumerate(cmd):
            if i > 0 and cmd[i - 1] == "-i" and Path(a).is_file():
                norm_cmd.append("sha256:" + hash_file(Path(a)))
            elif i == len(cmd) - 1:
                norm_cmd.append("<OUT>")
            else:
                norm_cmd.append(a)
        _st0 = Path(job["raw_clip"]).stat()
        job["_raw_stat"] = (_st0.st_size, _st0.st_mtime_ns)
        raw_sha = hash_file(Path(job["raw_clip"]))
        job["_raw_sha"] = raw_sha   # atomic encodes re-check it after ffmpeg (a re-pick can swap the file under us)
        payload = {
            "v": cls.FAST_NORM_CACHE_VERSION,
            "ffmpeg": ffmpeg_version,
            "cmd": norm_cmd,
            "base_vf": job["base_vf"],
            "floor_y": job["floor_y"],
            "tol": cls.EXPOSURE_TOLERANCE_Y,
            "max_gamma": exposure_mod.EXPOSURE_MAX_GAMMA,
            "grade_args": list(job["grade_args"]),
            "vc_shot": job["vc_shot"],
            "cam_stab_on": bool(job.get("cam_stab_on")),
            "scene_grade": bool(scene_grade_on),
            "clip_dur": job["clip_dur"],
            "raw_clip": "sha256:" + raw_sha,
            "trim_in": job["trim_in"],
            "add_fade_in": bool(job["add_fade_in"]),
        }
        blob = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ assemble_prewarm_v1 (SO6)
    PREWARM_LOCK_NAME = "assemble_prewarm.lock"
    PREWARM_LOCK_WAIT_S = 1800.0   # the final pass waits at most this long for a running prewarm of the same build dir

    @staticmethod
    @contextlib.contextmanager
    def _build_lock(work_dir: Path, wait_s: float) -> Iterator[bool]:
        """One writer per build dir: an OS file lock (released by the OS if the process dies). ``wait_s`` 0 = try once
        (prewarm: yields False when the final pass or another prewarm holds it); > 0 = wait up to that long (final pass:
        yields False on a timeout and goes on, tmp+rename keeps every clip whole)."""
        path = Path(work_dir) / MasterAssembler.PREWARM_LOCK_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+b")
        got = False
        try:
            deadline = time.monotonic() + max(0.0, wait_s)
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    got = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.5)
            yield got
        finally:
            if got:
                try:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()

    @staticmethod
    def _atomic_encode_cmd(cmd: List[str], norm_out: Path) -> Tuple[List[str], Path]:
        """The same encode command writing ``norm_<sid>.<pid>.tmp.mp4`` (still an .mp4 so ffmpeg picks the muxer); the
        caller ``os.replace``s it onto ``norm_out`` once ffmpeg exited 0, so a reader never sees a half-written clip.
        The pid keeps an orphaned ffmpeg of a killed run (it outlives its parent on Windows) off a later writer's file;
        the final pass's prune removes the leftover."""
        tmp = norm_out.with_name(f"{norm_out.stem}.{os.getpid()}.tmp.mp4")
        out = [str(a) for a in cmd]
        if out[-1] != str(norm_out):
            raise RuntimeError("assemble_prewarm_v1: normalise command does not end with its output path")
        out[-1] = str(tmp)
        return out, tmp

    @classmethod
    def _prewarm_report(
        cls, norm_jobs: List[Dict[str, Any]], shots: List[Dict[str, Any]], open_shots: Set[str], scene_grade_on: bool,
        stage_marks: List[Tuple[str, float]], *, nvenc: bool = False, sha_fn: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Phase B for the settled colour scenes only, then stop: no prune, no loudness, no mux, no master output."""
        t0 = time.perf_counter()
        by_scene: Dict[Tuple[str, ...], List[str]] = {}
        for s in shots:
            if isinstance(s, dict) and s.get("shot_id") is not None:
                by_scene.setdefault(tuple(exposure_mod.scene_color_key(s)), []).append(str(s["shot_id"]))
        have = {str(j["shot_id"]) for j in norm_jobs}
        done_scenes = sorted(
            "|".join(k) for k, ids in by_scene.items()
            if not any(i in open_shots for i in ids) and any(i in have for i in ids)
        )
        done_keys = {k for k in by_scene if "|".join(k) in done_scenes}
        jobs = [j for j in norm_jobs if tuple(exposure_mod.scene_color_key(j["vc_shot"])) in done_keys]
        stats: Dict[str, Any] = {}
        if jobs:
            workers = max(1, min((os.cpu_count() or 4) // 2, len(jobs)))
            res = cls._fast_normalise(jobs, scene_grade_on, workers, atomic=True, nvenc=nvenc, sha_fn=sha_fn)
            stats = {k: v for k, v in res.items() if k not in ("durs", "means")}
        return {
            "success": True,
            "prewarm": {
                "scenes_done": done_scenes, "scenes_waiting": sorted(
                    "|".join(k) for k in by_scene if "|".join(k) not in done_scenes),
                "clips": len(jobs), "cache_hits": stats.get("cache_hits", 0),
                "encoded": len(jobs) - stats.get("cache_hits", 0), "per_clip": stats.get("per_clip", {}),
                "phase_a_s": round((stage_marks[-1][1] - stage_marks[0][1]), 1) if stage_marks else None,
                "normalise_s": round(time.perf_counter() - t0, 1),
            },
        }

    @classmethod
    def _fast_cache_load(cls, sidecar: Path, key: str, norm_out: Path) -> Optional[Dict[str, Any]]:
        """The cached record when the sidecar matches ``key`` AND ``norm_out`` still has the recorded bytes."""
        try:
            rec = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(rec, dict) or rec.get("key") != key or not norm_out.is_file():
            return None
        try:
            if norm_out.stat().st_size != rec.get("out_size") or cls._file_sha256(norm_out) != rec.get("out_sha256"):
                return None
        except OSError:
            return None
        if not isinstance(rec.get("cmd"), list) or not isinstance(rec.get("vf"), str):
            return None
        return rec

    @classmethod
    def _fast_cache_store(cls, sidecar: Path, key: str, norm_out: Path, rec: Dict[str, Any]) -> None:
        full = {
            **rec, "key": key, "out_size": norm_out.stat().st_size, "out_sha256": cls._file_sha256(norm_out),
        }
        tmp = sidecar.with_name(sidecar.name + ".tmp")
        tmp.write_text(json.dumps(full, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, sidecar)

    @classmethod
    def _fast_colour_stats(
        cls,
        clips: List[Path],
        norm_dir: Path,
        workers: int,
        *,
        dur_by_path: Optional[Dict[str, float]] = None,
        sha_fn: Optional[Any] = None,
    ) -> List[Tuple[float, float, float, float]]:
        """``_measure_clip_color_stats`` per clip, cached by clip sha256 in one JSON file in the build dir. The file is
        rewritten with the current cut's clips only, so it never grows past one small entry per shot."""
        hash_file = sha_fn or cls._file_sha256
        cache_path = norm_dir / "colour_stats.fastcache.json"
        stamp = {"v": cls.FAST_NORM_CACHE_VERSION, "cv2": getattr(cv2, "__version__", None) if cv2 is not None else None,
                 "ffmpeg": cls._ffmpeg_version_line()}
        try:
            old = json.loads(cache_path.read_text(encoding="utf-8"))
            entries = old.get("entries") if isinstance(old, dict) and old.get("stamp") == stamp else None
        except (OSError, ValueError):
            entries = None
        entries = entries if isinstance(entries, dict) else {}

        def one(clip: Path) -> Tuple[str, Tuple[float, float, float, float], bool]:
            sha = hash_file(clip)
            hit = entries.get(sha)
            if isinstance(hit, list) and len(hit) == 4 and all(isinstance(v, (int, float)) for v in hit):
                return sha, (float(hit[0]), float(hit[1]), float(hit[2]), float(hit[3])), True
            d_hint = dur_by_path.get(str(clip)) if dur_by_path else None
            if d_hint is not None:
                try:
                    stats, complete = cls._measure_clip_color_samples(clip, dur=d_hint)
                except TypeError:
                    stats, complete = cls._measure_clip_color_samples(clip)
            else:
                stats, complete = cls._measure_clip_color_samples(clip)
            if complete and cls._file_sha256(clip) != sha:
                complete = False   # the clip was swapped while sampling: used this run, never cached under the old sha
            return sha, stats, complete

        if workers > 1 and len(clips) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pairs = list(pool.map(one, clips))
        else:
            pairs = [one(c) for c in clips]
        tmp = cache_path.with_name(cache_path.name + ".tmp")
        # only complete measurements are cached: a partial read or the could-not-read fallback is measured again
        keep = {k: list(v) for k, v, complete in pairs if complete}
        tmp.write_text(json.dumps({"stamp": stamp, "entries": keep}), encoding="utf-8")
        os.replace(tmp, cache_path)
        return [v for _, v, _c in pairs]

    @staticmethod
    def _fast_phase_a_finish(
        norm_jobs: List[Dict[str, Any]],
        a_cmds: List[Tuple[List[str], bool]],
        a_laps: List[Tuple[int, str, Path]],
        a_timbre: List[Tuple[int, str, Optional[str], Path]],
        voice_profiles_by_char: Dict[str, Any],
        workers: int,
        fresh_matches: bool = False,
    ) -> None:
        """assemble_fast_v1 end of Phase A: run the queued audio extractions in parallel (a ``check=True`` failure
        raises once every queued command has finished), take a J/L file only if the command just wrote it (> 200
        bytes), then the timbre lock in shot order with the matches in parallel. The job dicts get exactly the
        ``dlg_wav`` / ``cmd_norm`` dialogue input / pre / post the sequential loop would have given them."""

        def run(item: Tuple[List[str], bool]) -> int:
            return _run_subproc(item[0], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=item[1]).returncode

        rc_by_out: Dict[str, int] = {}
        if a_cmds:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(run, it) for it in a_cmds]
            for (cmd, _chk), fut in zip(a_cmds, futs):
                rc_by_out[str(cmd[-1])] = fut.result()
        for j_idx, field, cand in a_laps:   # a failed run never hands over a file left by an earlier assemble
            if rc_by_out.get(str(cand)) == 0 and cand.exists() and cand.stat().st_size > 200:
                norm_jobs[j_idx][field] = cand
        # a timbre-matched wav must not be any shot's dialogue input or a queued output (e.g. shot "matched_A"'s
        # cleanup is also named dlg_matched_A.wav): such a match is written to its own sub-folder instead
        taken = {str(j.get("dlg_wav")) for j in norm_jobs} | {str(c[-1]) for c, _chk in a_cmds}
        a_timbre = [
            (j_idx, cid, sts, mw.parent / "timbre_matched" / mw.name if str(mw) in taken else mw)
            for j_idx, cid, sts, mw in a_timbre
        ]
        for _j, _c, _s, mw in a_timbre:
            mw.parent.mkdir(parents=True, exist_ok=True)
        matches: List[Tuple[int, str, Optional[str], Path]] = []
        for j_idx, voice_cid, sts_cmd, matched_wav in a_timbre:   # the loop's rule, in shot order
            if voice_cid not in voice_profiles_by_char:
                prof = VoiceTimbreMatcher.extract_voice_profile(norm_jobs[j_idx]["dlg_wav"])
                if prof is not None:
                    voice_profiles_by_char[voice_cid] = prof
            else:
                matches.append((j_idx, voice_cid, sts_cmd, matched_wav))

        def match(item: Tuple[int, str, Optional[str], Path]) -> None:
            j_idx, voice_cid, sts_cmd, matched_wav = item
            if sts_cmd and fresh_matches:   # (prewarm flag ON) a converter that exits 0 without writing must not hand back an earlier run's wav
                matched_wav.unlink(missing_ok=True)
            VoiceTimbreMatcher.apply_voice_timbre_match(
                norm_jobs[j_idx]["dlg_wav"],
                voice_profiles_by_char[voice_cid],
                matched_wav,
                strength=0.65,
                voice_converter_cmd=sts_cmd,
            )

        # an external voice converter is a user command of unknown concurrency safety: those run one at a time
        par = [m for m in matches if not m[2]]
        if par:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(match, m) for m in par]
            for fut in futs:
                fut.result()
        for m in matches:
            if m[2]:
                match(m)
        for j_idx, _cid, _sts, matched_wav in matches:
            job = norm_jobs[j_idx]
            cmd = job["cmd_norm"]
            i_dlg = 9   # ["ffmpeg", "-y", "-ss", t, "-t", d, "-i", raw, "-i", dlg, ...]
            if cmd[i_dlg - 1] != "-i" or cmd[i_dlg] != str(job["dlg_wav"]):
                raise RuntimeError(f"assemble_fast_v1: unexpected normalise command layout for {job['shot_id']}")
            cmd[i_dlg] = str(matched_wav)
            job["dlg_wav"] = matched_wav

    @staticmethod
    def _fast_cache_prune(norm_dir: Path, keep: Sequence[Path]) -> Dict[str, Any]:
        """Reuse-only-current-run bound: the cache IS this master's own normalised clips (one ``norm_<shot>.mp4`` per
        shot in the current cut, which the flag-OFF path writes too) plus a small JSON sidecar each. Clips and sidecars
        of shots no longer in the cut are removed, so the cache never holds more than one encode per current shot.
        Only regular files matching ``norm_*`` directly in ``norm_dir`` are touched (no directories, no recursion)."""
        keep_names = {os.path.normcase(Path(p).name) for p in keep}   # case-insensitive on Windows
        keep_names |= {n + ".fastcache.json" for n in list(keep_names)}
        pruned = 0
        total = 0
        files = 0
        for p in norm_dir.glob("norm_*"):
            if p.is_symlink() or not p.is_file():
                continue
            is_cache_file = p.suffix == ".mp4" or p.name.endswith((".fastcache.json", ".fastcache.json.tmp"))
            if is_cache_file and os.path.normcase(p.name) not in keep_names:
                try:
                    p.unlink()
                    pruned += 1
                    continue
                except OSError:
                    pass
            if is_cache_file:
                files += 1
                total += p.stat().st_size
        return {"dir": str(norm_dir), "files": files, "bytes": total, "pruned": pruned}

    @staticmethod
    def _probe_norm_luma(cmd_norm: List[str], clip_dur: float, edge_skip_s: float = 0.5) -> Optional[float]:
        """Mean limited-range Y the normalise command WILL produce, measured on its filter graph output without
        encoding: same window, rate and rounding as ``exposure.mean_luma_limited`` on the encoded clip (which only
        adds the x264 quantisation, a fraction of a Y step). ``None`` when the graph cannot be probed."""
        cmd = [str(a) for a in cmd_norm]
        try:
            fi = cmd.index("-filter_complex")
        except ValueError:
            return None
        if fi + 3 >= len(cmd) or cmd[fi + 2] != "-map" or "[aout]" not in cmd[fi + 1]:
            return None
        v_label = cmd[fi + 3]
        window = ""
        if clip_dur > 2 * edge_skip_s + 0.8:
            window = f"trim=start={edge_skip_s:.3f}:duration={clip_dur - 2 * edge_skip_s:.3f},setpts=PTS-STARTPTS,"
        # Audio goes to an in-graph anullsink: with two output sinks (trimmed [lumav] + full [aout]) ffmpeg can stall
        # under parallel load (seen on looped-PNG tag/card clips: 2 of 12 hung, each burning the whole timeout).
        graph = (cmd[fi + 1] + f";{v_label}format=yuv420p,{window}fps=4,signalstats,metadata=mode=print:file=-[lumav]"
                 + ";[aout]anullsink")
        inputs = [a for a in cmd[1:fi] if a != "-y"]
        probe = ["ffmpeg", "-nostdin", "-v", "error", *inputs, "-filter_complex", graph,
                 "-map", "[lumav]", "-f", "null", "-"]
        # A timeout returns None -> the caller encodes, measures and applies the flag-OFF relift rule (same result).
        timeout_s = max(60.0, 15.0 * float(clip_dur or 0.0))
        try:
            out = subprocess.run(probe, capture_output=True, text=True, timeout=timeout_s,
                                 stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        vals = [float(v) for v in re.findall(r"signalstats\.YAVG=([\d.]+)", out or "")]
        return round(sum(vals) / len(vals), 1) if vals else None

    @classmethod
    def _fast_relift_plan(cls, job: Dict[str, Any], measured_y: float, scene_grade_on: bool) -> Any:
        """The L68 relift of one clip from a measured mean Y, exactly as the flag-OFF redo builds it.
        ``None``: already at the lift cap (no re-encode helps); ``"swap_failed"``: filter not found verbatim;
        else ``(new_cmd, new_vf)``."""
        a = job["grade_args"]
        pred_full, gamma0 = cls._predict_exposure(a[0], a[1], job["floor_y"])
        if gamma0 >= exposure_mod.EXPOSURE_MAX_GAMMA:
            return None
        pred_after = exposure_mod.full_to_limited(255.0 * exposure_mod.lift_curve(pred_full / 255.0, gamma0))
        offset = float(measured_y) - pred_after
        new_vf_tail = cls._build_di_grade_vf(
            a[0], a[1], mood=a[2], enable_film_grain=a[3], add_fade_in=a[4], add_fade_out=a[5],
            clip_dur=a[6], exposure_floor_y=job["floor_y"], exposure_offset_y=offset, scene_grade=scene_grade_on,
        )
        new_vf = cls._build_virtual_camera_vf(
            job["vc_shot"], clip_dur=a[6], di_tail_vf=new_vf_tail, stabilize=bool(job.get("cam_stab_on"))
        )
        swapped = cls._swap_filter_in_cmd(job["cmd_norm"], job["base_vf"], new_vf)
        if swapped is None:
            return "swap_failed"
        return swapped, new_vf

    @classmethod
    def _fast_normalise(
        cls, norm_jobs: List[Dict[str, Any]], scene_grade_on: bool, workers: int, atomic: bool = False,
        *, nvenc: bool = False, sha_fn: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """assemble_fast_v1 Phase B: per clip, ONE pipelined job (cache check -> exposure probe on the filter graph
        -> one encode with the decided lift -> measure -> black-start check -> duration). Replaces encode-all,
        measure-all, re-encode the misses. The flag-OFF relift rule still runs on the encoded clip when the probe
        could not decide or missed (fallback), so every clip gets at most the one relift OFF would give it."""
        ffv = cls._ffmpeg_version_line()
        tol = cls.EXPOSURE_TOLERANCE_Y
        nv_sem = None
        if nvenc:
            from . import cinematic_camera_v2 as _cam_v2_sem_mod
            nv_sem = _cam_v2_sem_mod.NVENC_SESSION_SEM

        def _run_cmd_with_nv_fallback(cmd_to_run: List[str]) -> None:
            uses_nv = "h264_nvenc" in cmd_to_run and nv_sem is not None
            if not uses_nv:
                _run_subproc(cmd_to_run, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                return
            with nv_sem:
                r = _run_subproc(cmd_to_run, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if r.returncode != 0:
                fb_cmd = cls._nvenc_to_x264_fallback(cmd_to_run)
                _run_subproc(fb_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        def _encode(job: Dict[str, Any]) -> None:
            if not atomic:   # flag OFF (assemble_prewarm_v1): the encode writes the clip in place, as before
                _run_cmd_with_nv_fallback(job["cmd_norm"])
                return
            cmd, tmp = cls._atomic_encode_cmd(job["cmd_norm"], job["norm_out"])
            try:
                _run_cmd_with_nv_fallback(cmd)
                want = job.get("_raw_sha")
                _st1 = Path(job["raw_clip"]).stat()
                # content hash AND (size, mtime) before/after: an A -> B -> A swap restored by copy still moves mtime
                if want and (cls._file_sha256(Path(job["raw_clip"])) != want
                             or (_st1.st_size, _st1.st_mtime_ns) != job.get("_raw_stat", (_st1.st_size, _st1.st_mtime_ns))):
                    # the raw clip was re-picked while ffmpeg ran: the key names the old bytes, so the output must not
                    # be published under it (fail loud; the next pass keys the new clip)
                    raise RuntimeError(f"raw clip changed during the normalise encode: {job['raw_clip']}")
                os.replace(tmp, job["norm_out"])
            finally:
                tmp.unlink(missing_ok=True)

        def one(job: Dict[str, Any]) -> Dict[str, Any]:
            t0 = time.perf_counter()
            norm_out: Path = job["norm_out"]
            sidecar = norm_out.with_name(norm_out.name + ".fastcache.json")
            job["cmd_norm"] = cls._fast_encode_settings(job["cmd_norm"], nvenc=nvenc)   # before the key: settings are in it
            key = cls._fast_norm_cache_key(job, scene_grade_on, ffv, sha_fn=sha_fn)
            rec = cls._fast_cache_load(sidecar, key, norm_out)
            if rec is not None:
                job["cmd_norm"], job["base_vf"] = rec["cmd"], rec["vf"]
                how = "hit"
            else:
                sidecar.unlink(missing_ok=True)
                relift = skipped = False
                how = "probe"
                y_probe = cls._probe_norm_luma(job["cmd_norm"], job["clip_dur"])
                if y_probe is not None and y_probe < job["floor_y"] - tol:
                    plan = cls._fast_relift_plan(job, y_probe, scene_grade_on)
                    if plan == "swap_failed":
                        skipped = True
                    elif plan is not None:
                        job["cmd_norm"], job["base_vf"] = plan
                        relift = True
                _encode(job)
                y = exposure_mod.mean_luma_limited(norm_out, 0.5, job["clip_dur"], True)
                if not relift and not skipped and y is not None and y < job["floor_y"] - tol:
                    plan = cls._fast_relift_plan(job, y, scene_grade_on)
                    if plan == "swap_failed":
                        skipped = True
                    elif plan is not None:
                        job["cmd_norm"], job["base_vf"] = plan
                        relift = True
                        how = "fallback"
                        _encode(job)
                        y = exposure_mod.mean_luma_limited(norm_out, 0.5, job["clip_dur"], True)
                rec = {"cmd": [str(a) for a in job["cmd_norm"]], "vf": job["base_vf"], "y": y, "y_probe": y_probe,
                       "relift": relift, "skipped": skipped, "how": how}
            if not isinstance(rec.get("dur"), (int, float)) or not isinstance(rec.get("black"), bool):
                # duration and black-start read only the clip bytes (verified by sha), raw clip, trim and fade-in
                # (all in the key), so they are stored with the clip and reused on a hit.
                rec["dur"] = cls._probe_duration(norm_out)
                black = cls._fast_unwanted_black_start(
                    norm_out, job["raw_clip"], job["trim_in"], fade_in_requested=job["add_fade_in"]
                )
                # a failed probe is not stored (the next run probes again); this run takes OFF's own verdict
                rec["black"] = bool(black) if black is not None else bool(cls._unwanted_black_start(
                    norm_out, job["raw_clip"], job["trim_in"], fade_in_requested=job["add_fade_in"]
                ))
                # prewarm mode: a clip whose luma could not be measured is not cached, or the final pass would hit with
                # y=None and drop the shot from the EXPOSURE_LOW mean (a cold run would have measured it)
                if not (atomic and rec.get("y") is None):
                    cls._fast_cache_store(
                        sidecar, key, norm_out,
                        rec if black is not None else {k: v for k, v in rec.items() if k != "black"},
                    )
            return {**rec, "how": how, "wall_s": round(time.perf_counter() - t0, 2)}

        if workers > 1 and len(norm_jobs) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(one, norm_jobs))
        else:
            results = [one(j) for j in norm_jobs]
        return {
            "durs": [r["dur"] for r in results],
            "means": [r["y"] for r in results],
            "relifted": [j["shot_id"] for j, r in zip(norm_jobs, results) if r["relift"]],
            "relift_skipped": [j["shot_id"] for j, r in zip(norm_jobs, results) if r["skipped"]],
            "black_starts": [j["shot_id"] for j, r in zip(norm_jobs, results) if r["black"]],
            "per_clip": {
                j["shot_id"]: {k: r[k] for k in ("how", "y_probe", "y", "relift", "wall_s")}
                for j, r in zip(norm_jobs, results)
            },
            "cache_hits": sum(1 for r in results if r["how"] == "hit"),
            "probe_relifts": sum(1 for r in results if r["how"] == "probe" and r["relift"]),
            "fallback_relifts": sum(1 for r in results if r["how"] == "fallback"),
            "workers": workers,
        }

    @staticmethod
    def _predict_exposure(
        clip_stats: Tuple[float, float, float, float],
        scene_med: Tuple[float, float, float, float],
        floor_y: Optional[float],
        offset_y: float = 0.0,
    ) -> Tuple[float, float]:
        """(predicted full-range mean Y after the colour-match shift, mid-tone lift gamma; 1.0 = no lift)."""
        y_c = clip_stats[0]
        b_shift = max(-0.06, min(0.06, (scene_med[0] - y_c) * 0.6 / 255.0))
        pred_full = exposure_mod.predict_post_match_mean_full(y_c, b_shift)
        if floor_y is None or exposure_mod.full_to_limited(pred_full) >= floor_y - offset_y:
            return pred_full, 1.0
        target_full = exposure_mod.limited_to_full(floor_y - offset_y)
        return pred_full, exposure_mod.solve_lift_gamma(pred_full / 255.0, target_full / 255.0)

    @staticmethod
    def _plan_exposure_gamma(
        clip_stats: Tuple[float, float, float, float],
        scene_med: Tuple[float, float, float, float],
        floor_y: Optional[float],
        offset_y: float = 0.0,
    ) -> float:
        """Mid-tone lift gamma (1.0 = none) that takes the colour-matched clip up to `floor_y` (limited-range Y)."""
        return MasterAssembler._predict_exposure(clip_stats, scene_med, floor_y, offset_y)[1]

    @staticmethod
    def _build_di_grade_vf(
        clip_stats: Tuple[float, float, float, float],
        scene_med: Tuple[float, float, float, float],
        mood: str,
        enable_film_grain: bool,
        add_fade_in: bool,
        add_fade_out: bool = False,
        clip_dur: float = 3.0,
        exposure_floor_y: Optional[float] = None,
        exposure_offset_y: float = 0.0,
        scene_grade: bool = False,
        fade_in_max_s: float = 0.45,
        fade_out_max_s: float = 0.35,
    ) -> str:
        """Tạo chuỗi filter DI Color Match + Mood LUT/Parametric Grade + 35mm Film Grain.

        `exposure_floor_y` (limited-range mean Y, see core/exposure.py): when the colour-matched clip would land
        below it, a black-protected mid-tone lift is added; clips at/above the floor are never touched.
        `exposure_offset_y` corrects the model after a measured miss (re-encode pass).
        `scene_grade` (scene_grade_v1): a non-neutral mood look is applied outside a skin mask instead of on the
        whole frame; the neutral look and `scene_grade=False` keep the legacy string exactly.
        """
        y_c, r_c, g_c, b_c = clip_stats
        y_m, r_m, g_m, b_m = scene_med

        delta_y = (y_m - y_c) * 0.6
        b_shift = max(-0.06, min(0.06, delta_y / 255.0))

        # Cân bằng trắng khử lệch sắc độ giữa các batch (trần ±0.08)
        dy_raw = y_m - y_c
        wb_rm = max(-0.08, min(0.08, ((r_m - r_c) - dy_raw) * 0.65 / 128.0))
        wb_gm = max(-0.08, min(0.08, ((g_m - g_c) - dy_raw) * 0.65 / 128.0))
        wb_bm = max(-0.08, min(0.08, ((b_m - b_c) - dy_raw) * 0.65 / 128.0))

        mood_key = (mood or "cinematic_neutral").lower()
        if mood_key == "warm_flashback":
            rs, gs, bs = 0.04, 0.01, -0.05
            rm_m, gm_m, bm_m = 0.04, 0.02, -0.04
            rh, bh = 0.03, -0.03
            contrast, sat = 0.98, 0.88
        elif mood_key == "cold_thriller":
            rs, gs, bs = -0.04, -0.01, 0.05
            rm_m, gm_m, bm_m = -0.02, 0.00, 0.03
            rh, bh = -0.01, 0.02
            contrast, sat = 1.04, 0.93
        else:  # cinematic_neutral
            rs, gs, bs = -0.02, 0.00, 0.02
            rm_m, gm_m, bm_m = 0.00, 0.00, 0.00
            rh, bh = 0.02, -0.02
            contrast, sat = 1.02, 1.01

        rm_tot = max(-0.12, min(0.12, wb_rm + rm_m))
        gm_tot = max(-0.12, min(0.12, wb_gm + gm_m))
        bm_tot = max(-0.12, min(0.12, wb_bm + bm_m))

        parts = [
            f"eq=brightness={b_shift:.4f}:contrast={contrast:.3f}:saturation={sat:.3f}",
            (
                f"colorbalance=rs={rs:.3f}:gs={gs:.3f}:bs={bs:.3f}:"
                f"rm={rm_tot:.4f}:gm={gm_tot:.4f}:bm={bm_tot:.4f}:"
                f"rh={rh:.3f}:bh={bh:.3f}"
            ),
        ]
        lift_gamma = MasterAssembler._plan_exposure_gamma(clip_stats, scene_med, exposure_floor_y, exposure_offset_y)
        lift_vf = exposure_mod.lift_curves_filter(lift_gamma)
        if lift_vf:
            parts.append(lift_vf)
        post: List[str] = ["unsharp=3:3:0.25"]
        if enable_film_grain:
            post.append("noise=c0s=3:c0f=t+u")
        post.append("fps=24")
        if add_fade_in and add_fade_out and clip_dur > 0.08:
            fi_d = min(float(fade_in_max_s), max(0.04, clip_dur * 0.42))
            fo_d = min(float(fade_out_max_s), max(0.04, clip_dur * 0.42))
            fo_st = max(fi_d, clip_dur - fo_d - 0.02)
            post.append(f"fade=t=in:st=0:d={fi_d:.2f}")
            post.append(f"fade=t=out:st={fo_st:.2f}:d={fo_d:.2f}")
        elif add_fade_in and clip_dur > 0.04:
            fi_d = min(float(fade_in_max_s), max(0.04, clip_dur * 0.45))
            post.append(f"fade=t=in:st=0:d={fi_d:.2f}")
        elif add_fade_out and clip_dur > 0.04:
            fo_d = min(float(fade_out_max_s), max(0.04, clip_dur * 0.45))
            fo_st = max(0.02, clip_dur - fo_d - 0.02)
            post.append(f"fade=t=out:st={fo_st:.2f}:d={fo_d:.2f}")
        look = scene_grade_mod.look_for(mood) if scene_grade else None
        if look is not None:
            # colour match + exposure stay whole-frame; only the mood look is kept off the skin
            pre = [
                f"eq=brightness={b_shift:.4f}",
                f"colorbalance=rm={wb_rm:.4f}:gm={wb_gm:.4f}:bm={wb_bm:.4f}",
            ]
            if lift_vf:
                pre.append(lift_vf)
            return scene_grade_mod.skin_protected_tail(pre, look, post)
        return ",".join(parts + post)

    @staticmethod
    def _build_virtual_camera_vf(
        shot: Dict[str, Any], clip_dur: float, di_tail_vf: str, *, stabilize: bool = False
    ) -> str:
        """
        Virtual Camera Rig (Post-Production Optical Dolly / Slider / Easyrig):
        Tạo chuyển động máy mượt mà (cosine ease-in-out) cho các cảnh khóa máy khi gen,
        xóa bỏ cảm giác khung hình chết cứng mà không làm méo khẩu hình AI.
        Khi `stabilize=True` (`world_rules.camera_stabilize_v1`), loại bỏ hoàn toàn `handheld_subtle`,
        `drift_*` cắt theo pixel nguyên và `trunc(.../2)*2` gây rung khung hình; chỉ dùng `static`
        hoặc `zoompan` nội suy trên khung 4K `3840x2160` cho cảnh cao trào, kèm `setpts` cho cảnh tua nhanh quá trình.
        """
        sf_raw = shot.get("speed_factor")
        try:
            sf = float(sf_raw) if sf_raw is not None else 1.0
        except (TypeError, ValueError):
            sf = 1.0
        speed_prefix = f"setpts=PTS/{sf:.4f}," if (1.02 <= sf <= 4.0) else ""

        if stabilize:
            icm = shot.get("intentional_camera_motion")
            native_3d_cam = isinstance(icm, dict) and icm.get("native_3d") is True
            deshake_prefix = (
                "deshake=x=-1:y=-1:w=-1:h=-1:rx=16:ry=16:edge=mirror,"
                if bool(shot.get("deshake_raw")) and not native_3d_cam
                else ""
            )
            prefix = f"{speed_prefix}{deshake_prefix}"
            if clip_dur < 1.8 or bool(shot.get("allow_camera_motion")) or native_3d_cam:
                return (
                    f"{prefix}scale=1920:1080:flags=lanczos:force_original_aspect_ratio=increase,"
                    f"crop=1920:1080,{di_tail_vf}"
                )
            raw_post = str(shot.get("post_camera_motion") or "").strip().lower()
            if not bool(shot.get("allow_post_zoom")):
                raw_post = "static"
            elif not raw_post:
                raw_post = "push_in" if shot.get("is_climax_closeup") else "static"
            n_frames = max(24, int(round(max(1.8, float(clip_dur)) * 24)))
            if raw_post in ("push_in", "push_in_slow", "dolly_in", "zoom_in"):
                return (
                    f"{prefix}fps=24,format=rgb24,scale=7680:4320:flags=lanczos:force_original_aspect_ratio=increase,"
                    f"crop=7680:4320,"
                    f"zoompan=z='1+0.035*(0.5-0.5*cos(PI*in/{n_frames}))':"
                    f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1920x1080:fps=24,format=yuv420p,{di_tail_vf}"
                )
            if raw_post in ("pull_out", "pull_out_slow", "dolly_out", "reveal"):
                return (
                    f"{prefix}fps=24,format=rgb24,scale=7680:4320:flags=lanczos:force_original_aspect_ratio=increase,"
                    f"crop=7680:4320,"
                    f"zoompan=z='1.035-0.035*(0.5-0.5*cos(PI*in/{n_frames}))':"
                    f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1920x1080:fps=24,format=yuv420p,{di_tail_vf}"
                )
            return (
                f"{prefix}scale=1920:1080:flags=lanczos:force_original_aspect_ratio=increase,"
                f"crop=1920:1080,{di_tail_vf}"
            )

        if clip_dur < 1.8 or bool(shot.get("allow_camera_motion")):
            return (
                f"{speed_prefix}scale=1920:1080:flags=lanczos:force_original_aspect_ratio=increase,"
                f"crop=1920:1080,{di_tail_vf}"
            )

        raw_post = str(shot.get("post_camera_motion") or "").strip().lower()
        if not raw_post:
            raw_post = "push_in" if shot.get("is_climax_closeup") else "static"

        dur_s = max(1.8, float(clip_dur))
        if raw_post in ("push_in", "push_in_slow", "dolly_in", "zoom_in"):
            return (
                f"{speed_prefix}scale=w='trunc(1920*(1+0.045*(0.5-0.5*cos(3.14159*t/{dur_s:.2f})))/2)*2':"
                f"h='trunc(1080*(1+0.045*(0.5-0.5*cos(3.14159*t/{dur_s:.2f})))/2)*2':eval=frame:flags=lanczos,"
                f"crop=1920:1080,{di_tail_vf}"
            )
        if raw_post in ("pull_out", "pull_out_slow", "dolly_out", "reveal"):
            return (
                f"{speed_prefix}scale=w='trunc(1920*(1.045-0.045*(0.5-0.5*cos(3.14159*t/{dur_s:.2f})))/2)*2':"
                f"h='trunc(1080*(1.045-0.045*(0.5-0.5*cos(3.14159*t/{dur_s:.2f})))/2)*2':eval=frame:flags=lanczos,"
                f"crop=1920:1080,{di_tail_vf}"
            )
        if raw_post in ("drift_right", "pan_right", "slider_right"):
            return (
                f"{speed_prefix}scale=2000:1126:flags=lanczos:force_original_aspect_ratio=increase,"
                f"crop=1920:1080:x='(iw-1920)*(0.5-0.5*cos(3.14159*t/{dur_s:.2f}))':y='(ih-1080)/2',{di_tail_vf}"
            )
        if raw_post in ("drift_left", "pan_left", "slider_left"):
            return (
                f"{speed_prefix}scale=2000:1126:flags=lanczos:force_original_aspect_ratio=increase,"
                f"crop=1920:1080:x='(iw-1920)*(0.5+0.5*cos(3.14159*t/{dur_s:.2f}))':y='(ih-1080)/2',{di_tail_vf}"
            )
        if raw_post in ("handheld_subtle", "handheld", "breathing"):
            return (
                f"{speed_prefix}scale=1976:1112:flags=lanczos:force_original_aspect_ratio=increase,"
                f"crop=1920:1080:x='(iw-1920)*(0.5+0.38*sin(1.65*t))':y='(ih-1080)*(0.5+0.35*cos(1.25*t))',{di_tail_vf}"
            )
        return (
            f"{speed_prefix}scale=1920:1080:flags=lanczos:force_original_aspect_ratio=increase,"
            f"crop=1920:1080,{di_tail_vf}"
        )

    @classmethod
    def create_character_tag_png(
        cls,
        name: str,
        role: str,
        output_path: Path,
        accent_color: Optional[Tuple[int, int, int, int]] = None,
        *,
        text_only: bool = False,
    ) -> Path:
        """Tạo thẻ định danh nhân vật cho khung 1080p (`text_only=True`: không nền, không vai trò, chỉ chữ tên nét)."""
        if text_only:
            try:
                font_name = ImageFont.truetype("arialbd.ttf", 36)
            except Exception:
                font_name = ImageFont.load_default()
            label = (name or "").strip().upper()
            dummy = Image.new("RGBA", (1, 1))
            d0 = ImageDraw.Draw(dummy)
            nb = d0.textbbox((0, 0), label, font=font_name, stroke_width=2)
            pad_x, pad_y = 14, 10
            box_w = max(24, (nb[2] - nb[0]) + pad_x * 2 + 4)
            box_h = max(24, (nb[3] - nb[1]) + pad_y * 2 + 4)
            img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            tx = pad_x - nb[0]
            ty = pad_y - nb[1]
            # Soft drop shadow + dark crisp stroke on 100% transparent background (zero box/pill)
            d.text((tx + 2, ty + 2), label, font=font_name, fill=(0, 0, 0, 145))
            d.text(
                (tx, ty),
                label,
                font=font_name,
                fill=(255, 255, 255, 255),
                stroke_width=2,
                stroke_fill=(10, 14, 22, 215),
            )
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(output_path)
            return output_path

        if accent_color is None:
            role_up = (role or "").upper()
            accent_color = (234, 179, 8, 255)
            for key, col in cls.ROLE_COLORS.items():
                if key in role_up:
                    accent_color = col
                    break

        try:
            font_name = ImageFont.truetype("arialbd.ttf", 32)
            font_title = ImageFont.truetype("arial.ttf", 22)
        except Exception:
            font_name = ImageFont.load_default()
            font_title = ImageFont.load_default()

        dummy = Image.new("RGBA", (1, 1))
        draw = ImageDraw.Draw(dummy)
        pad_x, pad_y = 28, 16
        nb = draw.textbbox((0, 0), name.upper(), font=font_name)
        rb = draw.textbbox((0, 0), role, font=font_title)
        tw = max(nb[2] - nb[0], rb[2] - rb[0])
        th = (nb[3] - nb[1]) + (rb[3] - rb[1]) + 10
        box_w = tw + pad_x * 2 + 16
        box_h = th + pad_y * 2

        img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [0, 0, box_w - 1, box_h - 1],
            radius=10,
            fill=(15, 23, 42, 218),
            outline=(255, 255, 255, 85),
            width=2,
        )
        d.rounded_rectangle([12, 14, 18, box_h - 14], radius=3, fill=accent_color)

        tx = 32
        ty = pad_y - 2
        d.text((tx, ty), name.upper(), font=font_name, fill=(255, 255, 255, 255))
        d.text((tx, ty + (nb[3] - nb[1]) + 10), role, font=font_title, fill=(203, 213, 225, 235))

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path)
        return output_path

    @staticmethod
    def create_scene_card_png(title: str, output_path: Path) -> Path:
        """Tạo thẻ địa điểm/bối cảnh tinh gọn ở góc dưới trái cho cảnh mở chuyển bối cảnh."""
        try:
            font = ImageFont.truetype("arialbd.ttf", 24)
        except Exception:
            font = ImageFont.load_default()
        dummy = Image.new("RGBA", (1, 1))
        d0 = ImageDraw.Draw(dummy)
        tb = d0.textbbox((0, 0), title, font=font)
        w = (tb[2] - tb[0]) + 44
        h = (tb[3] - tb[1]) + 24
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [0, 0, w - 1, h - 1],
            radius=6,
            fill=(15, 23, 42, 195),
            outline=(234, 179, 8, 170),
            width=1,
        )
        d.text((22, 11), title, font=font, fill=(248, 250, 252, 245))
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path)
        return output_path

    @staticmethod
    def _write_stereo_wav(
        path: Path,
        samples_l: np.ndarray,
        samples_r: Optional[np.ndarray] = None,
        sr: int = 48000,
    ) -> Path:
        if samples_r is None:
            samples_r = samples_l
        stereo = np.stack([samples_l, samples_r], axis=1)
        stereo = np.clip(stereo, -0.98, 0.98)
        pcm = (stereo * 32767.0).astype(np.int16)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return path

    @classmethod
    def synthesize_room_tone_wav(cls, duration_s: float, output_path: Path, sr: int = 48000) -> Path:
        """Tạo dải Room Tone liên tục (cabin/terminal hum êm ái, không gắt) chạy xuyên cảnh."""
        return CinemaAudioEngine.build_scene_ambience_track(
            [(0.0, max(1.0, float(duration_s)), "LOC_UNKNOWN")],
            output_path=output_path,
            total_duration_s=duration_s,
            sr=sr,
        )

    @classmethod
    def synthesize_tension_bgm_wav(cls, duration_s: float, output_path: Path, sr: int = 48000) -> Path:
        """Tạo lớp nhạc nền căng thẳng điện ảnh đa hợp âm khi chưa có BGM ngoài."""
        return CinemaAudioEngine.build_dynamic_score_track(
            [(0.0, max(1.0, float(duration_s)), "tension")],
            output_path=output_path,
            total_duration_s=duration_s,
            sr=sr,
        )

    @classmethod
    def synthesize_foley_sfx_track(
        cls,
        duration_s: float,
        sfx_events: List[Tuple[float, str]],
        output_path: Path,
        sr: int = 48000,
    ) -> Path:
        """Tổng hợp dải Stem 3 Foley SFX 12 lớp theo các mốc thời gian hành động thực trên timeline."""
        return CinemaAudioEngine.build_foley_track(duration_s, sfx_events, output_path, sr=sr)

    @staticmethod
    def _generate_edge_tts(text: str, output_mp3: Path, voice: str = "en-US-ChristopherNeural") -> bool:
        cmd = ["edge-tts", "--text", text.strip(), "--voice", voice, "--write-media", str(output_mp3)]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return res.returncode == 0 and output_mp3.exists() and output_mp3.stat().st_size > 0

    @classmethod
    def _loudnorm_two_pass(cls, input_media: Path, output_media: Path, has_video: bool = True) -> Dict[str, Any]:
        """Chạy FFmpeg loudnorm 2-Pass chuẩn EBU R128: -16.0 LUFS, TP <= -1.5 dB."""
        pass1_cmd = [
            "ffmpeg", "-y", "-i", str(input_media),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f", "null", "-",
        ]
        p1 = _run_subproc(pass1_cmd, capture_output=True, text=True, check=True)
        stderr = p1.stderr
        json_matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.DOTALL)

        v_args = ["-c:v", "copy"] if has_video else ["-vn"]
        if not json_matches:
            _run_subproc(
                [
                    "ffmpeg", "-y", "-i", str(input_media),
                    *v_args,
                    "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    "-movflags", "+faststart",
                    str(output_media),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"mode": "1-pass-fallback"}

        stats = json.loads(json_matches[-1])
        inp_i = str(stats.get("input_i", "-24.0"))
        if "-inf" in inp_i.lower():
            _run_subproc(
                [
                    "ffmpeg", "-y", "-i", str(input_media),
                    *v_args,
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    "-movflags", "+faststart",
                    str(output_media),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"mode": "silent-passthrough"}

        af_pass2 = (
            f"loudnorm=I=-16:TP=-1.5:LRA=11:"
            f"measured_I={stats['input_i']}:"
            f"measured_TP={stats['input_tp']}:"
            f"measured_LRA={stats['input_lra']}:"
            f"measured_thresh={stats['input_thresh']}:"
            f"offset={stats['target_offset']}:linear=true"
        )
        _run_subproc(
            [
                "ffmpeg", "-y", "-i", str(input_media),
                *v_args,
                "-af", af_pass2,
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart",
                str(output_media),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"mode": "2-pass", "measured_pass1": stats}

    @classmethod
    def measure_ebur128(cls, media_path: Path, audio_only: bool = False) -> Dict[str, Any]:
        """Đo thực tế Integrated Loudness (LUFS) & True Peak (dBTP) trên file xuất xưởng.

        ``audio_only`` (assemble_fast_v1): ``-vn`` on the input so the video stream is not decoded (same numbers,
        ~10x faster on a 1080p master)."""
        cmd = [
            "ffmpeg", *(["-vn"] if audio_only else []), "-i", str(media_path),
            "-af", "ebur128=framelog=verbose:peak=true",
            "-f", "null", "-",
        ]
        res = _run_subproc(cmd, capture_output=True, text=True)
        text = res.stderr
        i_match = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", text)
        tp_match = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", text)
        return {
            "integrated_lufs": float(i_match[-1]) if i_match else None,
            "true_peak_dbfs": float(tp_match[-1]) if tp_match else None,
        }

    @staticmethod
    def _discover_assets_audio_dir(output_mp4: Path, first_clip: Path) -> Optional[Path]:
        for anchor in (output_mp4.parent, output_mp4.parent.parent, first_clip.parent, first_clip.parent.parent):
            cand = anchor / "assets" / "audio"
            if cand.exists() and cand.is_dir():
                return cand
        return None

    # ------------------------------------------------------------------ dissolve runs
    @classmethod
    def _render_dissolve_runs(cls, items: List[Dict[str, Any]], run_dir: Path) -> List[Path]:
        """Returns the clip list for the concat demuxer, with every run of dissolve-joined clips rendered as ONE
        clip whose joins are real cross-dissolves (``xfade`` + ``acrossfade``).

        ``items``: ``[{"path", "dur", "ov_in"}]``; ``ov_in`` > 0 means "dissolve with the previous item, overlapping
        by that many seconds" (so the run lasts ``sum(dur) - sum(ov_in)``). Items without overlap pass through.
        """
        out: List[Path] = []
        i = 0
        n = len(items)
        while i < n:
            j = i + 1
            while j < n and float(items[j].get("ov_in") or 0.0) > 0.0:
                j += 1
            run = items[i:j]
            if len(run) == 1:
                out.append(Path(run[0]["path"]))
            else:
                run_dir.mkdir(parents=True, exist_ok=True)
                out.append(cls._render_dissolve_run(run, run_dir / f"dissolve_{i:03d}.mp4"))
            i = j
        return out

    # Windows caps a command line at 32767 chars: a longer chain of dissolves is rendered in groups, then joined.
    MAX_DISSOLVE_INPUTS = 24

    @classmethod
    def _render_dissolve_run(cls, run: List[Dict[str, Any]], out_path: Path) -> Path:
        size = max(2, int(cls.MAX_DISSOLVE_INPUTS))
        if len(run) > size:
            groups: List[Dict[str, Any]] = []
            for g, start in enumerate(range(0, len(run), size)):
                part = run[start:start + size]
                if len(part) == 1:
                    groups.append(dict(part[0]))
                    continue
                path = cls._render_dissolve_run(
                    part, out_path.with_name(f"{out_path.stem}_n{len(run)}_g{g:03d}.mp4")
                )
                dur = sum(float(p["dur"]) for p in part) - sum(float(p["ov_in"]) for p in part[1:])
                groups.append({"path": path, "dur": dur, "ov_in": float(part[0].get("ov_in") or 0.0)})
            return cls._render_dissolve_run(groups, out_path)
        cmd: List[str] = ["ffmpeg", "-y"]
        for it in run:
            cmd += ["-i", str(it["path"])]
        chains: List[str] = []
        for k in range(len(run)):
            chains.append(f"[{k}:v]fps=24,settb=1/24,setpts=PTS-STARTPTS,format=yuv420p[v{k}]")
            chains.append(
                f"[{k}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS[a{k}]"
            )
        v_cur, a_cur = "v0", "a0"
        length = float(run[0]["dur"])
        for k in range(1, len(run)):
            d = float(run[k]["ov_in"])
            chains.append(
                f"[{v_cur}][v{k}]xfade=transition=fade:duration={d:.3f}:offset={max(0.0, length - d):.3f}[vx{k}]"
            )
            chains.append(f"[{a_cur}][a{k}]acrossfade=d={d:.3f}:c1=tri:c2=tri[ax{k}]")
            v_cur, a_cur = f"vx{k}", f"ax{k}"
            length += float(run[k]["dur"]) - d
        cmd_base = cmd + [
            "-filter_complex", ";".join(chains),
            "-map", f"[{v_cur}]", "-map", f"[{a_cur}]",
        ]
        v_tail = [
            "-pix_fmt", "yuv420p", "-r", "24", "-video_track_timescale", "12288",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_path),
        ]
        cmd_nv = cmd_base + ["-c:v", "h264_nvenc", "-profile:v", "high", "-preset", "p4", "-cq", "18", "-b:v", "0"] + v_tail
        cmd_x264 = cmd_base + ["-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "18", "-threads", "2"] + v_tail
        from muse_studio.core import cinematic_camera_v2 as _cam_v2_dissolve
        _cam_v2_dissolve.run_ffmpeg_nvenc_or_x264(
            cmd_nv, cmd_x264, out_path=None, capture_output=False,
        )
        got = cls._probe_duration(out_path)
        if abs(got - length) > 0.35:
            raise RuntimeError(
                f"dissolve run {out_path.name}: duration {got:.2f}s != expected {length:.2f}s "
                f"(clips {[Path(it['path']).name for it in run]})"
            )
        return out_path

    # ------------------------------------------------------------------ stem null-sum check
    STEM_DURATION_TOLERANCE_SAMPLES = int(0.08 * 48000)  # 80 ms (~3.75 AAC frames at 48 kHz)

    @staticmethod
    def _astats_rms_and_samples(cmd_prefix: List[str], af: str) -> Tuple[Optional[float], Optional[int]]:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", *cmd_prefix, "-filter_complex", af, "-f", "null", "-"],
            capture_output=True, text=True,
        )
        if res.returncode != 0:
            return None, None
        stderr = res.stderr or ""
        found_rms = re.findall(r"RMS level dB:\s*(-?\d+(?:\.\d+)?|-?inf)", stderr)
        found_smp = re.findall(r"Number of samples:\s*(\d+)", stderr)
        rms = None if not found_rms else (-200.0 if "inf" in found_rms[-1] else float(found_rms[-1]))
        samples = int(found_smp[-1]) if found_smp else None
        return rms, samples

    @classmethod
    def _astats_rms_db(cls, cmd_prefix: List[str], af: str) -> Optional[float]:
        rms, _ = cls._astats_rms_and_samples(cmd_prefix, af)
        return rms

    @classmethod
    def _null_residual_db(
        cls, ref: Path, parts: Sequence[Path], ref_gain_db: float = 0.0, audio_only: bool = False
    ) -> Optional[float]:
        """RMS of ``ref * gain - sum(parts)`` relative to the RMS of ``ref * gain``, in dB (more negative = the
        parts sum to the reference more exactly). ``-200`` means a perfect null; ``None`` when unmeasurable.
        Duration differences beyond ``STEM_DURATION_TOLERANCE_SAMPLES`` (codec frame padding) return ``0.0``.
        ``audio_only`` (assemble_fast_v1): ``-vn`` on every input, so a video master is not decoded."""
        vn: List[str] = ["-vn"] if audio_only else []
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        gain = f"volume={ref_gain_db:.3f}dB," if ref_gain_db else ""
        ref_rms, ref_samples = cls._astats_rms_and_samples(
            [*vn, "-i", str(ref)],
            f"[0:a]{fmt},{gain}astats=measure_perchannel=none:measure_overall=RMS_level+Number_of_samples",
        )
        if ref_rms is None or ref_rms <= -90.0:
            return None
        pre: List[str] = [*vn, "-i", str(ref)]
        for p in parts:
            pre += [*vn, "-i", str(p)]
        plist = "".join(f"[p{k}]" for k in range(len(parts)))
        fc = f"[0:a]{fmt},{gain.rstrip(',') or 'anull'}[ref];"
        fc += "".join(f"[{k + 1}:a]{fmt}[p{k}];" for k in range(len(parts)))
        fc += (
            f"{plist}amix=inputs={len(parts)}:duration=longest:normalize=0,volume=-1,asplit=2[neg_m][neg];"
            "[neg_m]astats=measure_perchannel=none:measure_overall=Number_of_samples,anullsink;"
            "[ref][neg]amix=inputs=2:duration=shortest:normalize=0,"
            "astats=measure_perchannel=none:measure_overall=RMS_level"
        )
        res_rms, neg_samples = cls._astats_rms_and_samples(pre, fc)
        if res_rms is None or ref_samples is None or neg_samples is None:
            return None
        if abs(ref_samples - neg_samples) > cls.STEM_DURATION_TOLERANCE_SAMPLES:
            return 0.0
        return round(res_rms - ref_rms, 2)

    # ------------------------------------------------------------------ master lock
    LOCK_NAME = "master_lock.json"

    @classmethod
    def write_master_lock(
        cls,
        master_mp4: Path,
        shot_timeline: List[Dict[str, Any]],
        duration_s: float,
        build_dir: Path,
        title: str = "",
        music_policy: Optional[Dict[str, Any]] = None,
        loudness_ok: Optional[bool] = None,
        loudness: Optional[Dict[str, Any]] = None,
        stem_ok: Optional[bool] = None,
        loudness_target: Optional[Dict[str, float]] = None,
        super_log: Optional[List[Dict[str, Any]]] = None,
        insert_log: Optional[List[Dict[str, Any]]] = None,
        opening_title_s: Optional[float] = None,
        opening_title_slate: Optional[Dict[str, Any]] = None,
    ) -> Path:
        """Records THE delivered master (and the shot timeline inside it) next to it.

        ``deliver`` reads this instead of guessing a file name, so a master that was re-mixed or renamed is never
        silently swapped for another one.
        """
        master_mp4 = Path(master_mp4)
        lock_path = master_mp4.parent / cls.LOCK_NAME
        st = master_mp4.stat()
        lock_doc: Dict[str, Any] = {
                "schema": 1,
                "master_mp4": master_mp4.name,
                "master_abs": str(master_mp4.resolve()),
                "size_bytes": st.st_size,
                "sha256": _file_sha256(master_mp4),
                "loudness_ok": loudness_ok,
                "loudness": loudness or {},
                "loudness_target": loudness_target or {
                    "integrated_lufs": cls.LOUDNESS_TARGET_LUFS,
                    "true_peak_dbfs": cls.TRUE_PEAK_MAX_DBFS,
                },
                "stem_ok": stem_ok,
                "duration_s": round(float(duration_s), 3),
                "build_dir": str(Path(build_dir).resolve()),
                "normalized_clips_dir": str((Path(build_dir) / "normalized_clips").resolve()),
                "title": title,
                "music_policy": music_policy or {},
                "super_log": super_log or [],
                "shot_timeline": shot_timeline,
        }
        if insert_log:  # readable_insert_v1 only: a lock without inserts stays byte-identical
            lock_doc["insert_log"] = insert_log
        if opening_title_s is not None and float(opening_title_s) > 0.0:
            lock_doc["opening_title_s"] = round(float(opening_title_s), 3)
        if isinstance(opening_title_slate, dict) and opening_title_slate:
            lock_doc["opening_title_slate"] = dict(opening_title_slate)
        lock_path.write_text(json.dumps(lock_doc, indent=2, ensure_ascii=False), encoding="utf-8")
        return lock_path

    @classmethod
    def resolve_locked_master(cls, master_dir: Path, explicit: Optional[Path] = None) -> Dict[str, Any]:
        """Which master does ``deliver`` use? ``explicit`` > the lock > the only ``final_master_1080p*.mp4``.

        Returns ``{"master": Path, "source": "explicit"|"lock"|"only_candidate", "lock": dict|None}``. Raises
        ``ValueError`` (with a message that says what to do) when the lock is stale or the choice is ambiguous.
        """
        master_dir = Path(master_dir)
        lock: Optional[Dict[str, Any]] = None
        lock_path = master_dir / cls.LOCK_NAME
        unreadable = False
        if lock_path.exists():
            try:
                lock = json.loads(lock_path.read_text(encoding="utf-8"))
            except Exception:
                lock = None
            if not isinstance(lock, dict) or not lock.get("master_mp4"):
                lock, unreadable = None, True
        if explicit is not None:
            exp_path = Path(explicit)
            adj_lock_path = exp_path.parent / cls.LOCK_NAME
            exp_lock = lock
            if adj_lock_path != lock_path and adj_lock_path.exists():
                try:
                    cand_lock = json.loads(adj_lock_path.read_text(encoding="utf-8"))
                    if isinstance(cand_lock, dict) and cand_lock.get("master_mp4"):
                        exp_lock = cand_lock
                except Exception:
                    pass
            return {"master": exp_path, "source": "explicit", "lock": exp_lock if _lock_matches(exp_lock, exp_path) else None}
        if unreadable:
            raise ValueError(
                f"{lock_path.name} is unreadable or names no master. Re-run assemble, or pass --master explicitly."
            )
        if lock:
            cand = master_dir / str(lock.get("master_mp4") or "")
            if not cand.exists():
                raise ValueError(
                    f"{lock_path.name} points at {cand.name}, which no longer exists. Re-run assemble, or pass --master."
                )
            if not _lock_matches(lock, cand):
                raise ValueError(
                    f"{cand.name} changed after it was locked (size or content differs from {lock_path.name}). "
                    "Re-run assemble to lock the current master, or pass --master explicitly."
                )
            return {"master": cand, "source": "lock", "lock": lock}
        cands = sorted(p for p in master_dir.glob("final_master_1080p*.mp4") if p.is_file())
        if len(cands) == 1:
            return {"master": cands[0], "source": "only_candidate", "lock": None}
        if not cands:
            raise ValueError(f"no master found in {master_dir} (no {cls.LOCK_NAME}, no final_master_1080p*.mp4).")
        raise ValueError(
            f"ambiguous master in {master_dir}: {[c.name for c in cands]} and no {cls.LOCK_NAME}. "
            "Pass --master <file> for the one you locked, or re-run assemble."
        )

    # Delivered-master loudness gate (project spec: -16 LUFS, true peak <= -1.5 dBTP on the ENCODED master).
    # The mix bus is limited a little lower because the AAC encode overshoots its input peaks.
    BUS_TRUE_PEAK_DBFS = -2.0
    LOUDNESS_TARGET_LUFS = -16.0
    LOUDNESS_TOLERANCE_LU = 1.5
    TRUE_PEAK_MAX_DBFS = -1.5

    @classmethod
    def resolve_loudness_target(cls, story_bible: Optional[Dict[str, Any]] = None) -> Tuple[float, float]:
        """Per-film ``(target_lufs, true_peak_max_dbfs)``: the film's delivery loudness preset
        (``studio_face.loudness_preset``, also read by ``film.py mastercheck``); ``(-16.0, -1.5)`` for what is unset."""
        from studio_face import loudness_preset  # neutral package (import boundary)

        preset = loudness_preset.from_bible(story_bible)
        return (preset.get("integrated_lufs", cls.LOUDNESS_TARGET_LUFS),
                preset.get("true_peak_dbtp", cls.TRUE_PEAK_MAX_DBFS))

    @classmethod
    def loudness_verdict(
        cls,
        measured: Optional[Dict[str, Any]],
        target_lufs: Optional[float] = None,
        true_peak_max_dbfs: Optional[float] = None,
    ) -> Optional[bool]:
        """True / False for the encoded master's loudness and peak; ``None`` when it could not be measured."""
        i = (measured or {}).get("integrated_lufs")
        tp = (measured or {}).get("true_peak_dbfs")
        if i is None or tp is None or float(i) <= -69.0:
            return None
        tgt_i = cls.LOUDNESS_TARGET_LUFS if target_lufs is None else float(target_lufs)
        tgt_tp = cls.TRUE_PEAK_MAX_DBFS if true_peak_max_dbfs is None else float(true_peak_max_dbfs)
        return bool(
            abs(float(i) - tgt_i) <= cls.LOUDNESS_TOLERANCE_LU
            and float(tp) <= tgt_tp
        )

    STEM_RESIDUAL_MAX_DB = -30.0
    STEM_CHECKS = (
        "stem_null_residual_db", "stem_wav_vs_mix_db", "stem_wav_vs_master_db", "stem_m4a_vs_master_db",
    )

    @classmethod
    def stem_verdict(cls, check: Dict[str, Any]) -> bool:
        """True only when every stem null-sum (lossless and delivered) was measured and is low enough."""
        return all(check.get(k) is not None and check[k] <= cls.STEM_RESIDUAL_MAX_DB for k in cls.STEM_CHECKS)

    @staticmethod
    def delivery_gate_failures(loudness_ok: Optional[bool], stem_ok: Optional[bool]) -> List[str]:
        """The gates that block trailer/shorts. Only an explicit True passes: a gate that did not run is no pass."""
        return [name for name, ok in (("loudness", loudness_ok), ("stem null-sum", stem_ok)) if ok is not True]

    MUSIC_POLICIES = ("none", "score", "bgm_file")
    # Conservative: only an explicit "no music" style statement turns the score off. "native audio only" alone does not.
    _NO_MUSIC_RE = re.compile(
        r"\b(?:no|without|zero|omit|omitted|skip|(?:never|do\s+not|don['\u2019]?t|must\s+not|avoid)"
        r"(?:\s+(?:use|using|add|adding|include|including|play|playing|generate|generating))?)\s+"
        r"(?:(?:a|an|any|all|or|and|added|extra|background|musical|non[- ]?diegetic|synthesi[sz]ed)\s+){0,3}"
        r"(?:music|score|bgm|soundtrack)\b"
        r"|\b(?:music|score|bgm|soundtrack)\s+(?:(?:is|are)\s+)?(?:(?:strictly|completely)\s+)?"
        r"(?:forbidden|prohibited|banned|disallowed|disabled|not\s+(?:allowed|permitted|used|wanted))\b"
        r"|\b(?:music|score|bgm|soundtrack)\s*[:=\-]\s*(?:none|off|no)\b"
        r"|\bmusic[- ]?free\b|\bnon[- ]?musical\b",
        re.IGNORECASE,
    )

    @classmethod
    def resolve_music_policy(
        cls,
        story_bible: Optional[Dict[str, Any]],
        shots_manifest: Optional[Dict[str, Any]] = None,
        bgm_path: Optional[Path] = None,
        explicit: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Decides whether the mix carries a score. Returns ``{"policy": none|score|bgm_file, "source": str}``.

        Order: explicit argument > ``music_policy`` field (bible top level / ``world_rules`` / manifest) >
        conservative wording in ``audio_policy`` ("no music", "music: none") > a given ``bgm_path`` > default
        ``score`` (the synthesized dynamic score, the legacy behaviour for films that never said anything).
        """
        bible = story_bible or {}
        wr = bible.get("world_rules") if isinstance(bible.get("world_rules"), dict) else {}
        man = shots_manifest or {}
        raw_sources: List[Tuple[str, Any]] = [
            ("argument", explicit),
            ("bible.music_policy", bible.get("music_policy")),
            ("world_rules.music_policy", wr.get("music_policy")),
            ("manifest.music_policy", man.get("music_policy")),
        ]
        for src, raw in raw_sources:
            val = re.sub(r"[\s\-]+", "_", str(raw or "").strip().lower())
            if val in ("off", "no", "silent", "silence"):
                val = "none"
            if val in cls.MUSIC_POLICIES:
                if val == "bgm_file" and not (bgm_path and Path(bgm_path).exists()):
                    _log.warning("music_policy=bgm_file (%s) but no bgm file given/found: no music in the mix", src)
                    return {"policy": "none", "source": f"{src}:bgm_file_missing"}
                return {"policy": val, "source": src}
        for src, raw in (
            ("world_rules.audio_policy", wr.get("audio_policy")),
            ("bible.audio_policy", bible.get("audio_policy")),
        ):
            if raw and cls._NO_MUSIC_RE.search(str(raw)):
                return {"policy": "none", "source": src}
        if bgm_path and Path(bgm_path).exists():
            return {"policy": "bgm_file", "source": "bgm_path"}
        return {"policy": "score", "source": "default"}

    @staticmethod
    def character_tag_allowed(shot: Dict[str, Any], char: Dict[str, Any],
                              bible: Optional[Dict[str, Any]] = None) -> bool:
        """craft_s2_v1: reserve a first-appearance super for a visible named human's face."""
        if ((bible or {}).get("world_rules") or {}).get("craft_s2_v1") is not True:
            return True
        from studio_face.characters import is_cast
        from studio_face.kf_drift import is_detail_shot, size_class
        cid = shot.get("primary_character_id")
        visible = (shot.get("blocking") or {}).get("in_frame", shot.get("characters_present") or [])
        return (is_cast(char) and cid in visible and shot.get("lead_face_required") is not False
                and size_class(shot.get("framing")) != "INSERT" and not is_detail_shot(shot))

    @classmethod
    def assemble_project(
        cls,
        shots_manifest: Dict[str, Any],
        clip_paths_by_shot: Dict[str, Path],
        output_mp4: Path,
        story_bible: Optional[Dict[str, Any]] = None,
        qc_reports: Optional[Dict[str, Dict[str, Any]]] = None,
        bgm_path: Optional[Path] = None,
        room_tone_path: Optional[Path] = None,
        work_dir: Optional[Path] = None,
        capcut_draft: bool = False,
        color_mood: str = "cinematic_neutral",
        enable_film_grain: bool = True,
        enable_voice_timbre_lock: bool = True,
        enable_j_l_cuts: bool = True,
        with_titles: bool = False,
        export_stems: bool = True,
        build_promo_kit: bool = False,
        music_policy: Optional[str] = None,
        include_narration_in_srt: Optional[bool] = None,
        dissolve_s: Optional[float] = None,
        project_dir: Optional[Path] = None,
        prewarm_open_shots: Optional[Collection[str]] = None,
        _lock_held: bool = False,
        enable_character_tags: bool = True,
        native_post: bool = False,
    ) -> Dict[str, Any]:
        """
        Hậu kỳ & xuất bản Master 1920x1080 @ 24fps hoàn chỉnh:
        - Zero Hardsub, xuất kèm `.srt` chuẩn Netflix (`<= 42` ký tự/dòng, tối đa 2 dòng) & `.i18n_template.json`.
        - Tag nhân vật Face-Aware lần đầu xuất hiện toàn phim.
        - DI Color Match liên cảnh + Mood Color Grade + 35mm Film Grain + Slow Push-in 4% cảnh cao trào.
        - Dialogue Cleanup + Voice Timbre Lock theo nhân vật + J/L-Cuts + 4-Stem Cinema Mix + EBU R128 2-pass.
        """
        _call_kw = {k: v for k, v in locals().items() if k not in ("cls", "_lock_held")}   # parameters only (first statement)
        output_mp4 = Path(output_mp4)
        work_dir = Path(work_dir) if work_dir else (output_mp4.parent / f"_build_{output_mp4.stem}")
        _wr_early = (story_bible or {}).get("world_rules")
        _wr_early = _wr_early if isinstance(_wr_early, dict) else {}
        # assemble_prewarm_v1 (SO6, default OFF, needs assemble_fast_v1): one writer per build dir. The final pass waits for
        # a running prewarm; a prewarm never waits (it yields to a final pass or to another prewarm).
        prewarm_on = _wr_early.get("assemble_prewarm_v1") is True and _wr_early.get("assemble_fast_v1") is True
        if prewarm_open_shots is not None and not prewarm_on:
            return {"success": True, "prewarm": {"skipped": "flag_off"}}   # before any mkdir: flag OFF creates nothing
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        # A final pass also honours a lock file left by an earlier flag-ON run: a prewarm that started before the flag was
        # switched off may still be writing this build dir (a build dir never prewarmed has no lock file: nothing changes).
        lock_gate = prewarm_on or (prewarm_open_shots is None and (work_dir / cls.PREWARM_LOCK_NAME).exists())
        if lock_gate and not _lock_held:
            def _stamp() -> Dict[str, Tuple[int, int]]:
                out_st: Dict[str, Tuple[int, int]] = {}
                for sid_, p_ in clip_paths_by_shot.items():
                    try:
                        st_ = Path(p_).stat()
                        out_st[sid_] = (st_.st_size, st_.st_mtime_ns)
                    except OSError:
                        pass
                return out_st
            _before = _stamp()
            with cls._build_lock(work_dir, 0.0 if prewarm_open_shots is not None else cls.PREWARM_LOCK_WAIT_S) as _got:
                if not _got and prewarm_open_shots is not None:
                    return {"success": True, "prewarm": {"skipped": "build_dir_locked"}}
                if not _got:
                    # Never go on without the lock: a prewarm still running could re-pick a clip under our sidecar.
                    raise RuntimeError(
                        f"assemble_prewarm_v1: build dir {work_dir} is still locked after {cls.PREWARM_LOCK_WAIT_S:.0f}s; "
                        "refusing to assemble without exclusive access (retry the assemble)")
                # The caller's gates (audit identity, integrity, missing shots, scene review) ran before the wait: the
                # cut must not have changed since (a clip gone, replaced or rewritten while we waited fails loud).
                _after = _stamp()
                _gone = sorted(s for s in _before if s not in _after)
                if _gone:
                    raise RuntimeError(f"assemble_prewarm_v1: clips vanished while waiting for the build lock: {_gone[:8]}")
                _moved = sorted(s for s in _after if s in _before and _after[s] != _before[s])
                if _moved:
                    raise RuntimeError(f"assemble_prewarm_v1: clips changed while waiting for the build lock: {_moved[:8]}")
                return cls.assemble_project(**_call_kw, _lock_held=True)
        norm_dir = work_dir / "normalized_clips"
        tags_dir = work_dir / "tags"
        audio_dir = work_dir / "audio"
        norm_dir.mkdir(parents=True, exist_ok=True)
        tags_dir.mkdir(parents=True, exist_ok=True)
        audio_dir.mkdir(parents=True, exist_ok=True)

        char_map: Dict[str, Dict[str, Any]] = {}
        loc_name_map: Dict[str, str] = {}
        loc_ambience_map: Dict[str, str] = {}
        if story_bible:
            for c in story_bible.get("characters", []):
                char_map[c["id"]] = c
            for lc in story_bible.get("locations", []):
                if lc.get("id"):
                    loc_name_map[lc["id"]] = str(lc.get("name") or lc["id"])
                    if lc.get("ambient_sound"):
                        loc_ambience_map[lc["id"]] = str(lc["ambient_sound"])

        project_title = DeliveryPackager.resolve_film_title(
            story_bible, shots_manifest, fallback=output_mp4.stem
        )
        qc_warnings: List[str] = []
        if DeliveryPackager.is_id_like_title(project_title):
            if with_titles or build_promo_kit:
                # Fail BEFORE any encode: a title card / poster must never show a project id.
                DeliveryPackager.assert_presentable_title(project_title, "assemble_project")
            qc_warnings.append(f"title_looks_like_id:{project_title}")
            _log.warning("film title %r looks like a project id; add story_bible.film_title before titles/promo", project_title)
        music_info = cls.resolve_music_policy(story_bible, shots_manifest, bgm_path, music_policy)
        _log.info("music policy: %s (source=%s)", music_info["policy"], music_info["source"])
        wr_cfg = (story_bible or {}).get("world_rules")
        wr_cfg = wr_cfg if isinstance(wr_cfg, dict) else {}
        gap_g6_on = wr_cfg.get("gap_g6_v1") is True
        jl_speech_on = jl_speech_mod.enabled(story_bible)   # jl_speech_v1: default OFF
        foley_action_on = not native_post and foley_timing_mod.enabled(story_bible)
        foley_timing_log: Dict[str, str] = {}
        scene_grade_on = scene_grade_mod.enabled(story_bible)   # scene_grade_v1: default OFF
        tq_on = trim_quality_mod.enabled(story_bible)   # trim_by_quality_v1: default OFF
        cam_stab_on = wr_cfg.get("camera_stabilize_v1") is True   # default OFF
        cinema_v2_on = wr_cfg.get("cinematic_camera_v2") is True   # default OFF
        editorial_v5_on = wr_cfg.get("editorial_continuity_v5") is True   # default OFF
        suppress_char_tags = not enable_character_tags or (
            editorial_v5_on and wr_cfg.get("allow_character_tags_v5") is not True
        )
        text_only_tag_on = wr_cfg.get("name_tag_text_only_v1") is True   # default OFF
        fast_on = wr_cfg.get("assemble_fast_v1") is True   # assemble_fast_v1 (speed WP S1): default OFF
        nvenc_on = False
        if fast_on and wr_cfg.get("assemble_nvenc_v1") is True:
            from . import cinematic_camera_v2 as _cam_nv_probe
            nvenc_on = _cam_nv_probe.nvenc_available()
        narration_vo: Dict[str, Tuple[Path, float]] = {}   # HYBRID_VO shot -> (lane wav, VO seconds), flag ON only
        if include_narration_in_srt is None:
            include_narration_in_srt = bool(wr_cfg.get("srt_include_narration"))
        dissolve_len = cls.DISSOLVE_S if dissolve_s is None else max(0.0, float(dissolve_s))
        project_subtitle = str((story_bible or {}).get("subtitle") or "")

        shots = shots_manifest.get("shots", [])
        usable_shots = [
            s for s in shots
            if s.get("shot_id") in clip_paths_by_shot and Path(clip_paths_by_shot[s["shot_id"]]).exists()
        ]
        if not usable_shots:
            raise ValueError("Không tìm thấy clip hợp lệ nào để dựng Master!")

        assets_audio_dir = cls._discover_assets_audio_dir(
            output_mp4, Path(clip_paths_by_shot[usable_shots[0]["shot_id"]])
        )

        _stage_marks: List[Tuple[str, float]] = [("start", time.perf_counter())]
        _sha_lock = threading.Lock()
        _sha_memo: Dict[Tuple[str, int, int], str] = {}

        def _memo_sha256(path: Path) -> str:
            try:
                resolved = os.path.normcase(str(path.resolve()))
                st = path.stat()
                sk = (resolved, int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                return cls._file_sha256(path)
            with _sha_lock:
                hit = _sha_memo.get(sk)
            if hit is not None:
                return hit
            digest = cls._file_sha256(path)
            with _sha_lock:
                _sha_memo[sk] = digest
            return digest

        # 1. Đo (Y, R, G, B) theo từng cảnh (chapter_id + location) để cân bằng DI Color Match (song song đa luồng)
        raw_probe: Dict[str, Tuple[float, bool]] = {}
        try:
            from studio_face.cpu_governor import adaptive_worker_cap, apply_worker_governor, system_memory_status, trim_process_working_set

            apply_worker_governor(set_cv2=True)
            _gov_cap = adaptive_worker_cap
            _gov_mem = system_memory_status
            _gov_trim = trim_process_working_set
        except Exception:
            _gov_cap = lambda n, **_kw: n  # noqa: E731
            _gov_mem = lambda: {"avail_mb": 8192}  # noqa: E731
            _gov_trim = lambda: False  # noqa: E731

        color_by_shot: Dict[str, Tuple[float, float, float, float]] = {}
        color_by_scene: Dict[Tuple[str, ...], List[Tuple[float, float, float, float]]] = {}
        color_workers = _gov_cap(min(6, max(1, os.cpu_count() or 2), max(1, len(usable_shots))), per_worker_mb=200, reserve_mb=1800)
        uniq_raw = list(dict.fromkeys(str(Path(clip_paths_by_shot[sh["shot_id"]])) for sh in usable_shots))
        probe_workers = _gov_cap(max(1, min(8, os.cpu_count() or 4, len(uniq_raw))), per_worker_mb=120, reserve_mb=1500)
        if fast_on:
            if probe_workers > 1:
                with ThreadPoolExecutor(max_workers=probe_workers) as pool:
                    raw_probe = dict(zip(uniq_raw, pool.map(lambda rp: cls._probe_clip_meta_fast(Path(rp)), uniq_raw)))
            else:
                raw_probe = {rp: cls._probe_clip_meta_fast(Path(rp)) for rp in uniq_raw}
            dur_by_path = {rp: meta[0] for rp, meta in raw_probe.items()}
            measured_stats = cls._fast_colour_stats(
                [Path(clip_paths_by_shot[sh["shot_id"]]) for sh in usable_shots],
                norm_dir,
                color_workers,
                dur_by_path=dur_by_path,
                sha_fn=_memo_sha256,
            )
        else:
            def _probe_legacy_pair(rp: str) -> Tuple[float, bool]:
                p = Path(rp)
                return cls._probe_duration(p), cls._probe_has_audio(p)

            if probe_workers > 1:
                with ThreadPoolExecutor(max_workers=probe_workers) as pool:
                    raw_probe = dict(zip(uniq_raw, pool.map(_probe_legacy_pair, uniq_raw)))
            else:
                raw_probe = {rp: _probe_legacy_pair(rp) for rp in uniq_raw}
            if color_workers > 1:
                with ThreadPoolExecutor(max_workers=color_workers) as pool:
                    measured_stats = list(
                        pool.map(
                            lambda sh: cls._measure_clip_color_stats(Path(clip_paths_by_shot[sh["shot_id"]])),
                            usable_shots,
                        )
                    )
            else:
                measured_stats = [
                    cls._measure_clip_color_stats(Path(clip_paths_by_shot[sh["shot_id"]]))
                    for sh in usable_shots
                ]
        for s, stats_yrgb in zip(usable_shots, measured_stats):
            sid = s["shot_id"]
            color_by_shot[sid] = stats_yrgb
            sc_key = exposure_mod.scene_color_key(s)
            color_by_scene.setdefault(sc_key, []).append(stats_yrgb)

        scene_color_medians: Dict[Tuple[str, ...], Tuple[float, float, float, float]] = {}
        for sc_k, vals in color_by_scene.items():
            arr = np.asarray(vals, dtype=np.float64)
            med = np.median(arr, axis=0)
            scene_color_medians[sc_k] = (float(med[0]), float(med[1]), float(med[2]), float(med[3]))

        def _boundary_failed(exc: Exception) -> None:
            qc_warnings.append(f"scene_grade_boundary_unavailable:{type(exc).__name__}")
            _log.warning("scene_grade: scene boundary inference failed (%r); grading each shot on its own", exc)

        inferred_scenes = (
            scene_grade_mod.inferred_scene_ids(shots, _boundary_failed) if gap_g6_on and scene_grade_on else {}
        )

        def scene_grade_key(shot: Dict[str, Any]) -> Any:
            # With G6 the key is the de-duplicated inferred id, so two distinct scenes never share an authored id.
            if id(shot) in inferred_scenes:
                return inferred_scenes[id(shot)]
            # Authored scenes share a look even when per-shot lighting metadata differs.
            if shot.get("scene_id"):
                return str(shot["scene_id"])
            return exposure_mod.scene_color_key(shot)

        scene_mood_by_key: Dict[Any, str] = (
            scene_grade_mod.scene_moods(usable_shots, color_mood, scene_grade_key) if scene_grade_on else {}
        )

        # Nếu with_titles=True, dựng Opening Title Card trước để neo chính xác timeline_cursor_s
        concat_files: List[Path] = []
        capcut_clip_segments: List[Dict[str, Any]] = []
        timeline_cursor_s = 0.0
        opening_title_s: Optional[float] = None
        opening_title_slate: Optional[Dict[str, Any]] = None

        cold_open_on = editorial_v5_on and (wr_cfg.get("cold_open_v1", True) is not False)
        if with_titles and not cold_open_on:
            opening_mp4 = norm_dir / "00_opening_title.mp4"
            DeliveryPackager.render_slate_clip(
                opening_mp4,
                kind="opening",
                title=str(project_title),
                subtitle=project_subtitle,
                duration_s=2.5,
            )
            open_dur = cls._probe_duration(opening_mp4)
            concat_files.append(opening_mp4)
            capcut_clip_segments.append({"path": opening_mp4, "start_s": 0.0, "duration_s": open_dur})
            timeline_cursor_s += open_dur
            opening_title_s = round(open_dur, 3)
            opening_title_slate = {
                "filename": opening_mp4.name,
                "duration_s": opening_title_s,
                "sha256": _file_sha256(opening_mp4),
            }

        _stage_marks.append(("colour_stats", time.perf_counter()))
        # 2. Chuẩn hóa từng shot (DI Color + Grain + 1080p24 + Face-Aware Tag + Dialogue Cleanup + Timbre Lock)
        tagged_characters: Set[str] = set()
        super_log: List[Dict[str, Any]] = []  # every title super burnt into a shot, with its window
        # readable_insert_v1 (default OFF): a reviewed insert still cut in over its host shot; see studio_face.readable_insert
        from studio_face import readable_insert as _ri
        insert_on = _ri.enabled(story_bible)
        insert_log: List[Dict[str, Any]] = []
        insert_project: Optional[Path] = None
        if insert_on:
            insert_project = Path(project_dir) if project_dir else (
                output_mp4.parent.parent if output_mp4.parent.name == "MASTER_OUTPUT" else None
            )
        normalized_files: List[Path] = []
        srt_shot_specs: List[Dict[str, Any]] = []
        sdh_shot_specs: List[Dict[str, Any]] = []
        sfx_events: List[Tuple[float, str]] = []
        ambience_segments: List[Tuple[float, float, str]] = []
        score_segments: List[Tuple[float, float, str]] = []
        dialogue_seg_specs: List[Dict[str, Any]] = []
        chapter_spans: List[Dict[str, Any]] = []
        voice_profiles_by_char: Dict[str, np.ndarray] = {}

        if with_titles and timeline_cursor_s > 0.0:
            first_loc = str(usable_shots[0].get("location") or "LOC_UNKNOWN")
            first_mood = CinemaAudioEngine.infer_segment_mood(usable_shots[0])
            ambience_segments.append((0.0, timeline_cursor_s, first_loc))
            score_segments.append((0.0, timeline_cursor_s, first_mood))

        # Phase A: Chuẩn bị tuần tự Audio/Tag/Timbre/J-L Cut (bảo toàn thứ tự nhân vật & hồ sơ giọng)
        norm_jobs: List[Dict[str, Any]] = []
        # assemble_fast_v1: the raw-clip probes ran up front in parallel, and the per-shot audio extractions (dialogue
        # cleanup, J/L pre/post, HYBRID_VO cleanup) are queued and run in parallel after the loop; the timbre lock then
        # replays the loop's rule in shot order (first successful profile per character), and only the matches run in parallel.
        a_cmds: List[Tuple[List[str], bool]] = []
        a_laps: List[Tuple[int, str, Path]] = []
        a_timbre: List[Tuple[int, str, Optional[str], Path]] = []
        tag_probe_tasks: List[Dict[str, Any]] = []
        vo_dur_by_path: Dict[str, float] = {}
        _bg_cap = 3 if str(os.environ.get("MUSE_BG_PRIORITY") or "").strip().lower() in ("below_normal", "low", "idle", "1") else 6
        a_workers = _gov_cap(max(1, min(os.cpu_count() or 4, _bg_cap, len(usable_shots))), per_worker_mb=180, reserve_mb=1800)
        if fast_on:
            uniq_pre_vo = list(dict.fromkeys(
                str(Path(str(sh["voiceover_path"])))
                for sh in usable_shots
                if sh.get("audio_mode") == "HYBRID_VO" and sh.get("voiceover_path") and Path(str(sh["voiceover_path"])).is_file()
            ))
            if len(uniq_pre_vo) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(uniq_pre_vo))) as pool:
                    vo_dur_by_path = dict(zip(uniq_pre_vo, pool.map(lambda vp: cls._probe_duration(Path(vp)), uniq_pre_vo)))
            elif uniq_pre_vo:
                vo_dur_by_path = {uniq_pre_vo[0]: cls._probe_duration(Path(uniq_pre_vo[0]))}
        for shot_idx, s in enumerate(usable_shots):
            sid = s["shot_id"]
            raw_clip = Path(clip_paths_by_shot[sid])
            if str(raw_clip) in raw_probe:
                raw_dur = max(0.5, raw_probe[str(raw_clip)][0])
            else:
                raw_dur = max(0.5, cls._probe_duration(raw_clip))
            qc_entry = (qc_reports or {}).get(sid, {})
            qc_m = qc_entry.get("metrics", {})
            tw = qc_m.get("trim_window", {})
            from . import edl_lock as _edl_ma
            _res_in, _res_out, _res_bad = _edl_ma.resolve_shot_trim(s, qc_entry, master_dur=raw_dur)
            if not _res_bad and _res_in is not None and _res_out is not None:
                trim_in = float(_res_in)
                trim_out = min(raw_dur, float(_res_out))
            else:
                trim_in = float(tw.get("trim_in_s", 0.0)) if isinstance(tw, dict) else 0.0
                trim_out = float(tw.get("trim_out_s", min(raw_dur, s.get("target_trim_duration_s") or raw_dur))) if isinstance(tw, dict) else min(raw_dur, s.get("target_trim_duration_s") or raw_dur)
            v3_caps: Optional[Tuple[float, float]] = None
            if isinstance(s.get("resolved_camera_craft"), dict):
                from . import cinema_grammar_v3 as _cg3_ma

                if _cg3_ma.enabled(story_bible):
                    v3_caps = _cg3_ma.effective_window_caps(s)
            if v3_caps is not None:
                v3_max_keep, v3_max_end = v3_caps
                trim_out = min(trim_out, raw_dur, v3_max_end, trim_in + v3_max_keep)
            if trim_out <= trim_in + 0.5:
                trim_in = 0.0
                trim_out = min(raw_dur, v3_caps[1], v3_caps[0]) if v3_caps is not None else raw_dur
            raw_read_dur = max(0.5, min(raw_dur - trim_in, trim_out - trim_in))
            sf_raw = s.get("speed_factor")
            try:
                shot_sf = float(sf_raw) if sf_raw is not None else 1.0
            except (TypeError, ValueError):
                shot_sf = 1.0
            if not (1.02 <= shot_sf <= 4.0):
                shot_sf = 1.0
            else:
                # Never expand raw_in_dur past raw_read_dur on short trims (finding #2: preserve approved trim/drift window)
                max_safe_sf = max(1.0, raw_read_dur / 0.5)
                shot_sf = min(shot_sf, max_safe_sf)
                if shot_sf < 1.02:
                    shot_sf = 1.0
            s_vc = dict(s)
            if shot_sf >= 1.02:
                s_vc["speed_factor"] = shot_sf
            else:
                s_vc.pop("speed_factor", None)
            clip_dur = max(0.5, raw_read_dur / shot_sf)
            if v3_caps is not None:
                clip_dur = min(clip_dur, v3_caps[0])

            # Kiểm tra HYBRID_VO nếu có voiceover_path (Voice Studio local WAV/MP3) hoặc voiceover_text
            vo_file: Optional[Path] = None
            pre_vo_raw = s.get("voiceover_path")
            pre_vo = Path(str(pre_vo_raw)) if pre_vo_raw and Path(str(pre_vo_raw)).is_file() else None
            if s.get("audio_mode") == "HYBRID_VO" and pre_vo is not None:
                vo_dur = vo_dur_by_path[str(pre_vo)] if (fast_on and str(pre_vo) in vo_dur_by_path) else cls._probe_duration(pre_vo)
                vo_file = pre_vo
                ceiling = (raw_dur - trim_in) / shot_sf
                if tw.get("drift_cap_s") is not None:
                    ceiling = max(clip_dur, min(ceiling, (float(tw["drift_cap_s"]) - trim_in) / shot_sf))
                if v3_caps is not None:
                    ceiling = min(ceiling, v3_caps[0], max(0.5, (v3_caps[1] - trim_in) / shot_sf))
                if not tq_on:
                    clip_dur = min(ceiling, max(clip_dur, vo_dur + 0.35))
            elif s.get("audio_mode") == "HYBRID_VO" and s.get("voiceover_text"):
                if prewarm_open_shots is not None:   # edge-tts is an outside service: a prewarm never calls it
                    return {"success": True, "prewarm": {"skipped": "external_audio_provider"}}
                cand_vo = audio_dir / f"vo_{sid}.mp3"
                if cls._generate_edge_tts(s["voiceover_text"], cand_vo):
                    vo_dur = cls._probe_duration(cand_vo)
                    vo_file = cand_vo
                    ceiling = (raw_dur - trim_in) / shot_sf
                    if tw.get("drift_cap_s") is not None:   # take_drift_gate_v1: never stretch into the drifted span
                        ceiling = max(clip_dur, min(ceiling, (float(tw["drift_cap_s"]) - trim_in) / shot_sf))
                    if v3_caps is not None:
                        ceiling = min(ceiling, v3_caps[0], max(0.5, (v3_caps[1] - trim_in) / shot_sf))
                    if not tq_on:
                        clip_dur = min(ceiling, max(clip_dur, vo_dur + 0.4))

            # DI Color Match + Mood Grade + 35mm Grain + Smooth Transition Fade-in/out + Virtual Camera Rig
            sc_key = exposure_mod.scene_color_key(s)
            med_yrgb = scene_color_medians.get(sc_key, color_by_shot[sid])
            floor_y = exposure_mod.exposure_floor_y(s.get("lighting_mood"))
            shot_mood = "warm_flashback" if s.get("is_flashback") else str(s.get("color_mood") or color_mood)
            if scene_grade_on and not s.get("is_flashback"):
                shot_mood = scene_mood_by_key.get(scene_grade_key(s), shot_mood)   # one look per scene
            prev_shot = usable_shots[shot_idx - 1] if shot_idx > 0 else None
            next_shot = usable_shots[shot_idx + 1] if (shot_idx + 1 < len(usable_shots)) else None
            add_fade_in = cls._wants_fade_in(s, prev_shot)
            in_kind = cls.transition_kind(s.get("transition_in"))
            prev_out_kind = cls.transition_kind(prev_shot.get("transition_out")) if prev_shot is not None else "cut"
            out_kind = cls.transition_kind(s.get("transition_out"))
            add_fade_out = (not cls._is_dissolve_boundary(s, next_shot)) and bool(
                out_kind in ("fade", "dip_black_fast")
                or (out_kind == "dissolve" and next_shot is None)
                or (
                    next_shot is not None
                    and (
                        bool(next_shot.get("is_flashback")) != bool(s.get("is_flashback"))
                        or cls.transition_kind(next_shot.get("transition_in")) in ("fade", "dip_black_fast")
                    )
                )
            )
            fi_max_s = cls.DIP_BLACK_FAST_S if (in_kind == "dip_black_fast" or prev_out_kind == "dip_black_fast") else 0.45
            next_in_kind = cls.transition_kind(next_shot.get("transition_in")) if next_shot is not None else "cut"
            fo_max_s = cls.DIP_BLACK_FAST_S if (out_kind == "dip_black_fast" or next_in_kind == "dip_black_fast") else 0.35
            di_tail_vf = cls._build_di_grade_vf(
                color_by_shot[sid],
                med_yrgb,
                mood=shot_mood,
                enable_film_grain=enable_film_grain,
                add_fade_in=add_fade_in,
                add_fade_out=add_fade_out,
                clip_dur=clip_dur,
                exposure_floor_y=floor_y,
                scene_grade=scene_grade_on,
                fade_in_max_s=fi_max_s,
                fade_out_max_s=fo_max_s,
            )
            base_vf = cls._build_virtual_camera_vf(s_vc, clip_dur=clip_dur, di_tail_vf=di_tail_vf, stabilize=cam_stab_on)

            # Kiểm tra Tag nhân vật lần đầu tiên trong toàn bộ bộ phim (Face-Aware X placement)
            # Supers never outlast their host shot: the window is clamped to the clip (minus a small tail), and to
            # the optional per-shot ``tag_end_s`` / ``subject_visible_until_s`` (the subject leaves the frame).
            tag_t0 = 0.35
            tag_t1 = min(3.35, clip_dur - 0.15)
            subj_until = s.get("tag_end_s", s.get("subject_visible_until_s"))
            if subj_until is not None:
                try:
                    tag_t1 = min(tag_t1, float(subj_until))
                except (TypeError, ValueError):
                    pass
            tag_png: Optional[Path] = None
            primary_cid = s.get("primary_character_id")
            if (
                not suppress_char_tags
                and primary_cid and primary_cid not in tagged_characters and clip_dur >= 3.2
                and (tag_t1 - tag_t0) >= 1.5 and char_map.get(primary_cid)
                and cls.character_tag_allowed(s, char_map[primary_cid], story_bible)
            ):
                c_info = char_map[primary_cid]
                c_name = c_info.get("name", primary_cid)
                c_role = c_info.get("role", "").split(",")[0].strip() or "Cast"
                tag_png = tags_dir / f"tag_{primary_cid}.png"
                if text_only_tag_on:
                    cls.create_character_tag_png(c_name, c_role, tag_png, text_only=True)
                else:
                    cls.create_character_tag_png(c_name, c_role, tag_png)
                tagged_characters.add(primary_cid)

            card_t0 = min(0.25, max(0.05, clip_dur * 0.15))
            card_t1 = min(2.85, clip_dur - 0.15)
            card_png: Optional[Path] = None
            if s.get("scene_card_overlay") and clip_dur >= 0.6 and (card_t1 - card_t0) >= 0.25:
                card_png = tags_dir / f"card_{sid}.png"
                cls.create_scene_card_png(s["scene_card_overlay"], card_png)

            for kind, png, t0, t1 in (("tag", tag_png, tag_t0, tag_t1), ("card", card_png, card_t0, card_t1)):
                if png is not None:
                    entry: Dict[str, Any] = {
                        "shot_id": sid, "kind": kind, "t0_s": round(t0, 2), "t1_s": round(t1, 2),
                        "clip_dur_s": round(clip_dur, 3),
                    }
                    if kind == "card":
                        entry["text"] = str(s.get("scene_card_overlay") or "")
                    super_log.append(entry)

            # Chuẩn bị luồng thoại sạch (Dialogue Isolation + Voice Timbre Consistency Lock)
            dlg_wav = audio_dir / f"dlg_{sid}.wav"
            pre_lap_wav: Optional[Path] = None
            post_lap_wav: Optional[Path] = None
            has_raw_audio = raw_probe[str(raw_clip)][1] if str(raw_clip) in raw_probe else cls._probe_has_audio(raw_clip)
            lane_vo = tq_on and vo_file is not None
            if lane_vo:
                # trim_by_quality_v1: the picture keeps its passing window; the VO runs on the narration lane (it may
                # span the next shots) and the shot's own audio is silence, as when the VO replaced it
                lane_wav = audio_dir / f"vo_lane_{sid}.wav"
                vo_lane_cmd = [
                    "ffmpeg", "-y", "-i", str(vo_file), "-af", CinemaAudioEngine.build_dialogue_cleanup_af(clip_dur=vo_dur),
                    "-ar", "48000", "-ac", "2", str(lane_wav),
                ]
                if fast_on:
                    a_cmds.append((vo_lane_cmd, True))
                else:
                    subprocess.run(vo_lane_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                narration_vo[sid] = (lane_wav, float(vo_dur))
                vo_file = None

            if vo_file is not None:
                af_vo = (
                    f"{CinemaAudioEngine.build_dialogue_cleanup_af(clip_dur=clip_dur)},"
                    f"apad=whole_dur={clip_dur:.3f},atrim=0:{clip_dur:.3f}"
                )
                vo_cmd = ["ffmpeg", "-y", "-i", str(vo_file), "-af", af_vo, "-ar", "48000", "-ac", "2", str(dlg_wav)]
                if fast_on:
                    a_cmds.append((vo_cmd, True))
                else:
                    subprocess.run(vo_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            elif has_raw_audio and not lane_vo and not bool(s.get("mute_raw_audio")):
                raw_audio_in_dur = min(raw_dur - trim_in, clip_dur * shot_sf)
                atempo_parts: List[str] = []
                if shot_sf >= 1.02:
                    rem_sf = shot_sf
                    while rem_sf > 2.0 + 1e-6:
                        atempo_parts.append("atempo=2.0")
                        rem_sf /= 2.0
                    if rem_sf > 1.0 + 1e-4:
                        atempo_parts.append(f"atempo={rem_sf:.6f}")
                atempo_prefix = (",".join(atempo_parts) + ",") if atempo_parts else ""
                af_dlg = f"{atempo_prefix}{CinemaAudioEngine.build_dialogue_cleanup_af(clip_dur=clip_dur)}"
                dlg_cmd = [
                    "ffmpeg", "-y",
                    "-ss", f"{trim_in:.3f}", "-t", f"{raw_audio_in_dur:.3f}", "-i", str(raw_clip),
                    "-vn", "-af", af_dlg, "-ar", "48000", "-ac", "2", str(dlg_wav),
                ]
                if fast_on:
                    a_cmds.append((dlg_cmd, True))
                else:
                    subprocess.run(dlg_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                if enable_j_l_cuts and shot_sf < 1.02:
                    if trim_in >= 0.12:
                        pre_st = max(0.0, trim_in - (jl_speech_mod.MAX_LEAD_S if jl_speech_on else 0.26))
                        pre_d = trim_in - pre_st
                        cand_pre = audio_dir / f"pre_{sid}.wav"
                        pre_cmd = [
                            "ffmpeg", "-y", "-ss", f"{pre_st:.3f}", "-t", f"{pre_d:.3f}", "-i", str(raw_clip),
                            "-vn", "-af", "aformat=sample_rates=48000:channel_layouts=stereo,highpass=f=80,afftdn=nf=-24",
                            "-ar", "48000", "-ac", "2", str(cand_pre),
                        ]
                        if fast_on:   # checked after the command has run (a stale file from a last run never counts)
                            a_cmds.append((pre_cmd, False))
                            a_laps.append((len(norm_jobs), "pre_lap_wav", cand_pre))
                        else:
                            subprocess.run(pre_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                            if cand_pre.exists() and cand_pre.stat().st_size > 200:
                                pre_lap_wav = cand_pre
                    rem_tail = raw_dur - (trim_in + raw_audio_in_dur)
                    if rem_tail >= 0.12:
                        max_post_extract = (
                            jl_speech_mod.MAX_SILENT_BRIDGE_LAG_S
                            if (jl_speech_on and editorial_v5_on)
                            else (jl_speech_mod.MAX_LAG_S if jl_speech_on else 0.26)
                        )
                        post_d = min(max_post_extract, rem_tail)
                        cand_post = audio_dir / f"post_{sid}.wav"
                        post_cmd = [
                            "ffmpeg", "-y",
                            "-ss", f"{trim_in + raw_audio_in_dur:.3f}", "-t", f"{post_d:.3f}", "-i", str(raw_clip),
                            "-vn", "-af", "aformat=sample_rates=48000:channel_layouts=stereo,highpass=f=80,afftdn=nf=-24",
                            "-ar", "48000", "-ac", "2", str(cand_post),
                        ]
                        if fast_on:
                            a_cmds.append((post_cmd, False))
                            a_laps.append((len(norm_jobs), "post_lap_wav", cand_post))
                        else:
                            subprocess.run(post_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                            if cand_post.exists() and cand_post.stat().st_size > 200:
                                post_lap_wav = cand_post

                # line_split_v1 / offscreen_narrator: keep NARRATOR offscreen voice timbre isolated from on-camera cast
                is_offscreen_vo = (
                    str(s.get("audio_mode") or "").upper() == "NATIVE_OFFSCREEN_VO"
                    or bool(s.get("offscreen_narrator"))
                )
                if is_offscreen_vo:
                    voice_cid = str(s.get("voice_character_id") or s.get("speaker_id") or "NARRATOR")
                else:
                    voice_cid = s["voice_character_id"] if "voice_character_id" in s else primary_cid
                if (prewarm_open_shots is not None and enable_voice_timbre_lock and voice_cid
                        and (char_map.get(voice_cid) or {}).get("voice_converter_cmd")):
                    # a configured voice converter may call a provider: a prewarm never runs it
                    return {"success": True, "prewarm": {"skipped": "external_audio_provider"}}
                if enable_voice_timbre_lock and voice_cid and fast_on:
                    a_timbre.append((
                        len(norm_jobs), voice_cid, (char_map.get(voice_cid) or {}).get("voice_converter_cmd"),
                        audio_dir / f"dlg_matched_{sid}.wav",
                    ))
                elif enable_voice_timbre_lock and voice_cid:
                    if voice_cid not in voice_profiles_by_char:
                        prof = VoiceTimbreMatcher.extract_voice_profile(dlg_wav)
                        if prof is not None:
                            voice_profiles_by_char[voice_cid] = prof
                    else:
                        matched_wav = audio_dir / f"dlg_matched_{sid}.wav"
                        sts_cmd = (char_map.get(voice_cid) or {}).get("voice_converter_cmd")
                        VoiceTimbreMatcher.apply_voice_timbre_match(
                            dlg_wav,
                            voice_profiles_by_char[voice_cid],
                            matched_wav,
                            strength=0.65,
                            voice_converter_cmd=sts_cmd,
                        )
                        dlg_wav = matched_wav
            else:
                n_sil = max(4800, int(round(clip_dur * 48000)))
                cls._write_stereo_wav(dlg_wav, np.zeros(n_sil, dtype=np.float32), sr=48000)

            norm_out = norm_dir / f"norm_{sid}.mp4"
            raw_in_dur = min(raw_dur - trim_in, clip_dur * shot_sf)
            cmd_norm: List[str] = [
                "ffmpeg", "-y",
                "-ss", f"{trim_in:.3f}", "-t", f"{raw_in_dur:.3f}", "-i", str(raw_clip),
                "-i", str(dlg_wav),
            ]
            # Input 0 = raw video, Input 1 = cleaned/matched stereo WAV
            extra_inputs = 1
            filter_chains: List[str] = [f"[0:v]{base_vf}[v0]"]
            v_cur = "[v0]"

            if insert_on and insert_project is not None:
                # the readable insert goes UNDER the tag and the card: a card logged in super_log stays visible
                ins_sp = _ri.spec(s)
                ins_w = _ri.window(ins_sp, clip_dur) if ins_sp else None
                static_full_ins = bool(
                    ins_w is not None
                    and s.get("lock_static_camera")
                    and isinstance(story_bible, dict)
                    and ((story_bible.get("world_rules") or {}).get("cinema_staging_v2") is True)
                )
                if static_full_ins:
                    ins_w = (0.0, round(float(clip_dur), 3))
                ins_png = norm_dir / f"insert_{sid}.png"
                ins_sha = _ri.verified_copy(insert_project, sid, ins_sp, ins_png) if ins_w else None
                if ins_sha is not None:
                    extra_inputs += 1
                    i_idx = extra_inputs
                    # the still lives exactly as long as its window; eof_action=pass hands the rest to the host, so
                    # the clip keeps its length (a longer overlay stream would stretch the shot and shift later audio)
                    cmd_norm.extend([
                        "-framerate", str(_ri.FPS), "-loop", "1", "-t", f"{ins_w[1] - ins_w[0]:.3f}",
                        "-i", str(ins_png),
                    ])
                    filter_chains.append(
                        _ri.ken_burns_chain(
                            i_idx,
                            ins_w[0],
                            ins_w[1],
                            static_frame=bool(s.get("lock_static_camera")),
                            full_clip=static_full_ins,
                        )
                    )
                    filter_chains.append(
                        f"{v_cur}[insv]overlay=0:0:eof_action=pass:"
                        f"enable='between(t,{ins_w[0]:.3f},{ins_w[1]:.3f})'[vins]"
                    )
                    v_cur = "[vins]"
                    insert_log.append({
                        "shot_id": sid, "t0_s": round(ins_w[0], 3), "t1_s": round(ins_w[1], 3),
                        "text": ins_sp["text"], "asset_sha256": ins_sha, "clip_dur_s": round(clip_dur, 3),
                    })

            if tag_png is not None:
                extra_inputs += 1
                t_idx = extra_inputs
                cmd_norm.extend(["-loop", "1", "-t", f"{clip_dur:.3f}", "-i", str(tag_png)])

                fb = (
                    qc_entry.get("face_boxes")
                    or qc_m.get("face_boxes")
                    or qc_m.get("faces")
                    or (qc_m.get("actor_consistency") or {}).get("face_boxes")
                )
                tag_y = 210
                if fast_on:
                    tag_x_tok = "__TAG_X_PLACEHOLDER__"
                    blk_marks = ((s.get("blocking") or {}).get("marks") or {}) if isinstance(s.get("blocking"), dict) else {}
                    c_mark = blk_marks.get(primary_cid) if isinstance(blk_marks, dict) else None
                    c_side = str((c_mark or {}).get("side") or "").strip().lower() if isinstance(c_mark, dict) else ""
                    tag_probe_tasks.append({
                        "job_idx": len(norm_jobs),
                        "raw_clip": raw_clip,
                        "fb": fb,
                        "sample_ts": trim_in + min(1.0, clip_dur * 0.35),
                        "gaze": s.get("gaze") or "",
                        "text_only": text_only_tag_on,
                        "c_side": c_side,
                        "tag_png": tag_png,
                        "tag_y": tag_y,
                    })
                    tag_x = tag_x_tok
                else:
                    if fb:
                        _, raw_w, _ = DeliveryPackager._probe_video_info(raw_clip)
                        tag_x = DeliveryPackager.choose_face_aware_tag_x(
                            fb, ref_width=raw_w, default_gaze=s.get("gaze") or ""
                        )
                    else:
                        det_fb, raw_w = DeliveryPackager.extract_clip_face_boxes(
                            raw_clip, sample_ts=trim_in + min(1.0, clip_dur * 0.35)
                        )
                        tag_x = DeliveryPackager.choose_face_aware_tag_x(
                            det_fb, ref_width=raw_w, default_gaze=s.get("gaze") or ""
                        )
                    if text_only_tag_on:
                        blk_marks = ((s.get("blocking") or {}).get("marks") or {}) if isinstance(s.get("blocking"), dict) else {}
                        c_mark = blk_marks.get(primary_cid) if isinstance(blk_marks, dict) else None
                        c_side = str((c_mark or {}).get("side") or "").strip().lower() if isinstance(c_mark, dict) else ""
                        try:
                            with Image.open(tag_png) as _tim:
                                tag_w = _tim.size[0]
                        except Exception:
                            tag_w = 260
                        if c_side == "left":
                            tag_x = 110
                            tag_y = 800
                        elif c_side == "right" or tag_x > 960:
                            tag_x = max(110, 1920 - tag_w - 110)
                            tag_y = 800
                        else:
                            tag_x = 110
                            tag_y = 800
                filter_chains.append(
                    f"[{t_idx}:v]format=rgba,fade=in:st={tag_t0:.2f}:d=0.3:alpha=1,"
                    f"fade=out:st={tag_t1 - 0.3:.2f}:d=0.3:alpha=1[tagv]"
                )
                if fast_on:
                    filter_chains.append(
                        f"{v_cur}[tagv]overlay=__TAG_X_PLACEHOLDER__:__TAG_Y_PLACEHOLDER__:enable='between(t,{tag_t0:.2f},{tag_t1:.2f})'[vtag]"
                    )
                else:
                    filter_chains.append(
                        f"{v_cur}[tagv]overlay={tag_x}:{tag_y}:enable='between(t,{tag_t0:.2f},{tag_t1:.2f})'[vtag]"
                    )
                v_cur = "[vtag]"

            if card_png is not None:
                extra_inputs += 1
                c_idx = extra_inputs
                cmd_norm.extend(["-loop", "1", "-t", f"{clip_dur:.3f}", "-i", str(card_png)])
                filter_chains.append(
                    f"[{c_idx}:v]format=rgba,fade=in:st={card_t0:.2f}:d=0.25:alpha=1,"
                    f"fade=out:st={card_t1 - 0.3:.2f}:d=0.3:alpha=1[cardv]"
                )
                filter_chains.append(
                    f"{v_cur}[cardv]overlay=90:920:enable='between(t,{card_t0:.2f},{card_t1:.2f})'[vcard]"
                )
                v_cur = "[vcard]"

            filter_chains.append(
                f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"apad=whole_dur={clip_dur:.3f},atrim=0:{clip_dur:.3f}[aout]"
            )

            cmd_norm.extend([
                "-filter_complex", ";".join(filter_chains),
                "-map", v_cur,
                "-map", "[aout]",
                "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "18",
                "-threads", "2",
                "-pix_fmt", "yuv420p", "-r", "24", "-video_track_timescale", "12288",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                str(norm_out),
            ])
            speech_words = (qc_m.get("dialogue_qc") or {}).get("words") or []
            if gap_g6_on and vo_file is not None:
                # A real TTS file replaced the audio: VO is placed at t=0 of the kept window, independent of the
                # raw clip's trim/ASR. If TTS failed the raw audio is kept, so its own ASR words stay.
                speech_words = jl_speech_mod.placed_vo_words(
                    trim_in, 0.0, min(vo_dur, clip_dur) if vo_dur > 0 else clip_dur,
                )
            elif jl_speech_on and vo_file is not None:
                # TTS replaces the raw speech and starts at the kept window's first frame.
                speech_words = [{"start": trim_in, "end": trim_in + min(vo_dur, clip_dur)}]
            if lane_vo:
                speech_words = []   # the shot carries no speech of its own; its VO is on the narration lane
            norm_jobs.append({
                "shot": s,
                "shot_id": sid,
                "trim_in": trim_in,
                "dlg_wav": dlg_wav,
                "pre_lap_wav": pre_lap_wav,
                "post_lap_wav": post_lap_wav,
                "clip_dur": clip_dur,
                "raw_dur": raw_dur,
                "raw_in_dur": raw_in_dur,
                "shot_sf": shot_sf,
                "words": speech_words,
                "cmd_norm": cmd_norm,
                "norm_out": norm_out,
                "raw_clip": raw_clip,
                "add_fade_in": add_fade_in,
                "qc_m": qc_m,
                "base_vf": base_vf,
                "di_tail_vf": di_tail_vf,
                "floor_y": floor_y,
                "grade_args": (
                    color_by_shot[sid], med_yrgb, shot_mood, enable_film_grain, add_fade_in, add_fade_out, clip_dur,
                ),
                "vc_shot": s_vc,
                "cam_stab_on": cam_stab_on,
            })

        if tag_probe_tasks:
            def _resolve_tag_coords(tk: Dict[str, Any]) -> Tuple[int, int]:
                if tk["fb"]:
                    _, raw_w, _ = DeliveryPackager._probe_video_info(tk["raw_clip"])
                    tx = DeliveryPackager.choose_face_aware_tag_x(
                        tk["fb"], ref_width=raw_w, default_gaze=tk["gaze"]
                    )
                else:
                    det_fb, raw_w = DeliveryPackager.extract_clip_face_boxes(
                        tk["raw_clip"], sample_ts=tk["sample_ts"]
                    )
                    tx = DeliveryPackager.choose_face_aware_tag_x(
                        det_fb, ref_width=raw_w, default_gaze=tk["gaze"]
                    )
                ty = tk["tag_y"]
                if tk["text_only"]:
                    try:
                        with Image.open(tk["tag_png"]) as _tim:
                            tag_w = _tim.size[0]
                    except Exception:
                        tag_w = 260
                    c_side = tk["c_side"]
                    if c_side == "left":
                        tx, ty = 110, 800
                    elif c_side == "right" or tx > 960:
                        tx, ty = max(110, 1920 - tag_w - 110), 800
                    else:
                        tx, ty = 110, 800
                return tx, ty

            if len(tag_probe_tasks) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(tag_probe_tasks))) as pool:
                    tag_coords = list(pool.map(_resolve_tag_coords, tag_probe_tasks))
            else:
                tag_coords = [_resolve_tag_coords(tag_probe_tasks[0])]
            for tk, (tx, ty) in zip(tag_probe_tasks, tag_coords):
                job_t = norm_jobs[tk["job_idx"]]
                fc_i = job_t["cmd_norm"].index("-filter_complex") + 1
                job_t["cmd_norm"][fc_i] = job_t["cmd_norm"][fc_i].replace(
                    "overlay=__TAG_X_PLACEHOLDER__:__TAG_Y_PLACEHOLDER__:", f"overlay={tx}:{ty}:", 1
                )

        if cinema_v2_on and norm_jobs:
            from . import cinematic_camera_v2 as _cam_v2_mod
            cam_v2_dir = norm_dir / "_cam_v2"
            cam_v2_dir.mkdir(parents=True, exist_ok=True)
            cam_ffmpeg_ver = cls._ffmpeg_version_line()
            try:
                import cv2 as _cv2_mod
                cam_cv2_ver = str(getattr(_cv2_mod, "__version__", ""))
            except Exception:
                cam_cv2_ver = ""

            def _prep_cam_v2_job(idx_and_job: Tuple[int, Dict[str, Any]]) -> Optional[Path]:
                jb_idx, job = idx_and_job
                sh = job["shot"]
                s_id = str(job["shot_id"])
                rc_path = Path(job["raw_clip"])
                t_in = float(job["trim_in"])
                r_read = max(0.5, float(job["raw_in_dur"]))
                sf_v = float(job["shot_sf"])
                q_ent = (qc_reports or {}).get(s_id, {})
                icm_sh = sh.get("intentional_camera_motion")
                native_3d_sh = isinstance(icm_sh, dict) and icm_sh.get("native_3d") is True
                do_stab = _cam_v2_mod.should_stabilize_raw(q_ent, sh)
                cinema_staging_v2_on = wr_cfg.get("cinema_staging_v2") is True
                move_name = _cam_v2_mod.canonical_move(sh.get("post_camera_motion"))
                if cinema_staging_v2_on or bool(sh.get("lock_static_camera")) or str(sh.get("subpixel_move") or "").lower() == "static":
                    move_name = "static"
                elif (
                    editorial_v5_on
                    and move_name == "static"
                    and "subpixel_move" not in sh
                    and not native_3d_sh
                    and not bool(sh.get("allow_camera_motion"))
                    and not bool(sh.get("lock_static_camera"))
                ):
                    out_d_est = r_read / max(1.0, sf_v)
                    f_low_sh = str(sh.get("framing") or "").strip().lower()
                    in_frm_sh = (sh.get("blocking") or {}).get("in_frame") or []
                    if (
                        out_d_est >= 5.8
                        and f_low_sh in ("wide shot", "medium wide shot")
                        and len(in_frm_sh) <= 2
                        and str(sh.get("shot_role") or "") != "establishing"
                    ):
                        move_name = "axial_cut_in"
                    else:
                        move_name = _cam_v2_mod.assign_motivated_subpixel_move(sh, idx=jb_idx)
                do_subpx = (
                    (not cinema_staging_v2_on)
                    and (not bool(sh.get("allow_camera_motion")))
                    and (not native_3d_sh)
                    and (move_name != "static")
                )
                if not do_stab and not do_subpx:
                    return None

                ax_cut_u = 0.5
                ax_bias = "center"
                if do_subpx and move_name == "axial_cut_in":
                    ax_cut_u = _cam_v2_mod.pick_axial_cut_u(
                        job.get("words") or (), trim_in=t_in, raw_in_dur=r_read, idx=jb_idx
                    )
                    ax_bias = _cam_v2_mod.infer_axial_lead_bias(sh)

                raw_sha = _memo_sha256(rc_path)
                cache_payload: Dict[str, Any] = {
                    "v": "cam_v2_cache_v1",
                    "raw_sha256": raw_sha,
                    "trim_in": f"{t_in:.3f}",
                    "raw_in_dur": f"{r_read:.3f}",
                    "speed_factor": f"{sf_v:.4f}",
                    "stabilize": bool(do_stab),
                    "move": move_name if do_subpx else "static",
                    "ffmpeg": cam_ffmpeg_ver,
                    "cv2": cam_cv2_ver if do_subpx else "",
                }
                if do_subpx and move_name == "axial_cut_in":
                    cache_payload["cut_u"] = f"{ax_cut_u:.4f}"
                    cache_payload["lead_bias"] = ax_bias
                c_key = hashlib.sha256(
                    json.dumps(cache_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
                meta_path = cam_v2_dir / f"{s_id}.camcache.json"
                if meta_path.is_file():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        out_name = str(meta.get("out") or "")
                        if meta.get("key") == c_key and out_name:
                            cached_clip = cam_v2_dir / out_name
                            if (
                                cached_clip.is_file()
                                and cached_clip.stat().st_size == meta.get("out_size")
                                and cls._file_sha256(cached_clip) == meta.get("out_sha256")
                            ):
                                return cached_clip
                    except (OSError, ValueError, TypeError):
                        pass

                cur_src = rc_path
                cur_t_in = t_in
                cur_in_dur = r_read
                stab_tmp: Optional[Path] = None
                subpx_tmp: Optional[Path] = None
                sp_tmp: Optional[Path] = None
                final_out: Optional[Path] = None
                try:
                    if do_stab:
                        stab_tmp = cam_v2_dir / f"stab_{s_id}.tmp.{os.getpid()}.mp4"
                        stab_res = _cam_v2_mod.run_vidstab_two_pass(
                            cur_src,
                            stab_tmp,
                            trim_in=cur_t_in,
                            raw_in_dur=cur_in_dur,
                            work_dir=cam_v2_dir,
                            sid=s_id,
                            no_zoom=cinema_staging_v2_on,
                        )
                        if stab_res != cur_src and stab_res.is_file():
                            cur_src = stab_res
                            cur_t_in = 0.0
                            cur_in_dur = max(0.5, cls._probe_duration(cur_src))

                    if do_subpx:
                        subpx_tmp = cam_v2_dir / f"subpx_{s_id}.tmp.{os.getpid()}.mp4"
                        rendered = _cam_v2_mod.render_subpixel_virtual_camera(
                            cur_src,
                            subpx_tmp,
                            move=move_name,
                            trim_in=cur_t_in,
                            raw_in_dur=cur_in_dur,
                            speed_factor=sf_v,
                            cut_u=ax_cut_u,
                            lead_bias=ax_bias,
                        )
                        if rendered is not None and rendered.is_file():
                            subpx_final = cam_v2_dir / f"subpx_{s_id}.mp4"
                            os.replace(rendered, subpx_final)
                            final_out = subpx_final

                    if final_out is None and cur_src != rc_path:
                        if sf_v >= 1.02:
                            sp_tmp = cam_v2_dir / f"spd_{s_id}.tmp.{os.getpid()}.mp4"
                            sp_vf = f"setpts=PTS/{sf_v:.4f},fps=24"
                            r_sp = _cam_v2_mod.run_ffmpeg_nvenc_or_x264(
                                [
                                    "ffmpeg", "-y", "-v", "error", "-i", str(cur_src),
                                    "-vf", sp_vf, "-an",
                                    "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "15", "-b:v", "0", "-pix_fmt", "yuv420p",
                                    str(sp_tmp),
                                ],
                                [
                                    "ffmpeg", "-y", "-v", "error", "-i", str(cur_src),
                                    "-vf", sp_vf, "-an",
                                    "-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-threads", "2", "-pix_fmt", "yuv420p",
                                    str(sp_tmp),
                                ],
                                out_path=sp_tmp, min_bytes=1, check=False, capture_output=False,
                            )
                            if r_sp.returncode == 0 and sp_tmp.is_file():
                                sp_final = cam_v2_dir / f"spd_{s_id}.mp4"
                                os.replace(sp_tmp, sp_final)
                                final_out = sp_final
                        if final_out is None and cur_src.is_file():
                            stab_final = cam_v2_dir / f"stab_{s_id}.mp4"
                            if cur_src != stab_final:
                                os.replace(cur_src, stab_final)
                            final_out = stab_final

                    if final_out is not None and final_out.is_file():
                        meta_doc = {
                            "key": c_key,
                            "out": final_out.name,
                            "out_size": final_out.stat().st_size,
                            "out_sha256": _memo_sha256(final_out),
                        }
                        meta_tmp = cam_v2_dir / f"{s_id}.camcache.json.tmp.{os.getpid()}"
                        meta_tmp.write_text(json.dumps(meta_doc, sort_keys=True), encoding="utf-8")
                        os.replace(meta_tmp, meta_path)
                        return final_out
                    return None
                finally:
                    for tmp_p in (stab_tmp, subpx_tmp, sp_tmp):
                        if tmp_p is not None and tmp_p != final_out and tmp_p.exists():
                            try:
                                tmp_p.unlink()
                            except OSError:
                                pass

            v2_workers = _gov_cap(max(1, min((os.cpu_count() or 4) // 2, _bg_cap, len(norm_jobs))), per_worker_mb=450, reserve_mb=2200)
            indexed_jobs = list(enumerate(norm_jobs))
            if v2_workers > 1 and len(indexed_jobs) > 1:
                with ThreadPoolExecutor(max_workers=v2_workers) as pool:
                    v2_results = list(pool.map(_prep_cam_v2_job, indexed_jobs))
            else:
                v2_results = [_prep_cam_v2_job(ij) for ij in indexed_jobs]
            _gov_trim()

            for job, p_clip in zip(norm_jobs, v2_results):
                if p_clip is None or not p_clip.is_file():
                    continue
                cmd_j = job["cmd_norm"]
                if (
                    len(cmd_j) >= 10
                    and cmd_j[2] == "-ss"
                    and cmd_j[4] == "-t"
                    and cmd_j[6] == "-i"
                    and cmd_j[8] == "-i"
                ):
                    cmd_j[3] = "0.000"
                    cmd_j[5] = f"{float(job['clip_dur']):.3f}"
                    cmd_j[7] = str(p_clip)
                s_vc_j = dict(job["vc_shot"])
                s_vc_j["post_camera_motion"] = "static"
                s_vc_j["allow_post_zoom"] = False
                s_vc_j["deshake_raw"] = False
                s_vc_j.pop("speed_factor", None)
                new_base_vf = cls._build_virtual_camera_vf(
                    s_vc_j,
                    clip_dur=float(job["clip_dur"]),
                    di_tail_vf=job["di_tail_vf"],
                    stabilize=bool(job["cam_stab_on"]),
                )
                swapped = cls._swap_filter_in_cmd(cmd_j, job["base_vf"], new_base_vf)
                if swapped is not None:
                    job["cmd_norm"] = swapped
                    job["base_vf"] = new_base_vf
                job["vc_shot"] = s_vc_j

        if fast_on:
            cls._fast_phase_a_finish(norm_jobs, a_cmds, a_laps, a_timbre, voice_profiles_by_char, a_workers,
                                    fresh_matches=prewarm_on)
        _stage_marks.append(("phase_a", time.perf_counter()))
        fast_stats: Dict[str, Any] = {}
        if prewarm_open_shots is not None:
            # assemble_prewarm_v1: normalise only the colour scenes whose shots are all settled (the grade is a scene
            # median, so a scene with an open shot would be normalised with a grade the final pass will not use). The
            # keys come from the real Phase A of the current cut, so a changed trim / take / grade / tag is a plain miss.
            return cls._prewarm_report(
                norm_jobs, shots, set(map(str, prewarm_open_shots)), scene_grade_on, _stage_marks,
                nvenc=nvenc_on, sha_fn=_memo_sha256,
            )
        if fast_on:
            # assemble_fast_v1: one pipelined job per clip (cache, exposure probe, one encode, checks).
            _t_norm = time.perf_counter()
            fast_workers = _gov_cap(max(1, min((os.cpu_count() or 4) // 2, _bg_cap, len(norm_jobs))), per_worker_mb=350, reserve_mb=2000)
            fast_norm = cls._fast_normalise(
                norm_jobs, scene_grade_on, fast_workers, atomic=prewarm_on, nvenc=nvenc_on, sha_fn=_memo_sha256
            )
            _gov_trim()
            norm_durs = fast_norm["durs"]
            clip_means: List[Optional[float]] = fast_norm["means"]
            exposure_retried: List[str] = fast_norm["relifted"]
            relift_skipped: List[str] = fast_norm["relift_skipped"]
            black_starts = fast_norm["black_starts"]
            fast_stats["normalise"] = {k: v for k, v in fast_norm.items() if k not in ("durs", "means")}
            fast_stats["cache"] = cls._fast_cache_prune(norm_dir, [j["norm_out"] for j in norm_jobs])
            fast_stats["stage_s"] = {"normalise": round(time.perf_counter() - _t_norm, 1)}
        else:
            # Phase B: Encode normalize đa luồng FFmpeg song song
            def _run_norm_job(job: Dict[str, Any]) -> float:
                _run_subproc(job["cmd_norm"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                return cls._probe_duration(job["norm_out"])

            norm_workers = min(4, max(1, (os.cpu_count() or 4) // 2), max(1, len(norm_jobs)))
            if wr_cfg.get("wave_scheduler_v1") is True:   # WAVE_SCHEDULER_V1 item 5: every 2-thread encoder a core pair
                norm_workers = max(1, min((os.cpu_count() or 4) // 2, len(norm_jobs)))
            if norm_workers > 1:
                with ThreadPoolExecutor(max_workers=norm_workers) as pool:
                    norm_durs = list(pool.map(_run_norm_job, norm_jobs))
            else:
                norm_durs = [_run_norm_job(job) for job in norm_jobs]

            # Exposure floor verification (L68): measure every normalised clip; re-encode once with a corrected lift
            # when the model missed its floor. Measured on the encoded clips, fades at the ends skipped.
            def _measure_norm(job: Dict[str, Any]) -> Optional[float]:
                return exposure_mod.mean_luma_limited(job["norm_out"])

            def _exposure_pass(jobs: List[Dict[str, Any]]) -> List[Optional[float]]:
                if len(jobs) > 1 and norm_workers > 1:
                    with ThreadPoolExecutor(max_workers=norm_workers) as pool:
                        return list(pool.map(_measure_norm, jobs))
                return [_measure_norm(j) for j in jobs]

            clip_means: List[Optional[float]] = _exposure_pass(norm_jobs)
            exposure_retried: List[str] = []
            relift_skipped: List[str] = []
            redo: List[int] = []
            offsets: Dict[int, float] = {}
            for i, (job, y) in enumerate(zip(norm_jobs, clip_means)):
                if y is None or y >= job["floor_y"] - cls.EXPOSURE_TOLERANCE_Y:
                    continue
                pred_full, gamma0 = cls._predict_exposure(job["grade_args"][0], job["grade_args"][1], job["floor_y"])
                if gamma0 >= exposure_mod.EXPOSURE_MAX_GAMMA:
                    continue  # already at the lift cap: a re-encode would not help
                pred_after = exposure_mod.full_to_limited(255.0 * exposure_mod.lift_curve(pred_full / 255.0, gamma0))
                offsets[i] = float(y) - pred_after  # measured - modelled (negative: the model was too bright)
                redo.append(i)
            redo_jobs: List[Dict[str, Any]] = []
            redo_idx: List[int] = []
            if redo:
                for i in redo:
                    job = norm_jobs[i]
                    a = job["grade_args"]
                    new_vf_tail = cls._build_di_grade_vf(
                        a[0], a[1], mood=a[2], enable_film_grain=a[3], add_fade_in=a[4], add_fade_out=a[5],
                        clip_dur=a[6], exposure_floor_y=job["floor_y"], exposure_offset_y=offsets[i],
                        scene_grade=scene_grade_on,
                    )
                    new_vf = cls._build_virtual_camera_vf(
            job["vc_shot"], clip_dur=a[6], di_tail_vf=new_vf_tail, stabilize=bool(job.get("cam_stab_on"))
        )
                    swapped = cls._swap_filter_in_cmd(job["cmd_norm"], job["base_vf"], new_vf)
                    if swapped is None:
                        # Never silently re-encode with the unchanged filter.
                        relift_skipped.append(job["shot_id"])
                        continue
                    job["cmd_norm"] = swapped
                    job["base_vf"] = new_vf
                    exposure_retried.append(job["shot_id"])
                    redo_jobs.append(job)
                    redo_idx.append(i)
                if len(redo_jobs) > 1 and norm_workers > 1:
                    with ThreadPoolExecutor(max_workers=norm_workers) as pool:
                        list(pool.map(_run_norm_job, redo_jobs))
                else:
                    for j in redo_jobs:
                        _run_norm_job(j)
                for i, y in zip(redo_idx, _exposure_pass(redo_jobs) if redo_jobs else []):
                    clip_means[i] = y
                if len(norm_jobs) > 1:
                    with ThreadPoolExecutor(max_workers=min(4, len(norm_jobs))) as pool:
                        norm_durs = list(pool.map(lambda j: cls._probe_duration(j["norm_out"]), norm_jobs))
                else:
                    norm_durs = [cls._probe_duration(job["norm_out"]) for job in norm_jobs]

            # Post-normalise guard: a clip must not open on black frames its source does not have.
            if len(norm_jobs) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(norm_jobs))) as pool:
                    black_flags = list(pool.map(
                        lambda job: cls._unwanted_black_start(
                            job["norm_out"], job["raw_clip"], job["trim_in"], fade_in_requested=job["add_fade_in"]
                        ),
                        norm_jobs,
                    ))
                black_starts = [job["shot_id"] for job, bad in zip(norm_jobs, black_flags) if bad]
            else:
                black_starts = [
                    job["shot_id"]
                    for job in norm_jobs
                    if cls._unwanted_black_start(
                        job["norm_out"], job["raw_clip"], job["trim_in"], fade_in_requested=job["add_fade_in"]
                    )
                ]

        if black_starts:
            raise RuntimeError(
                "Normalised clip(s) start with black frames that the source clip does not have: "
                + ", ".join(black_starts)
            )

        _stage_marks.append(("normalise", time.perf_counter()))
        # Phase C: timeline in shot order. A dissolve boundary overlaps the two clips by ``ov`` seconds, so the
        # next shot starts at ``cursor - ov`` and every audio/subtitle/chapter anchor below uses that start.
        n_jobs = len(norm_jobs)
        ov_in: List[float] = [0.0] * n_jobs
        for i in range(1, n_jobs):
            if cls._is_dissolve_boundary(norm_jobs[i - 1]["shot"], norm_jobs[i]["shot"]):
                d = min(dissolve_len, 0.4 * min(norm_durs[i - 1], norm_durs[i]))
                if d >= 0.1:
                    ov_in[i] = round(d, 3)
        dissolve_boundaries = [
            {"from": norm_jobs[i - 1]["shot_id"], "to": norm_jobs[i]["shot_id"], "overlap_s": ov_in[i]}
            for i in range(1, n_jobs) if ov_in[i] > 0.0
        ]
        timeline_items: List[Dict[str, Any]] = [
            {"path": p, "dur": cls._probe_duration(p), "ov_in": 0.0} for p in concat_files
        ]
        shot_timeline: List[Dict[str, Any]] = []
        foley_log: Dict[str, List[str]] = {}
        if gap_g6_on:
            jl_laps = jl_speech_mod.laps_for_boundaries(
                norm_jobs, max_lap_s=None if jl_speech_on else jl_speech_mod.LEGACY_LAP_S, editorial_v5=editorial_v5_on,
            )
        else:
            jl_laps = jl_speech_mod.laps_for_boundaries(norm_jobs, editorial_v5=editorial_v5_on) if jl_speech_on else []

        foley_prefetched: Dict[int, Tuple[List[Tuple[float, str]], str]] = {}
        if foley_action_on and norm_jobs:
            _cur_c = timeline_cursor_s
            _foley_tasks: List[Tuple[int, str, float, float, Path, float]] = []
            for idx_j, (job_j, seg_d_j) in enumerate(zip(norm_jobs, norm_durs)):
                seg_st_j = _cur_c - ov_in[idx_j]
                act_j = f"{job_j['shot'].get('pre_action') or ''} {job_j['shot'].get('action_summary') or ''}".strip()
                if CinemaAudioEngine.foley_kinds_for_text(act_j):
                    _foley_tasks.append((idx_j, act_j, seg_st_j, seg_d_j, job_j["raw_clip"], job_j["trim_in"]))
                _cur_c = seg_st_j + seg_d_j
            if len(_foley_tasks) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(_foley_tasks))) as pool:
                    _foley_res = list(pool.map(
                        lambda t: foley_timing_mod.events_for_shot(t[1], t[2], t[3], t[4], t[5]),
                        _foley_tasks,
                    ))
                for t_item, res_f in zip(_foley_tasks, _foley_res):
                    foley_prefetched[t_item[0]] = res_f
            elif _foley_tasks:
                t_item = _foley_tasks[0]
                foley_prefetched[t_item[0]] = foley_timing_mod.events_for_shot(
                    t_item[1], t_item[2], t_item[3], t_item[4], t_item[5]
                )

        lane_items: List[Dict[str, Any]] = []
        for idx_job, (job, actual_seg_dur) in enumerate(zip(norm_jobs, norm_durs)):
            s = job["shot"]
            sid = job["shot_id"]
            trim_in = job["trim_in"]
            dlg_wav = job["dlg_wav"]
            pre_lap_wav = job["pre_lap_wav"]
            post_lap_wav = job["post_lap_wav"]
            norm_out = job["norm_out"]
            qc_m = job["qc_m"]

            ov = ov_in[idx_job]
            ov_out = ov_in[idx_job + 1] if idx_job + 1 < n_jobs else 0.0
            seg_start = timeline_cursor_s - ov

            normalized_files.append(norm_out)
            timeline_items.append({"path": norm_out, "dur": actual_seg_dur, "ov_in": ov})
            capcut_clip_segments.append({
                "path": norm_out,
                "start_s": seg_start,
                "duration_s": actual_seg_dur,
                "ov_in_s": ov,
                "ov_out_s": ov_out,
            })
            raw_clip_sha: Optional[str] = None
            try:
                _h_rc = hashlib.sha256()
                with open(job["raw_clip"], "rb") as _fh_rc:
                    for _chk in iter(lambda: _fh_rc.read(1 << 20), b""):
                        _h_rc.update(_chk)
                raw_clip_sha = _h_rc.hexdigest()
            except OSError:
                raw_clip_sha = None
            _tl_trim_in = round(float(trim_in), 3)
            _tl_trim_out = round(float(trim_in) + float(job.get("raw_in_dur") or actual_seg_dur), 3)
            shot_timeline.append({
                "shot_id": sid,
                "start_s": round(seg_start, 3),
                "end_s": round(seg_start + actual_seg_dur, 3),
                "duration_s": round(actual_seg_dur, 3),
                "trim_in_s": _tl_trim_in,
                "trim_out_s": _tl_trim_out,
                "speed_factor": round(float(job.get("shot_sf") or 1.0), 3),
                "clip_sha256": raw_clip_sha or "",
                "ov_in_s": round(ov, 3),
                "ov_out_s": round(ov_out, 3),
                "norm_clip": str(norm_out),
            })

            spec: Dict[str, Any] = {
                "wav_path": dlg_wav,
                "start_s": seg_start,
                "duration_s": actual_seg_dur,
                "pre_lap_wav": pre_lap_wav,
                "post_lap_wav": post_lap_wav,
            }
            if jl_speech_on or gap_g6_on:
                spec.update(jl_laps[idx_job])
            if ov > 0.0:
                spec["edge_in_s"] = ov
            if ov_out > 0.0:
                spec["edge_out_s"] = ov_out
            dialogue_seg_specs.append(spec)
            if sid in narration_vo:
                lane_items.append({"shot_id": sid, "shot_start_s": seg_start, "vo_dur_s": narration_vo[sid][1]})

            loc_id = str(s.get("location") or "LOC_UNKNOWN")
            ambience_segments.append((seg_start, actual_seg_dur, loc_id))
            score_segments.append((seg_start, actual_seg_dur, CinemaAudioEngine.infer_segment_mood(s)))

            # Foley: only ACTION events of the shot's own action text; logged per shot.
            action_text = f"{s.get('pre_action') or ''} {s.get('action_summary') or ''}".strip()
            fired = [] if native_post else CinemaAudioEngine.foley_kinds_for_text(action_text)
            foley_log[sid] = fired
            if foley_action_on and fired:
                if idx_job in foley_prefetched:
                    foley_events, foley_how = foley_prefetched[idx_job]
                else:
                    foley_events, foley_how = foley_timing_mod.events_for_shot(
                        action_text, seg_start, actual_seg_dur, norm_jobs[idx_job]["raw_clip"], norm_jobs[idx_job]["trim_in"]
                    )
                foley_timing_log[sid] = foley_how
                sfx_events.extend(foley_events)
            elif not native_post:
                sfx_events.extend(
                    CinemaAudioEngine.detect_foley_events(
                        action_text,
                        start_s=seg_start,
                        duration_s=actual_seg_dur,
                    )
                )

            # Chương (Chapters)
            ch_id = str(s.get("chapter_id") or "CH01")
            loc_label = loc_name_map.get(loc_id, loc_id)
            if not chapter_spans or chapter_spans[-1]["chapter_id"] != ch_id:
                ch_start = 0.0 if not chapter_spans else seg_start
                chapter_spans.append({
                    "chapter_id": ch_id,
                    "start_s": ch_start,
                    "end_s": seg_start + actual_seg_dur,
                    "title": f"{ch_id}: {loc_label}",
                })
            else:
                chapter_spans[-1]["end_s"] = seg_start + actual_seg_dur

            # Subtitles: spoken dialogue only. Narration becomes cues only on request, and that includes HYBRID_VO's
            # voice-over line (the compiler fills voiceover_text from the beat's narration).
            sub_text = s.get("dialogue")
            if not sub_text and str(s.get("audio_mode") or "").upper() == "NATIVE_OFFSCREEN_VO":
                sub_text = s.get("voiceover_text") or s.get("narration")
            if not sub_text and include_narration_in_srt:
                sub_text = s.get("narration")
                if not sub_text and str(s.get("audio_mode") or "").upper() in ("HYBRID_VO", "NATIVE_OFFSCREEN_VO"):
                    sub_text = s.get("voiceover_text")
            qc_words_all = (qc_m.get("dialogue_qc") or {}).get("words") or []
            if sub_text:
                is_off_vo_srt = (
                    str(s.get("audio_mode") or "").upper() == "NATIVE_OFFSCREEN_VO"
                    or bool(s.get("offscreen_narrator"))
                    or str(s.get("speaker") or "") == "OFFSCREEN_NARRATOR"
                )
                srt_shot_specs.append({
                    "shot_id": sid,
                    "speaker": None if is_off_vo_srt else s.get("speaker"),
                    "text": sub_text,
                    "timeline_start_s": seg_start,
                    "seg_dur_s": actual_seg_dur,
                    "trim_in_s": trim_in,
                    "words": qc_words_all,
                })
            sdh_shot_specs.append({
                **s,
                "shot_id": sid,
                "speaker": s.get("speaker"),
                "text": sub_text or "",
                "timeline_start_s": seg_start,
                "seg_dur_s": actual_seg_dur,
                "trim_in_s": trim_in,
                "words": qc_words_all if sub_text else [],
            })

            timeline_cursor_s = seg_start + actual_seg_dur

        narration_lane: Optional[Dict[str, Any]] = None
        if tq_on:
            narration_lane = cls._place_narration_lane(
                lane_items, narration_vo, shot_timeline, usable_shots, dialogue_seg_specs, srt_shot_specs,
                sdh_shot_specs, film_end_s=timeline_cursor_s, qc_warnings=qc_warnings)

        if with_titles:
            credits_mp4 = norm_dir / "99_end_credits.mp4"
            DeliveryPackager.render_slate_clip(
                credits_mp4,
                kind="credits",
                title=str(project_title),
                characters=(story_bible or {}).get("characters", []),
                duration_s=3.0,
            )
            cred_dur = cls._probe_duration(credits_mp4)
            timeline_items.append({"path": credits_mp4, "dur": cred_dur, "ov_in": 0.0})
            capcut_clip_segments.append({
                "path": credits_mp4,
                "start_s": timeline_cursor_s,
                "duration_s": cred_dur,
            })
            score_segments.append((timeline_cursor_s, cred_dur, "emotional_resolution"))
            if ambience_segments:
                ambience_segments.append((timeline_cursor_s, cred_dur, ambience_segments[-1][2]))
            if chapter_spans:
                chapter_spans[-1]["end_s"] = timeline_cursor_s + cred_dur
            timeline_cursor_s += cred_dur

        _stage_marks.append(("timeline_slates", time.perf_counter()))
        # 3. Nối toàn bộ các clip đã chuẩn hóa (+ Slates nếu có); dissolve runs are rendered as real cross-dissolves.
        concat_files = cls._render_dissolve_runs(timeline_items, norm_dir / "_dissolve")
        concat_txt = work_dir / "concat_list.txt"
        concat_txt.write_text(
            "\n".join(f"file '{str(p.resolve()).replace(chr(92), '/')}'" for p in concat_files),
            encoding="utf-8",
        )
        concat_mp4 = work_dir / "concat_video.mp4"
        # The final mux takes audio from the mix bus. AAC priming in the unused
        # concat track can shift picture PTS and trim tail frames at -shortest.
        concat_args = ["-map", "0:v:0", "-c:v", "copy", "-an"] if native_post else ["-c:v", "copy", "-c:a", "copy"]
        _run_subproc(
            [
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                *concat_args, str(concat_mp4),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )

        total_dur = max(1.0, cls._probe_duration(concat_mp4))
        expected_dur = max(1.0, sum(it["dur"] - it["ov_in"] for it in timeline_items))
        if abs(total_dur - expected_dur) > 0.5:
            qc_warnings.append(f"timeline_duration_mismatch:concat={total_dur:.2f}s expected={expected_dur:.2f}s")

        prune_scratch_on = str(os.environ.get("STUDIO_PRUNE_ASSEMBLE_SCRATCH") or "").strip().lower() in (
            "1", "true", "yes", "on"
        )
        # L116: Once concat_video.mp4 is sealed, reclaim normalized_clips/ early when --prune-scratch is active
        # and free disk space on the target drive is below 6.5 GiB (nothing downstream reads norm_dir when
        # capcut_draft, build_promo_kit, and otio_export_v1 are all off).
        if prune_scratch_on and not capcut_draft and not build_promo_kit and not otio_export.enabled(story_bible):
            import shutil as _shutil
            try:
                free_gb = _shutil.disk_usage(work_dir).free / (1024 ** 3)
            except OSError:
                free_gb = 999.0
            if free_gb < 6.5 and norm_dir.is_dir():
                for sub_name in ("_dissolve", "_cam_v2"):
                    sub_d = norm_dir / sub_name
                    if sub_d.is_dir():
                        for fp in list(sub_d.rglob("*")):
                            if fp.is_file():
                                fp.unlink(missing_ok=True)
                for fp in list(norm_dir.glob("*.mp4*")):
                    if fp.is_file():
                        fp.unlink(missing_ok=True)

        _stage_marks.append(("dissolve_concat", time.perf_counter()))
        # 4. Chuẩn bị 4-Stem Audio (J/L-Cut Dialogue + Scene Ambience + 12-Class Foley + optional Score)
        dialogue_wav = audio_dir / "dialogue_stem.wav"
        CinemaAudioEngine.build_dialogue_stem_with_jl_cuts(
            dialogue_seg_specs,
            total_duration_s=total_dur,
            output_wav=dialogue_wav,
            enable_j_l_cuts=enable_j_l_cuts,
        )

        amb_pre_lap_s = 0.38 if editorial_v5_on else 0.0
        sound_spotting_on = CinemaAudioEngine.sound_spotting_enabled(story_bible)
        spotting_plan = (
            CinemaAudioEngine.resolve_score_spotting_plan(shot_timeline, usable_shots)
            if sound_spotting_on
            else None
        )
        amb_pre_lap_per_cut = (
            spotting_plan.get("per_location_prelaps")
            if isinstance(spotting_plan, dict) and any(v > 0.0 for v in (spotting_plan.get("per_location_prelaps") or ()))
            else None
        )
        music_mode = music_info["policy"]
        bgm_wav: Optional[Path] = None
        need_synth_room = not (room_tone_path and Path(room_tone_path).exists())
        room_wav = (audio_dir / "scene_ambience.wav") if need_synth_room else Path(room_tone_path)  # type: ignore[arg-type]
        foley_wav = audio_dir / "foley_sfx.wav"
        need_synth_score = False
        if music_mode == "bgm_file" and bgm_path and Path(bgm_path).exists():
            bgm_wav = Path(bgm_path)
        elif music_mode == "score":
            bgm_wav = audio_dir / "dynamic_score.wav"
            need_synth_score = True
        else:
            music_mode = "none"
            stale_score = audio_dir / "dynamic_score.wav"
            if stale_score.exists():
                stale_score.unlink()  # a score left by an earlier run must not be picked up by the delivery

        _gov_trim()
        if fast_on:
            _avail_audio_mb = int((_gov_mem() or {}).get("avail_mb") or 8192)
            _audio_workers = 1 if _avail_audio_mb < 4200 else (2 if _avail_audio_mb < 6500 else 3)
            with ThreadPoolExecutor(max_workers=_audio_workers) as audio_pool:
                fut_room = (
                    audio_pool.submit(
                        CinemaAudioEngine.build_scene_ambience_track,
                        ambience_segments,
                        output_path=room_wav,
                        total_duration_s=total_dur + 0.5,
                        assets_audio_dir=assets_audio_dir,
                        pre_lap_s=amb_pre_lap_s,
                        **({"pre_lap_per_cut": amb_pre_lap_per_cut} if amb_pre_lap_per_cut else {}),
                        **({"location_ambience": loc_ambience_map} if editorial_v5_on and loc_ambience_map else {}),
                    )
                    if need_synth_room
                    else None
                )
                fut_foley = audio_pool.submit(
                    CinemaAudioEngine.build_foley_track,
                    total_dur + 0.5,
                    sfx_events,
                    output_path=foley_wav,
                    assets_audio_dir=assets_audio_dir,
                )
                fut_score = (
                    audio_pool.submit(
                        CinemaAudioEngine.build_dynamic_score_track,
                        score_segments,
                        output_path=bgm_wav,  # type: ignore[arg-type]
                        total_duration_s=total_dur + 0.5,
                        assets_audio_dir=assets_audio_dir,
                        sub_bass_contrast=editorial_v5_on,
                    )
                    if need_synth_score and bgm_wav is not None
                    else None
                )
                if fut_room is not None:
                    fut_room.result()
                fut_foley.result()
                if fut_score is not None:
                    fut_score.result()
        else:
            if need_synth_room:
                CinemaAudioEngine.build_scene_ambience_track(
                    ambience_segments,
                    output_path=room_wav,
                    total_duration_s=total_dur + 0.5,
                    assets_audio_dir=assets_audio_dir,
                    pre_lap_s=amb_pre_lap_s,
                    **({"pre_lap_per_cut": amb_pre_lap_per_cut} if amb_pre_lap_per_cut else {}),
                    **({"location_ambience": loc_ambience_map} if editorial_v5_on and loc_ambience_map else {}),
                )
            CinemaAudioEngine.build_foley_track(
                total_dur + 0.5,
                sfx_events,
                output_path=foley_wav,
                assets_audio_dir=assets_audio_dir,
            )
            if need_synth_score and bgm_wav is not None:
                CinemaAudioEngine.build_dynamic_score_track(
                    score_segments,
                    output_path=bgm_wav,
                    total_duration_s=total_dur + 0.5,
                    assets_audio_dir=assets_audio_dir,
                    sub_bass_contrast=editorial_v5_on,
                )
        if sound_spotting_on and isinstance(spotting_plan, dict) and spotting_plan.get("active_spotting") and bgm_wav is not None and bgm_wav.exists():
            spotted_bgm = audio_dir / "dynamic_score_spotted.wav"
            bgm_wav = CinemaAudioEngine.apply_score_spotting_envelope(bgm_wav, spotting_plan, spotted_bgm)
        if editorial_v5_on and bgm_wav is not None and bgm_wav.exists():
            ctl_ids = set((spotting_plan or {}).get("controlled_shot_ids") or ())
            uncontrolled_pairs = [
                (tl_p, sh_p)
                for tl_p, sh_p in zip(shot_timeline, usable_shots)
                if str(sh_p.get("shot_id") or "") not in ctl_ids
            ]
            if uncontrolled_pairs:
                drop_wins = CinemaAudioEngine.detect_punchline_drop_windows(
                    [p[0] for p in uncontrolled_pairs], [p[1] for p in uncontrolled_pairs]
                )
                if drop_wins:
                    shaped_bgm = audio_dir / "dynamic_score_punchline_shaped.wav"
                    bgm_wav = CinemaAudioEngine.apply_punchline_silence_drops(bgm_wav, drop_wins, shaped_bgm)
        music_info = {
            **music_info,
            "policy": music_mode,
            "track": str(bgm_wav) if bgm_wav else None,
            **({"sound_spotting": spotting_plan} if sound_spotting_on and isinstance(spotting_plan, dict) else {}),
        }
        _log.info("music: %s -> %s", music_mode, bgm_wav or "no score track")

        _gov_trim()
        _stage_marks.append(("audio_prep", time.perf_counter()))
        # 4b. One bus graph feeds the master AND the stems: dialogue bus, M&E bus (room + foley + ducked score),
        # mix = dialogue + M&E. Same gains, same ducking; written as float WAV so dialogue + M&E null-sums to the mix.
        bus_dir = audio_dir / "buses"
        bus_dir.mkdir(parents=True, exist_ok=True)
        dlg_bus = bus_dir / "dialogue_bus.wav"
        me_bus = bus_dir / "me_bus.wav"
        mix_bus = bus_dir / "mix_bus.wav"
        pad = f"apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}"
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        bus_inputs: List[str] = [
            "-i", str(dialogue_wav),
            "-stream_loop", "-1", "-i", str(room_wav),
            "-i", str(foley_wav),
        ]
        if bgm_wav is not None:
            bus_inputs += ["-stream_loop", "-1", "-i", str(bgm_wav)]
            if editorial_v5_on:
                bus_fc = (
                    f"[0:a]{fmt},{pad},asplit=4[dlg_mix][dlg_out][dlg_sc][dlg_sc_f];"
                    f"[1:a]{fmt},{pad},volume=0.28[room];"
                    f"[2:a]{fmt},{pad},volume=0.65[foley_raw];"
                    "[foley_raw][dlg_sc_f]sidechaincompress=threshold=0.035:ratio=3:attack=15:release=220[foley];"
                    f"[3:a]{fmt},{pad},volume=0.35,equalizer=f=2500:t=q:w=1.2:g=-2.8[bgm_raw];"
                    "[bgm_raw][dlg_sc]sidechaincompress=threshold=0.03:ratio=6:attack=25:release=350[bgm_ducked];"
                    "[room][foley][bgm_ducked]amix=inputs=3:duration=longest:normalize=0,asplit=2[me_mix][me_out];"
                )
            else:
                bus_fc = (
                    f"[0:a]{fmt},{pad},asplit=3[dlg_mix][dlg_out][dlg_sc];"
                    f"[1:a]{fmt},{pad},volume=0.28[room];"
                    f"[2:a]{fmt},{pad},volume=0.65[foley];"
                    f"[3:a]{fmt},{pad},volume=0.35[bgm_raw];"
                    "[bgm_raw][dlg_sc]sidechaincompress=threshold=0.03:ratio=6:attack=25:release=350[bgm_ducked];"
                    "[room][foley][bgm_ducked]amix=inputs=3:duration=longest:normalize=0,asplit=2[me_mix][me_out];"
                )
        else:
            if editorial_v5_on:
                bus_fc = (
                    f"[0:a]{fmt},{pad},asplit=3[dlg_mix][dlg_out][dlg_sc_f];"
                    f"[1:a]{fmt},{pad},volume=0.28[room];"
                    f"[2:a]{fmt},{pad},volume=0.65[foley_raw];"
                    "[foley_raw][dlg_sc_f]sidechaincompress=threshold=0.035:ratio=3:attack=15:release=220[foley];"
                    "[room][foley]amix=inputs=2:duration=longest:normalize=0,asplit=2[me_mix][me_out];"
                )
            else:
                bus_fc = (
                    f"[0:a]{fmt},{pad},asplit=2[dlg_mix][dlg_out];"
                    f"[1:a]{fmt},{pad},volume=0.28[room];"
                    f"[2:a]{fmt},{pad},volume=0.65[foley];"
                    "[room][foley]amix=inputs=2:duration=longest:normalize=0,asplit=2[me_mix][me_out];"
                )
        bus_fc += "[dlg_mix][me_mix]amix=inputs=2:duration=longest:normalize=0[mix_out]"
        _run_subproc(
            [
                "ffmpeg", "-y", *bus_inputs,
                "-filter_complex", bus_fc,
                "-map", "[dlg_out]", "-t", f"{total_dur:.3f}", "-c:a", "pcm_f32le", str(dlg_bus),
                "-map", "[me_out]", "-t", f"{total_dur:.3f}", "-c:a", "pcm_f32le", str(me_bus),
                "-map", "[mix_out]", "-t", f"{total_dur:.3f}", "-c:a", "pcm_f32le", str(mix_bus),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        # L116: Once dialogue_bus / me_bus / mix_bus exist, reclaim superseded pre-mix scratch WAVs strictly
        # inside audio_dir before loudness mux & stem export so long features do not hit ENOSPC.
        if prune_scratch_on and not capcut_draft:
            # Keep the ambience and Foley beds for later edits until explicit post-delivery pruning.
            for pat in (
                "dlg_*.wav", "pre_*.wav", "post_*.wav", "vo_lane_*.wav",
                "dialogue_stem.wav",
                "dynamic_score.wav", "dynamic_score_punchline_shaped.wav", "dynamic_score_spotted.wav",
            ):
                for fp in list(audio_dir.glob(pat)):
                    if fp.is_file():
                        fp.unlink(missing_ok=True)

        _stage_marks.append(("bus_graph", time.perf_counter()))
        # 5. EBU R128 target with ONE constant gain measured on the mix bus; the same gain goes on both stems.
        # ONE gain curve (constant gain; plus a peak-limiter envelope only when the peaks demand it), put on the mix
        # here and on both stems below, so the stems keep summing to the delivered mix.
        mix_final = bus_dir / "mix_final.wav"

        def _apply_curve_with(ld: Optional[Dict[str, Any]], bus: Path, dst: Path) -> Path:
            pcm = DeliveryPackager.read_pcm_stereo(bus)
            if ld is None:
                return DeliveryPackager.write_pcm_stereo(dst, pcm)
            curve = ld["curve"]
            if len(pcm) < len(curve):
                pcm = np.pad(pcm, ((0, len(curve) - len(pcm)), (0, 0)))
            return DeliveryPackager.write_pcm_stereo(dst, pcm[: len(curve)] * curve[:, None].astype(np.float32))

        def _apply_curve(bus: Path, dst: Path) -> Path:
            return _apply_curve_with(loud, bus, dst)

        def _write_stem_with(ld: Optional[Dict[str, Any]], bus: Path, label: str) -> Tuple[Path, Path]:
            wav = output_mp4.with_name(f"{output_mp4.stem}.{label}.wav")
            m4a = output_mp4.with_name(f"{output_mp4.stem}.{label}.m4a")
            gained = _apply_curve_with(ld, bus, bus_dir / f"{label}_final.wav")
            _run_subproc(
                ["ffmpeg", "-y", "-i", str(gained), "-t", f"{total_dur:.3f}",
                 "-vn", "-c:a", "pcm_s24le", str(wav)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
            )
            _run_subproc(
                ["ffmpeg", "-y", "-i", str(gained), "-t", f"{total_dur:.3f}",
                 "-vn", "-c:a", "aac", "-b:a", "384k", "-ar", "48000", "-ac", "2",
                 "-movflags", "+faststart", str(m4a)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
            )
            gained.unlink(missing_ok=True)
            return wav, m4a

        # assemble_fast_v1: ebur128 meter in the gain loop (the gate's own meter), audio-only master measures, and
        # the two stems written while the master's AAC encodes. They use the curve of the attempt they were started
        # for; an attempt that is not final has its stems awaited and rewritten by the next attempt.
        _t_audio = time.perf_counter()
        stem_pool: Optional[ThreadPoolExecutor] = (
            ThreadPoolExecutor(max_workers=2) if fast_on and export_stems else None
        )
        stem_futs: List[Any] = []
        target_lufs, target_tp = cls.resolve_loudness_target(story_bible)
        bus_ceiling = min(cls.BUS_TRUE_PEAK_DBFS, target_tp - 0.5)
        try:
            for _attempt in range(3):
                for f in stem_futs:
                    f.result()   # a previous attempt's stems: finish before they are rewritten
                stem_futs = []
                if fast_on:
                    loud = DeliveryPackager.loudness_gain_curve(
                        mix_bus, bus_dir / "loudness_probe.wav", target_lufs, bus_ceiling, fast=True
                    )
                else:
                    loud = DeliveryPackager.loudness_gain_curve(
                        mix_bus, bus_dir / "loudness_probe.wav", target_lufs, bus_ceiling
                    )
                _apply_curve(mix_bus, mix_final)
                if stem_pool is not None:
                    stem_futs = [
                        stem_pool.submit(_write_stem_with, loud, dlg_bus, "dialogue_stem"),
                        stem_pool.submit(_write_stem_with, loud, me_bus, "me_stem"),
                    ]
                _run_subproc(
                    [
                        "ffmpeg", "-y",
                        "-i", str(concat_mp4),
                        "-i", str(mix_final),
                        "-map", "0:v", "-map", "1:a",
                        "-c:v", "copy",
                        # 384k: max stereo AAC-LC bitrate so codec noise stays well below the -30 dB stem null gate even at -14 LUFS
                        "-t", f"{total_dur:.3f}",
                        "-c:a", "aac", "-b:a", "384k", "-ar", "48000", "-ac", "2",
                        "-shortest", "-movflags", "+faststart",
                        str(output_mp4),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
                peak = (cls.measure_ebur128(output_mp4, audio_only=True) if fast_on
                        else cls.measure_ebur128(output_mp4)).get("true_peak_dbfs")
                if loud is None or peak is None or peak <= target_tp:
                    break
                bus_ceiling -= (peak - target_tp) + 0.3  # the encode overshot: limit lower, re-encode
        finally:
            if stem_pool is not None:
                stem_pool.shutdown(wait=True)
        fast_stem_results = [f.result() for f in stem_futs]
        if prune_scratch_on:
            # L116: concat_video.mp4 is never read again after output_mp4 is muxed; unlink it before
            # embed_chapters_and_export_txt rewrites a temporary remux of output_mp4.
            concat_mp4.unlink(missing_ok=True)
        if fast_on:
            fast_stats["loudness_attempts"] = _attempt + 1
        ln_meta: Dict[str, Any] = (
            {k: v for k, v in loud.items() if k != "curve"} if loud else {"mode": "none", "gain_db": 0.0}
        )
        if loud is None:
            qc_warnings.append("loudness_unmeasurable:mix_is_silent_or_unreadable")
        else:
            if loud["shortfall_lu"] > 1.0:
                qc_warnings.append(f"loudness_peak_limited:short_of_target_by_{loud['shortfall_lu']}LU")
            if loud["max_reduction_db"] > 6.0:
                qc_warnings.append(f"limiter_reduction_high:{loud['max_reduction_db']}dB")

        _stage_marks.append(("loudness_mux", time.perf_counter()))
        # 6. Xuất phụ đề Netflix-Spec .srt rời + .i18n_template.json + nhúng Chapters FFMETADATA1
        srt_entries, i18n_cues = DeliveryPackager.build_srt_entries(
            srt_shot_specs, include_narration=include_narration_in_srt
        )
        srt_out = output_mp4.with_suffix(".srt")
        srt_out.write_text("\n".join(srt_entries), encoding="utf-8")

        sdh_out: Optional[Path] = None
        if DeliveryPackager.sdh_enabled(story_bible):
            sdh_entries = DeliveryPackager.build_sdh_entries(
                sdh_shot_specs,
                include_narration=include_narration_in_srt,
                sound_cues=sfx_events,
                ambience_segments=ambience_segments,
                location_ambience=loc_ambience_map,
                score_segments=score_segments,
                music_mode=music_mode,
                total_duration_s=total_dur,
                char_map=char_map,
            )
            sdh_out = output_mp4.with_suffix(".sdh.srt")
            sdh_out.write_text("\n".join(sdh_entries), encoding="utf-8")

        i18n_out = output_mp4.with_name(f"{output_mp4.stem}.i18n_template.json")
        DeliveryPackager.export_i18n_template(i18n_cues, i18n_out, project_title=str(project_title))

        chapters_txt = DeliveryPackager.embed_chapters_and_export_txt(
            target_mp4=output_mp4,
            chapters=chapter_spans,
            project_title=str(project_title),
        )

        _stage_marks.append(("srt_chapters", time.perf_counter()))
        # 7. Stems from the SAME buses and the SAME gain as the master (dialogue + M&E null-sums to the mix).
        # The dialogue bus is the production (native clip) sound; it is not separated from any music/room the
        # generator baked into the take, so "dialogue" means "native clip audio" (open item).
        dialogue_stem_m4a: Optional[Path] = None
        me_stem_m4a: Optional[Path] = None
        dialogue_stem_wav: Optional[Path] = None
        me_stem_wav: Optional[Path] = None
        stem_check: Dict[str, Any] = {}
        fast_loudness_measured: Optional[Dict[str, Any]] = None
        if export_stems:
            if fast_on:
                (dialogue_stem_wav, dialogue_stem_m4a), (me_stem_wav, me_stem_m4a) = fast_stem_results
                # the four null checks + final master EBU R128 read are independent audio-only reads: run all 5 together
                with ThreadPoolExecutor(max_workers=5) as pool:
                    ebur_fut = pool.submit(cls.measure_ebur128, output_mp4, True)
                    jobs = {
                        "stem_null_residual_db": pool.submit(
                            cls._null_residual_db, mix_bus, [dlg_bus, me_bus], 0.0, True),
                        "stem_wav_vs_mix_db": pool.submit(
                            cls._null_residual_db, mix_final, [dialogue_stem_wav, me_stem_wav], 0.0, True),
                        "stem_wav_vs_master_db": pool.submit(
                            cls._null_residual_db, output_mp4, [dialogue_stem_wav, me_stem_wav], 0.0, True),
                        "stem_m4a_vs_master_db": pool.submit(
                            cls._null_residual_db, output_mp4, [dialogue_stem_m4a, me_stem_m4a], 0.0, True),
                    }
                    stem_check = {k: f.result() for k, f in jobs.items()}
                    fast_loudness_measured = ebur_fut.result()
            else:
                dialogue_stem_wav, dialogue_stem_m4a = _write_stem_with(loud, dlg_bus, "dialogue_stem")
                me_stem_wav, me_stem_m4a = _write_stem_with(loud, me_bus, "me_stem")
                stem_check = {
                    # float buses: exact sum (the stems' own contract)
                    "stem_null_residual_db": cls._null_residual_db(mix_bus, [dlg_bus, me_bus]),
                    # deliverable lossless stems vs the lossless final mix (same gain curve as the master)
                    "stem_wav_vs_mix_db": cls._null_residual_db(mix_final, [dialogue_stem_wav, me_stem_wav]),
                }
                # against the delivered (AAC) master: what the viewer actually hears
                stem_check["stem_wav_vs_master_db"] = cls._null_residual_db(
                    output_mp4, [dialogue_stem_wav, me_stem_wav])
                stem_check["stem_m4a_vs_master_db"] = cls._null_residual_db(
                    output_mp4, [dialogue_stem_m4a, me_stem_m4a])
            stem_check["stem_ok"] = cls.stem_verdict(stem_check)
            if not stem_check["stem_ok"]:
                qc_warnings.append(
                    f"stems_do_not_null_sum:bus={stem_check['stem_null_residual_db']}dB "
                    f"wav={stem_check['stem_wav_vs_mix_db']}dB master={stem_check['stem_wav_vs_master_db']}dB "
                    f"m4a={stem_check['stem_m4a_vs_master_db']}dB (deliver refuses this locked master)"
                )

        _stage_marks.append(("stems_qc", time.perf_counter()))
        loudness_target_dict = {"integrated_lufs": target_lufs, "true_peak_dbfs": target_tp}
        loudness = (
            fast_loudness_measured
            if fast_loudness_measured is not None
            else (cls.measure_ebur128(output_mp4, audio_only=True) if fast_on else cls.measure_ebur128(output_mp4))
        )
        loudness_ok = cls.loudness_verdict(loudness, target_lufs=target_lufs, true_peak_max_dbfs=target_tp)
        if loudness_ok is False:
            qc_warnings.append(
                f"loudness_gate_failed:I={loudness.get('integrated_lufs')}LUFS "
                f"TP={loudness.get('true_peak_dbfs')}dBFS target={target_lufs}/{target_tp} "
                f"(deliver refuses this locked master)"
            )
        master_dur = cls._probe_duration(output_mp4)

        report: Dict[str, Any] = {
            "success": True,
            "master_mp4": str(output_mp4),
            "sidecar_srt": str(srt_out),
            "chapters_txt": str(chapters_txt),
            "i18n_template": str(i18n_out),
            "shots_assembled": len(normalized_files),
            "tagged_characters": sorted(tagged_characters),
            "duration_s": round(master_dur, 2),
            "size_bytes": output_mp4.stat().st_size,
            "loudnorm": ln_meta,
            "ebur128": loudness,
            "loudness_target": loudness_target_dict,
            "loudness_ok": loudness_ok,
            "capcut_draft_requested": capcut_draft,
            "film_title": str(project_title),
            "music_policy": music_info,
            "foley_log": foley_log,
            **({"native_post": True} if native_post else {}),
            "super_log": super_log,
            "dissolve_boundaries": dissolve_boundaries,
            "shot_timeline": shot_timeline,
        }
        if foley_action_on:
            report["foley_timing"] = foley_timing_log   # shot -> "motion" | "even"
        if fast_on:
            fast_stats.setdefault("stage_s", {})["audio_master_stems_qc"] = round(time.perf_counter() - _t_audio, 1)
            _stage_marks.append(("final_measure_report", time.perf_counter()))
            fast_stats["stages_s"] = {
                name: round(t - _stage_marks[i][1], 1) for i, (name, t) in enumerate(_stage_marks[1:])
            }
            report["assemble_fast"] = {"version": cls.FAST_NORM_CACHE_VERSION, **fast_stats}
        if tq_on:
            report["trim_by_quality"] = {
                "version": trim_quality_mod.VERSION,
                "narration_lane": narration_lane,
                "kept": trim_quality_mod.timeline_report(shot_timeline, qc_reports),
            }
        exposure = exposure_mod.exposure_report(
            {job["shot_id"]: y for job, y in zip(norm_jobs, clip_means)},
            {job["shot_id"]: d for job, d in zip(norm_jobs, norm_durs)},
        )
        exposure["floor_y"] = {job["shot_id"]: job["floor_y"] for job in norm_jobs}
        exposure["relifted"] = exposure_retried
        exposure["relift_skipped"] = relift_skipped
        report["exposure"] = exposure
        report["qc_warnings"] = list(exposure["warnings"]) + qc_warnings
        if sdh_out is not None:
            report["sdh_srt"] = str(sdh_out)

        if export_stems and me_stem_m4a and dialogue_stem_m4a:
            report["me_stem"] = str(me_stem_m4a)
            report["dialogue_stem"] = str(dialogue_stem_m4a)
            report["me_stem_wav"] = str(me_stem_wav)
            report["dialogue_stem_wav"] = str(dialogue_stem_wav)
            report.update(stem_check)

        if capcut_draft:
            draft_meta = output_mp4.with_suffix(".capcut_manifest.json")
            draft_meta.write_text(
                json.dumps(
                    {
                        "master_video": str(output_mp4),
                        "sidecar_srt": str(srt_out),
                        "clips": [str(p) for p in normalized_files],
                        "stems": {
                            "dialogue": str(dialogue_stem_m4a or dialogue_wav),
                            "me_stem": str(me_stem_m4a) if me_stem_m4a else None,
                            "room_tone": str(room_wav),
                            "foley": str(foley_wav),
                            "bgm": str(bgm_wav) if bgm_wav else None,
                        },
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report["capcut_manifest"] = str(draft_meta)

            cc_dir = DeliveryPackager.export_capcut_draft_project(
                output_mp4=output_mp4,
                clip_segments=capcut_clip_segments,
                dialogue_stem_path=dialogue_stem_m4a or dialogue_wav,
                me_stem_path=me_stem_m4a or room_wav,
                subtitle_cues=i18n_cues,
            )
            report["capcut_draft_dir"] = str(cc_dir)

        if otio_export.enabled(story_bible):
            try:
                otio_path = otio_export.export_otio_timeline(
                    output_mp4=output_mp4,
                    timeline_items=timeline_items,
                    master_dur_s=master_dur,
                    project_title=str(project_title),
                    chapter_spans=chapter_spans,
                    shot_timeline=shot_timeline,
                    dialogue_stem_path=dialogue_stem_m4a or dialogue_stem_wav,
                    me_stem_path=me_stem_m4a or me_stem_wav,
                )
                report["otio"] = str(otio_path)
            except (OSError, ValueError, TypeError) as exc:  # a sidecar never blocks the master lock / SRT publish
                report["otio_error"] = f"{type(exc).__name__}: {exc}"[:300]

        def _clear_stale_promos() -> None:
            kit_dir = output_mp4.parent / "DELIVERY_KIT"
            for stale_name in ("trailer_1080p.mp4", "shorts_vertical_9x16.mp4", "poster_1080p.png"):
                sp = kit_dir / stale_name
                if sp.is_file():
                    sp.unlink()

        blocked = cls.delivery_gate_failures(loudness_ok, stem_check.get("stem_ok")) if build_promo_kit else []
        if blocked:
            _clear_stale_promos()
            report["promo_kit"] = None
            report["qc_warnings"].append(f"promo_kit_skipped:{' and '.join(blocked)} gate not passed")
            _log.warning("promo kit skipped: %s gate not passed (failed or not checked)", " and ".join(blocked))
        elif build_promo_kit:
            # Promos are conformed by time range on THIS locked master, so they carry the final mix.
            try:
                report["promo_kit"] = DeliveryPackager.build_delivery_kit(
                    output_mp4=output_mp4,
                    normalized_clips=normalized_files,
                    shots=usable_shots,
                    project_title=str(project_title),
                    qc_reports=qc_reports,
                    master_timeline={
                        t["shot_id"]: {
                            "start_s": t["start_s"],
                            "duration_s": t["duration_s"],
                            "ov_in_s": t.get("ov_in_s", 0.0),
                            "ov_out_s": t.get("ov_out_s", 0.0),
                        }
                        for t in shot_timeline
                    },
                    target_lufs=target_lufs,
                    true_peak_db=target_tp,
                )
            except (PromoGateError, subprocess.CalledProcessError, OSError) as exc:
                _clear_stale_promos()
                report["promo_kit"] = None
                report["qc_warnings"].append(f"promo_kit_failed:{exc}")
                _log.warning("promo kit refused: %s", exc)

        # Lock last: the master (chapters embedded, stems measured) is final now; deliver reads this file.
        report["master_lock"] = str(
            cls.write_master_lock(
                output_mp4, shot_timeline, master_dur, work_dir, title=str(project_title), music_policy=music_info,
                stem_ok=stem_check.get("stem_ok"), loudness_ok=loudness_ok, loudness=loudness,
                loudness_target=loudness_target_dict, super_log=super_log, insert_log=insert_log,
                opening_title_s=opening_title_s, opening_title_slate=opening_title_slate,
            )
        )
        # The delivered SRT follows this edited timeline; the compile-time one (source times) is only a preview.
        try:
            delivered_srt = publish_delivered_srt(output_mp4)
            if delivered_srt:
                report["delivered_srt"] = str(delivered_srt)
        except (ValueError, OSError) as exc:
            report["qc_warnings"].append(f"delivered_srt_not_written:{exc}")
            _log.warning("delivered SRT not written: %s", exc)
        if str(os.environ.get("STUDIO_PRUNE_ASSEMBLE_SCRATCH") or "").strip().lower() in ("1", "true", "yes", "on"):
            report["scratch_prune"] = cls.prune_assemble_scratch(output_mp4, work_dir=work_dir)
        _gov_trim()
        return report

    @classmethod
    def prune_assemble_scratch(
        cls,
        output_mp4: Path,
        *,
        work_dir: Optional[Path] = None,
        remove_norm_clips: bool = False,
    ) -> Dict[str, Any]:
        """Reclaim multi-GiB transient assembly intermediates (`concat_video.mp4`, float buses, per-shot temp WAVs)
        after `final_master_1080p.mp4` and `master_lock.json` are finalized, keeping `normalized_clips/*.mp4` intact by default.
        """
        output_mp4 = Path(output_mp4)
        wdir = Path(work_dir) if work_dir is not None else (output_mp4.parent / f"_build_{output_mp4.stem}")
        if not wdir.is_dir():
            return {"freed_bytes": 0, "removed_files": 0}

        freed = 0
        removed = 0

        def _unlink(p: Path) -> None:
            nonlocal freed, removed
            try:
                if p.is_file() or p.is_symlink():
                    sz = p.stat().st_size if not p.is_symlink() else 0
                    p.unlink()
                    freed += sz
                    removed += 1
            except OSError:
                pass

        _unlink(wdir / "concat_video.mp4")
        bus_d = wdir / "audio" / "buses"
        if bus_d.is_dir():
            for fp in list(bus_d.glob("*.wav")):
                _unlink(fp)
        aud_d = wdir / "audio"
        if aud_d.is_dir():
            for pat in (
                "dlg_*.wav", "pre_*.wav", "post_*.wav", "vo_lane_*.wav",
                "dialogue_stem.wav",
                "dynamic_score.wav", "dynamic_score_punchline_shaped.wav", "dynamic_score_spotted.wav",
            ):
                for fp in list(aud_d.glob(pat)):
                    _unlink(fp)
            if remove_norm_clips:
                for fp in list(aud_d.rglob("*.wav")):
                    _unlink(fp)
        norm_d = wdir / "normalized_clips"
        if norm_d.is_dir():
            for sub_name in ("_dissolve", "_cam_v2"):
                sub_d = norm_d / sub_name
                if sub_d.is_dir():
                    for fp in list(sub_d.rglob("*")):
                        if fp.is_file():
                            _unlink(fp)
            if remove_norm_clips:
                for fp in list(norm_d.glob("*.mp4*")):
                    _unlink(fp)
        return {"freed_bytes": freed, "freed_mib": round(freed / (1024 * 1024), 2), "removed_files": removed}
