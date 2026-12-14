#!/usr/bin/env python3
"""
Film QA/QC Engine for Muse Studio & AI Filmmaking Pipeline (Preflight + 5-Gate Postflight).
1. Preflight QA:
   - Prompt 5-Aspect (16:9, locked-off static tripod), Hand Anatomy Guard
   - Keyframe integrity & anti-hardsub check (KeyframeComposer)
   - Story-level 180-degree axis lock, dialogue vs silent consistency & duplicate anchor detection
2. Post-Generation 5-Gate QC:
   - Gate 1: FFprobe specs & full FFmpeg stream decode (`-v error -f null -`)
   - Gate 2: Windowed temporal motion energy (4fps) & freeze-frame / blackout detection
   - Gate 3: Flicker / luma-jump detection (`> 60.0`) + Optical Flow camera drift & head motion
   - Gate 4: Hand ROI anomaly scan + Defensive Trim Point + 4-frame Contact Strip generation
   - Gate 5: Faster-Whisper ASR (`base.en` int8) WER <= 15% + exact `trim_in_s` / `trim_out_s`
"""

import copy
import json
import math
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw

try:
    from . import exposure as exposure_mod
    from . import trim_quality as trim_quality_mod
    from .native_audio import clip_speech, is_native_offscreen_vo, model_first_dialogue_coverage
    from .spoken_line import expected_spoken_text
    from .staging import is_legacy_generated_cutaway
except ImportError:
    from core import exposure as exposure_mod
    from core import trim_quality as trim_quality_mod
    from core.native_audio import clip_speech, is_native_offscreen_vo, model_first_dialogue_coverage
    from core.spoken_line import expected_spoken_text
    from core.staging import is_legacy_generated_cutaway


try:
    from studio_face.cpu_governor import subprocess_low_priority_kwargs
except ImportError:
    def subprocess_low_priority_kwargs() -> Dict[str, Any]:
        return {}

_STDLIB_SUBPROCESS_RUN = subprocess.run


def _run_qc_subprocess(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """Run an ffprobe/ffmpeg QC helper at BelowNormal priority when using real ``subprocess.run``.

    Preserves monkeypatched ``subprocess.run`` fakes in unit tests without passing unexpected ``creationflags``.
    """
    if subprocess.run is _STDLIB_SUBPROCESS_RUN:
        merged = {**subprocess_low_priority_kwargs(), **kwargs}
        try:
            return subprocess.run(cmd, **merged)
        except TypeError:
            return subprocess.run(cmd, **kwargs)
    return subprocess.run(cmd, **kwargs)


# Version of the per-clip QC verdict logic. `qc-audit` reuses a candidate's cached evaluation only while this matches,
# so BUMP IT (any new string) whenever a change can alter what `evaluate_generated_clip` returns for the same clip and
# shot: a threshold, a gate, a defect rule, the quality score, a metric, the ASR model or its normalisation. Pure
# refactors, logging and selection-only changes (`choose_best_result`) need no bump.
QC_ENGINE_VERSION = "2026-12-14.1"

# --- Burned-in text (lesson L66): a take with a subtitle drawn into the picture is a QC_REJECT ---------------------
# Native-audio dialogue takes sometimes burn the spoken line into the frame ("Msr. Quinna" typo, farmer25 S910). The
# check looks at the bottom third for caption glyphs (near-white strokes with a dark outline, the subtitle style the
# generator draws), grouped into one text row, that stay at the same place for BURNED_TEXT_MIN_S. Natural scenes
# (white shirts, hay, fences, specular glints) do not make a persistent row of >= 6 same-height glyphs.
BURNED_TEXT_BRIGHT = 225        # glyph fill: gray >= this
BURNED_TEXT_DARK = 70           # glyph outline: gray <= this within ~2 px
BURNED_TEXT_MIN_GLYPHS = 6      # glyph-like components that make a text row
BURNED_TEXT_MIN_SPAN = 0.12     # row width / frame width
BURNED_TEXT_CENTER_TOL = 0.10   # the row's centre is within this fraction of the frame width from the middle (subtitles are centred; signs rarely are)
BURNED_TEXT_MAX_GLYPHS = 400    # a texture (fence, glints) makes thousands of glyph-sized parts; a caption far fewer
BURNED_TEXT_MIN_S = 1.0         # the row must persist this long (same band, sampled frames)


def detect_caption_rows(bgr: np.ndarray) -> List[Tuple[float, int, int, int]]:
    """Caption-like text rows in the bottom third of a BGR frame: ``[(y_center_px, x0, x1, n_glyphs)]``.

    A glyph is a connected component of near-white pixels that touch a dark outline, 6-70 px tall (720p scale) and
    at most 70 px wide; >= BURNED_TEXT_MIN_GLYPHS glyphs of similar height on one line (and >= BURNED_TEXT_MIN_SPAN
    of the frame wide) make a row. Pure and cheap (no OCR dependency; the text is not read).
    """
    if bgr is None or bgr.ndim < 2:
        return []
    h, w = bgr.shape[:2]
    if h < 120 or w < 160:
        return []
    y0 = int(h * 2 / 3)
    gray = bgr[y0:] if bgr.ndim == 2 else cv2.cvtColor(bgr[y0:], cv2.COLOR_BGR2GRAY)
    sc = h / 720.0
    bright = (gray >= BURNED_TEXT_BRIGHT).astype(np.uint8)
    dark = cv2.dilate((gray <= BURNED_TEXT_DARK).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    n, _lab, st, _cen = cv2.connectedComponentsWithStats(bright & dark, connectivity=8)
    glyphs = []
    for i in range(1, n):
        x, y, cw, ch, area = (int(v) for v in st[i])
        if 6 * sc <= ch <= 70 * sc and 1 <= cw <= 70 * sc and area >= 4 * sc * sc:
            glyphs.append((x, y, cw, ch))
    if len(glyphs) < BURNED_TEXT_MIN_GLYPHS or len(glyphs) > BURNED_TEXT_MAX_GLYPHS:
        return []
    glyphs.sort(key=lambda g: g[1] + g[3] / 2.0)
    rows: List[Tuple[float, int, int, int]] = []
    used = [False] * len(glyphs)
    for i, gi in enumerate(glyphs):
        if used[i]:
            continue
        cy = gi[1] + gi[3] / 2.0
        grp = [j for j, gj in enumerate(glyphs)
               if not used[j] and abs(gj[1] + gj[3] / 2.0 - cy) <= 0.6 * max(gi[3], gj[3])]
        if len(grp) < BURNED_TEXT_MIN_GLYPHS:
            continue
        mh = float(np.median([glyphs[j][3] for j in grp]))
        ok = [j for j in grp if 0.5 * mh <= glyphs[j][3] <= 1.6 * mh]
        x0 = min(glyphs[j][0] for j in ok) if ok else 0
        x1 = max(glyphs[j][0] + glyphs[j][2] for j in ok) if ok else 0
        if (len(ok) >= BURNED_TEXT_MIN_GLYPHS and (x1 - x0) >= BURNED_TEXT_MIN_SPAN * w
                and abs((x0 + x1) / 2.0 - w / 2.0) <= BURNED_TEXT_CENTER_TOL * w):
            rows.append((round(y0 + cy, 1), x0, x1, len(ok)))
            for j in grp:
                used[j] = True
    return rows


def burned_text_verdict(rows_per_frame: List[List[Tuple[float, int, int, int]]], sample_fps: float,
                        frame_h: int = 720, frame_w: int = 1280) -> Dict[str, Any]:
    """Burned-in text when one caption row (same band, +-1.5% height / +-3% width) shows in enough sampled frames to
    last BURNED_TEXT_MIN_S. ``rows_per_frame`` = ``detect_caption_rows`` per sampled frame (frame order)."""
    need = max(2, int(math.ceil(BURNED_TEXT_MIN_S * float(sample_fps) - 1e-9)))
    flat = [(fi, r) for fi, rows in enumerate(rows_per_frame) for r in rows]
    best_n, best_frames, best_row = 0, [], None
    for _fi, r in flat:
        frames = sorted({fj for fj, r2 in flat
                         if abs(r2[0] - r[0]) <= 0.015 * frame_h and abs(r2[1] - r[1]) <= 0.03 * frame_w})
        if len(frames) > best_n:
            best_n, best_frames, best_row = len(frames), frames, r
    out: Dict[str, Any] = {"detected": best_n >= need, "persist_frames": best_n, "need_frames": need,
                           "sampled": len(rows_per_frame)}
    if best_row is not None and best_n >= need:
        out.update(first_s=round(best_frames[0] / float(sample_fps), 2), last_s=round(best_frames[-1] / float(sample_fps), 2),
                   y_px=float(best_row[0]), x0=int(best_row[1]), x1=int(best_row[2]), glyphs=int(best_row[3]))
    return out


_SCREEN_SIDE_RE = re.compile(r"\bscreen[\s_-]*(left|right)\b", re.IGNORECASE)


def screen_side(text: Any) -> Optional[str]:
    """Screen side ("left" / "right") named by the project's own `axis_gaze` vocabulary ("looking screen-right").

    Not a free-text classifier: only the fixed `screen-left` / `screen-right` token counts. Wording that only moves
    the eyes (down, at the crowd, at a prop) names no side and returns None.
    """
    m = _SCREEN_SIDE_RE.search(str(text or ""))
    return m.group(1).lower() if m else None


def shot_screen_side(shot: Dict[str, Any]) -> Optional[str]:
    """Screen side locked for the shot's primary character: explicit side field, then `axis_gaze`, then `gaze`."""
    explicit = str(shot.get("screen_side") or "").strip().lower()
    if explicit in ("left", "right"):
        return explicit
    return screen_side(shot.get("axis_gaze")) or screen_side(shot.get("gaze"))


class FilmQCEngine:
    """Bộ máy kiểm định chất lượng điện ảnh toàn diện (Preflight & Postflight 5-Gate)."""

    # Included in the opt-in QC shot/cache key; the legacy engine identity stays byte-identical when OFF.
    GAP_G7_VERSION = "gap-g7/1"

    _whisper_model = None
    _whisper_device: Optional[str] = None
    _whisper_lock = threading.Lock()
    _whisper_transcribe_lock = threading.Lock()

    _CACHE_LOCK = threading.RLock()
    _MAX_CACHE_ENTRIES = 2048
    _MAX_VIDEO_FEATURE_CACHE = 128
    _PROBE_CACHE: Dict[Tuple[str, int, int, int], Dict[str, Any]] = {}
    _REF_VISUAL_CACHE: Dict[Tuple[str, int, int], Tuple[np.ndarray, np.ndarray]] = {}
    _PCM16K_CACHE: Dict[Tuple[str, int, int], np.ndarray] = {}
    _DECODE_CACHE: Dict[Tuple[str, int, int], Tuple[bool, str]] = {}
    _SPATIAL_GRID_CACHE: Dict[Tuple[str, int, int, int], Tuple[List[List[np.ndarray]], List[float], float, float]] = {}
    _MOTION_CACHE: Dict[Tuple[str, int, int, int, bool, int], Dict[str, Any]] = {}
    _FLOW_CACHE: Dict[Tuple[str, int, int, float, int], Dict[str, Any]] = {}
    _HARD_CUTS_CACHE: Dict[Tuple[str, int, int, float, float, int], Dict[str, Any]] = {}
    _FREEZE_SPANS_CACHE: Dict[Tuple[str, int, int, float, int], List[Dict[str, float]]] = {}
    _CACHE_STATS: Dict[str, int] = {
        "probe_hits": 0,
        "probe_misses": 0,
        "ref_visual_hits": 0,
        "ref_visual_misses": 0,
        "pcm16k_hits": 0,
        "pcm16k_misses": 0,
        "decode_hits": 0,
        "decode_misses": 0,
        "spatial_grid_hits": 0,
        "spatial_grid_misses": 0,
        "motion_hits": 0,
        "motion_misses": 0,
        "flow_hits": 0,
        "flow_misses": 0,
        "hard_cuts_hits": 0,
        "hard_cuts_misses": 0,
        "freeze_spans_hits": 0,
        "freeze_spans_misses": 0,
    }
    _HAAR_LOCK = threading.Lock()
    _HAAR_CASCADE: Any = None
    _HAAR_PATH: Optional[str] = None

    @classmethod
    def clear_caches(cls) -> None:
        """Clear in-memory QC probe/visual/PCM/decode/video-feature/face embedding caches."""
        with cls._CACHE_LOCK:
            cls._PROBE_CACHE.clear()
            cls._REF_VISUAL_CACHE.clear()
            cls._PCM16K_CACHE.clear()
            cls._DECODE_CACHE.clear()
            cls._SPATIAL_GRID_CACHE.clear()
            cls._MOTION_CACHE.clear()
            cls._FLOW_CACHE.clear()
            cls._HARD_CUTS_CACHE.clear()
            cls._FREEZE_SPANS_CACHE.clear()
            for k in cls._CACHE_STATS:
                cls._CACHE_STATS[k] = 0
        try:
            from studio_face import face_identity as _fid
            _fid.clear_caches()
        except Exception:
            pass

    @classmethod
    def cache_stats(cls) -> Dict[str, Any]:
        """Return cache hit/miss counters across probe, visual ref, PCM16k, decode, video features, and face embeddings."""
        with cls._CACHE_LOCK:
            out: Dict[str, Any] = {
                **cls._CACHE_STATS,
                "probe_cached": len(cls._PROBE_CACHE),
                "ref_visual_cached": len(cls._REF_VISUAL_CACHE),
                "pcm16k_cached": len(cls._PCM16K_CACHE),
                "decode_cached": len(cls._DECODE_CACHE),
                "spatial_grid_cached": len(cls._SPATIAL_GRID_CACHE),
                "motion_cached": len(cls._MOTION_CACHE),
                "flow_cached": len(cls._FLOW_CACHE),
                "hard_cuts_cached": len(cls._HARD_CUTS_CACHE),
                "freeze_spans_cached": len(cls._FREEZE_SPANS_CACHE),
            }
        try:
            from studio_face import face_identity as _fid
            out["face_identity"] = _fid.cache_stats()
        except Exception:
            out["face_identity"] = {}
        return out

    @staticmethod
    def _stat_cache_key(path: Path) -> Optional[Tuple[str, int, int]]:
        try:
            resolved = os.path.normcase(str(path.resolve()))
            st = path.stat()
            return resolved, int(st.st_mtime_ns), int(st.st_size)
        except OSError:
            return None

    @staticmethod
    def get_reference_face_embeddings(paths: Dict[str, List[str]]) -> Dict[str, List[List[float]]]:
        """Lazy-load studio face embedder and return cached embeddings keyed by ``(path, mtime_ns, size)``."""
        from studio_face import face_identity as _fid
        return _fid.reference_embeddings_from_paths(paths)

    @staticmethod
    def get_cached_keyframe_faces(image_path: Path) -> Optional[List[Dict[str, Any]]]:
        """Lazy-load studio face detector/embedder and return cached faces for a keyframe PNG."""
        from studio_face import face_identity as _fid
        return _fid.cached_image_faces(image_path, allow_none=True)

    # `MUSE_ASR_DEVICE`: auto (default: CUDA when ctranslate2 sees a device, else CPU), cuda, or cpu.
    ASR_DEVICE_ENV = "MUSE_ASR_DEVICE"
    # Extra folders holding cuBLAS 12 / cuDNN 9 DLLs (os.pathsep-separated). The `nvidia-cublas-cu12` and
    # `nvidia-cudnn-cu12` wheels, when installed, are found without it.
    CUDA_DLL_DIRS_ENV = "MUSE_CUDA_DLL_DIRS"

    @classmethod
    def _register_cuda_dll_dirs(cls) -> List[str]:
        """Make the CUDA runtime DLLs loadable by ctranslate2 on Windows; returns the folders added."""
        dirs = [d for d in (os.environ.get(cls.CUDA_DLL_DIRS_ENV) or "").split(os.pathsep) if d.strip()]
        try:
            import nvidia  # namespace package of the nvidia-*-cu12 wheels
            for root in list(getattr(nvidia, "__path__", [])):
                for sub in ("cublas", "cudnn", "cuda_runtime"):
                    dirs.append(os.path.join(root, sub, "bin"))
        except Exception:
            pass
        added: List[str] = []
        for d in dirs:
            if not os.path.isdir(d):
                continue
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(d)
                except OSError:
                    pass
            # ctranslate2 loads cuBLAS lazily by name, which searches PATH rather than the add_dll_directory list.
            if d not in os.environ.get("PATH", "").split(os.pathsep):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            added.append(d)
        return added

    @staticmethod
    def _cuda_libs_loadable() -> bool:
        """cuBLAS 12 and cuDNN 9, which ctranslate2's CUDA path loads lazily, can be loaded in this process."""
        import ctypes
        names = (["cublas64_12.dll", "cudnn64_9.dll"] if os.name == "nt" else ["libcublas.so.12", "libcudnn.so.9"])
        loader = getattr(ctypes, "WinDLL", ctypes.CDLL)
        for name in names:
            try:
                loader(name)
            except OSError:
                return False
        return True

    @classmethod
    def _whisper_device_candidates(cls) -> List[Tuple[str, str]]:
        pref = (os.environ.get(cls.ASR_DEVICE_ENV) or "auto").strip().lower()
        cpu = [("cpu", "int8")]
        if pref == "cpu":
            return cpu
        n_cuda = 0
        try:
            import ctranslate2
            n_cuda = int(ctranslate2.get_cuda_device_count())
        except Exception:
            n_cuda = 0
        if n_cuda <= 0 and pref != "cuda":
            return cpu
        cls._register_cuda_dll_dirs()
        if pref != "cuda" and not cls._cuda_libs_loadable():
            # Without cuBLAS 12 / cuDNN 9 the first CUDA transcribe can hang instead of raising: never try it.
            return cpu
        # One CUDA attempt only: a failed CUDA context is not worth a second compute type before the CPU fallback.
        return [("cuda", "float16")] + cpu

    @classmethod
    def get_whisper_model(cls, model_size: str = "base.en"):
        """Thread-safe Faster-Whisper singleton: GPU first when available, verified by a warm-up, else CPU int8."""
        try:
            from studio_face.cpu_governor import apply_worker_governor
            gov = apply_worker_governor(set_cv2=True)
            cpu_threads = int(gov.get("threads") or 2)
        except Exception:
            cpu_threads = 2
        if cls._whisper_model is None:
            with cls._whisper_lock:
                if cls._whisper_model is None:
                    errors: List[str] = []
                    for device, compute_type in cls._whisper_device_candidates():
                        try:
                            from faster_whisper import WhisperModel
                            kw: Dict[str, Any] = {"device": device, "compute_type": compute_type}
                            if device == "cpu":
                                try:
                                    import inspect
                                    _sig = inspect.signature(WhisperModel.__init__)
                                    if "cpu_threads" in _sig.parameters or any(
                                        _p.kind == inspect.Parameter.VAR_KEYWORD for _p in _sig.parameters.values()
                                    ):
                                        kw["cpu_threads"] = cpu_threads
                                except Exception:
                                    pass
                            model = WhisperModel(model_size, **kw)
                            if device != "cpu":
                                # A CUDA model can load and still fail on the first transcribe (missing cuBLAS/cuDNN).
                                list(model.transcribe(np.zeros(16000, dtype=np.float32), language="en")[0])
                            cls._whisper_model = model
                            cls._whisper_device = f"{device}:{compute_type}"
                            break
                        except Exception as e:
                            errors.append(f"{device}/{compute_type}: {e}")
                    if cls._whisper_model is None:
                        print(f"[!] Warning: Cannot initialize Faster-Whisper model: {'; '.join(errors)}")
                        cls._whisper_model = False
                        cls._whisper_device = None
                    elif errors:
                        print(f"[!] ASR fell back to {cls._whisper_device}: {'; '.join(errors)}")
        return cls._whisper_model if cls._whisper_model is not False else None

    @classmethod
    def whisper_device(cls) -> Optional[str]:
        """Device the loaded ASR model runs on (`cuda:float16`, `cpu:int8`, ...); None before load or when unavailable."""
        return cls._whisper_device

    # ----------------- 1. TIỀN KIỂM (PREFLIGHT QA) -----------------
    @staticmethod
    def validate_shot_preflight(shot: Dict[str, Any], prev_shot: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
        """Kiểm định trước khi gen cho từng shot: prompt 5-Aspect, ảnh đầu, trục & an toàn bàn tay."""
        errors: List[str] = []
        if is_legacy_generated_cutaway(shot):
            errors.append("LEGACY_STAGING_CUTAWAY: Recompile the project to resolve the source beat before rendering.")
        prompt = shot.get("prompt") or shot.get("compiled_prompt") or ""

        if not prompt or len(prompt.strip()) < 30:
            errors.append("PROMPT_TOO_SHORT: Prompt mô tả cảnh quá ngắn hoặc để trống.")

        p_lower = prompt.lower()
        if "16:9" not in p_lower and "aspect ratio" not in p_lower:
            errors.append("MISSING_ASPECT_RATIO: Prompt thiếu khai báo tỉ lệ 16:9 bắt buộc.")

        icm_pre = shot.get("intentional_camera_motion")
        allow_cam_pre = (shot.get("allow_camera_motion") is True) or (isinstance(icm_pre, dict) and icm_pre.get("native_3d") is True)
        if not allow_cam_pre:
            if "locked-off" not in p_lower and "static" not in p_lower and "tripod" not in p_lower:
                errors.append("UNLOCKED_CAMERA: Thiếu quy tắc khóa máy tĩnh 'locked-off static tripod'.")

        # Kiểm tra ảnh tham chiếu đầu vào + độ sạch chữ
        refs = list(shot.get("reference_images") or [])
        ff_path = shot.get("first_frame_path")
        if ff_path and str(ff_path) not in [str(r) for r in refs]:
            refs.insert(0, str(ff_path))

        if refs:
            try:
                from .keyframe_composer import KeyframeComposer
            except ImportError:
                from core.keyframe_composer import KeyframeComposer
        for r in refs:
            if not r:
                continue
            p_r = Path(r)
            if not p_r.exists():
                errors.append(f"MISSING_REF_FILE: File ảnh tham chiếu không tồn tại: {r}")
            elif p_r.stat().st_size < 1024:
                errors.append(f"CORRUPTED_REF_FILE: File ảnh tham chiếu rỗng hoặc hỏng: {r}")
            else:
                ok_img, img_errs, _ = KeyframeComposer.verify_keyframe_image(p_r)
                if not ok_img:
                    errors.extend([f"KEYFRAME_DEFECT ({p_r.name}): {ie}" for ie in img_errs])

        # Kiểm tra thứ tự & trục 180° với cảnh kề trước
        if prev_shot:
            curr_order = shot.get("order", 1)
            prev_order = prev_shot.get("order", 1)
            if curr_order != prev_order + 1:
                errors.append(f"NON_CONSECUTIVE_ORDER: Thứ tự cảnh không liên tục ({prev_order} -> {curr_order}).")

            # Axis lock: compare the screen SIDE, never the free-text per-beat gaze wording.
            side, prev_side = shot_screen_side(shot), shot_screen_side(prev_shot)
            if (
                shot.get("chapter_id") == prev_shot.get("chapter_id")
                and shot.get("location") == prev_shot.get("location")
                and shot.get("primary_character_id")
                and shot.get("primary_character_id") == prev_shot.get("primary_character_id")
                and side
                and prev_side
                and side != prev_side
                and str(shot.get("continuity_role") or "") not in ("character_entrance", "character_exit")
                and str(prev_shot.get("continuity_role") or "") not in ("character_entrance", "character_exit")
            ):
                errors.append(
                    f"AXIS_JUMP_180: Nhân vật {shot.get('primary_character_id')} đổi phía màn hình giữa 2 shot liên tiếp (screen-{prev_side} -> screen-{side})."
                )

        # Kiểm tra mâu thuẫn thoại vs im lặng
        is_offscreen_vo_pre = is_native_offscreen_vo(shot)
        _, clip_text = clip_speech(shot)
        has_dialogue = bool(clip_text)
        if has_dialogue and (not is_offscreen_vo_pre) and any(
            c in p_lower for c in ("lips stay closed", "nobody speaks", "lips remain completely closed")
        ):
            errors.append("DIALOGUE_SILENT_CONTRADICTION: Shot có lời thoại nhưng prompt lại khóa ngậm miệng.")
        if not has_dialogue and "says in english" in p_lower:
            errors.append("INVENTED_SPEECH: Shot không có thoại nhưng prompt lại ra lệnh nói.")

        # Khóa an toàn giải phẫu bàn tay (bỏ qua nếu tay được khóa rõ là nằm ngoài khung hình)
        hands_hidden = ("out of frame" in p_lower) or ("below frame" in p_lower) or ("hands stay hidden" in p_lower)
        hand_keywords = ["hand", "finger", "phone", "badge", "hold", "touch", "pocket", "grip", "clipboard", "tablet", "throttle"]
        if any(w in p_lower for w in hand_keywords):
            hazardous_actions = ["tap screen", "type on", "flick finger", "intertwined fingers"]
            if any(h in p_lower for h in hazardous_actions):
                errors.append(
                    "HAZARDOUS_FINGER_ACTION: Prompt yêu cầu chuyển động ngón tay tinh vi (tap screen/type), cần chuyển sang tư thế cầm chắc chắn (firm grip)."
                )
            if not hands_hidden and "five finger" not in p_lower and "five distinct finger" not in p_lower and "hand anatomy" not in p_lower:
                errors.append(
                    "MISSING_HAND_ANATOMY_GUARD: Cảnh có tương tác bàn tay/đồ vật nhưng thiếu câu khóa giải phẫu 'five distinct fingers each, no extra fingers, no fused digits'."
                )

        return len(errors) == 0, errors

    @classmethod
    def validate_manifest_preflight(
        cls,
        manifest: Dict[str, Any],
        bible: Optional[Dict[str, Any]] = None,
        *,
        beats: Optional[List[Dict[str, Any]]] = None,
        approval_receipts: Optional[Dict[str, Dict[str, Any]]] = None,
        review_receipts: Optional[List[Dict[str, Any]]] = None,
        project_dir: Optional[Path | str] = None,
    ) -> Tuple[bool, List[Dict[str, Any]]]:
        """Tiền kiểm toàn bộ `shots_manifest` (từng shot + trục 180° toàn cảnh).

        The axis is the character's locked screen side: the bible's `axis_gaze` when `bible` is given, else the first
        side the character shows in the chapter. Per-beat `gaze` wording that names no side never raises an axis error.
        gap_g2_v1: that first-seen lock is held per scene strand (`shot.blocking.scene`). A shot that carries none is
        judged against the chapter: it may use the side of any strand the character already holds there (it belongs to
        one of them) and is flagged only when it matches none; with no strand yet it keeps the chapter lock.
        """
        from .blocking import gap_g2_enabled

        by_strand = gap_g2_enabled(bible)
        findings: List[Dict[str, Any]] = []
        shots = manifest.get("shots", [])
        prev_shot = None
        seen_side_by_scene_char: Dict[Tuple[str, str], str] = {}
        bible_side: Dict[str, str] = {}
        for c in (bible or {}).get("characters") or []:
            if isinstance(c, dict) and c.get("id") and screen_side(c.get("axis_gaze")):
                bible_side[str(c["id"])] = screen_side(c.get("axis_gaze"))  # type: ignore[assignment]

        strand_sides: Dict[Tuple[str, str], set] = {}   # gap_g2_v1: (chapter, character) -> sides its strands lock

        from muse_studio.core import sequence_continuity as _seq_ax
        from muse_studio.core.preprod_axis import scene_axis_enabled
        seq_axis_on = _seq_ax.enabled(bible) and scene_axis_enabled(bible)

        for shot in shots:
            sid = shot.get("shot_id") or shot.get("id") or "?"
            ok, errs = cls.validate_shot_preflight(shot, prev_shot=prev_shot)
            for e in errs:
                findings.append({"shot_id": sid, "severity": "HARD", "error": e})

            ch = chapter = shot.get("chapter_id") or "CH01"
            blk = shot.get("blocking")
            cid = shot.get("primary_character_id")
            scoped = bool(by_strand and isinstance(blk, dict) and blk.get("scene"))
            if scoped:
                ch = str(blk["scene"])   # the strand key SC / SC@strand: intercut strands do not share an axis
            elif seq_axis_on and isinstance(blk, dict) and blk.get("scene"):
                ch = str(blk["scene"])
            side = shot_screen_side(shot)
            is_threshold_turn = str(shot.get("continuity_role") or "") in (
                "character_entrance",
                "character_exit",
                "occupant_turn_reaction",
            )
            if cid and side and not is_threshold_turn:
                key = (ch, cid)
                scene_mark_gaze: Optional[str] = None
                if seq_axis_on and isinstance(blk, dict) and isinstance(blk.get("marks"), dict):
                    m_info = blk["marks"].get(str(cid))
                    m_side = str((m_info or {}).get("side") or "").lower().replace("screen-", "") if isinstance(m_info, dict) else ""
                    if m_side in ("left", "right"):
                        scene_mark_gaze = "right" if m_side == "left" else "left"
                locked = scene_mark_gaze or bible_side.get(str(cid)) or seen_side_by_scene_char.get(key)
                known = strand_sides.get((chapter, cid), set()) if by_strand and not scoped else set()
                if known and not bible_side.get(str(cid)):
                    if side in known:
                        locked = side   # a shot with no strand that matches one of the character's strands
                    elif not locked:
                        locked = sorted(known)[0]
                if locked and locked != side:
                    findings.append({
                        "shot_id": sid,
                        "severity": "HARD",
                        "error": f"SCENE_AXIS_VIOLATION: {cid} trong {ch} đổi phía màn hình (screen-{locked} -> screen-{side})."
                    })
                else:
                    if scoped:
                        strand_sides.setdefault((chapter, cid), set()).add(side)
                    if not (known and side in known):
                        seen_side_by_scene_char[key] = side

            findings.extend(cls._pair_facing_findings(sid, shot, bible))
            prev_shot = shot

        from muse_studio.core import cinema_grammar_v3 as _cg3_qc
        from muse_studio.core import cinema_staging_v2 as _cs2_qc
        from muse_studio.core import sequence_continuity as _seq_qc

        if _cs2_qc.enabled(bible):
            for cf in _cs2_qc.audit_cinema_staging_v2(shots, bible):
                findings.append(
                    {
                        "shot_id": cf.get("shot_id") or "?",
                        "severity": cf.get("severity") or "HARD",
                        "error": f"{cf.get('code')}: {cf.get('detail')}",
                    }
                )
        elif _seq_qc.enabled(bible):
            for sf in _seq_qc.audit_sequence_continuity(shots, bible):
                findings.append(
                    {
                        "shot_id": sf.get("shot_id") or "?",
                        "severity": sf.get("severity") or "HARD",
                        "error": f"{sf.get('code')}: {sf.get('detail')}",
                    }
                )
        if _cg3_qc.enabled(bible) and not _cs2_qc.enabled(bible):
            for gf in _cg3_qc.audit_cinema_grammar_v3(shots, bible):
                findings.append(
                    {
                        "shot_id": gf.get("shot_id") or "?",
                        "severity": gf.get("severity") or "HARD",
                        "error": f"{gf.get('code')}: {gf.get('detail')}",
                    }
                )

        from muse_studio.core import machine_causality as _mc_qc

        for mf_c in _mc_qc.audit_machine_causality(shots, bible):
            findings.append(
                {
                    "shot_id": mf_c.get("shot_id") or "?",
                    "severity": mf_c.get("severity") or "HARD",
                    "error": f"{mf_c.get('code')}: {mf_c.get('detail')}",
                }
            )

        if beats is not None or approval_receipts is not None:
            sync_r = _mc_qc.verify_artifact_sync(
                beats=beats or [],
                manifest_shots=shots,
                approval_receipts=approval_receipts,
            )
            for sf in sync_r.get("findings") or []:
                findings.append(
                    {
                        "shot_id": sf.get("shot_id") or "?",
                        "severity": sf.get("severity") or "HARD",
                        "error": f"{sf.get('code')}: {sf.get('detail')}",
                    }
                )

        if review_receipts is not None:
            s_by_id = {str(s.get("shot_id")): s for s in shots if isinstance(s, dict) and s.get("shot_id")}
            rec_r = _mc_qc.validate_review_receipts(review_receipts, shots_by_id=s_by_id)
            for rf in rec_r.get("findings") or []:
                findings.append(
                    {
                        "shot_id": rf.get("shot_id") or "?",
                        "severity": rf.get("severity") or "HARD",
                        "error": f"{rf.get('code')}: {rf.get('detail')}",
                    }
                )

        from muse_studio.core import director_treatment as _dt_qc
        from muse_studio.core import model_first_contracts as _mfc_qc

        eff_proj_dir = project_dir if project_dir is not None else manifest.get("project_dir")
        for dtf in _dt_qc.audit_manifest_and_treatment(shots, bible, project_dir=eff_proj_dir):
            findings.append(
                {
                    "shot_id": dtf.get("shot_id") or "?",
                    "severity": dtf.get("severity") or "WARN",
                    "error": f"{dtf.get('code')}: {dtf.get('detail')}",
                }
            )
        for mfcf in _mfc_qc.audit_manifest_contracts(manifest, bible, project_dir=eff_proj_dir):
            findings.append(
                {
                    "shot_id": mfcf.get("shot_id") or "?",
                    "severity": mfcf.get("severity") or "HARD",
                    "error": f"{mfcf.get('code')}: {mfcf.get('detail')}",
                }
            )

        hard_findings = [f for f in findings if str(f.get("severity") or "HARD").upper() != "WARN"]
        return len(hard_findings) == 0, findings

    @staticmethod
    def _pair_facing_findings(sid: Any, shot: Dict[str, Any], bible: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """HARD PAIR_FACES_AWAY when the two-shot keyframe would place the pair facing away from each other (L58).

        Uses the same placement as the keyframe composer: each character stands on the side its `axis_gaze` implies.
        It still fails when both gazes point the same way, because no placement makes that pair face each other."""
        present = shot.get("characters_present") or []
        stage = shot.get("staging") or {}
        blk_pf = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else {}
        if (not bible or not shot.get("is_multi_person") or len(present) < 2
                or shot.get("cutaway_type") == "prop_insert" or stage.get("kind") == "state_insert"
                or blk_pf.get("same_bank_cluster") is True
                or str(shot.get("continuity_role") or "") in ("same_bank_cluster", "character_exit", "character_entrance")):
            return []
        from muse_studio.core.blocking import enabled as blocking_enabled
        from muse_studio.core.preprod_axis import (
            pair_faces_away, pair_placement, scene_axis_enabled, scene_pair_faces_away,
        )

        # Order-invariant 3-person wide group check: by Pigeonhole Principle, 2 of 3 characters in {left, right}
        # always share one bank; as long as both left and right banks are occupied in-frame, the group faces across.
        in_f_pf = [str(c) for c in (blk_pf.get("in_frame") or present) if c]
        if blocking_enabled(bible) and blk_pf.get("tier") == "wide" and len(in_f_pf) >= 3:
            marks_w = blk_pf.get("marks") if isinstance(blk_pf.get("marks"), dict) else {}
            sides_w = {
                str((marks_w.get(cid) or {}).get("side") or "").lower().replace("screen-", "")
                for cid in in_f_pf
                if isinstance(marks_w.get(cid), dict)
            } & {"left", "right"}
            if sides_w == {"left", "right"}:
                return []

        by_id = {str(c.get("id")): c for c in bible.get("characters") or [] if isinstance(c, dict)}
        a, b = by_id.get(str(present[0])), by_id.get(str(present[1]))
        if a is None or b is None:
            return []
        marks: Optional[Dict[str, Any]] = None
        if scene_axis_enabled(bible):  # world_rules.scene_axis_v1: the sides come from this shot's blocking marks
            blk = shot.get("blocking")
            # blocking_v1 off: saved marks are stale and the keyframe composer ignores them, so does this check
            if blocking_enabled(bible) and isinstance(blk, dict) and isinstance(blk.get("marks"), dict):
                marks = blk["marks"]
            left, right, away = scene_pair_faces_away(a, b, marks)
        else:
            left, right = pair_placement(a, b)
            away = pair_faces_away(left, right)
        if not away:
            return []
        if left is not a and left is not b:  # the marks decided (copies come back), so the marks are what to fix
            error = (
                f"PAIR_FACES_AWAY: {left.get('id')} and {right.get('id')} are both marked screen-"
                f"{str(marks[str(a.get('id'))].get('side')).lower().replace('screen-', '')} in this scene's blocking, "
                "so they cannot face each other; fix the marks in scene_blocking."
            )
        else:
            error = (
                f"PAIR_FACES_AWAY: {left.get('id')} (screen-left, {left.get('axis_gaze')}) and {right.get('id')} "
                f"(screen-right, {right.get('axis_gaze')}) face away from each other; fix axis_gaze in the bible."
            )
        return [{"shot_id": sid, "severity": "HARD", "error": error}]

    # ----------------- 2. HẬU KIỂM KỸ THUẬT & QUANG HỌC (GATE 1-4) -----------------
    @classmethod
    def probe_clip(cls, clip_path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Phân tích luồng video & audio qua ffprobe (cached in-memory by ``(resolved_path, mtime_ns, size)``)."""
        p = Path(clip_path)
        if not p.is_file() or p.stat().st_size == 0:
            return None, "File video không tồn tại hoặc có dung lượng 0 bytes."

        stat_k = cls._stat_cache_key(p)
        ck = (*stat_k, id(subprocess.run)) if stat_k is not None else None
        if ck is not None:
            with cls._CACHE_LOCK:
                hit = cls._PROBE_CACHE.get(ck)
                if hit is not None:
                    cls._CACHE_STATS["probe_hits"] += 1
                    return dict(hit), None

        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration,size,bit_rate",
            "-show_streams",
            "-print_format", "json",
            str(p)
        ]
        try:
            res = _run_qc_subprocess(cmd, capture_output=True, text=True, check=True)
            data = json.loads(res.stdout)
            v_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
            a_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
            if not v_stream:
                return None, "Không tìm thấy luồng video (Video stream missing)."

            info: Dict[str, Any] = {
                "size_bytes": p.stat().st_size,
                "duration": float(data.get("format", {}).get("duration", 0)),
                "codec": v_stream.get("codec_name"),
                "width": int(v_stream.get("width", 0)),
                "height": int(v_stream.get("height", 0)),
                "fps": v_stream.get("r_frame_rate", "24/1"),
                "has_audio": a_stream is not None,
            }
            if a_stream:
                info["audio_codec"] = a_stream.get("codec_name")
                info["audio_sample_rate"] = int(a_stream.get("sample_rate", 0))
                info["audio_channels"] = int(a_stream.get("channels", 1))
            if ck is not None:
                with cls._CACHE_LOCK:
                    cls._CACHE_STATS["probe_misses"] += 1
                    if ck not in cls._PROBE_CACHE and len(cls._PROBE_CACHE) >= cls._MAX_CACHE_ENTRIES:
                        try:
                            del cls._PROBE_CACHE[next(iter(cls._PROBE_CACHE))]
                        except StopIteration:
                            pass
                    cls._PROBE_CACHE[ck] = dict(info)
            return info, None
        except Exception as e:
            return None, f"Lỗi ffprobe: {e}"

    @classmethod
    def verify_full_decode(cls, clip_path: Path) -> Tuple[bool, str]:
        """Gate 1: Giải mã 100% luồng video qua FFmpeg (-threads 2 + stat-keyed cache tránh giải mã lặp clip không đổi)."""
        p = Path(clip_path)
        ck = cls._stat_cache_key(p)
        if ck is not None:
            with cls._CACHE_LOCK:
                hit = cls._DECODE_CACHE.get(ck)
                if hit is not None:
                    cls._CACHE_STATS["decode_hits"] += 1
                    return hit
        cmd = ["ffmpeg", "-v", "error", "-threads", "2", "-i", str(p), "-f", "null", "-"]
        res = _run_qc_subprocess(cmd, capture_output=True, text=True)
        if res.returncode == 0 and not res.stderr.strip():
            verdict = (True, "Giải mã luồng sạch sẽ, không có lỗi stream.")
        else:
            verdict = (False, f"Lỗi giải mã: {res.stderr.strip()}")
        if ck is not None:
            with cls._CACHE_LOCK:
                cls._CACHE_STATS["decode_misses"] += 1
                if ck not in cls._DECODE_CACHE and len(cls._DECODE_CACHE) >= cls._MAX_CACHE_ENTRIES:
                    try:
                        del cls._DECODE_CACHE[next(iter(cls._DECODE_CACHE))]
                    except StopIteration:
                        pass
                cls._DECODE_CACHE[ck] = verdict
        return verdict

    @staticmethod
    def analyze_temporal_motion_and_freeze(
        clip_path: Path,
        sample_fps: int = 4,
        has_dialogue: bool = False
    ) -> Dict[str, Any]:
        """Gate 2 & Gate 3 (Luma): Giải mã trực tiếp trên RAM ở 4fps đo chuyển động trượt, blackout, flicker & jump-cut."""
        st_key = FilmQCEngine._stat_cache_key(Path(clip_path))
        m_key = (*st_key, int(sample_fps), bool(has_dialogue), id(cv2.VideoCapture)) if st_key is not None else None
        if m_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                cached = FilmQCEngine._MOTION_CACHE.get(m_key)
                if cached is not None:
                    FilmQCEngine._CACHE_STATS["motion_hits"] += 1
                    return copy.deepcopy(cached)

        cap = cv2.VideoCapture(str(clip_path))
        if not cap.isOpened():
            return {
                "is_frozen": True,
                "partial_freeze_speech": False,
                "has_flicker": False,
                "avg_motion_energy": 0.0,
                "max_motion_energy": 0.0,
                "max_luma_jump": 0.0,
                "error": "Không thể mở video để phân tích chuyển động.",
            }

        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        if fps <= 0:
            fps = 24.0
        step = max(1, int(round(fps / float(max(1, sample_fps)))))

        diffs: List[float] = []
        luma_means: List[float] = []
        hand_roi_diffs: List[float] = []
        hist_corrs: List[float] = []
        caption_rows: List[List[Tuple[float, int, int, int]]] = []
        frame_hw = (720, 1280)
        black_frames = 0
        sampled_count = 0
        prev_gray = None
        prev_roi = None
        prev_hist = None
        frame_idx = 0

        try:
            while cap.grab():
                if frame_idx % step == 0:
                    ok, bgr = cap.retrieve()
                    if not ok or bgr is None:
                        frame_idx += 1
                        continue
                    sampled_count += 1
                    small_hsv = cv2.cvtColor(
                        cv2.resize(bgr, (320, 180), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2HSV,
                    )
                    hist = cv2.calcHist([small_hsv], [0, 1], None, [24, 24], [0, 180, 0, 256])
                    cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
                    if prev_hist is not None:
                        corr = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL))
                        hist_corrs.append(corr)
                    prev_hist = hist

                    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                    h, w = gray.shape[:2]
                    frame_hw = (h, w)
                    caption_rows.append(detect_caption_rows(bgr))
                    mean_y = float(cv2.mean(gray)[0])
                    luma_means.append(mean_y)
                    if mean_y < 5.0:
                        black_frames += 1

                    roi = gray[int(h * 0.45) : int(h * 0.95), int(w * 0.15) : int(w * 0.85)]

                    if prev_gray is not None:
                        diffs.append(float(cv2.mean(cv2.absdiff(gray, prev_gray))[0]))
                    if prev_roi is not None and roi.shape == prev_roi.shape and roi.size > 0:
                        hand_roi_diffs.append(float(cv2.mean(cv2.absdiff(roi, prev_roi))[0]))
                    prev_gray = gray
                    prev_roi = roi
                frame_idx += 1
        finally:
            cap.release()

        if sampled_count < 2:
            return {
                "is_frozen": True,
                "partial_freeze_speech": False,
                "has_flicker": False,
                "avg_motion_energy": 0.0,
                "max_motion_energy": 0.0,
                "max_luma_jump": 0.0,
                "error": "Quá ít khung hình để phân tích chuyển động.",
            }

        avg_energy = sum(diffs) / len(diffs) if diffs else 0.0
        max_energy = max(diffs) if diffs else 0.0
        luma_jumps = [abs(luma_means[i] - luma_means[i - 1]) for i in range(1, len(luma_means))]
        max_luma_jump = max(luma_jumps) if luma_jumps else 0.0

        early_idx = int(1.25 * sample_fps)
        early_corrs = hist_corrs[:early_idx]
        stable_corrs = hist_corrs[early_idx:] if len(hist_corrs) > early_idx else hist_corrs
        min_early_corr = min(early_corrs) if early_corrs else 1.0
        min_stable_corr = min(stable_corrs) if stable_corrs else min_early_corr
        early_transition_cut_s = 1.25 if (min_early_corr < 0.72 and min_stable_corr >= 0.55) else None

        # Cut-on-motion: detect initial static I2V keyframe inertia [0.0s .. 0.40s] before organic movement starts
        motion_onset_s = 0.0
        if diffs and avg_energy >= 0.40:
            onset_thresh = max(0.45, min(1.20, avg_energy * 0.35))
            max_onset_i = min(len(diffs), max(1, int(round(0.40 * sample_fps))))
            if diffs[0] < onset_thresh:
                motion_onset_s = round(max_onset_i / float(sample_fps), 2)
                for k_on in range(max_onset_i):
                    if diffs[k_on] >= onset_thresh:
                        motion_onset_s = round(k_on / float(sample_fps), 2)
                        break

        # Kiểm tra đơ trong cửa sổ thoại (0.5s -> 4.5s) nếu clip có thoại
        partial_freeze = False
        if has_dialogue and len(diffs) >= int(4.5 * sample_fps):
            start_i = int(0.5 * sample_fps)
            end_i = min(len(diffs), int(4.5 * sample_fps))
            speech_window = diffs[start_i:end_i]
            if speech_window and (sum(speech_window) / len(speech_window)) < 0.22:
                partial_freeze = True

        # Phát hiện biến động đột biến vùng tay ở nửa sau clip (giật tay / biến dạng cục bộ)
        hand_spike_time_s = None
        if len(hand_roi_diffs) >= 8:
            med_roi = float(np.median(hand_roi_diffs))
            for idx_r, val_r in enumerate(hand_roi_diffs):
                t_sec = (idx_r + 1) / float(sample_fps)
                if t_sec >= 3.5 and val_r > max(14.0, med_roi * 4.5):
                    hand_spike_time_s = round(t_sec, 2)
                    break

        # Exposure (lesson L68): limited-range mean Y over the clip without its fade-in/out edges (0.5 s each side).
        edge = int(round(0.5 * sample_fps))
        core_means = luma_means[edge:len(luma_means) - edge] if len(luma_means) > 2 * edge + 2 else luma_means
        mean_y_limited = round(exposure_mod.full_to_limited(sum(core_means) / len(core_means)), 1) if core_means else None

        res_motion = {
            "total_frames_sampled": sampled_count,
            "sample_fps": sample_fps,
            "mean_y_limited": mean_y_limited,
            "burned_text": burned_text_verdict(caption_rows, sample_fps, frame_hw[0], frame_hw[1]),
            "avg_motion_energy": round(avg_energy, 3),
            "max_motion_energy": round(max_energy, 3),
            "max_luma_jump": round(max_luma_jump, 2),
            "min_hist_corr": round(min_stable_corr, 3),
            "min_early_hist_corr": round(min_early_corr, 3),
            "early_transition_cut_s": early_transition_cut_s,
            "motion_onset_s": motion_onset_s,
            "is_frozen": avg_energy < 0.4,
            "partial_freeze_speech": partial_freeze,
            "has_flicker": max_luma_jump > 60.0,
            "has_internal_cut": False,
            "has_black_out": black_frames > sampled_count * 0.3,
            "black_frames_count": black_frames,
            "hand_spike_time_s": hand_spike_time_s,
        }
        if m_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                FilmQCEngine._CACHE_STATS["motion_misses"] += 1
                if len(FilmQCEngine._MOTION_CACHE) >= FilmQCEngine._MAX_VIDEO_FEATURE_CACHE:
                    FilmQCEngine._MOTION_CACHE.pop(next(iter(FilmQCEngine._MOTION_CACHE)))
                FilmQCEngine._MOTION_CACHE[m_key] = copy.deepcopy(res_motion)
        return res_motion

    @staticmethod
    def _extract_spatial_grid(
        clip_path: Path, *, native: bool = False,
    ) -> Tuple[List[List[np.ndarray]], List[float], float, float]:
        """Cache 3x3 HSV grids independently for 4 fps screening and native cut verification."""
        st_key = FilmQCEngine._stat_cache_key(Path(clip_path))
        sg_key = (*st_key, id(cv2.VideoCapture), native) if st_key is not None else None
        if sg_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                cached = FilmQCEngine._SPATIAL_GRID_CACHE.get(sg_key)
                if cached is not None:
                    FilmQCEngine._CACHE_STATS["spatial_grid_hits"] += 1
                    return cached

        cap = cv2.VideoCapture(str(clip_path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        step = 1 if native else max(1, int(round(fps / 4.0)))
        sample_dt = step / float(fps)
        hs: List[List[np.ndarray]] = []
        ts: List[float] = []
        idx = 0
        try:
            while cap.grab():
                if idx % step == 0:
                    ok, frame = cap.retrieve()
                    if not ok or frame is None:
                        idx += 1
                        continue
                    small = cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2HSV)
                    cells: List[np.ndarray] = []
                    for ry in range(3):
                        for rx in range(3):
                            patch = small[ry * 30 : (ry + 1) * 30, rx * 53 : (rx + 1) * 53]
                            h = cv2.calcHist([patch], [0, 1], None, [12, 12], [0, 180, 0, 256])
                            cv2.normalize(h, h, 0, 1, cv2.NORM_MINMAX)
                            cells.append(h)
                    hs.append(cells)
                    ts.append(idx / fps if native else round(idx / fps, 2))
                idx += 1
        finally:
            cap.release()
        clip_dur_s = round(idx / float(fps), 3) if idx > 0 else 0.0
        out = (hs, ts, clip_dur_s, sample_dt)
        if sg_key is not None and len(hs) >= 2:
            with FilmQCEngine._CACHE_LOCK:
                FilmQCEngine._CACHE_STATS["spatial_grid_misses"] += 1
                if len(FilmQCEngine._SPATIAL_GRID_CACHE) >= FilmQCEngine._MAX_VIDEO_FEATURE_CACHE:
                    FilmQCEngine._SPATIAL_GRID_CACHE.pop(next(iter(FilmQCEngine._SPATIAL_GRID_CACHE)))
                FilmQCEngine._SPATIAL_GRID_CACHE[sg_key] = out
        return out

    @staticmethod
    def analyze_spatial_continuity(
        clip_path: Path,
        has_dialogue: bool,
        speech_start_s: Optional[float] = None,
        speech_end_s: Optional[float] = None,
        min_duration_s: float = 3.0,
        is_walking_shot: bool = False,
        allow_camera_motion: bool = False,
    ) -> Dict[str, Any]:
        """Kiểm tra tính liên tục bố cục không gian 3x3 HSV và tìm đoạn ổn định sạch (auto-settle trim)."""
        hs, ts, clip_dur_s, sample_dt = FilmQCEngine._extract_spatial_grid(clip_path)

        if len(hs) < 2:
            return {
                "has_internal_cut": False,
                "span_grid_corr": 1.0,
                "settled_in_s": None,
                "settled_out_s": None,
            }

        def _gcorr(i: int, j: int) -> float:
            return float(np.mean([cv2.compareHist(a, b, cv2.HISTCMP_CORREL) for a, b in zip(hs[i], hs[j])]))

        adj = [_gcorr(k, k + 1) for k in range(len(hs) - 1)]

        if has_dialogue:
            pre_speech_cut_s: Optional[float] = None
            speech_bound = (speech_start_s or 0.0) + 0.10
            for k, val in enumerate(adj):
                if val < 0.72 and ts[k + 1] <= speech_bound:
                    pre_speech_cut_s = round(ts[k + 1] + 0.15, 2)

            t_ref = max(1.25, (speech_start_s or 0.8) + 0.25, pre_speech_cut_s or 0.0)
            t_end = max(t_ref + 0.5, min(ts[-1] - 0.35, speech_end_s or (ts[-1] - 0.8)))
            t_mid = 0.5 * (t_ref + t_end)
            ir = min(range(len(ts)), key=lambda k: abs(ts[k] - t_ref))
            im = min(range(len(ts)), key=lambda k: abs(ts[k] - t_mid))
            ie = min(range(len(ts)), key=lambda k: abs(ts[k] - t_end))

            span_corr = min(_gcorr(ir, im), _gcorr(ir, ie))
            min_speech_adj = min(adj[ir:ie]) if ie > ir else 1.0
            if allow_camera_motion:
                # Khi cho phép dolly/pan mượt trong thoại, chỉ bắt lỗi cắt cảnh đột ngột giữa 2 mẫu kề nhau
                has_internal_cut = min_speech_adj < 0.58
            else:
                has_internal_cut = (span_corr < 0.48) or (min_speech_adj < 0.62)
            return {
                "has_internal_cut": has_internal_cut,
                "span_grid_corr": round(span_corr, 3),
                "min_speech_adj_corr": round(min_speech_adj, 3),
                "settled_in_s": pre_speech_cut_s,
                "settled_out_s": None,
            }

        dynamic_camera_ok = bool(is_walking_shot or allow_camera_motion)
        req_seg_s = max(min_duration_s, 4.5 if ts[-1] >= 7.5 else min_duration_s)
        cuts = [0] + [k + 1 for k, val in enumerate(adj) if val < 0.70] + [len(hs)]
        best_a, best_b, best_dur = 0, len(hs) - 1, -1.0
        for j in range(len(cuts) - 1):
            a = cuts[j]
            b = cuts[j + 1] - 1
            if b <= a:
                continue
            ref_b = max(a, b - 1)
            if not dynamic_camera_ok and _gcorr(a, ref_b) < 0.60:
                for k in range(a + 1, ref_b):
                    if _gcorr(k, ref_b) >= 0.65:
                        a = min(ref_b, k + 1)
                        break
            seg_dur = (ts[b] - ts[a]) + sample_dt
            if clip_dur_s > 0:
                seg_dur = min(clip_dur_s - ts[a], seg_dur)
            if seg_dur > best_dur:
                best_a, best_b, best_dur = a, b, seg_dur

        if best_dur < 0:
            best_a, best_b = 0, len(hs) - 1
            best_dur = min(clip_dur_s, (ts[best_b] - ts[best_a]) + sample_dt) if clip_dur_s > 0 else (ts[best_b] - ts[best_a]) + sample_dt

        end_corr = _gcorr(best_a, max(best_a, best_b - 1))
        # At 4 fps the outgoing span may include part of the following shot.
        # Native samples may shorten this span, never remove an existing cut.
        if best_b + 1 < len(hs) and req_seg_s <= best_dur <= req_seg_s + sample_dt:
            try:
                frames, times, _, dt = FilmQCEngine._extract_spatial_grid(clip_path, native=True)
                if len(frames) < 2 or times[-1] + dt < ts[best_b + 1] - 0.005:
                    return {"has_internal_cut": True, "error": "incomplete native cut verification"}
                for k in range(1, len(frames)):
                    if not ts[best_b] < times[k] <= ts[best_b + 1] + 0.005:
                        continue
                    corr = np.mean([cv2.compareHist(a, b, cv2.HISTCMP_CORREL)
                                    for a, b in zip(frames[k - 1], frames[k])])
                    if corr < 0.70:
                        best_dur = min(best_dur, times[k] - ts[best_a])
                        break
            except (OSError, ValueError, RuntimeError, cv2.error) as exc:
                return {"has_internal_cut": True, "error": f"native cut verification failed: {exc}"}
        has_internal_cut = (best_dur < req_seg_s) or (not dynamic_camera_ok and end_corr < 0.48)
        return {
            "has_internal_cut": has_internal_cut,
            "span_grid_corr": round(end_corr, 3),
            "clean_seg_duration_s": round(best_dur, 2),
            "settled_in_s": ts[best_a],
            "settled_out_s": ts[best_b],
        }

    @staticmethod
    def analyze_optical_flow(clip_path: Path, top_frac: float = 0.6) -> Dict[str, Any]:
        """Gate 3 (Optical Flow + PhaseCorrelate): Đo dịch chuyển phông nền tĩnh (2 góc trên) và biên độ đầu."""
        st_key = FilmQCEngine._stat_cache_key(Path(clip_path))
        fl_key = (*st_key, round(float(top_frac), 4), id(cv2.VideoCapture)) if st_key is not None else None
        if fl_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                cached = FilmQCEngine._FLOW_CACHE.get(fl_key)
                if cached is not None:
                    FilmQCEngine._CACHE_STATS["flow_hits"] += 1
                    return dict(cached)

        cap = cv2.VideoCapture(str(clip_path))
        ok, first = cap.read()
        if not ok or first is None:
            cap.release()
            return {"valid": False, "camera_drift_px": 0.0, "camera_zoom_pct": 0.0, "nod_range_pct": 0.0, "shake_range_pct": 0.0}

        h, w = first.shape[:2]
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        flow_step = max(1, int(round(fps / 8.0))) if fps >= 14.0 else 1
        g0 = cv2.cvtColor(first, cv2.COLOR_BGR2GRAY)
        scale_half = w >= 960
        flow_w = max(1, w // 2) if scale_half else w
        flow_h = max(1, h // 2) if scale_half else h
        min_dist = 4 if scale_half else 6
        lk_win = (13, 13) if scale_half else (19, 19)
        mag_thresh = 0.20 if scale_half else 0.35

        g0_flow = cv2.resize(g0, (flow_w, flow_h), interpolation=cv2.INTER_AREA) if scale_half else g0
        pts = cv2.goodFeaturesToTrack(g0_flow[: int(flow_h * top_frac)], 140, 0.01, min_dist)
        if pts is None or len(pts) < 8:
            cap.release()
            return {"valid": True, "camera_drift_px": 0.0, "camera_zoom_pct": 0.0, "nod_range_pct": 0.0, "shake_range_pct": 0.0, "frames": 1}

        border_mask = np.ones((flow_h, flow_w), dtype=np.uint8) * 255
        border_mask[int(flow_h * 0.20) :, int(flow_w * 0.24) : int(flow_w * 0.76)] = 0
        b_pts = cv2.goodFeaturesToTrack(g0_flow, 180, 0.008, max(5, min_dist), mask=border_mask)
        cum_zoom_scale = 1.0
        b_prev = g0_flow
        b_stride = 0

        cw = max(64, int(w * 0.22))
        ch = max(48, int(h * 0.22))
        corner_pairs: List[Tuple[np.ndarray, np.ndarray]] = [
            (g0[0:ch, 0:cw].copy(), g0[0:ch, w - cw : w].copy())
        ]

        cy = [0.0]
        cx = [0.0]
        prev = g0_flow
        p0 = pts
        f_idx = 1

        while cap.grab():
            if f_idx % flow_step != 0:
                f_idx += 1
                continue
            ok, frame = cap.retrieve()
            f_idx += 1
            if not ok or frame is None:
                continue
            g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            corner_pairs.append((g[0:ch, 0:cw].copy(), g[0:ch, w - cw : w].copy()))
            g_flow = cv2.resize(g, (flow_w, flow_h), interpolation=cv2.INTER_AREA) if scale_half else g
            b_stride += 1
            if b_pts is not None and len(b_pts) >= 12 and (b_stride % 3 == 0):
                bp1, bst, _ = cv2.calcOpticalFlowPyrLK(b_prev, g_flow, b_pts, None, winSize=(19, 19), maxLevel=3)
                if bp1 is not None and bst is not None and int((bst.ravel() == 1).sum()) >= 10:
                    bgood = bst.ravel() == 1
                    M_z, _ = cv2.estimateAffinePartial2D(
                        b_pts[bgood], bp1[bgood], method=cv2.RANSAC, ransacReprojThreshold=3.0
                    )
                    if M_z is not None:
                        s_step = float(np.hypot(M_z[0, 0], M_z[1, 0]))
                        if 0.85 <= s_step <= 1.20:
                            cum_zoom_scale *= s_step
                    b_pts = (
                        bp1[bgood].reshape(-1, 1, 2)
                        if int(bgood.sum()) >= 24
                        else cv2.goodFeaturesToTrack(g_flow, 180, 0.008, max(5, min_dist), mask=border_mask)
                    )
                else:
                    b_pts = cv2.goodFeaturesToTrack(g_flow, 180, 0.008, max(5, min_dist), mask=border_mask)
                b_prev = g_flow

            p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, g_flow, p0, None, winSize=lk_win, maxLevel=2)
            if p1 is None or st is None:
                break
            good = st.ravel() == 1
            if good.sum() < 8:
                p0 = cv2.goodFeaturesToTrack(g_flow[: int(flow_h * top_frac)], 140, 0.01, min_dist)
                prev = g_flow
                if p0 is None:
                    break
                cy.append(cy[-1])
                cx.append(cx[-1])
                continue

            d = (p1[good] - p0[good]).reshape(-1, 2)
            mag = np.hypot(d[:, 0], d[:, 1])
            mv = mag > mag_thresh
            if mv.sum() >= 8:
                cy.append(cy[-1] + float(np.median(d[mv, 1])))
                cx.append(cx[-1] + float(np.median(d[mv, 0])))
            else:
                cy.append(cy[-1])
                cx.append(cx[-1])

            prev = g_flow
            p0 = (
                p1[good].reshape(-1, 1, 2)
                if good.sum() > 28
                else cv2.goodFeaturesToTrack(g_flow[: int(flow_h * top_frac)], 140, 0.01, min_dist)
            )
            if p0 is None:
                break

        cap.release()
        cy_arr = np.array(cy)
        cx_arr = np.array(cx)
        k = min(48 // flow_step, max(3, len(cy_arr) // 2))

        def _hp(arr: np.ndarray) -> np.ndarray:
            if len(arr) <= k:
                return arr - np.mean(arr)
            m = np.convolve(arr, np.ones(k) / k, mode="same")
            return arr - m

        ry = float(np.ptp(_hp(cy_arr)) / max(1, flow_h) * 100.0)
        rx = float(np.ptp(_hp(cx_arr)) / max(1, flow_w) * 100.0)

        # Đo trôi camera thật bằng phaseCorrelate trên 2 góc nền trên cùng (tránh vai/mặt diễn viên)
        drift_px = 0.0
        n_f = len(corner_pairs)
        if n_f >= 4:
            hann = cv2.createHanningWindow((cw, ch), cv2.CV_32F)
            ref_idx = min(n_f - 1, max(1, 6 // flow_step))
            tl0_u8, tr0_u8 = corner_pairs[ref_idx]
            tl0 = tl0_u8.astype(np.float32)
            tr0 = tr0_u8.astype(np.float32)
            tl_shifts = []
            tr_shifts = []
            for tidx in sorted({n_f // 2, max(0, n_f - max(2, 6 // flow_step))}):
                tl_t_u8, tr_t_u8 = corner_pairs[tidx]
                s_tl, r_tl = cv2.phaseCorrelate(tl0, tl_t_u8.astype(np.float32), hann)
                s_tr, r_tr = cv2.phaseCorrelate(tr0, tr_t_u8.astype(np.float32), hann)
                if r_tl > 0.15:
                    tl_shifts.append(float(np.hypot(s_tl[0], s_tl[1])))
                if r_tr > 0.15:
                    tr_shifts.append(float(np.hypot(s_tr[0], s_tr[1])))
            if tl_shifts and tr_shifts:
                drift_px = min(max(tl_shifts), max(tr_shifts))

        res_flow = {
            "valid": True,
            "frames": len(cy_arr),
            "camera_drift_px": round(drift_px, 2),
            "camera_zoom_pct": round((cum_zoom_scale - 1.0) * 100.0, 2),
            "nod_range_pct": round(ry, 2),
            "shake_range_pct": round(rx, 2),
        }
        if fl_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                FilmQCEngine._CACHE_STATS["flow_misses"] += 1
                if len(FilmQCEngine._FLOW_CACHE) >= FilmQCEngine._MAX_VIDEO_FEATURE_CACHE:
                    FilmQCEngine._FLOW_CACHE.pop(next(iter(FilmQCEngine._FLOW_CACHE)))
                FilmQCEngine._FLOW_CACHE[fl_key] = dict(res_flow)
        return res_flow

    _YUNET_BG_DET: Any = None
    _YUNET_BG_LOCK = threading.Lock()

    @classmethod
    def _get_yunet_bg_detector(cls, w: int = 384, h: int = 216) -> Any:
        with cls._YUNET_BG_LOCK:
            if cls._YUNET_BG_DET is not None:
                return cls._YUNET_BG_DET
            from studio_face.backend import models_dir

            yp = models_dir() / "face_detection_yunet_2023mar.onnx"
            if yp.is_file() and hasattr(cv2, "FaceDetectorYN"):
                try:
                    cls._YUNET_BG_DET = cv2.FaceDetectorYN.create(str(yp), "", (w, h), 0.55, 0.3, 20)
                except Exception:
                    cls._YUNET_BG_DET = False
            else:
                cls._YUNET_BG_DET = False
            return cls._YUNET_BG_DET

    @classmethod
    def analyze_unattended_background_motion(
        cls,
        clip_path: Path,
        shot_spec: Dict[str, Any],
        *,
        face_boxes: Optional[List[Dict[str, Any]]] = None,
        drift_px: float = 0.0,
        max_t: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Gate 3B (`L073`): Detect self-opening background cabinet doors or window strobes outside occupied actor columns."""
        role = str(shot_spec.get("continuity_role") or "")
        if (
            shot_spec.get("allow_camera_motion") is True
            or drift_px > 24.0
            or role in ("character_entrance", "character_cross", "character_exit", "prop_detail", "tight_closeup")
            or bool(shot_spec.get("cutaway_type") == "prop_insert")
        ):
            return {"triggered": False, "reason": "exempt"}

        cap = cv2.VideoCapture(str(clip_path))
        if not cap.isOpened():
            return {"triggered": False, "reason": "unopened"}
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        if fps <= 0:
            fps = 24.0
        step = max(1, int(round(fps / 6.0)))
        W, H = 384, 216
        GX, GY = 6, 4
        cw, ch = W // GX, H // GY

        raw_frames: List[np.ndarray] = []
        frames: List[np.ndarray] = []
        ts: List[float] = []
        idx = 0
        try:
            while cap.grab():
                t_cur = idx / float(fps)
                if max_t is not None and t_cur > float(max_t):
                    break
                if idx % step == 0:
                    ok, bgr = cap.retrieve()
                    if ok and bgr is not None:
                        sm_u8 = cv2.resize(bgr, (W, H), interpolation=cv2.INTER_AREA)
                        raw_frames.append(sm_u8)
                        frames.append(cv2.GaussianBlur(sm_u8, (5, 5), 0).astype(np.float32))
                        ts.append(round(t_cur, 2))
                idx += 1
        finally:
            cap.release()

        if len(frames) < 7:
            return {"triggered": False, "reason": "short"}

        occupied_cols = set()
        det = cls._get_yunet_bg_detector(W, H)
        if det:
            with cls._YUNET_BG_LOCK:
                for sample_u8 in (raw_frames[1], raw_frames[len(raw_frames) // 2], raw_frames[-2]):
                    try:
                        _, faces = det.detect(sample_u8)
                    except Exception:
                        faces = None
                    if faces is not None:
                        for row in faces:
                            fx, fy, fw, fh = float(row[0]) / W, float(row[1]) / H, float(row[2]) / W, float(row[3]) / H
                            f_score = float(row[-1]) if len(row) >= 15 else 1.0
                            if f_score < 0.72 or fh < 0.085 or fy > 0.58:
                                continue
                            cx = fx + 0.5 * fw
                            hw = max(1.8 * fw, 0.12)
                            for gx in range(GX):
                                if (gx + 1) / GX >= (cx - hw) and (gx / GX) <= (cx + hw):
                                    occupied_cols.add(gx)

        for fb in face_boxes or ():
            if not isinstance(fb, dict):
                continue
            fx = float(fb.get("x_norm") or 0.0)
            fy = float(fb.get("y_norm") or 0.0)
            fw = float(fb.get("w_norm") or 0.0)
            fh = float(fb.get("h_norm") or 0.0)
            if fh < 0.095 or fy > 0.58:
                continue
            cx = fx + 0.5 * fw
            hw = max(1.8 * fw, 0.12)
            for gx in range(GX):
                if (gx + 1) / GX >= (cx - hw) and (gx / GX) <= (cx + hw):
                    occupied_cols.add(gx)

        blk = shot_spec.get("blocking") if isinstance(shot_spec.get("blocking"), dict) else {}
        ots_cid = str(shot_spec.get("ots_shoulder_cid") or "")
        if ots_cid:
            scr_pos = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), dict) else {}
            prim = str(shot_spec.get("primary_character_id") or "")
            tgt_s = str((scr_pos or {}).get(prim) or "")
            if "left" in tgt_s:
                occupied_cols.update({4, 5})
            elif "right" in tgt_s:
                occupied_cols.update({0, 1})

        in_f = blk.get("in_frame") if isinstance(blk.get("in_frame"), list) else (shot_spec.get("characters_present") or [])
        scr_pos_all = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), dict) else {}
        marks = blk.get("marks") if isinstance(blk.get("marks"), dict) else {}
        for c_id in in_f:
            c_str = str(c_id)
            if ots_cid and c_str == ots_cid:
                continue
            sp_txt = str((scr_pos_all or {}).get(c_str) or "")
            m0 = marks.get(c_str) if isinstance(marks.get(c_str), dict) else {}
            sd = "left" if "left" in sp_txt else ("right" if "right" in sp_txt else str((m0 or {}).get("side") or blk.get("bank_side") or ""))
            if sd == "left" and not (occupied_cols & {0, 1, 2}):
                occupied_cols.update({0, 1, 2} if len(in_f) == 1 else {1, 2})
            elif sd == "right" and not (occupied_cols & {3, 4, 5}):
                occupied_cols.update({3, 4, 5} if len(in_f) == 1 else {3, 4})

        ref = frames[1]
        events: Dict[int, List[Tuple[float, float, float]]] = {}
        for fi in range(5, len(frames)):
            cur = frames[fi]
            grid = [
                [
                    float(np.mean(np.abs(cur[gy * ch : (gy + 1) * ch, gx * cw : (gx + 1) * cw] - ref[gy * ch : (gy + 1) * ch, gx * cw : (gx + 1) * cw])))
                    for gx in range(GX)
                ]
                for gy in range(GY)
            ]
            boundary_vals = [grid[0][0], grid[0][5], grid[3][0], grid[3][5]]
            if sorted(boundary_vals)[1] > 7.5:
                continue
            for gx in range(GX):
                if gx in occupied_cols:
                    continue
                upper_max = max(grid[0][gx], grid[1][gx])
                lower_base = grid[3][gx]
                if upper_max >= 17.5 and lower_base <= 8.0 and (upper_max / max(1.8, lower_base)) >= 3.0:
                    events.setdefault(gx, []).append((ts[fi], round(upper_max, 1), round(lower_base, 1)))

        confirmed = {f"col_{k}": v for k, v in events.items() if len(v) >= 3}
        if not confirmed:
            return {"triggered": False, "occupied_cols": sorted(occupied_cols)}
        first_anom_s = min(v[0][0] for v in confirmed.values())
        summary = {k: {"start_s": v[0][0], "end_s": v[-1][0], "peak_upper_diff": max(x[1] for x in v), "frames": len(v)} for k, v in confirmed.items()}
        return {
            "triggered": True,
            "first_anom_s": round(first_anom_s, 2),
            "occupied_cols": sorted(occupied_cols),
            "confirmed": summary,
        }

    @classmethod
    def analyze_camera_trajectory(
        cls,
        clip_path: Path,
        shot_spec: Dict[str, Any],
        *,
        min_t: float = 0.0,
        max_t: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Gate 3E (`cinema_camera_craft_v3` Phase 2A): Motion-Aware QC combining depth-coherent
        affine/homography decomposition (`tx, ty, isotropic scale, roll, monotonicity`),
        2-layer parallax-aware homography-compensated background residual anomaly detection,
        every-6Hz-frame face guard, and rack-focus sharpness-shift diagnostics.
        """
        from muse_studio.core import cinema_grammar_v3 as _cg3_tr

        contract = _cg3_tr.trajectory_contract_for(shot_spec)
        if contract is None:
            return {"valid": False, "skipped": True, "reason": "no_v3_contract", "defects": [], "warnings": []}
        if contract.get("unverified"):
            u_reason = str(contract.get("reason") or "uncalibrated_motion_primitive")
            return {
                "valid": False,
                "skipped": False,
                "unverified": True,
                "trajectory_verdict": "UNVERIFIED",
                "kind": str(contract.get("kind") or "unverified_custom_motion"),
                "reason": u_reason,
                "defects": [],
                "warnings": [f"TRAJECTORY_UNVERIFIED ({u_reason}): requires independent visual dailies review."],
            }

        cap = cv2.VideoCapture(str(clip_path))
        if not cap.isOpened():
            return {"valid": False, "skipped": False, "reason": "unopened", "defects": [], "warnings": []}

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 0:
            fps = 24.0
        step = max(1, int(round(fps / 6.0)))
        W, H = 384, 216
        GX, GY = 6, 4
        cw, ch = W // GX, H // GY
        orig_w = float(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280.0)
        px_scale = 1280.0 / float(W)

        caps_v3 = _cg3_tr.effective_window_caps(shot_spec)
        eff_min_t = max(0.0, float(min_t or 0.0))
        eff_max_t = float(max_t) if max_t is not None else None
        if caps_v3 is not None:
            cap_out = min(caps_v3[1], eff_min_t + caps_v3[0])
            eff_max_t = min(eff_max_t, cap_out) if eff_max_t is not None else cap_out

        bgr_frames: List[np.ndarray] = []
        gray_frames: List[np.ndarray] = []
        blur_frames: List[np.ndarray] = []
        ts_list: List[float] = []
        f_idx = 0
        try:
            while cap.grab():
                t_cur = f_idx / fps
                if eff_max_t is not None and t_cur > eff_max_t + 0.05:
                    break
                if t_cur + 0.05 >= eff_min_t and (f_idx % step == 0):
                    ok, frm = cap.retrieve()
                    if ok and frm is not None:
                        sm = cv2.resize(frm, (W, H), interpolation=cv2.INTER_AREA)
                        bgr_frames.append(sm)
                        gr = cv2.cvtColor(sm, cv2.COLOR_BGR2GRAY)
                        gray_frames.append(gr)
                        blur_frames.append(cv2.GaussianBlur(sm, (5, 5), 0).astype(np.float32))
                        ts_list.append(round(t_cur, 2))
                f_idx += 1
        finally:
            cap.release()

        if len(gray_frames) < 4:
            return {
                "valid": False,
                "skipped": False,
                "reason": "too_few_frames",
                "frames": len(gray_frames),
                "defects": [],
                "warnings": [],
            }

        # Layer 4: Continuous face visibility scan across EVERY collected 6Hz frame (catches brief flashes)
        forbid_faces = bool(contract.get("forbid_faces"))
        require_face_cont = bool(contract.get("require_face_continuous"))
        occupied_cols: set = set()
        face_counts: List[int] = []
        n_fr = len(bgr_frames)
        det = cls._get_yunet_bg_detector(W, H)
        for si in range(n_fr):
            frm_u8 = bgr_frames[si]
            f_here = 0
            if det:
                with cls._YUNET_BG_LOCK:
                    try:
                        _, faces = det.detect(frm_u8)
                    except Exception:
                        faces = None
                if faces is not None:
                    for row in faces:
                        fx, fy, fw, fh = float(row[0]) / W, float(row[1]) / H, float(row[2]) / W, float(row[3]) / H
                        f_score = float(row[-1]) if len(row) >= 15 else 1.0
                        if f_score < 0.72 or fh < 0.085 or fy > 0.72:
                            continue
                        f_here += 1
                        if not forbid_faces:
                            cx_f = fx + 0.5 * fw
                            hw_f = max(1.8 * fw, 0.14)
                            for gx in range(GX):
                                if (gx + 1) / GX >= (cx_f - hw_f) and (gx / GX) <= (cx_f + hw_f):
                                    occupied_cols.add(gx)
            else:
                rects = cls._detect_face_rects(frm_u8)
                for (rx, ry, rw, rh) in rects:
                    if (rh / float(H)) >= 0.095 and (ry / float(H)) <= 0.72:
                        f_here += 1
                        if not forbid_faces:
                            cx_f = (rx + 0.5 * rw) / float(W)
                            hw_f = max(1.8 * (rw / float(W)), 0.14)
                            for gx in range(GX):
                                if (gx + 1) / GX >= (cx_f - hw_f) and (gx / GX) <= (cx_f + hw_f):
                                    occupied_cols.add(gx)
            if forbid_faces and f_here == 0 and str(contract.get("kind") or "") == "vertical_tilt_up_face_free":
                # Also catch side-profile faces missed by frontal detectors (arrival_4beat_pilot SHOT_003 lesson)
                try:
                    prof_xml = Path(cv2.data.haarcascades) / "haarcascade_profileface.xml"
                    if prof_xml.is_file():
                        prof_cas = cv2.CascadeClassifier(str(prof_xml))
                        g_pr = cv2.cvtColor(frm_u8, cv2.COLOR_BGR2GRAY)
                        for g_view in (g_pr, cv2.flip(g_pr, 1)):
                            prects = prof_cas.detectMultiScale(
                                g_view, scaleFactor=1.15, minNeighbors=5, minSize=(int(H * 0.10), int(H * 0.10))
                            )
                            for (_px, py, _pw, ph) in prects:
                                if (ph / float(H)) >= 0.10 and (py / float(H)) <= 0.65:
                                    f_here += 1
                                    break
                            if f_here > 0:
                                break
                except Exception:
                    pass
            face_counts.append(f_here)

        max_faces_det = max(face_counts) if face_counts else 0
        face_present_ratio = round(sum(1 for c in face_counts if c > 0) / float(max(1, len(face_counts))), 3)

        # Build background tracking mask (exclude actor columns on subject shots; on vertical_tilt_up_face_free exclude
        # the moving central actor/door-leaf corridor [22%..78% W] so optical flow locks onto static outer jamb/wall strips)
        kind = str(contract.get("kind") or "")
        bg_mask = np.ones((H, W), dtype=np.uint8) * 255
        if kind == "vertical_tilt_up_face_free":
            bg_mask[:, int(W * 0.24) : int(W * 0.76)] = 0
        elif not forbid_faces:
            blk = shot_spec.get("blocking") if isinstance(shot_spec.get("blocking"), dict) else {}
            if not occupied_cols:
                scr_pos = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), dict) else {}
                for c_id in (blk.get("in_frame") or shot_spec.get("characters_present") or []):
                    sp = str(scr_pos.get(str(c_id)) or "").lower()
                    if "left" in sp:
                        occupied_cols.update({1, 2})
                    elif "right" in sp:
                        occupied_cols.update({3, 4})
                    else:
                        occupied_cols.update({2, 3})
            for gx in occupied_cols:
                bg_mask[:, gx * cw : (gx + 1) * cw] = 0
            if int((bg_mask > 0).sum()) < int(0.25 * W * H):
                bg_mask[:, : int(W * 0.22)] = 255
                bg_mask[:, int(W * 0.78) :] = 255
                bg_mask[: int(H * 0.22), :] = 255

        # Layer 1: Tight-RANSAC (1.0px) depth-coherent decomposition:
        # On horizontal sliders, vertical focal scale `sy` is invariant to horizontal parallax yet catches true zoom;
        # on dolly/rack-focus, tight RANSAC `M_sim` locks onto the dominant background plane cleanly;
        # on vertical_tilt_up_face_free, measure true camera horizon roll from architectural line-orientation drift vs
        # Frame 0 (immune to perspective tilt shear and step-to-step affine error integration, yet catches real Dutch roll).
        cx_i, cy_i = W * 0.5, H * 0.5
        tx_steps: List[float] = []
        ty_steps: List[float] = []
        scale_steps: List[float] = []
        roll_cum = 0.0
        roll_max = 0.0
        for i in range(1, n_fr):
            g_prev = gray_frames[i - 1]
            g_cur = gray_frames[i]
            pts0 = cv2.goodFeaturesToTrack(g_prev, maxCorners=260, qualityLevel=0.01, minDistance=6, mask=bg_mask)
            if (pts0 is None or len(pts0) < 10) and kind == "vertical_tilt_up_face_free":
                pts0 = cv2.goodFeaturesToTrack(g_prev, maxCorners=260, qualityLevel=0.01, minDistance=6)
            if pts0 is None or len(pts0) < 10:
                continue
            pts1, st, _ = cv2.calcOpticalFlowPyrLK(g_prev, g_cur, pts0, None, winSize=(19, 19), maxLevel=3)
            if pts1 is None or st is None:
                continue
            good = st.ravel() == 1
            if int(good.sum()) < 8:
                continue
            p0_g = pts0[good]
            p1_g = pts1[good]
            M_aff, inl_aff = cv2.estimateAffine2D(p0_g, p1_g, method=cv2.RANSAC, ransacReprojThreshold=1.0)
            M_sim, inl_sim = cv2.estimateAffinePartial2D(p0_g, p1_g, method=cv2.RANSAC, ransacReprojThreshold=1.0)
            if M_aff is None and M_sim is None:
                M_sim, inl_sim = cv2.estimateAffinePartial2D(p0_g, p1_g, method=cv2.RANSAC, ransacReprojThreshold=2.5)
            M_use = M_aff if M_aff is not None else M_sim
            if M_use is None:
                continue
            sx = float(np.hypot(M_use[0, 0], M_use[1, 0]))
            sy = float(np.hypot(M_use[0, 1], M_use[1, 1]))
            s_sim = float(np.hypot(M_sim[0, 0], M_sim[1, 0])) if M_sim is not None else sy
            if not (0.85 <= sx <= 1.18 and 0.85 <= sy <= 1.18 and 0.85 <= s_sim <= 1.18):
                continue
            if kind == "lateral_slider":
                # Horizontal depth parallax never alters vertical scale `sy`, whereas true optical zoom (or opposing
                # vertical distortion) moves `sy` directly without being canceled by foreground horizontal shear.
                s_step = sy
            else:
                # On dolly / rack_focus: use tight-RANSAC dominant-plane similarity scale; if side parallax skews sx,
                # prefer sy when its magnitude indicates real focal/forward scaling.
                s_step = sy if abs(sx - sy) > 0.008 else s_sim
            M_t = M_sim if (M_sim is not None and inl_sim is not None and int(inl_sim.sum()) >= 8) else M_use
            dx_c = (M_t[0, 0] * cx_i + M_t[0, 1] * cy_i + M_t[0, 2] - cx_i) * px_scale
            dy_c = (M_t[1, 0] * cx_i + M_t[1, 1] * cy_i + M_t[1, 2] - cy_i) * px_scale
            r_step = float(np.degrees(np.arctan2(M_t[1, 0], M_t[0, 0])))
            tx_steps.append(float(dx_c))
            ty_steps.append(float(dy_c))
            scale_steps.append(s_step)
            roll_cum += r_step
            roll_max = max(roll_max, abs(roll_cum))

        if kind == "vertical_tilt_up_face_free" and n_fr >= 3:
            # Architectural line-orientation roll measurement: measure median deviation of long near-horizontal and
            # near-vertical edges relative to Frame 0 across the clip (tight <=12 deg window + strict angular
            # coherence MAD <= 1.8 deg so diagonal railings or disjoint non-linear blob edges never forge fake
            # architectural lines, while reliably catching true camera horizon roll >= 4 deg).
            def _frame_ortho_angle_deg(g_img: np.ndarray) -> Optional[float]:
                edges = cv2.Canny(cv2.GaussianBlur(g_img, (3, 3), 0), 55, 145)
                lines = cv2.HoughLinesP(
                    edges,
                    1,
                    np.pi / 180.0,
                    threshold=32,
                    minLineLength=int(min(W, H) * 0.20),
                    maxLineGap=3,
                )
                if lines is None or len(lines) < 3:
                    return None
                errs: List[float] = []
                for ln in lines[:, 0, :]:
                    lx1, ly1, lx2, ly2 = int(ln[0]), int(ln[1]), int(ln[2]), int(ln[3])
                    ang = float(np.degrees(np.arctan2(ly2 - ly1, lx2 - lx1)))
                    dev = ((ang + 45.0) % 90.0) - 45.0
                    if abs(dev) <= 12.0:
                        errs.append(dev)
                if len(errs) < 3:
                    return None
                med_e = float(np.median(errs))
                mad_e = float(np.median([abs(e - med_e) for e in errs]))
                if mad_e > 1.8:
                    return None
                return med_e

            ortho_angles = [a for a in (_frame_ortho_angle_deg(gf) for gf in gray_frames) if a is not None]
            if len(ortho_angles) >= max(4, n_fr // 2):
                base_a = ortho_angles[0]
                roll_max = max(abs(a - base_a) for a in ortho_angles[1:])
            else:
                # Sparse-line fallback (e.g. non-linear gravel/foliage texture without coherent Manhattan lines):
                # estimate pure rotational component on static outer strips with wide horizontal lever-arm guard
                # (ptp(x) >= 0.45*W) and sub-0.04 deg numerical noise suppression so level vertical tilts stay near
                # 0 deg while gentle-to-strong genuine Dutch roll (>= 4 deg) still accumulates cleanly.
                sparse_roll_cum = 0.0
                sparse_roll_max = 0.0
                for j_sp in range(1, n_fr):
                    p0_sp = cv2.goodFeaturesToTrack(gray_frames[j_sp - 1], maxCorners=260, qualityLevel=0.01, minDistance=6, mask=bg_mask)
                    if p0_sp is None or len(p0_sp) < 10:
                        continue
                    p1_sp, st_sp, _ = cv2.calcOpticalFlowPyrLK(gray_frames[j_sp - 1], gray_frames[j_sp], p0_sp, None, winSize=(19, 19), maxLevel=3)
                    if p1_sp is None or st_sp is None:
                        continue
                    gm_sp = st_sp.ravel() == 1
                    if int(gm_sp.sum()) < 10:
                        continue
                    M_sp, inl_sp = cv2.estimateAffinePartial2D(p0_sp[gm_sp], p1_sp[gm_sp], method=cv2.RANSAC, ransacReprojThreshold=1.5)
                    if M_sp is None or inl_sp is None or int(inl_sp.sum()) < 10:
                        continue
                    # Reject degenerate frames where inliers cluster on one vertical strip (no horizontal lever arm)
                    inl_pts = p0_sp[gm_sp][inl_sp.ravel() == 1].reshape(-1, 2)
                    if float(np.ptp(inl_pts[:, 0])) < W * 0.45:
                        continue
                    r_sp = float(np.degrees(np.arctan2(M_sp[1, 0], M_sp[0, 0])))
                    if abs(r_sp) >= 0.04:
                        sparse_roll_cum += r_sp
                        sparse_roll_max = max(sparse_roll_max, abs(sparse_roll_cum))
                roll_max = sparse_roll_max

        tx_cum_px = round(float(sum(tx_steps)), 2)
        ty_cum_px = round(float(sum(ty_steps)), 2)
        cum_scale = 1.0
        for s_v in scale_steps:
            cum_scale *= s_v
        scale_cum_pct = round((cum_scale - 1.0) * 100.0, 2)
        roll_max_deg = round(float(roll_max), 2)

        sig_tx = [v for v in tx_steps if abs(v) >= 0.5]
        exp_sign = int(contract.get("expected_tx_sign") or (1 if tx_cum_px >= 0 else -1))
        tx_mono = (
            round(sum(1 for v in sig_tx if (v * exp_sign) > 0) / float(len(sig_tx)), 3)
            if sig_tx
            else 0.0
        )
        sig_ty = [v for v in ty_steps if abs(v) >= 0.5]
        exp_y_sign = int(contract.get("expected_ty_sign") or (1 if ty_cum_px >= 0 else -1))
        ty_mono = (
            round(sum(1 for v in sig_ty if (v * exp_y_sign) > 0) / float(len(sig_ty)), 3)
            if sig_ty
            else 0.0
        )
        sig_sc = [s - 1.0 for s in scale_steps if abs(s - 1.0) >= 0.0012]
        scale_mono = (
            round(sum(1 for ds in sig_sc if ds > 0) / float(len(sig_sc)), 3)
            if sig_sc
            else 0.0
        )

        # Layer 3: Grid-independent morphological blob residual on 2-plane parallax-compensated background
        max_bg_res = 0.0
        max_blob_area = 0
        sustained_anom_count = 0
        peak_anom_t: Optional[float] = None
        ones_mask = np.ones((H, W), dtype=np.uint8) * 255
        interior_mask = np.zeros((H, W), dtype=np.uint8)
        mx0, mx1 = int(W * 0.10), int(W * 0.90)
        my0, my1 = int(H * 0.10), int(H * 0.90)
        interior_mask[my0:my1, mx0:mx1] = 255
        for gx in occupied_cols:
            interior_mask[:, gx * cw : (gx + 1) * cw] = 0
        morph_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        # Area threshold in 384x216 coordinates: ~240 px (~15.5x15.5 px -> ~52x52 px at 720p) catches compact
        # 100x100 & grid-straddling 180x180 anomalies while 5x5 opening erases thin 2-4px parallax slivers.
        min_anom_blob_area = 240
        shock_blob_area = 480
        consec_hi = 0
        res_thresh = float(contract.get("max_bg_residual_l1") or 18.0)
        for i in range(2, n_fr):
            ga, gb = gray_frames[i - 2], gray_frames[i]
            pts_a = cv2.goodFeaturesToTrack(ga, maxCorners=260, qualityLevel=0.01, minDistance=6, mask=bg_mask)
            if pts_a is None or len(pts_a) < 12:
                consec_hi = 0
                continue
            pts_b, st_b, _ = cv2.calcOpticalFlowPyrLK(ga, gb, pts_a, None, winSize=(19, 19), maxLevel=3)
            if pts_b is None or st_b is None or int((st_b.ravel() == 1).sum()) < 10:
                consec_hi = 0
                continue
            gb_mask = st_b.ravel() == 1
            pa_g = pts_a[gb_mask]
            pb_g = pts_b[gb_mask]
            H_mat, inl_h1 = cv2.findHomography(pa_g, pb_g, cv2.RANSAC, 2.0)
            if H_mat is None or not np.all(np.isfinite(H_mat)):
                consec_hi = 0
                continue
            warped_a = cv2.warpPerspective(blur_frames[i - 2], H_mat, (W, H), flags=cv2.INTER_LINEAR)
            valid_w = cv2.warpPerspective(ones_mask, H_mat, (W, H), flags=cv2.INTER_NEAREST)
            diff_map = np.mean(np.abs(blur_frames[i] - warped_a), axis=2)

            # Secondary full-height architectural depth plane (e.g. doorway jamb / pillar spanning >= 45% of frame height)
            if kind == "lateral_slider" and inl_h1 is not None:
                out_mask = ~(inl_h1.ravel().astype(bool))
                if int(out_mask.sum()) >= 12:
                    pa_o, pb_o = pa_g[out_mask], pb_g[out_mask]
                    M2, inl_m2 = cv2.estimateAffinePartial2D(pa_o, pb_o, method=cv2.RANSAC, ransacReprojThreshold=1.5)
                    if M2 is not None and inl_m2 is not None and int(inl_m2.sum()) >= 10:
                        inl_pts2 = pa_o[inl_m2.ravel().astype(bool)].reshape(-1, 2)
                        y_span_frac = float(np.ptp(inl_pts2[:, 1])) / float(max(1, H)) if len(inl_pts2) >= 2 else 0.0
                        s2 = float(np.hypot(M2[0, 0], M2[1, 0]))
                        r2 = abs(float(np.degrees(np.arctan2(M2[1, 0], M2[0, 0]))))
                        dx2 = float(M2[0, 0] * cx_i + M2[0, 1] * cy_i + M2[0, 2] - cx_i)
                        dy2 = float(M2[1, 0] * cx_i + M2[1, 1] * cy_i + M2[1, 2] - cy_i)
                        if (
                            y_span_frac >= 0.45
                            and 0.96 <= s2 <= 1.04
                            and r2 <= 2.0
                            and (dx2 * exp_sign) > 0.5
                            and abs(dy2) <= max(1.8, 0.35 * abs(dx2))
                        ):
                            H2 = np.vstack([M2, [0.0, 0.0, 1.0]]).astype(np.float64)
                            warped_2 = cv2.warpPerspective(blur_frames[i - 2], H2, (W, H), flags=cv2.INTER_LINEAR)
                            valid_2 = cv2.warpPerspective(ones_mask, H2, (W, H), flags=cv2.INTER_NEAREST)
                            diff_2 = np.mean(np.abs(blur_frames[i] - warped_2), axis=2)
                            both_v = (valid_w >= 250) & (valid_2 >= 250)
                            diff_map = np.where(both_v, np.minimum(diff_map, diff_2), diff_map)
                            valid_w = np.maximum(valid_w, valid_2)

            eval_mask = (valid_w >= 250) & (interior_mask > 0)
            anom_bin = ((diff_map > res_thresh) & eval_mask).astype(np.uint8) * 255
            opened = cv2.morphologyEx(anom_bin, cv2.MORPH_OPEN, morph_k)
            n_lbl, labels_img, stats_cc, _ = cv2.connectedComponentsWithStats(opened, connectivity=8)
            frame_best_area = 0
            frame_best_res = 0.0
            for cc_i in range(1, n_lbl):
                area_cc = int(stats_cc[cc_i, cv2.CC_STAT_AREA])
                if area_cc > frame_best_area:
                    frame_best_area = area_cc
                    frame_best_res = float(np.mean(diff_map[labels_img == cc_i]))
            if frame_best_area > max_blob_area:
                max_blob_area = frame_best_area
            if frame_best_res > max_bg_res:
                max_bg_res = frame_best_res
            if frame_best_area >= shock_blob_area and frame_best_res >= (res_thresh + 10.0):
                # Sudden high-contrast mid-clip pop-in/disappearance shock (caught even if it later moves rigidly)
                sustained_anom_count += 1
                if peak_anom_t is None:
                    peak_anom_t = ts_list[i]
                consec_hi += 1
            elif frame_best_area >= min_anom_blob_area:
                consec_hi += 1
                if consec_hi >= 2:
                    sustained_anom_count += 1
                    if peak_anom_t is None:
                        peak_anom_t = ts_list[i]
            else:
                consec_hi = 0
        max_bg_res = round(float(max_bg_res), 2)

        # Rack focus diagnostic: sharpness ratio between lower foreground band and upper-center subject band
        focus_shift_ratio: Optional[float] = None
        if contract.get("check_focus_shift") and n_fr >= 4:
            def _band_sharpness(g_img: np.ndarray) -> Tuple[float, float]:
                fg_b = g_img[int(H * 0.65) :, :]
                subj_b = g_img[int(H * 0.15) : int(H * 0.60), int(W * 0.20) : int(W * 0.80)]
                return (
                    float(cv2.Laplacian(fg_b, cv2.CV_64F).var()),
                    float(cv2.Laplacian(subj_b, cv2.CV_64F).var()),
                )
            fg0, sb0 = _band_sharpness(gray_frames[1])
            fg1, sb1 = _band_sharpness(gray_frames[-2])
            r0 = (sb0 + 1.0) / (fg0 + 1.0)
            r1 = (sb1 + 1.0) / (fg1 + 1.0)
            focus_shift_ratio = round(float(r1 / max(1e-6, r0)), 3)

        # Layer 2: Intent-Trajectory Contract Evaluation
        tr_defects: List[str] = []
        tr_warnings: List[str] = []
        kind = str(contract.get("kind") or "")
        tech_name = str((shot_spec.get("resolved_camera_craft") or {}).get("technique") or kind)

        if forbid_faces and max_faces_det > 0:
            code_f = (
                "DEFECT_FOOTWEAR_FACE_LEAK"
                if tech_name == "footwear_detail_static"
                else (
                    "DEFECT_ARRIVAL_TILT_FACE_LEAK"
                    if tech_name == "arrival_tilt_feet_to_hand"
                    else "DEFECT_ENVIRONMENT_PERSON_LEAK"
                )
            )
            tr_defects.append(
                f"{code_f}: Phát hiện {max_faces_det} khuôn mặt trong shot cấm mặt ({tech_name}, ratio={face_present_ratio})."
            )
        if require_face_cont and len(face_counts) >= 3 and face_present_ratio < 0.50:
            has_ff_face_expect = bool(shot_spec.get("first_frame_path")) or max_faces_det > 0
            if has_ff_face_expect:
                tr_defects.append(
                    f"DEFECT_DOLLY_FACE_LOST: Chủ thể mất mặt trong lúc dolly push-in (face_present_ratio={face_present_ratio:.2f} < 0.50)."
                )

        if kind == "lateral_slider":
            min_tx = float(contract["min_tx_px"])
            signed_proj = tx_cum_px * exp_sign
            if signed_proj < min_tx:
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_MISMATCH: environment_lateral_slider ({contract['direction']}) "
                    f"không trượt đúng trục ngang kỳ vọng (tx={tx_cum_px:+.1f}px, proj={signed_proj:+.1f}px < {min_tx:.1f}px)."
                )
            if abs(tx_cum_px) >= min_tx and abs(ty_cum_px) > abs(tx_cum_px) * float(contract["max_ty_ratio"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_MISMATCH: Trôi dọc quá mức trên lateral slider (ty={ty_cum_px:+.1f}px vs tx={tx_cum_px:+.1f}px)."
                )
            if abs(scale_cum_pct) > float(contract["max_zoom_pct"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_UNINTENDED_ZOOM: Lateral slider tự zoom ({scale_cum_pct:+.1f}% > ±{contract['max_zoom_pct']:.1f}%)."
                )
            if roll_max_deg > float(contract["max_roll_deg"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_HORIZON_ROLL: Nghiêng chân trời trên slider ({roll_max_deg:.2f}° > {contract['max_roll_deg']:.1f}°)."
                )
            if sig_tx and tx_mono < float(contract["min_monotonicity"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_REVERSAL: Chuyển động slider giật/đảo chiều (monotonicity={tx_mono:.2f} < {contract['min_monotonicity']:.2f})."
                )
            if sustained_anom_count > 0:
                tr_defects.append(
                    f"DEFECT_MOVING_BG_ANOMALY: Phát hiện nền biến dạng/đồ vật tự dịch chuyển bất thường khi slider đang chạy "
                    f"(max_residual={max_bg_res:.1f} > {res_thresh:.1f} tại {peak_anom_t}s)."
                )
        elif kind == "dolly_push_in":
            min_s = float(contract["min_scale_pct"])
            max_s = float(contract["max_scale_pct"])
            if scale_cum_pct < min_s:
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_MISMATCH: dolly_push_in_slow không tiến vào như thiết kế "
                    f"(scale={scale_cum_pct:+.1f}% < +{min_s:.1f}%)."
                )
            elif scale_cum_pct > max_s:
                tr_defects.append(
                    f"DEFECT_CAMERA_UNINTENDED_ZOOM: dolly_push_in_slow phóng quá đà ({scale_cum_pct:+.1f}% > +{max_s:.1f}%)."
                )
            if abs(tx_cum_px) > float(contract["max_lateral_drift_px"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_MISMATCH: dolly_push_in_slow bị lia ngang mạnh (tx={tx_cum_px:+.1f}px)."
                )
            if roll_max_deg > float(contract["max_roll_deg"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_HORIZON_ROLL: Nghiêng chân trời trên dolly ({roll_max_deg:.2f}° > {contract['max_roll_deg']:.1f}°)."
                )
            if sig_sc and scale_mono < float(contract["min_monotonicity"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_REVERSAL: Dolly giật lùi/đảo chiều (scale_monotonicity={scale_mono:.2f} < {contract['min_monotonicity']:.2f})."
                )
            if sustained_anom_count > 0:
                tr_defects.append(
                    f"DEFECT_MOVING_BG_ANOMALY: Phát hiện nền biến dạng/đồ vật tự dịch chuyển bất thường khi dolly đang chạy "
                    f"(max_residual={max_bg_res:.1f} > {res_thresh:.1f} tại {peak_anom_t}s)."
                )
        elif kind == "vertical_tilt_up_face_free":
            min_ty = float(contract["min_ty_px"])
            signed_y_proj = ty_cum_px * exp_y_sign
            if signed_y_proj < min_ty:
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_MISMATCH: arrival_tilt_feet_to_hand không lia dọc lên như thiết kế "
                    f"(ty={ty_cum_px:+.1f}px, proj={signed_y_proj:+.1f}px < {min_ty:.1f}px)."
                )
            if abs(ty_cum_px) >= min_ty and abs(tx_cum_px) > abs(ty_cum_px) * float(contract["max_tx_ratio"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_MISMATCH: Trôi ngang quá mức trên vertical tilt-up "
                    f"(tx={tx_cum_px:+.1f}px vs ty={ty_cum_px:+.1f}px)."
                )
            if abs(scale_cum_pct) > float(contract["max_zoom_pct"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_UNINTENDED_ZOOM: Vertical tilt-up tự zoom/pullback "
                    f"({scale_cum_pct:+.1f}% > ±{contract['max_zoom_pct']:.1f}%)."
                )
            if roll_max_deg > float(contract["max_roll_deg"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_HORIZON_ROLL: Nghiêng chân trời trên vertical tilt-up "
                    f"({roll_max_deg:.2f}° > {contract['max_roll_deg']:.1f}°)."
                )
            if sig_ty and ty_mono < float(contract["min_monotonicity"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_TRAJECTORY_REVERSAL: Chuyển động tilt-up giật/đảo chiều "
                    f"(ty_monotonicity={ty_mono:.2f} < {contract['min_monotonicity']:.2f})."
                )
            if sustained_anom_count > 0:
                tr_defects.append(
                    f"DEFECT_MOVING_BG_ANOMALY: Phát hiện cánh cửa/tường biến dạng bất thường khi tilt-up "
                    f"(max_residual={max_bg_res:.1f} > {res_thresh:.1f} tại {peak_anom_t}s)."
                )
        elif kind == "rack_focus":
            drift_tot = float(np.hypot(tx_cum_px, ty_cum_px))
            if drift_tot > float(contract["max_drift_px"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_DRIFT: rack_focus_static phải khóa máy tĩnh nhưng thân máy trôi ({drift_tot:.1f}px > {contract['max_drift_px']:.1f}px)."
                )
            if abs(scale_cum_pct) > float(contract["max_zoom_pct"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_UNINTENDED_ZOOM: rack_focus_static tự zoom ({scale_cum_pct:+.1f}% > ±{contract['max_zoom_pct']:.1f}%)."
                )
            if roll_max_deg > float(contract["max_roll_deg"]):
                tr_defects.append(
                    f"DEFECT_CAMERA_HORIZON_ROLL: Nghiêng khung trên rack_focus_static ({roll_max_deg:.2f}°)."
                )
            if focus_shift_ratio is not None and 0.90 <= focus_shift_ratio <= 1.11:
                tr_warnings.append(
                    f"RACK_FOCUS_WEAK_SHIFT: Độ chuyển nét đo được nhẹ (focus_shift_ratio={focus_shift_ratio:.3f}); kiểm tra bằng mắt."
                )

        return {
            "valid": True,
            "skipped": False,
            "kind": kind,
            "technique": tech_name,
            "frames": n_fr,
            "orig_width": int(orig_w),
            "tx_cum_px": tx_cum_px,
            "ty_cum_px": ty_cum_px,
            "scale_cum_pct": scale_cum_pct,
            "roll_max_deg": roll_max_deg,
            "tx_monotonicity": tx_mono,
            "ty_monotonicity": ty_mono,
            "scale_monotonicity": scale_mono,
            "max_bg_residual_l1": max_bg_res,
            "max_bg_blob_area": max_blob_area,
            "sustained_bg_anomalies": sustained_anom_count,
            "peak_anom_t": peak_anom_t,
            "max_faces_detected": max_faces_det,
            "face_present_ratio": face_present_ratio,
            "focus_shift_ratio": focus_shift_ratio,
            "defects": tr_defects,
            "warnings": tr_warnings,
        }

    @classmethod
    def analyze_moving_camera_object_motion(
        cls,
        clip_path: Path,
        shot_spec: Dict[str, Any],
        *,
        min_t: float = 0.0,
        max_t: Optional[float] = None,
        res_thresh: float = 20.0,
    ) -> Dict[str, Any]:
        """Homography-compensated unattended object / parked-vehicle motion detector independent of valid camera moves.

        Closes L-PREVIEW-002 Req 3 & 5: detects an independently translating/rolling parked vehicle or self-moving
        object across the ENTIRE selected window `[min_t, max_t]` even when `allow_camera_motion=True` and without
        disabling legitimate camera movement. Returns explicit `status='NOT_RUN'` when local media is missing.
        """
        cp = Path(clip_path) if clip_path else Path("")
        if not clip_path or not cp.is_file() or cp.stat().st_size == 0:
            return {
                "status": "NOT_RUN",
                "valid": False,
                "reason": "LOCAL_MEDIA_MISSING",
                "not_a_creative_pass": True,
                "window_s": [round(float(min_t), 3), round(float(max_t), 3) if max_t is not None else None],
                "defects": [],
                "warnings": ["MOVING_CAM_OBJECT_QC_NOT_RUN: Local video media is missing; unverified."],
            }

        cap = cv2.VideoCapture(str(cp))
        if not cap.isOpened():
            return {
                "status": "NOT_RUN",
                "valid": False,
                "reason": "LOCAL_MEDIA_UNREADABLE",
                "not_a_creative_pass": True,
                "window_s": [round(float(min_t), 3), round(float(max_t), 3) if max_t is not None else None],
                "defects": [],
                "warnings": ["MOVING_CAM_OBJECT_QC_NOT_RUN: Local video media could not be opened; unverified."],
            }

        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        if fps <= 0:
            fps = 24.0
        step = max(1, int(round(fps / 6.0)))
        W, H = 384, 216
        GX = 6
        cw = W // GX

        raw_frames: List[np.ndarray] = []
        gray_frames: List[np.ndarray] = []
        blur_frames: List[np.ndarray] = []
        ts_list: List[float] = []
        idx = 0
        try:
            while cap.grab():
                t_cur = idx / float(fps)
                if max_t is not None and t_cur > float(max_t) + 1e-3:
                    break
                if t_cur + 1e-3 >= float(min_t) and idx % step == 0:
                    ok, bgr = cap.retrieve()
                    if ok and bgr is not None:
                        sm_u8 = cv2.resize(bgr, (W, H), interpolation=cv2.INTER_AREA)
                        raw_frames.append(sm_u8)
                        gray_frames.append(cv2.cvtColor(sm_u8, cv2.COLOR_BGR2GRAY))
                        blur_frames.append(cv2.GaussianBlur(sm_u8, (5, 5), 0).astype(np.float32))
                        ts_list.append(round(t_cur, 2))
                idx += 1
        finally:
            cap.release()

        n_fr = len(gray_frames)
        if n_fr < 6:
            return {
                "status": "NOT_RUN",
                "valid": False,
                "reason": "WINDOW_TOO_SHORT",
                "not_a_creative_pass": True,
                "frames": n_fr,
                "defects": [],
                "warnings": ["MOVING_CAM_OBJECT_QC_NOT_RUN: Too few frames in selected window."],
            }

        # Mask ONLY detected human face + upper-torso bounding boxes (never the full vertical column!) so tractor
        # hood/chassis/wheels directly underneath a seated driver remain fully monitored (TechLead Finding 2).
        human_masks: List[np.ndarray] = [np.zeros((H, W), dtype=np.uint8) for _ in range(n_fr)]
        bg_mask = np.ones((H, W), dtype=np.uint8) * 255
        det = cls._get_yunet_bg_detector(W, H)
        if det:
            with cls._YUNET_BG_LOCK:
                for fi_u, u8_fr in enumerate(raw_frames):
                    try:
                        _, faces = det.detect(u8_fr)
                    except Exception:
                        faces = None
                    if faces is not None and len(faces) > 0:
                        for f in faces:
                            if float(f[-1]) >= 0.60:
                                fx, fy, fw, fh = float(f[0]), float(f[1]), float(f[2]), float(f[3])
                                if fh >= H * 0.05:
                                    x0 = max(0, int(fx - 0.55 * fw))
                                    x1 = min(W, int(fx + 1.55 * fw))
                                    y0 = max(0, int(fy - 0.25 * fh))
                                    y1 = min(H, int(fy + 2.10 * fh))
                                    human_masks[fi_u][y0:y1, x0:x1] = 255
                                    bg_mask[y0:y1, x0:x1] = 0
        if int((bg_mask > 0).sum()) < int(0.30 * W * H):
            bg_mask[:, : int(W * 0.20)] = 255
            bg_mask[:, int(W * 0.80) :] = 255

        ones_mask = np.ones((H, W), dtype=np.uint8) * 255
        base_interior = np.zeros((H, W), dtype=np.uint8)
        base_interior[int(H * 0.08) : int(H * 0.92), int(W * 0.08) : int(W * 0.92)] = 255
        morph_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

        max_bg_res = 0.0
        max_blob_area = 0
        sustained_anom = 0
        peak_anom_t: Optional[float] = None
        consec_hi = 0
        cx_i, cy_i = W * 0.5, H * 0.5
        for i in range(2, n_fr):
            ga, gb = gray_frames[i - 2], gray_frames[i]
            pts_a = cv2.goodFeaturesToTrack(ga, maxCorners=260, qualityLevel=0.01, minDistance=6, mask=bg_mask)
            if pts_a is None or len(pts_a) < 12:
                consec_hi = 0
                continue
            pts_b, st_b, _ = cv2.calcOpticalFlowPyrLK(ga, gb, pts_a, None, winSize=(19, 19), maxLevel=3)
            if pts_b is None or st_b is None or int((st_b.ravel() == 1).sum()) < 10:
                consec_hi = 0
                continue
            gmask = st_b.ravel() == 1
            pa_g, pb_g = pts_a[gmask], pts_b[gmask]
            H_mat, inl_h = cv2.findHomography(pa_g, pb_g, cv2.RANSAC, 2.0)
            if H_mat is None or not np.all(np.isfinite(H_mat)):
                consec_hi = 0
                continue
            warped_a = cv2.warpPerspective(blur_frames[i - 2], H_mat, (W, H), flags=cv2.INTER_LINEAR)
            valid_w = cv2.warpPerspective(ones_mask, H_mat, (W, H), flags=cv2.INTER_NEAREST)
            diff_map = np.mean(np.abs(blur_frames[i] - warped_a), axis=2)

            # 2nd rigid depth-plane parallax tolerance (mirrors analyze_camera_trajectory):
            # A genuinely stationary object on a closer midground plane moves along the EXACT same pure camera
            # translation direction as the background (same sign, ratio 0.35..2.8x, zero roll/zoom distortion, low
            # perpendicular drift). An independently rolling vehicle moves against/off the camera vector or shears.
            cam_vec = pb_g - pa_g
            cam_dx = float(np.median(cam_vec[:, 0, 0]))
            cam_dy = float(np.median(cam_vec[:, 0, 1]))
            cam_mag = float(np.hypot(cam_dx, cam_dy))
            if cam_mag >= 1.2 and inl_h is not None:
                out_mask = (inl_h.ravel() == 0)
                if int(out_mask.sum()) >= 8:
                    po_a, po_b = pa_g[out_mask], pb_g[out_mask]
                    M2, _ = cv2.estimateAffinePartial2D(po_a, po_b, method=cv2.RANSAC, ransacReprojThreshold=2.0)
                    if M2 is not None and np.all(np.isfinite(M2)):
                        s2 = float(np.hypot(M2[0, 0], M2[1, 0]))
                        r2 = abs(float(np.degrees(np.arctan2(M2[1, 0], M2[0, 0]))))
                        dx2 = float(M2[0, 0] * cx_i + M2[0, 1] * cy_i + M2[0, 2] - cx_i)
                        dy2 = float(M2[1, 0] * cx_i + M2[1, 1] * cy_i + M2[1, 2] - cy_i)
                        # Project plane-2 translation onto unit camera motion vector
                        ux, uy = cam_dx / cam_mag, cam_dy / cam_mag
                        par_proj = dx2 * ux + dy2 * uy
                        perp_mag = abs(-dx2 * uy + dy2 * ux)
                        depth_ratio = par_proj / cam_mag
                        if (
                            0.96 <= s2 <= 1.04
                            and r2 <= 2.0
                            and 0.35 <= depth_ratio <= 2.8
                            and perp_mag <= max(2.0, 0.25 * cam_mag)
                        ):
                            H2 = np.vstack([M2, [0.0, 0.0, 1.0]]).astype(np.float64)
                            warped_2 = cv2.warpPerspective(blur_frames[i - 2], H2, (W, H), flags=cv2.INTER_LINEAR)
                            valid_2 = cv2.warpPerspective(ones_mask, H2, (W, H), flags=cv2.INTER_NEAREST)
                            diff_2 = np.mean(np.abs(blur_frames[i] - warped_2), axis=2)
                            both_v = (valid_w >= 250) & (valid_2 >= 250)
                            diff_map = np.where(both_v, np.minimum(diff_map, diff_2), diff_map)
                            valid_w = np.maximum(valid_w, valid_2)

            actor_here = cv2.bitwise_or(human_masks[i - 2], human_masks[i])
            eval_mask = (valid_w >= 250) & (base_interior > 0) & (actor_here == 0)
            anom_bin = ((diff_map > float(res_thresh)) & eval_mask).astype(np.uint8) * 255
            opened = cv2.morphologyEx(anom_bin, cv2.MORPH_OPEN, morph_k)
            n_lbl, labels_img, stats_cc, _ = cv2.connectedComponentsWithStats(opened, connectivity=8)
            frame_area = 0
            frame_res = 0.0
            for cc_i in range(1, n_lbl):
                area_cc = int(stats_cc[cc_i, cv2.CC_STAT_AREA])
                if area_cc > frame_area:
                    frame_area = area_cc
                    frame_res = float(np.mean(diff_map[labels_img == cc_i]))
            max_blob_area = max(max_blob_area, frame_area)
            max_bg_res = max(max_bg_res, frame_res)
            if frame_area >= 480 and frame_res >= (float(res_thresh) + 10.0):
                sustained_anom += 1
                if peak_anom_t is None:
                    peak_anom_t = ts_list[i]
                consec_hi += 1
            elif frame_area >= 240:
                consec_hi += 1
                if consec_hi >= 2:
                    sustained_anom += 1
                    if peak_anom_t is None:
                        peak_anom_t = ts_list[i]
            else:
                consec_hi = 0

        mc_defects: List[str] = []
        if sustained_anom > 0:
            mc_defects.append(
                f"DEFECT_MOVING_CAM_UNATTENDED_OBJECT_MOTION: Phát hiện vật thể/xe đỗ tự dịch chuyển độc lập với "
                f"chuyển động camera (max_residual={max_bg_res:.1f} > {res_thresh:.1f}, max_blob={max_blob_area}px tại {peak_anom_t}s)."
            )
        return {
            "status": "REJECT" if mc_defects else "PASS",
            "valid": True,
            "frames": n_fr,
            "window_s": [ts_list[0], ts_list[-1]],
            "max_bg_residual_l1": round(float(max_bg_res), 2),
            "max_bg_blob_area": int(max_blob_area),
            "sustained_anomalies": int(sustained_anom),
            "peak_anom_t": peak_anom_t,
            "defects": mc_defects,
            "warnings": [],
            "not_a_creative_pass": True,
        }

    @staticmethod
    def generate_qc_strip(
        clip_path: Path,
        output_path: Path,
        timestamps: Optional[List[float]] = None,
        label_prefix: str = ""
    ) -> Optional[Path]:
        """Xuất dải 4 khung hình kiểm chứng (0.5s, mid, end, tail) trên RAM để Gemini Agent duyệt thị giác."""
        clip_path = Path(clip_path)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        ts_list = timestamps or [0.5, 2.5, 5.0, 7.5]

        thumbs: List[Tuple[float, Image.Image]] = []
        cap = cv2.VideoCapture(str(clip_path))
        if cap.isOpened():
            try:
                fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
                if ts_list and max(ts_list) <= 20.0 and ts_list == sorted(ts_list):
                    targets = [(float(ts), max(0, int(round(max(0.0, float(ts)) * fps)))) for ts in ts_list]
                    t_ptr = 0
                    f_idx = 0
                    last_frame = None
                    while t_ptr < len(targets) and cap.grab():
                        if f_idx >= targets[t_ptr][1]:
                            ok, frame = cap.retrieve()
                            if ok and frame is not None:
                                last_frame = frame
                                rgb = cv2.cvtColor(
                                    cv2.resize(frame, (426, 240), interpolation=cv2.INTER_AREA),
                                    cv2.COLOR_BGR2RGB,
                                )
                                while t_ptr < len(targets) and f_idx >= targets[t_ptr][1]:
                                    thumbs.append((targets[t_ptr][0], Image.fromarray(rgb)))
                                    t_ptr += 1
                        f_idx += 1
                    # If clip slightly shorter than tail ts, clamp last valid frame for remaining tail markers
                    if t_ptr < len(targets) and last_frame is not None:
                        rgb = cv2.cvtColor(
                            cv2.resize(last_frame, (426, 240), interpolation=cv2.INTER_AREA),
                            cv2.COLOR_BGR2RGB,
                        )
                        while t_ptr < len(targets):
                            thumbs.append((targets[t_ptr][0], Image.fromarray(rgb)))
                            t_ptr += 1
                else:
                    for ts in ts_list:
                        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(ts)) * 1000.0)
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            rgb = cv2.cvtColor(
                                cv2.resize(frame, (426, 240), interpolation=cv2.INTER_AREA),
                                cv2.COLOR_BGR2RGB,
                            )
                            thumbs.append((ts, Image.fromarray(rgb)))
            finally:
                cap.release()

        if not thumbs:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                for idx, ts in enumerate(ts_list):
                    fp = tmp / f"t_{idx}.png"
                    subprocess.run(
                        ["ffmpeg", "-y", "-ss", str(max(0.0, ts)), "-i", str(clip_path), "-vframes", "1", str(fp)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if fp.exists() and fp.stat().st_size > 0:
                        with Image.open(fp) as im:
                            thumbs.append((ts, im.convert("RGB").resize((426, 240), Image.Resampling.LANCZOS)))

        if not thumbs:
            return None

        strip = Image.new("RGB", (426 * len(thumbs), 270), (16, 20, 28))
        draw = ImageDraw.Draw(strip)
        for idx, (ts, im) in enumerate(thumbs):
            x = idx * 426
            strip.paste(im, (x, 0))
            draw.rectangle([x, 240, x + 426, 270], fill=(28, 34, 46))
            draw.text((x + 10, 248), f"{label_prefix} t={ts:.2f}s".strip(), fill=(235, 240, 245))
        strip.save(output_path, quality=90)
        return output_path

    @classmethod
    def _get_haar_cascade(cls) -> Any:
        cascade_cls = getattr(cv2, "CascadeClassifier", None)
        if cascade_cls is None:
            return None
        haar_dir = getattr(getattr(cv2, "data", None), "haarcascades", "") or ""
        xml_path = haar_dir + "haarcascade_frontalface_default.xml"
        with cls._HAAR_LOCK:
            if cls._HAAR_CASCADE is not None and cls._HAAR_PATH == xml_path and isinstance(cls._HAAR_CASCADE, cascade_cls):
                return cls._HAAR_CASCADE
            try:
                cascade = cascade_cls(xml_path)
                if not hasattr(cascade, "empty") or not cascade.empty():
                    cls._HAAR_CASCADE = cascade
                    cls._HAAR_PATH = xml_path
                    return cascade
            except Exception:
                return None
        return None

    @classmethod
    def _detect_face_rects(cls, frame_bgr: np.ndarray) -> List[Tuple[int, int, int, int]]:
        """Dò khung mặt qua CascadeClassifier (cached singleton) hoặc fallback phân vùng da mặt YCrCb trên OpenCV 5+."""
        cascade = cls._get_haar_cascade()
        if cascade is not None:
            try:
                gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
                rects = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30))
                if rects is not None and len(rects) > 0:
                    return [(int(x), int(y), int(bw), int(bh)) for (x, y, bw, bh) in rects]
                return []
            except Exception:
                pass

        fh, fw = frame_bgr.shape[:2]
        ycrcb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2YCrCb)
        mask = cv2.inRange(
            ycrcb,
            np.array([25, 142, 77], dtype=np.uint8),
            np.array([245, 177, 118], dtype=np.uint8),
        )
        mask[int(fh * 0.78) :, :] = 0
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = max(900.0, fh * fw * 0.004)
        max_area = fh * fw * 0.35
        detected: List[Tuple[int, int, int, int]] = []
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            area = float(bw * bh)
            aspect = bw / max(1.0, float(bh))
            if min_area <= area <= max_area and 0.50 <= aspect <= 1.55 and bw >= 30 and bh >= 30:
                detected.append((int(x), int(y), int(bw), int(bh)))
        return detected

    @classmethod
    def analyze_actor_visual_consistency(
        cls,
        clip_path: Path,
        reference_image_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Gate 4B: Lấy mẫu tối đa 3 khung hình, dò mặt Haar Cascade và đo độ tương đồng HSV + LAB so với ảnh gốc."""
        cap = cv2.VideoCapture(str(clip_path))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        sampled_bgr: List[np.ndarray] = []

        if total_frames >= 3:
            indices = sorted({
                min(total_frames - 1, max(0, int(total_frames * 0.10))),
                min(total_frames - 1, int(total_frames * 0.50)),
                min(total_frames - 1, max(0, int(total_frames * 0.85))),
            })[:3]
            used_seq = False
            try:
                from studio_face import seq_frames as _sf
                if _sf.enabled():
                    fps_g4 = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
                    got_seq = _sf.frames_at(cap, indices, fps_g4)
                    if all(idx_g in got_seq for idx_g in indices):
                        sampled_bgr = [got_seq[idx_g] for idx_g in indices if got_seq[idx_g] is not None]
                        used_seq = len(sampled_bgr) == len(indices)
                    if not used_seq:
                        cap.release()
                        cap = cv2.VideoCapture(str(clip_path))
            except Exception:
                used_seq = False
            if not used_seq:
                sampled_bgr = []
                if hasattr(cap, "grab") and hasattr(cap, "retrieve") and max(indices) <= 720:
                    target_idx_set = set(indices)
                    max_target_idx = max(indices)
                    cur_i = 0
                    while cur_i <= max_target_idx and cap.grab():
                        if cur_i in target_idx_set:
                            ok, frm = cap.retrieve()
                            if ok and frm is not None:
                                sampled_bgr.append(frm)
                        cur_i += 1
                    if len(sampled_bgr) != len(indices):
                        sampled_bgr = []
                        cap.release()
                        cap = cv2.VideoCapture(str(clip_path))
                if not sampled_bgr:
                    for f_idx in indices:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
                        ok, frm = cap.read()
                        if ok and frm is not None:
                            sampled_bgr.append(frm)

        if not sampled_bgr:
            # Zero-buffer two-pass grab when container header omits CAP_PROP_FRAME_COUNT (avoids 1.5 GB RAM spike)
            cap.release()
            cap_cnt = cv2.VideoCapture(str(clip_path))
            n_grab = 0
            while cap_cnt.grab():
                n_grab += 1
            cap_cnt.release()
            if n_grab > 0:
                target_set = (
                    set(range(n_grab))
                    if n_grab <= 3
                    else {int(n_grab * 0.10), int(n_grab * 0.50), int(n_grab * 0.85)}
                )
                max_t = max(target_set)
                cap = cv2.VideoCapture(str(clip_path))
                f_cur = 0
                while f_cur <= max_t and cap.grab():
                    if f_cur in target_set:
                        ok, frm = cap.retrieve()
                        if ok and frm is not None:
                            sampled_bgr.append(frm)
                    f_cur += 1
                cap.release()
        else:
            cap.release()

        if not sampled_bgr:
            return {
                "frames_sampled": 0,
                "face_boxes": [],
                "max_faces_detected": 0,
                "hsv_hist_corr": None,
                "lab_similarity": None,
                "identity_similarity": None,
            }

        per_frame_boxes: List[List[Dict[str, float]]] = []
        for frm in sampled_bgr:
            fh, fw = frm.shape[:2]
            boxes: List[Dict[str, float]] = []
            rects = cls._detect_face_rects(frm)
            for (x, y, bw, bh) in rects:
                boxes.append({
                    "x_norm": round(float(np.clip(x / max(1, fw), 0.0, 1.0)), 4),
                    "y_norm": round(float(np.clip(y / max(1, fh), 0.0, 1.0)), 4),
                    "w_norm": round(float(np.clip(bw / max(1, fw), 0.0, 1.0)), 4),
                    "h_norm": round(float(np.clip(bh / max(1, fh), 0.0, 1.0)), 4),
                })
            per_frame_boxes.append(boxes)

        max_faces = max((len(b) for b in per_frame_boxes), default=0)
        if per_frame_boxes[0]:
            primary_boxes = per_frame_boxes[0]
        elif len(per_frame_boxes) >= 2 and per_frame_boxes[1]:
            primary_boxes = per_frame_boxes[1]
        else:
            primary_boxes = []

        hsv_corr_val: Optional[float] = None
        lab_sim_val: Optional[float] = None
        identity_sim_val: Optional[float] = None

        if reference_image_path is not None and Path(reference_image_path).is_file():
            try:
                ref_p = Path(reference_image_path)
                ref_k = cls._stat_cache_key(ref_p)
                ref_hist = ref_lab = None
                if ref_k is not None:
                    with cls._CACHE_LOCK:
                        cached_ref = cls._REF_VISUAL_CACHE.get(ref_k)
                        if cached_ref is not None:
                            cls._CACHE_STATS["ref_visual_hits"] += 1
                            ref_hist = cached_ref[0].copy()
                            ref_lab = cached_ref[1].copy()
                if ref_hist is None or ref_lab is None:
                    with Image.open(ref_p) as pil_ref:
                        ref_rgb = np.array(pil_ref.convert("RGB"))
                    ref_bgr = cv2.cvtColor(ref_rgb, cv2.COLOR_RGB2BGR)

                    ref_hsv = cv2.cvtColor(cv2.resize(ref_bgr, (160, 90)), cv2.COLOR_BGR2HSV)
                    ref_hist = cv2.calcHist([ref_hsv], [0, 1], None, [12, 12], [0, 180, 0, 256])
                    ref_hist = cv2.GaussianBlur(ref_hist, (3, 3), 0.8)
                    cv2.normalize(ref_hist, ref_hist, 0, 1, cv2.NORM_MINMAX)

                    ref_lab = cv2.cvtColor(cv2.resize(ref_bgr, (64, 36)), cv2.COLOR_BGR2LAB).astype(np.float32)
                    if ref_k is not None:
                        with cls._CACHE_LOCK:
                            cls._CACHE_STATS["ref_visual_misses"] += 1
                            if ref_k not in cls._REF_VISUAL_CACHE and len(cls._REF_VISUAL_CACHE) >= 512:
                                try:
                                    del cls._REF_VISUAL_CACHE[next(iter(cls._REF_VISUAL_CACHE))]
                                except StopIteration:
                                    pass
                            cls._REF_VISUAL_CACHE[ref_k] = (ref_hist.copy(), ref_lab.copy())

                hsv_corrs: List[float] = []
                lab_sims: List[float] = []
                for frm in sampled_bgr:
                    frm_hsv = cv2.cvtColor(cv2.resize(frm, (160, 90)), cv2.COLOR_BGR2HSV)
                    frm_hist = cv2.calcHist([frm_hsv], [0, 1], None, [12, 12], [0, 180, 0, 256])
                    frm_hist = cv2.GaussianBlur(frm_hist, (3, 3), 0.8)
                    cv2.normalize(frm_hist, frm_hist, 0, 1, cv2.NORM_MINMAX)
                    corr = float(np.clip(cv2.compareHist(ref_hist, frm_hist, cv2.HISTCMP_CORREL), -1.0, 1.0))
                    hsv_corrs.append(corr)

                    frm_lab = cv2.cvtColor(cv2.resize(frm, (64, 36)), cv2.COLOR_BGR2LAB).astype(np.float32)
                    mean_de = float(np.mean(np.linalg.norm(ref_lab - frm_lab, axis=2)))
                    lab_sims.append(float(np.clip(1.0 - (mean_de / 65.0), -1.0, 1.0)))

                hsv_corr_val = round(float(np.mean(hsv_corrs)), 4)
                lab_sim_val = round(float(np.mean(lab_sims)), 4)
                identity_sim_val = round(
                    float(np.clip(0.55 * hsv_corr_val + 0.45 * lab_sim_val, -1.0, 1.0)),
                    4,
                )
            except Exception:
                pass

        return {
            "frames_sampled": len(sampled_bgr),
            "face_boxes": primary_boxes,
            "max_faces_detected": max_faces,
            "hsv_hist_corr": hsv_corr_val,
            "lab_similarity": lab_sim_val,
            "identity_similarity": identity_sim_val,
        }

    @classmethod
    def _decode_pcm16k(cls, clip_path: Path) -> np.ndarray:
        """Mono 16 kHz float32 PCM of the clip's audio via ffmpeg (bounded stat-keyed LRU cache across Gate 5/5B/5C)."""
        p = Path(clip_path)
        ck = cls._stat_cache_key(p)
        if ck is not None:
            with cls._CACHE_LOCK:
                cached = cls._PCM16K_CACHE.get(ck)
                if cached is not None:
                    cls._CACHE_STATS["pcm16k_hits"] += 1
                    return cached.copy()
        res = _run_qc_subprocess(
            [
                "ffmpeg", "-v", "error", "-threads", "2", "-i", str(p),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
            ],
            capture_output=True,
        )
        raw_bytes = res.stdout[: (len(res.stdout) // 2) * 2] if res.stdout else b""
        pcm = (
            np.zeros(0, dtype=np.float32)
            if len(raw_bytes) < 2
            else (np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0)
        )
        if ck is not None:
            with cls._CACHE_LOCK:
                cls._CACHE_STATS["pcm16k_misses"] += 1
                if ck not in cls._PCM16K_CACHE and len(cls._PCM16K_CACHE) >= 64:
                    try:
                        del cls._PCM16K_CACHE[next(iter(cls._PCM16K_CACHE))]
                    except StopIteration:
                        pass
                cls._PCM16K_CACHE[ck] = pcm.copy()
        return pcm

    @classmethod
    def analyze_audio_signal_and_lipsync(
        cls,
        clip_path: Path,
        has_dialogue: bool,
        speech_start_s: Optional[float] = None,
        speech_end_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Gate 5B: Giải mã PCM 16kHz đo biên độ/clipping và đo chuyển động khẩu hình vùng mặt trung tâm."""
        samples = cls._decode_pcm16k(clip_path)
        if samples.size >= 1:
            rms = float(np.sqrt(np.mean(np.square(samples))))
            peak = float(np.max(np.abs(samples)))
            rms_dbfs = round(float(20.0 * np.log10(max(rms, 1e-5))), 2)
            peak_dbfs = round(float(20.0 * np.log10(max(peak, 1e-5))), 2)
            clipping_ratio = round(float(np.mean(np.abs(samples) >= 0.995)), 5)
        else:
            rms_dbfs = -100.0
            peak_dbfs = -100.0
            clipping_ratio = 0.0

        mouth_motion_energy: Optional[float] = None
        if has_dialogue:
            win_start = float(speech_start_s if speech_start_s is not None else 0.5)
            win_end = float(speech_end_s if speech_end_s is not None else 3.0)
            if win_end <= win_start + 0.15:
                win_end = win_start + 0.5

            cap = cv2.VideoCapture(str(clip_path))
            fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
            step = max(1, int(round(fps / 12.0)))
            roi_diffs: List[float] = []
            prev_roi: Optional[np.ndarray] = None
            idx = 0
            while cap.grab():
                t_s = idx / fps
                if t_s > win_end + (1.0 / fps):
                    break
                if t_s >= max(0.0, win_start) and (idx % step == 0):
                    ok, frm = cap.retrieve()
                    if not ok or frm is None:
                        idx += 1
                        continue
                    fh, fw = frm.shape[:2]
                    frm_roi = frm[int(fh * 0.20) : int(fh * 0.65), int(fw * 0.25) : int(fw * 0.75)]
                    roi = cv2.cvtColor(frm_roi, cv2.COLOR_BGR2GRAY).astype(np.float32)
                    if prev_roi is not None and prev_roi.shape == roi.shape:
                        roi_diffs.append(float(np.mean(np.abs(roi - prev_roi))))
                    prev_roi = roi
                idx += 1
            cap.release()
            mouth_motion_energy = round(float(np.mean(roi_diffs)), 4) if roi_diffs else 0.0

        return {
            "rms_dbfs": rms_dbfs,
            "peak_dbfs": peak_dbfs,
            "clipping_ratio": clipping_ratio,
            "mouth_motion_energy": mouth_motion_energy,
        }

    # ----------------- 3. HẬU KIỂM LỜI THOẠI NATIVE (GATE 5: ASR SPEECH QC) -----------------
    @staticmethod
    def _int_to_words(n: int) -> str:
        ones = [
            "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
            "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
        ]
        tens = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
        if n < 20:
            return ones[n]
        if n < 100:
            return tens[n // 10] + ("" if n % 10 == 0 else " " + ones[n % 10])
        if n < 1000:
            rem = n % 100
            return ones[n // 100] + " hundred" + ("" if rem == 0 else " " + FilmQCEngine._int_to_words(rem))
        if n < 10000:
            hi, lo = n // 100, n % 100
            if lo == 0 and n % 1000 == 0:
                return ones[n // 1000] + " thousand"
            return FilmQCEngine._int_to_words(hi) + " " + (FilmQCEngine._int_to_words(lo) if lo else "hundred")
        if n < 1000000:
            hi, lo = n // 1000, n % 1000
            return FilmQCEngine._int_to_words(hi) + " thousand" + ("" if lo == 0 else " " + FilmQCEngine._int_to_words(lo))
        return str(n)

    @classmethod
    def _normalize_asr_text(cls, text: str) -> str:
        """Chuẩn hóa chữ thường, từ tương đương Anh-Mỹ, từ ghép và số nguyên sang chữ tiếng Anh."""
        s = (text or "").lower()
        s = re.sub(r"(\d),(\d)", r"\1\2", s)
        s = re.sub(r"([a-z])(\d)", r"\1 \2", s)
        s = re.sub(r"(\d)([a-z])", r"\1 \2", s)
        s = re.sub(r"[^\w\s]", " ", s)
        replacements = {
            r"\bmum\b": "mom",
            r"\bniner\b": "nine",
            r"\bhundred and\b": "hundred",
            r"\bbe con(?:nective|active)\b": "beacon active",
            r"\bwalkaround\b": "walk around",
            r"\bpreflight\b": "pre flight",
            r"\boccrew\b": "occ crew",
            r"\bstanddown\b": "stand down",
            r"\bpiloting\b": "pilot in",
            r"\bmaam\b": "ma am",
            r"\bim\b": "i m",
            r"\bill\b": "i ll",
            r"\byoure\b": "you re",
            r"\bdont\b": "don t",
        }
        for pat, rep in replacements.items():
            s = re.sub(pat, rep, s)
        s = re.sub(r"\b(\d{1,6})\b", lambda m: cls._int_to_words(int(m.group(1))), s)
        return " ".join(s.split())

    @staticmethod
    def _align_compound_words(ref: str, hyp: str) -> Tuple[str, str]:
        """Align purely orthographic 2-word vs 1-word English compounds ('bay board' <-> 'bayboard', 'fire house' <-> 'firehouse')."""
        rw = ref.split()
        hw = hyp.split()
        if not rw or not hw:
            return ref, hyp
        r_pairs = {rw[i] + rw[i + 1]: f"{rw[i]} {rw[i + 1]}" for i in range(len(rw) - 1)}
        if r_pairs:
            hw = " ".join(r_pairs.get(w, w) for w in hw).split()
        h_set = set(hw)
        out_r: List[str] = []
        i = 0
        while i < len(rw):
            if i + 1 < len(rw) and (rw[i] + rw[i + 1]) in h_set and rw[i] not in h_set:
                out_r.append(rw[i] + rw[i + 1])
                i += 2
            else:
                out_r.append(rw[i])
                i += 1
        return " ".join(out_r), " ".join(hw)

    @classmethod
    def _to_digit_stream(cls, text: str) -> str:
        """Chuyển các chữ số & số đọc từng chữ số (seven-eight-one-niner-four / 781-904) về chuỗi từng chữ số."""
        s = (text or "").lower()
        s = re.sub(r"(\d),(\d)", r"\1\2", s)
        s = re.sub(r"[^\w\s]", " ", s)
        digit_words = {
            "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
            "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "niner": "9",
        }
        out_toks: List[str] = []
        for tok in s.split():
            if tok in digit_words:
                out_toks.append(digit_words[tok])
            elif tok.isdigit():
                out_toks.extend(list(tok))
            else:
                out_toks.append(tok)
        return " ".join(out_toks)

    # Lines of <=3 words: one wrong letter is a 33-50% WER, so compare characters instead (P1 S07 "the bet" / "the bed").
    SHORT_LINE_MAX_WORDS = 3
    SHORT_LINE_MIN_SIMILARITY = 0.75

    @staticmethod
    def _short_tokens(text: str) -> List[str]:
        """Lowercase and strip punctuation (apostrophes dropped, so "don't" stays one word)."""
        s = (text or "").lower().replace("'", "").replace("’", "")
        return [t for t in re.split(r"[^a-z0-9]+", s) if t]

    @staticmethod
    def _char_similarity(a: str, b: str) -> float:
        """1 - Levenshtein(a, b) / max(len); 1.0 means identical."""
        if a == b:
            return 1.0
        if not a or not b:
            return 0.0
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            for j, cb in enumerate(b, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
            prev = cur
        return 1.0 - prev[-1] / max(len(a), len(b))

    # ---- meaning guard (2026-11-26 review M2): fuzzy WER / character similarity let "I can" -> "I can't" pass at 0.833.
    # Negation, numbers and names are checked as required tokens BEFORE any fuzzy score is trusted.
    NEGATION_WORDS = frozenset("not no never nothing nobody none nowhere neither nor noone".split())
    # apostrophe-less contractions (ASR or authoring may drop the apostrophe); "wont" (a rare noun) reads as "won't"
    _NEG_CONTRACTIONS = {
        "cant": "can not", "cannot": "can not", "dont": "do not", "doesnt": "does not", "didnt": "did not",
        "isnt": "is not", "arent": "are not", "wasnt": "was not", "werent": "were not", "couldnt": "could not",
        "wouldnt": "would not", "shouldnt": "should not", "hasnt": "has not", "havent": "have not",
        "hadnt": "had not", "aint": "am not", "mustnt": "must not", "neednt": "need not", "shant": "shall not",
        "wont": "will not",
    }
    # ASR spells names loosely; compared on a sound key ("Bryce"/"Brice" 1.0, "Holden"/"Holton" 0.83, "Andre"/"Andrea"
    # 0.83) while "Andre" vs the "are" of a line that dropped the name stays 0.6
    NAME_MIN_SIMILARITY = 0.7

    @staticmethod
    def _sound_key(word: str) -> str:
        s = (word or "").lower().replace("ph", "f").replace("ck", "k")
        s = s.translate(str.maketrans({"c": "k", "y": "i", "z": "s", "d": "t", "q": "k"}))
        return re.sub(r"(.)\1+", r"\1", s)
    _NOT_NAMES = frozenset("i i'm i'll i've i'd ok okay god lord mr mrs ms dr".split())

    _NEG_SKIP_WORDS = frozenset(
        "a an the to be been being do does did have has had am is are was were will would shall should "
        "can could may might must just really ever even still please so very".split()
    )
    _LEXICAL_CLAUSE_SPLIT_RE = re.compile(r"[.!?;:]+|\b(?:but|and|or|while|whereas|yet|though|although|then)\b")

    @classmethod
    def _expand_negation_text(cls, text: str) -> str:
        s = (text or "").lower().replace("’", "'")
        s = re.sub(r"(\d),(\d)", r"\1\2", s)
        s = re.sub(r"\bcan't\b", "can not", s)
        s = re.sub(r"\bwon't\b", "will not", s)
        s = re.sub(r"\bshan't\b", "shall not", s)
        s = re.sub(r"\bain't\b", "am not", s)
        s = re.sub(r"n't\b", " not", s)
        s = re.sub(r"\b(\d{1,6})\b", lambda m: cls._int_to_words(int(m.group(1))), s)
        return s

    @classmethod
    def _negation_tokens(cls, text: str) -> List[str]:
        s = cls._expand_negation_text(text)
        toks = [t for t in re.split(r"[^a-z]+", s) if t]
        out: List[str] = []
        for t in toks:
            out.extend(cls._NEG_CONTRACTIONS.get(t, t).split())
        return [t for t in out if t in cls.NEGATION_WORDS]

    @classmethod
    def _negation_targets(cls, text: str) -> List[List[str]]:
        """Per negation token, up to 2 sound-keyed content words it negates in the same clause
        (coalescing bare 'No.' interjections so 'No, I will go.' == 'No. I will go.', and expanding digits)."""
        s = cls._expand_negation_text(text)
        s = re.sub(r"(^|[.!?;:]\s*)no\s*[.!?;:]+(?=\s+[a-z])", r"\1no,", s)
        s = re.sub(r"[^a-z.!?;:\s]+", " ", s)
        targets: List[List[str]] = []
        skip = cls._NEG_SKIP_WORDS | cls.NEGATION_WORDS
        for raw_cl in cls._LEXICAL_CLAUSE_SPLIT_RE.split(s):
            words: List[str] = []
            for t in raw_cl.split():
                words.extend(cls._NEG_CONTRACTIONS.get(t, t).split())
            for i, w in enumerate(words):
                if w not in cls.NEGATION_WORDS:
                    continue
                post = [cls._sound_key(words[j]) for j in range(i + 1, len(words)) if words[j] not in skip][:2]
                if not post:
                    prev = next((words[j] for j in range(i - 1, -1, -1) if words[j] not in cls.NEGATION_WORDS), w)
                    post = [cls._sound_key(prev)]
                targets.append(post)
        return targets

    _SCALE_WORDS = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
    _TEENS_TENS_WORDS = frozenset(
        "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen "
        "twenty thirty forty fifty sixty seventy eighty ninety".split()
    )

    @classmethod
    def _digit_tokens(cls, text: str) -> List[str]:
        """Digit-by-digit stream ("seven eight one" == "781"); scale/tens/teen words and decimal points ("1.5" ==
        "one point five" != "15"; "twenty one" != "fifty one") stay distinct."""
        s = (text or "").lower()
        s = re.sub(r"(\d),(\d)", r"\1\2", s)
        s = re.sub(r"(\d)\.(\d)", r"\1 point \2", s)
        s = re.sub(r"\ba (hundred|thousand|million|billion)\b", r"one \1", s)
        keep = set(cls._SCALE_WORDS) | {"point"} | cls._TEENS_TENS_WORDS
        return [t for t in cls._to_digit_stream(s).split() if t.isdigit() or t in keep]

    @classmethod
    def _number_groups(cls, text: str) -> List[List[float]]:
        """Contiguous number groups of ``text`` separated by non-number lexical words.
        'Read 1 before the bell and 11 after' -> [[1.0], [11.0]]; 'Read one one ... and one' -> [[1.0, 1.0], [1.0]];
        'Code 781 904' -> [[781.0, 904.0]]; 'a hundred and twenty' -> [[120.0]]."""
        small = {w: i for i, w in enumerate(
            "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
            "seventeen eighteen nineteen".split())}
        small["oh"] = 0
        tens = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
        s = re.sub(r"(\d),(\d)", r"\1\2", (text or "").lower())
        s = re.sub(r"\ba (hundred|thousand|million|billion)\b", r"one \1", s)
        groups: List[List[float]] = []
        cur_group: List[float] = []
        state = {"total": 0.0, "cur": 0.0, "last": None}   # last: small / tens / digit / scale / None

        def flush() -> None:
            if state["last"] is not None:
                cur_group.append(state["total"] + state["cur"])
            state.update(total=0.0, cur=0.0, last=None)

        def close_group() -> None:
            nonlocal cur_group
            flush()
            if cur_group:
                groups.append(cur_group)
                cur_group = []

        toks = re.findall(r"\d+(?:\.\d+)?|[a-z]+", s)
        i = 0
        while i < len(toks):
            tok = toks[i]
            last = state["last"]
            if tok == "oh":
                prev_num = last is not None or bool(cur_group)
                next_num = i + 1 < len(toks) and (toks[i + 1][0].isdigit() or toks[i + 1] in small or toks[i + 1] in tens)
                if not (prev_num and next_num):
                    close_group()
                    i += 1
                    continue
            if tok == "point" and last in ("small", "tens", "digit") and i + 1 < len(toks):
                frac_digits: List[str] = []
                j = i + 1
                while j < len(toks):
                    nt = toks[j]
                    if nt.isdigit():
                        frac_digits.append(nt)
                    elif nt in small and small[nt] < 10:
                        frac_digits.append(str(small[nt]))
                    else:
                        break
                    j += 1
                if frac_digits:
                    base = state["total"] + state["cur"]
                    cur_group.append(float(f"{int(round(base))}.{''.join(frac_digits)}"))
                    state.update(total=0.0, cur=0.0, last=None)
                    i = j
                    continue
            if tok[0].isdigit():            # "5 thousand" == "five thousand"
                flush()
                state.update(cur=float(tok), last="digit")
            elif tok in small:
                if last in ("small", "digit") or (last == "tens" and (small[tok] >= 10 or small[tok] == 0)):
                    flush()
                state["cur"] += small[tok]
                state["last"] = "small"
            elif tok in tens:
                if last in ("small", "tens", "digit"):
                    flush()
                state["cur"] += tens[tok]
                state["last"] = "tens"
            elif tok in cls._SCALE_WORDS and last is not None:
                scale = cls._SCALE_WORDS[tok]
                if scale == 100:
                    state["cur"] = (state["cur"] or 1) * 100
                else:
                    state["total"] += (state["cur"] or 1) * scale
                    state["cur"] = 0.0
                state["last"] = "scale"
            elif tok == "and" and last == "scale":
                pass
            else:
                close_group()
            i += 1
        close_group()
        return groups

    @classmethod
    def _number_values(cls, text: str) -> List[float]:
        """Numbers of ``text`` as values: "1,500" == "one thousand five hundred" == 1500; "1.5" == "one point five";
        "seven eight" is two numbers (7, 8) while "twenty one" is 21."""
        return [v for grp in cls._number_groups(text) for v in grp]

    _LETTER_DESIGNATOR_HOMOPHONES: Dict[str, Tuple[str, ...]] = {
        "a": ("a", "ay"),
        "b": ("b", "be", "bee"),
        "c": ("c", "see", "sea", "cee"),
        "d": ("d", "dee"),
        "e": ("e", "ee"),
        "f": ("f", "ef", "eff"),
        "g": ("g", "gee"),
        "h": ("h", "aitch"),
        "i": ("i", "eye"),
        "j": ("j", "jay"),
        "k": ("k", "kay"),
        "l": ("l", "el", "ell"),
        "m": ("m", "em"),
        "n": ("n", "en"),
        "o": ("o", "oh"),
        "p": ("p", "pee", "pea"),
        "q": ("q", "cue", "queue"),
        "r": ("r", "are", "ar"),
        "s": ("s", "es", "ess"),
        "t": ("t", "tee", "tea"),
        "u": ("u", "you"),
        "v": ("v", "vee"),
        "x": ("x", "ex"),
        "y": ("y", "why", "wye"),
        "z": ("z", "zee", "zed"),
    }

    @classmethod
    def _align_spoken_homophones(cls, ref: str, hyp: str) -> Tuple[str, str]:
        """Align purely acoustic clitic & single-letter designator homophones for WER when ``asr_currency_norm_v1`` is ON."""
        rw = ref.split()
        hw = hyp.split()
        if not rw or not hw:
            return ref, hyp
        clitic_map = {
            ("you", "re"): {"your"},
            ("they", "re"): {"their", "there"},
            ("it", "s"): {"its"},
            ("who", "s"): {"whose"},
        }
        # Collapse 2-token clitics to the 1-token homophone only when the other side contains that homophone.
        def _collapse(seq: List[str], other_set: set) -> List[str]:
            out: List[str] = []
            idx = 0
            while idx < len(seq):
                pair = (seq[idx], seq[idx + 1]) if idx + 1 < len(seq) else None
                if pair in clitic_map:
                    matched = next((cand for cand in clitic_map[pair] if cand in other_set), None)
                    if matched:
                        out.append(matched)
                        idx += 2
                        continue
                out.append(seq[idx])
                idx += 1
            return out

        rw = _collapse(rw, set(hw))
        hw = _collapse(hw, set(rw))
        # Align single-word pure acoustic homophones ("cent" <-> "scent", "cents" <-> "scents").
        word_homophone_sets = (
            frozenset({"cent", "scent"}),
            frozenset({"cents", "scents"}),
        )
        rw_set, hw_set = set(rw), set(hw)
        for hset in word_homophone_sets:
            if len(hset & rw_set) == 1 and len(hset & hw_set) == 1 and (hset & rw_set) != (hset & hw_set):
                canon = next(iter(hset & rw_set))
                hw = [canon if tok in hset else tok for tok in hw]
        # Align single-letter designator homophone immediately after the same anchor word ("cabinet b" <-> "cabinet be").
        for r_idx, r_tok in enumerate(rw):
            if len(r_tok) == 1 and r_tok in cls._LETTER_DESIGNATOR_HOMOPHONES and r_idx > 0:
                anchor_key = cls._sound_key(rw[r_idx - 1])
                homos = set(cls._LETTER_DESIGNATOR_HOMOPHONES[r_tok])
                for h_idx in range(1, len(hw)):
                    if hw[h_idx] in homos and hw[h_idx] != r_tok:
                        if cls._char_similarity(anchor_key, cls._sound_key(hw[h_idx - 1])) >= 0.70:
                            hw[h_idx] = r_tok
                            break
        return " ".join(rw), " ".join(hw)

    @staticmethod
    def _ordinal_suffix(n: int) -> str:
        if 11 <= (n % 100) <= 13:
            return f"{n}th"
        return f"{n}" + {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")

    @staticmethod
    def _ordinal_values(text: str) -> List[int]:
        """Extract explicit ordinal tokens (`1st`, `2nd`, `3rd`, `4th`, `28th`, ...) as integer ranks."""
        return [int(m.group(1)) for m in re.finditer(r"\b(\d+)(?:st|nd|rd|th)\b", text or "", flags=re.IGNORECASE)]

    @classmethod
    def _expand_currency_shorthand(cls, text: str) -> str:
        """Expand `$10k` / `$37.8k` / `10k dollars` and clock meridiem (`A.M.` / `6am`) before ASR/number comparison."""
        def _k_repl(m: re.Match) -> str:
            val = int(round(float(m.group(1)) * 1000.0))
            return str(val)

        def _preserve_case(src: str, dst: str) -> str:
            if src.isupper():
                return dst.upper()
            if src and src[0].isupper():
                return dst[0].upper() + dst[1:]
            return dst

        s = text or ""
        s = re.sub(r"\$\s*(\d+(?:\.\d+)?)\s*[kK]\b", _k_repl, s)
        s = re.sub(r"\b(\d+(?:\.\d+)?)\s*[kK](?=\s+(?:dollars?|bucks?|usd)\b)", _k_repl, s, flags=re.IGNORECASE)
        # Normalize meridiem abbreviations ("six A.M." / "6 a.m." / "6am" -> "six am" / "6 am") so "A.M." isn't parsed as proper name 'A'.
        s = re.sub(r"\b([aApP])\.\s*([mM])\.(?=\s|$|[,;!?])", lambda m: f"{m.group(1).lower()}{m.group(2).lower()}", s)
        s = re.sub(r"\b(\d{1,2})\s*([aApP])\.?\s*([mM])\.?(?=\s|$|[.,;!?])", lambda m: f"{m.group(1)} {m.group(2).lower()}{m.group(3).lower()}", s)
        # Normalize honorific abbreviations ("Dr." <-> "Doctor", "Mrs." <-> "Missus", "Mr." <-> "Mister", "St. <Name>" <-> "Saint <Name>").
        s = re.sub(r"\b[dD]r\.(?=\s|$|[,;!?])", "Doctor", s)
        s = re.sub(r"\b[mM]rs\.(?=\s|$|[,;!?])", "Missus", s)
        s = re.sub(r"\b[mM]r\.(?=\s|$|[,;!?])", "Mister", s)
        s = re.sub(r"\b[sS]t\.(?=\s+[A-Z])", "Saint", s)
        # Normalize sibilant singular possessives ("Marcus's" <-> "Marcus'") so ASR punctuation stripping doesn't emit a stray "s" token.
        s = re.sub(r"\b([A-Za-z]{2,}s)[’']s\b", r"\1'", s)
        # Normalize spelled ordinals to explicit ordinal tokens (`28th`, `4th`) WITHOUT stripping ordinal suffixes
        # to bare cardinals, so `"fourth tablet"` (`4th`) never collapses onto `"four tablets"` (`4`).
        tens_val = {
            "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
            "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
        }
        ord_units = {
            "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
        }
        ord_single = {
            "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
            "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
            "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18, "nineteenth": 19,
            "twentieth": 20, "thirtieth": 30, "fortieth": 40, "fiftieth": 50,
            "sixtieth": 60, "seventieth": 70, "eightieth": 80, "ninetieth": 90,
        }
        cal_cardinals = {
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
            "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
        }
        scale_coeff = {
            "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
            "seventeen": 17, "eighteen": 18, "nineteen": 19,
        }
        tens_pat = "|".join(tens_val.keys())
        ord_units_pat = "|".join(ord_units.keys())
        ord_single_pat = "|".join(ord_single.keys())
        coeff_pat = "|".join(scale_coeff.keys())
        months_pat = r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"

        def _parse_scale_prefix(th_c: Optional[str], hu_c: Optional[str]) -> int:
            total = 0
            if th_c:
                total += scale_coeff[th_c.lower()] * 1000
            if hu_c:
                total += scale_coeff[hu_c.lower()] * 100
            return total

        # Full compound ordinals including hundreds/thousands prefixes
        # ("East One Hundred Twenty-First Street" -> "East 121st Street", "one hundred fourth" -> "104th",
        #  "two hundred and third" -> "203rd", "one thousand two hundred thirty-fourth" -> "1234th")
        s = re.sub(
            rf"\b(?:({coeff_pat})\s+thousand(?:\s+and)?\s+)?(?:({coeff_pat})\s+hundred(?:\s+and)?\s+)?({tens_pat})[-\s]+({ord_units_pat})\b",
            lambda m: cls._ordinal_suffix(
                _parse_scale_prefix(m.group(1), m.group(2))
                + tens_val[m.group(3).lower()]
                + ord_units[m.group(4).lower()]
            ),
            s,
            flags=re.IGNORECASE,
        )
        # Scale-prefixed ordinals ending in first/second/third or fourth..ninetieth ("one hundred fourth" -> "104th", "two hundred and first" -> "201st")
        ord_with_123 = {**ord_single, "first": 1, "second": 2, "third": 3}
        s = re.sub(
            rf"\b(?:({coeff_pat})\s+thousand(?:\s+and)?\s+(?:({coeff_pat})\s+hundred(?:\s+and)?\s+)?|({coeff_pat})\s+hundred(?:\s+and)?\s+)({'|'.join(ord_with_123.keys())})\b",
            lambda m: cls._ordinal_suffix(
                _parse_scale_prefix(m.group(1), m.group(2) or m.group(3))
                + ord_with_123[m.group(4).lower()]
            ),
            s,
            flags=re.IGNORECASE,
        )
        # Exact scale ordinals ("one hundredth" -> "100th", "two thousandth" -> "2000th", "hundredth" -> "100th")
        s = re.sub(
            rf"\b(?:({coeff_pat})\s+)?(hundred|thousand)th\b",
            lambda m: cls._ordinal_suffix(
                (scale_coeff[m.group(1).lower()] if m.group(1) else 1)
                * (1000 if m.group(2).lower() == "thousand" else 100)
            ),
            s,
            flags=re.IGNORECASE,
        )
        # Explicit calendar date equivalence ("November first" / "November twenty-eight" / "November 28" <-> "November 28th")
        s = re.sub(
            rf"\b({months_pat})\s+(?:the\s+)?(first|second|third)\b",
            lambda m: f"{m.group(1)} {cls._ordinal_suffix(ord_units[m.group(2).lower()])}",
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            rf"\b({months_pat})\s+(?:the\s+)?(twenty|thirty)[-\s]+(one|two|three|four|five|six|seven|eight|nine)\b",
            lambda m: (
                f"{m.group(1)} {cls._ordinal_suffix(tens_val[m.group(2).lower()] + cal_cardinals[m.group(3).lower()])}"
                if (tens_val[m.group(2).lower()] + cal_cardinals[m.group(3).lower()]) <= 31
                else m.group(0)
            ),
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            rf"\b({months_pat})\s+(?:the\s+)?({'|'.join(cal_cardinals.keys())})\b(?!\s+(?:hundred|thousand|million|billion)\b)",
            lambda m: f"{m.group(1)} {cls._ordinal_suffix(cal_cardinals[m.group(2).lower()])}",
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            rf"\b({months_pat})\s+(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\b",
            lambda m: f"{m.group(1)} {cls._ordinal_suffix(int(m.group(2)))}" if 1 <= int(m.group(2)) <= 31 else m.group(0),
            s,
            flags=re.IGNORECASE,
        )
        # Standalone spelled ordinals ("fourth" -> "4th", "twentieth" -> "20th") keep ordinal identity
        s = re.sub(
            rf"\b({ord_single_pat})\b",
            lambda m: cls._ordinal_suffix(ord_single[m.group(1).lower()]),
            s,
            flags=re.IGNORECASE,
        )
        # Normalize British/Commonwealth Whisper spellings to US English while preserving original capitalization
        # so proper names like "Mr. Grey" -> "Mister Gray" retain their capital letter for required-name checks.
        uk_to_us = {
            "defence": "defense",
            "defences": "defenses",
            "offence": "offense",
            "offences": "offenses",
            "licence": "license",
            "licences": "licenses",
            "cancelled": "canceled",
            "cancelling": "canceling",
            "counsellor": "counselor",
            "counsellors": "counselors",
            "cheque": "check",
            "cheques": "checks",
            "grey": "gray",
            "honour": "honor",
            "favour": "favor",
            "behaviour": "behavior",
            "centre": "center",
            "metre": "meter",
        }
        s = re.sub(
            r"\b(" + "|".join(uk_to_us.keys()) + r")\b",
            lambda m: _preserve_case(m.group(1), uk_to_us[m.group(1).lower()]),
            s,
            flags=re.IGNORECASE,
        )
        return s

    @staticmethod
    def _strip_currency_units(text: str) -> str:
        s = re.sub(r"\b(?:dollars?|cents?|bucks?|usd)\b", " ", text or "", flags=re.IGNORECASE)
        s = re.sub(r"\band\b(?=\s+\d)", " ", s, flags=re.IGNORECASE)
        return " ".join(s.split())

    @staticmethod
    def _values_equivalent(a: List[float], b: List[float], *, allow_currency_cents: bool = False) -> bool:
        """True when ordered number sequences ``a`` and ``b`` match, allowing 4-digit years/numbers (e.g. 2024 <->
        [20, 24], 2005 <-> [20, 0, 5], 1500 <-> [15, 0] disallowed unless hundred) spoken as two-digit parts."""

        def _match_seq(xs: List[float], ys: List[float], ix: int = 0, iy: int = 0) -> bool:
            if ix == len(xs) and iy == len(ys):
                return True
            if ix >= len(xs) or iy >= len(ys):
                return False
            x, y = xs[ix], ys[iy]
            if abs(x - y) < 1e-6 and _match_seq(xs, ys, ix + 1, iy + 1):
                return True
            if allow_currency_cents:
                # Spoken decimal/clock/shorthand pairs:
                # $2.40 (2.4) <-> [2, 40]; 3.15 <-> [3, 15]; 37.8 <-> [37, 8]
                for one, seq, i2, adv in ((x, ys, iy, True), (y, xs, ix, False)):
                    if one != int(one) and one >= 0.0 and i2 + 1 < len(seq):
                        whole = float(int(one))
                        frac_str = f"{one:.4f}".rstrip("0").split(".")[1] if "." in f"{one:.4f}".rstrip("0") else ""
                        cents = float(int(round((one - whole) * 100.0)))
                        raw_frac = float(int(frac_str)) if frac_str.isdigit() else -1.0
                        if abs(seq[i2] - whole) < 1e-6 and (
                            (1.0 <= cents <= 99.0 and abs(seq[i2 + 1] - cents) < 1e-6)
                            or (raw_frac >= 0.0 and abs(seq[i2 + 1] - raw_frac) < 1e-6)
                        ):
                            if (_match_seq(xs, ys, ix + 1, iy + 2) if adv else _match_seq(xs, ys, ix + 2, iy + 1)):
                                return True
                # 3-digit integer spoken as (hundreds_digit, two_digit_rem): 525 <-> [5, 25], 240 <-> [2, 40], 423 <-> [4, 23]
                for one, seq, i2, adv in ((x, ys, iy, True), (y, xs, ix, False)):
                    if one == int(one) and 101 <= int(one) <= 999 and int(one) % 100 != 0:
                        hi3, lo3 = int(one) // 100, int(one) % 100
                        if lo3 >= 10 and i2 + 1 < len(seq) and abs(seq[i2] - hi3) < 1e-6 and abs(seq[i2 + 1] - lo3) < 1e-6:
                            if (_match_seq(xs, ys, ix + 1, iy + 2) if adv else _match_seq(xs, ys, ix + 2, iy + 1)):
                                return True
                        if 1 <= lo3 <= 9 and i2 + 2 < len(seq) and abs(seq[i2] - hi3) < 1e-6 and abs(seq[i2 + 1]) < 1e-6 and abs(seq[i2 + 2] - lo3) < 1e-6:
                            if (_match_seq(xs, ys, ix + 1, iy + 3) if adv else _match_seq(xs, ys, ix + 3, iy + 1)):
                                return True
            # x is a multi-digit integer spoken digit-by-digit (e.g. 781 <-> [7, 8, 1], 904 <-> [9, 0, 4])
            for one, seq, i1, i2, adv in ((x, ys, ix, iy, True), (y, xs, iy, ix, False)):
                if one == int(one) and int(one) >= 10:
                    digs = [float(ch) for ch in str(int(one))]
                    if i2 + len(digs) <= len(seq) and all(abs(seq[i2 + k] - digs[k]) < 1e-6 for k in range(len(digs))):
                        if (_match_seq(xs, ys, ix + 1, iy + len(digs)) if adv else _match_seq(xs, ys, ix + len(digs), iy + 1)):
                            return True
            # x is 4-digit integer spoken as (hi, lo) or (hi, 0, lo) in ys
            for one, seq, i1, i2, adv in ((x, ys, ix, iy, True), (y, xs, iy, ix, False)):
                if one == int(one) and 1001 <= int(one) <= 9999 and int(one) % 100 != 0:
                    hi, lo = int(one) // 100, int(one) % 100
                    if lo >= 10 and i2 + 1 < len(seq) and seq[i2] == hi and seq[i2 + 1] == lo:
                        if (_match_seq(xs, ys, ix + 1, iy + 2) if adv else _match_seq(xs, ys, ix + 2, iy + 1)):
                            return True
                    if 1 <= lo <= 9 and i2 + 2 < len(seq) and seq[i2] == hi and seq[i2 + 1] == 0 and seq[i2 + 2] == lo:
                        if (_match_seq(xs, ys, ix + 1, iy + 3) if adv else _match_seq(xs, ys, ix + 3, iy + 1)):
                            return True
            return False

        return _match_seq(a, b)

    @classmethod
    def _repeat_words(cls, text: str) -> List[str]:
        """Tokens for whole-line repeat detection: numbers expanded to words, contractions preserved ("can't")."""
        s = re.sub(r"(\d),(\d)", r"\1\2", (text or "").lower().replace("’", "'"))
        out: List[str] = []
        for t in re.findall(r"\d+(?:\.\d+)?|[a-z]+(?:'[a-z]+)*", s):
            if t.isdigit() and len(t) <= 6:
                out.extend(cls._int_to_words(int(t)).split())
            else:
                out.append(t)
        return out

    @classmethod
    def _repeat_chunks(cls, expected: str, transcript: str) -> Optional[List[str]]:
        """When ``transcript`` consists of ``k >= 2`` back-to-back near-copies of ``expected``, return the ``k``
        normalised chunk strings; else ``None``."""
        ref_toks = cls._repeat_words(expected)
        hyp_toks = cls._repeat_words(transcript)
        n_ref, n_hyp = len(ref_toks), len(hyp_toks)
        if not n_ref or n_hyp < 2 * n_ref * 0.85:
            return None
        ref_s = " ".join(ref_toks)
        ref_neg_n = len(cls._negation_tokens(expected))
        k_cand = max(2, round(n_hyp / n_ref))
        for k in (k_cand, k_cand - 1, k_cand + 1):
            if k < 2 or not (0.85 * k * n_ref <= n_hyp <= 1.2 * k * n_ref):
                continue
            bounds = [round(idx * n_hyp / k) for idx in range(k + 1)]
            chunks: List[str] = []
            ok_chunks = True
            for j in range(k):
                if bounds[j + 1] <= bounds[j]:
                    ok_chunks = False
                    break
                chunk_s = " ".join(hyp_toks[bounds[j]:bounds[j + 1]])
                if (cls._char_similarity(ref_s, chunk_s) < cls.SHORT_LINE_MIN_SIMILARITY
                        or len(cls._negation_tokens(chunk_s)) != ref_neg_n):
                    ok_chunks = False
                    break
                chunks.append(chunk_s)
            if ok_chunks:
                return chunks
        return None

    @classmethod
    def _repeat_count(cls, expected: str, transcript: str) -> int:
        """How many times the whole line was actually repeated back-to-back (k >= 2 only when k normalised chunks each
        match the expected line and keep its negation count)."""
        chunks = cls._repeat_chunks(expected, transcript)
        return len(chunks) if chunks is not None else 1

    # sentence-initial words that are not names even when a comma follows
    _VOCATIVE_NOT_NAMES = frozenset(
        "well yes yeah yep no nope okay ok oh ah hey look listen now so please sorry thanks thank right fine wait "
        "come go see honey baby darling sweetheart son dad mom mama papa sir ma'am folks guys everyone man boy girl "
        "friends brother sister kids still and but then here there first second finally again besides anyway "
        "meanwhile also however alright good great amen lord god".split())

    @classmethod
    def _name_tokens(cls, text: str) -> List[str]:
        """Proper names, lower-cased: capitalised words that do not start a sentence, plus a sentence-initial
        capitalised word used as a vocative ("Andre, we need ..."; not "Well," / "Listen,")."""
        out: List[str] = []
        sentence_start = True
        toks = re.findall(r"[A-Za-z][A-Za-z'’\-]*|[.!?,]", text or "")
        for i, raw in enumerate(toks):
            if raw in ".!?":
                sentence_start = True
                continue
            if raw == ",":
                continue
            word = raw.strip("'’-")
            low = word.lower().replace("’", "'")
            vocative = (sentence_start and i + 1 < len(toks) and toks[i + 1] == ","
                        and low not in cls._VOCATIVE_NOT_NAMES)
            if word and word[0].isupper() and (not sentence_start or vocative) and low not in cls._NOT_NAMES:
                out.append(low)
            sentence_start = False
        return out

    @classmethod
    def meaning_guard(cls, expected: str, transcript: str,
                      required_names: Optional[List[str]] = None,
                      *, _allow_repeat: bool = True, world_rules: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Required-token check run before fuzzy matching: negation polarity, numbers and names of ``expected``
        must survive in ``transcript``. ``passed`` False with ``reasons`` (NEGATION_MISMATCH, NUMBER_MISMATCH,
        NAME_MISSING) means the line changed meaning, whatever its WER. "7" and "seven" are the same number."""
        if _allow_repeat:
            chunks = cls._repeat_chunks(expected, transcript)
            if chunks is not None:
                chunk_reasons = list(dict.fromkeys(
                    r
                    for ch in chunks
                    for r in cls.meaning_guard(expected, ch, required_names=required_names, _allow_repeat=False,
                                               world_rules=world_rules)["reasons"]
                ))
                return {"passed": not chunk_reasons, "reasons": chunk_reasons}
        reasons: List[str] = []
        reps = {1}
        neg_expected, neg_transcript = expected, transcript
        if (world_rules or {}).get("gap_g7_v1") is True:
            # A contraction is expanded only where the other side says the expanded form ("family's" vs "family
            # is"); a possessive the other side drops ("John's" vs "John") keeps its mismatch.
            expansions = {"s": ("is", "has"), "re": ("are",), "m": ("am",), "ve": ("have",),
                          "ll": ("will", "shall"), "d": ("would", "had")}

            tok_re = re.compile(r"\w+(?:'\w+)?|[.!?;]")

            def norm(tok: str) -> str:
                return "|" if tok in ".!?;" else tok      # sentence boundary: an expansion never crosses it

            def expand(text: str, other: str) -> str:
                # Positional: the expanded form must appear in ``other`` with the SAME neighbours (word before, word
                # after, sentence boundaries included), so "John is" in another sentence cannot launder "John's".
                low = text.lower().replace("’", "'")
                hay = " " + " ".join(norm(t) for t in tok_re.findall(other.lower().replace("’", "'"))) + " "
                found = list(tok_re.finditer(low))
                out, last = [], 0
                for i, m in enumerate(found):
                    c = re.fullmatch(r"(\w+)'(s|re|m|ve|ll|d)", m[0])
                    if not c:
                        continue
                    prev = [norm(found[i - 1][0])] if i > 0 else []
                    nxt = [norm(found[i + 1][0])] if i + 1 < len(found) else []
                    for full in expansions[c[2]]:
                        if " " + " ".join(prev + [c[1], full] + nxt) + " " in hay:
                            out.append(low[last:m.start()] + c[1] + " " + full)
                            last = m.end()
                            break
                return "".join(out) + low[last:]

            neg_expected, neg_transcript = expand(expected, transcript), expand(transcript, expected)
        ref_neg, hyp_neg = cls._negation_tokens(neg_expected), cls._negation_tokens(neg_transcript)
        r_n, h_n = len(ref_neg), len(hyp_neg)
        if not any(h_n == r_n * k for k in reps):     # "not" -> "not not" in a line said once flips the meaning
            reasons.append(f"NEGATION_MISMATCH: expected {r_n} negation(s) {ref_neg}, heard {h_n} {hyp_neg}")
        elif r_n > 0:
            ref_t = cls._negation_targets(neg_expected)
            hyp_t = cls._negation_targets(neg_transcript)
            target_ok = any(
                len(hyp_t) == len(ref_t) * k
                and all(
                    len(rt) == len(ht)
                    and all(cls._char_similarity(rw, hw) >= 0.70 for rw, hw in zip(rt, ht))
                    for rt, ht in zip(ref_t * k, hyp_t)
                )
                for k in reps if h_n == r_n * k
            )
            if not target_ok:
                reasons.append(
                    f"NEGATION_MISMATCH: negation moved target (expected {ref_t}, heard {hyp_t})"
                )
        curr_on = (world_rules or {}).get("asr_currency_norm_v1") is True
        num_expected = cls._expand_currency_shorthand(expected) if curr_on else expected
        num_transcript = cls._expand_currency_shorthand(transcript) if curr_on else transcript
        has_currency_cue = curr_on
        if curr_on:
            # Keep ordinals (`4th`, `28th`) strictly separate from cardinals (`4`, `four`) so position != quantity.
            card_expected = re.sub(r"\b\d+(?:st|nd|rd|th)\b", " ", num_expected, flags=re.IGNORECASE)
            card_transcript = re.sub(r"\b\d+(?:st|nd|rd|th)\b", " ", num_transcript, flags=re.IGNORECASE)
            ref_ords = cls._ordinal_values(num_expected)
            hyp_ords = cls._ordinal_values(num_transcript)
        else:
            card_expected, card_transcript = num_expected, num_transcript
            ref_ords, hyp_ords = [], []
        ref_grps, hyp_grps = cls._number_groups(card_expected), cls._number_groups(card_transcript)
        ref_val = [v for g in ref_grps for v in g]
        hyp_val = [v for g in hyp_grps for v in g]
        if ref_val or hyp_val:
            def _groups_match(eg_list: List[List[float]], hg_list: List[List[float]]) -> bool:
                if len(eg_list) == len(hg_list) and all(
                    cls._values_equivalent(eg, hg, allow_currency_cents=has_currency_cue)
                    for eg, hg in zip(eg_list, hg_list)
                ):
                    return True
                if has_currency_cue:
                    flat_e = [v for g in eg_list for v in g]
                    flat_h = [v for g in hg_list for v in g]
                    if cls._values_equivalent(flat_e, flat_h, allow_currency_cents=True):
                        return True
                return False

            same_values = any(
                _groups_match(ref_grps * k, hyp_grps)
                or (k > 1 and len(ref_grps) == 1 and _groups_match([ref_grps[0] * k], hyp_grps))
                for k in reps
            )
            if not same_values:
                ref_s = " ".join(f"{v:g}" for v in ref_val) or "-"
                hyp_s = " ".join(f"{v:g}" for v in hyp_val) or "-"
                reasons.append(f"NUMBER_MISMATCH: expected {ref_s}, heard {hyp_s}")
        if curr_on and (ref_ords or hyp_ords):
            if not any(hyp_ords == ref_ords * k for k in reps):
                ref_os = " ".join(cls._ordinal_suffix(v) for v in ref_ords) or "-"
                hyp_os = " ".join(cls._ordinal_suffix(v) for v in hyp_ords) or "-"
                reasons.append(f"ORDINAL_MISMATCH: expected {ref_os}, heard {hyp_os}")
        names = (
            [cls._expand_currency_shorthand(n).lower() if curr_on else n.lower() for n in required_names]
            if required_names
            else cls._name_tokens(num_expected if curr_on else expected)
        )
        if curr_on and names:
            num_vocab = frozenset(
                "zero oh one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                "fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty "
                "ninety hundred thousand million billion point am pm".split()
            )
            names = [
                n for n in names
                if not all(part in num_vocab for part in re.split(r"[-'’]+", n) if part)
            ]
        if names:
            raw_exp_toks = cls._short_tokens(num_expected if curr_on else expected)
            raw_hyp_toks = cls._short_tokens(num_transcript if curr_on else transcript)
            hyp_toks = [cls._sound_key(t) for t in raw_hyp_toks]
            cands = hyp_toks + ["".join(hyp_toks[i:i + 2]) for i in range(len(hyp_toks) - 1)]
            for name in dict.fromkeys(names):
                clean_name = name.replace("'", "").replace("-", "")
                key = cls._sound_key(clean_name)
                best = max((cls._char_similarity(key, c) for c in cands), default=0.0)
                if best < cls.NAME_MIN_SIMILARITY and curr_on and len(clean_name) == 1 and clean_name in cls._LETTER_DESIGNATOR_HOMOPHONES:
                    homos = set(cls._LETTER_DESIGNATOR_HOMOPHONES[clean_name])
                    prev_anchors = [
                        raw_exp_toks[idx - 1]
                        for idx, tok in enumerate(raw_exp_toks)
                        if tok == clean_name and idx > 0
                    ]
                    anchored_hit = any(re.fullmatch(r"\d+" + re.escape(clean_name), ht) for ht in raw_hyp_toks)
                    if not anchored_hit:
                        for h_idx, ht in enumerate(raw_hyp_toks):
                            if ht not in homos:
                                continue
                            if (
                                ht == "be"
                                and h_idx + 1 < len(raw_hyp_toks)
                                and raw_hyp_toks[h_idx + 1].endswith(("ed", "en"))
                                and any(
                                    m in raw_hyp_toks[:h_idx]
                                    for m in ("will", "would", "can", "could", "should", "must", "may", "might", "shall")
                                )
                            ):
                                continue
                            if not prev_anchors and h_idx == 0:
                                anchored_hit = True
                                break
                            if h_idx > 0 and (
                                raw_hyp_toks[h_idx - 1].isdigit()
                                or any(
                                    cls._char_similarity(cls._sound_key(pa), cls._sound_key(raw_hyp_toks[h_idx - 1])) >= 0.70
                                    for pa in prev_anchors
                                )
                            ):
                                anchored_hit = True
                                break
                    if anchored_hit:
                        best = 1.0
                if best < cls.NAME_MIN_SIMILARITY:
                    reasons.append(f"NAME_MISSING: {name!r} not heard (best similarity {best:.2f})")
        return {"passed": not reasons, "reasons": reasons}

    @classmethod
    def short_line_compare(cls, expected: str, transcript: str, *,
                           world_rules: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Character-level check for expected lines of <=3 words; None for longer lines (those keep the WER).
        ``passed`` also needs the meaning guard (negation / number / name)."""
        exp = cls._short_tokens(expected)
        if not exp or len(exp) > cls.SHORT_LINE_MAX_WORDS:
            return None
        hyp = cls._short_tokens(transcript)
        ref_s = " ".join(exp)
        sim = cls._char_similarity(ref_s, " ".join(hyp))
        # Also try the number-normalised form, so "7" and "seven" count as the same word.
        alt_ref, alt_hyp = cls._normalize_asr_text(expected), cls._normalize_asr_text(transcript)
        if alt_ref and alt_hyp:
            sim = max(sim, cls._char_similarity(alt_ref, alt_hyp))
        # Count back-to-back near-copies of the line ("The bet. The bet.").
        n, i, hits, best = len(exp), 0, 0, 0.0
        while i + n <= len(hyp):
            chunk_sim = cls._char_similarity(ref_s, " ".join(hyp[i:i + n]))
            if chunk_sim >= cls.SHORT_LINE_MIN_SIMILARITY:
                hits += 1
                best = max(best, chunk_sim)
                i += n
            else:
                i += 1
        repeated = hits > 1
        if repeated:
            # The line itself was said; the repeat is flagged separately instead of failing the take.
            sim = max(sim, best)
        warnings = []
        if repeated:
            warnings.append(
                f"REPEATED_LINE: expected short line {expected.strip()!r} heard {hits} times in {transcript.strip()!r}; "
                f"use a tight timing window (e.g. [1-2 s]) or a shorter shot."
            )
        guard = cls.meaning_guard(expected, transcript, world_rules=world_rules)
        return {
            "similarity": round(sim, 3),
            "passed": sim >= cls.SHORT_LINE_MIN_SIMILARITY and guard["passed"],
            "meaning_guard": guard,
            "repeat_count": hits,
            "repeated_line": repeated,
            "warnings": warnings,
        }

    @classmethod
    def verify_native_dialogue(
        cls,
        clip_path: Path,
        expected_dialogue: str,
        max_wer: float = 0.15,
        *, world_rules: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Dùng Faster-Whisper ASR đo WER <= 15%, chặn lỗi đọc nhầm chỉ dẫn sân khấu & trích word timestamps."""
        model = cls.get_whisper_model()
        if not model:
            return {
                "passed": False,
                "error": "Faster-Whisper unavailable on this machine.",
                "wer": 1.0,
                "pauses": [],
                "words": [],
            }

        try:
            p_in = Path(clip_path)
            asr_audio_src: Any = str(clip_path)
            if p_in.is_file():
                pcm_in = cls._decode_pcm16k(p_in)
                if pcm_in.size > 0:
                    asr_audio_src = pcm_in
            with cls._whisper_transcribe_lock:
                segments_gen, _ = model.transcribe(
                    asr_audio_src,
                    beam_size=5,
                    word_timestamps=True,
                    language="en"
                )
                segments = list(segments_gen)

            all_words: List[Dict[str, Any]] = []
            transcript_parts: List[str] = []
            pauses: List[Dict[str, Any]] = []
            prev_word_end = 0.0

            for seg in segments:
                transcript_parts.append(seg.text.strip())
                if seg.words:
                    for w in seg.words:
                        clean_w = w.word.strip()
                        all_words.append({
                            "word": clean_w,
                            "start": round(w.start, 3),
                            "end": round(w.end, 3),
                            "probability": round(w.probability, 3)
                        })
                        if prev_word_end > 0.0:
                            gap = w.start - prev_word_end
                            if gap > 1.0:
                                pauses.append({
                                    "start": round(prev_word_end, 3),
                                    "end": round(w.start, 3),
                                    "gap_duration": round(gap, 3)
                                })
                        prev_word_end = w.end

            full_transcript = " ".join(transcript_parts).strip()

            import jiwer
            curr_on = (world_rules or {}).get("asr_currency_norm_v1") is True
            exp_for_asr = cls._expand_currency_shorthand(expected_dialogue) if curr_on else expected_dialogue
            hyp_for_asr = cls._expand_currency_shorthand(full_transcript) if curr_on else full_transcript
            ref = cls._normalize_asr_text(exp_for_asr)
            hyp = cls._normalize_asr_text(hyp_for_asr)
            ref, hyp = cls._align_compound_words(ref, hyp)
            if curr_on:
                ref, hyp = cls._align_spoken_homophones(ref, hyp)
            if not ref:
                wer = 0.0
            elif not hyp:
                wer = 1.0
            else:
                word_wer = float(jiwer.wer(ref, hyp))
                if curr_on and ("$" in (expected_dialogue or "") or "$" in (full_transcript or "")):
                    c_ref = cls._normalize_asr_text(cls._strip_currency_units(exp_for_asr))
                    c_hyp = cls._normalize_asr_text(cls._strip_currency_units(hyp_for_asr))
                    if c_ref and c_hyp:
                        word_wer = min(word_wer, float(jiwer.wer(c_ref, c_hyp)))
                d_ref = cls._to_digit_stream(exp_for_asr)
                d_hyp = cls._to_digit_stream(hyp_for_asr)
                digit_wer = float(jiwer.wer(d_ref, d_hyp)) if (d_ref and d_hyp) else word_wer
                wer = round(min(word_wer, digit_wer), 3)

                if wer > max_wer and pauses:
                    for p in pauses:
                        if p["gap_duration"] < 1.8:
                            continue
                        prefix_words = [w for w in all_words if w["end"] <= p["start"] + 0.05]
                        if len(prefix_words) < 4:
                            continue
                        prefix_text = " ".join(
                            (w.get("word") or w.get("text") or "").strip()
                            for w in prefix_words
                            if (w.get("word") or w.get("text") or "").strip()
                        )
                        p_hyp = cls._normalize_asr_text(prefix_text)
                        if not p_hyp:
                            continue
                        p_word_wer = float(jiwer.wer(ref, p_hyp))
                        pd_hyp = cls._to_digit_stream(prefix_text)
                        p_digit_wer = float(jiwer.wer(d_ref, pd_hyp)) if (d_ref and pd_hyp) else p_word_wer
                        p_wer = round(min(p_word_wer, p_digit_wer), 3)
                        if p_wer <= max_wer:
                            wer = p_wer
                            all_words = prefix_words
                            full_transcript = prefix_text
                            hyp = p_hyp
                            break

            # Lines of <=3 words: character similarity instead of WER (long lines keep the WER above untouched).
            short = cls.short_line_compare(expected_dialogue, full_transcript, world_rules=world_rules)
            word_wer_kept = wer
            if short is not None:
                wer = round(1.0 - short["similarity"], 3)
                line_ok = short["passed"]
                guard = short["meaning_guard"]
            else:
                guard = cls.meaning_guard(expected_dialogue, full_transcript, world_rules=world_rules)
                line_ok = wer <= max_wer and guard["passed"]

            # Kiểm tra lỗi AI đọc thành tiếng chỉ dẫn sân khấu ("brief pause", "short pause", ...)
            stage_leak_phrases = ("brief pause", "short pause", "point three", "natural breath")
            spoken_stage_direction = any(ph in hyp and ph not in ref for ph in stage_leak_phrases)

            speech_start = all_words[0]["start"] if all_words else None
            speech_end = all_words[-1]["end"] if all_words else None

            extra: Dict[str, Any] = {}
            if short is not None:
                extra = {
                    "mode": "short_line",
                    "similarity": short["similarity"],
                    "word_wer": word_wer_kept,
                    "repeat_count": short["repeat_count"],
                    "warnings": short["warnings"],
                }

            return {
                **extra,
                "passed": line_ok and (not spoken_stage_direction),
                "meaning_guard": guard,
                "spoken_stage_direction": spoken_stage_direction,
                "transcript": full_transcript,
                "expected": expected_dialogue,
                "wer": wer,
                "word_count": len(all_words),
                "words": all_words,
                "speech_start_s": speech_start,
                "speech_end_s": speech_end,
                "pauses": pauses,
                "has_long_pause": len(pauses) > 0,
                "device": cls.whisper_device(),
            }
        except Exception as e:
            return {
                "passed": False,
                "error": f"Lỗi Faster-Whisper ASR: {e}",
                "wer": 1.0,
                "pauses": [],
                "words": [],
            }

    # Gate 5C: a shot without dialogue can still carry off-script talking or PA voices (Muse research report, R49).
    STRAY_SPEECH_SILENT_DBFS = -60.0  # quieter audio track: nothing to listen to, ASR skipped
    STRAY_SPEECH_MIN_PROB = 0.50  # a recognised word counts as speech from this Whisper word probability
    STRAY_SPEECH_DEFECT_WORDS = 3  # this many distinct confident lexical words -> DEFECT_STRAY_SPEECH; fewer -> warning
    # Calibrated on 187 farmer25 shots without dialogue: on punches, footsteps, music and laughter Whisper "hears"
    # counting ("one, two, three, four"), "ha ha", "B-B-B" or a lone "you" with high word probability. Such tokens never
    # count towards a DEFECT; real off-script talk uses varied words.
    STRAY_SPEECH_NON_LEXICAL = frozenset(
        "one two three four five six seven eight nine ten ah ahh aah ha haha oh ooh uh ugh um hmm mm huh hey yeah "
        "yes no you whoa wow".split()
    )
    STRAY_SPEECH_SEGMENT_SKIP = (0.60, -1.0)  # Whisper's own silence rule: no_speech_prob > a and avg_logprob < b
    # Real talk is heard clearly throughout (>=90% confident words on the bench dialogue clips); Whisper's stock
    # hallucination "I'm going to go ahead and get a little bit of a" on farmer25 S919 noise had 3 of 12.
    STRAY_SPEECH_MIN_CONFIDENT_SHARE = 0.5
    STRAY_SPEECH_MAX_COMPRESSION = 2.4  # Whisper's own loop rule: a more compressible segment is a hallucinated loop

    @classmethod
    def detect_stray_speech(cls, clip_path: Path, rms_dbfs: Optional[float] = None) -> Dict[str, Any]:
        """Listen to a shot that has no dialogue: VAD-filtered Whisper, returns the words it is sure it heard."""
        base: Dict[str, Any] = {"checked": False, "transcript": "", "words": [], "confident_words": 0}
        if rms_dbfs is not None and rms_dbfs < cls.STRAY_SPEECH_SILENT_DBFS:
            return {**base, "checked": True, "skipped": "silent_track"}
        model = cls.get_whisper_model()
        if not model:
            return {**base, "error": "Faster-Whisper unavailable on this machine."}
        try:
            # Decoded with ffmpeg, as Gate 5B does: PyAV path decoding inside faster-whisper is not needed (and av 19
            # breaks it).
            samples = cls._decode_pcm16k(clip_path)
            if samples.size < 1600:
                return {**base, "checked": True, "skipped": "no_audio"}
            with cls._whisper_transcribe_lock:
                # Greedy, one temperature: on noise Whisper's default fallback re-decodes up to 6 times with beam 5,
                # which cost ~15 s per farmer25 clip on CPU. The loops that fallback would have retried are dropped
                # below by compression ratio instead.
                segments_gen, _ = model.transcribe(
                    samples,
                    beam_size=1,
                    temperature=0.0,
                    word_timestamps=True,
                    language="en",
                    vad_filter=True,
                    condition_on_previous_text=False,
                )
                segments = list(segments_gen)
        except Exception as e:
            return {**base, "error": f"Faster-Whisper ASR error: {e}", "device": cls.whisper_device()}
        nsp_max, lp_min = cls.STRAY_SPEECH_SEGMENT_SKIP
        words: List[Dict[str, Any]] = []
        parts: List[str] = []
        for seg in segments:
            if seg.no_speech_prob > nsp_max and seg.avg_logprob < lp_min:
                continue
            if float(getattr(seg, "compression_ratio", 0.0) or 0.0) > cls.STRAY_SPEECH_MAX_COMPRESSION:
                continue  # greedy decoding on noise loops ("I'm not going to do this." x8); not speech
            parts.append(seg.text.strip())
            for w in seg.words or []:
                if w.word.strip():
                    words.append({"word": w.word.strip(), "start": round(w.start, 3), "end": round(w.end, 3),
                                  "probability": round(w.probability, 3)})
        confident = [w for w in words if w["probability"] >= cls.STRAY_SPEECH_MIN_PROB]
        lexical = set()
        for w in confident:
            token = "".join(ch for ch in w["word"].lower() if ch.isalpha() or ch == "'")
            if len(token) >= 2 and token not in cls.STRAY_SPEECH_NON_LEXICAL:
                lexical.add(token)
        return {
            **base,
            "checked": True,
            "transcript": " ".join(p for p in parts if p).strip(),
            "words": words,
            "confident_words": len(confident),
            "lexical_words": sorted(lexical),
            "confident_share": round(len(confident) / len(words), 3) if words else 0.0,
            "device": cls.whisper_device(),
        }

    @staticmethod
    def _speech_free_trim_candidate(words: List[Dict[str, Any]], duration: float,
                                    planned: Any) -> Optional[Dict[str, Any]]:
        """Earliest full planned window outside every ASR word; evidence only, never a replacement QC verdict."""
        if (not words or not isinstance(planned, (int, float)) or isinstance(planned, bool)
                or not math.isfinite(planned) or planned <= 0 or planned > duration):
            return None
        spans = []
        for word in words:
            if not isinstance(word, dict):
                return None
            lo, hi = word.get("start"), word.get("end")
            if (any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in (lo, hi))
                    or not 0 <= lo < hi <= duration):
                return None
            spans.append((lo, hi))
        cursor = 0.0
        for lo, hi in sorted(spans) + [(duration, duration)]:
            if lo - cursor >= planned - 1e-6:   # float subtraction: 4.1 - 0.6 < 3.5
                return {"trim_in_s": cursor, "trim_out_s": cursor + planned, "trimmed_duration_s": planned,
                        "requires_review": True, "source": "asr_word_timestamps"}
            cursor = max(cursor, hi)
        return None

    # ----------------- 3D. HARD CUTS & REPEATED COPIES (window-aware) -----------------
    HARD_CUT_MIN_BHATT = 0.25        # HSV-histogram Bhattacharyya distance of two consecutive frames: 16 contact-sheet-confirmed cuts on the bench 0.26-0.63, worst non-cut 0.237
    HARD_CUT_MIN_GRAY_DIFF = 8.0     # ... and mean absolute grey difference (cuts 10.6-51; the 0.22-0.24 non-cuts have 8.0-11.6, below the histogram bar)
    HARD_CUT_MARGIN_S = 0.10         # the rescued window starts/ends this far from the cut frame
    REPEAT_LONG_MIN_WORDS = 3        # a repeated n-gram of >= this many words counts for lines longer than SHORT_LINE_MAX_WORDS
    REPEAT_LONG_MIN_SIMILARITY = 0.85
    REPEAT_MIN_GAP_S = 0.15          # copies closer than this cannot be separated by a trim
    REPEAT_COVER_MIN = 0.80          # the words up to the end of copy 1 must already read as the whole line (else a trim loses speech)

    @staticmethod
    def detect_hard_cuts(clip_path: Path) -> Dict[str, Any]:
        """Hard cuts (an instant scene change) at native fps: ``{"cuts": [{"t", "bhatt", "gray_diff"}], "fps", "frames"}``.

        ``t`` is the timestamp of the first frame AFTER the cut. Both the colour-histogram distance and the pixel
        difference must exceed their thresholds, so fast motion / flicker (large pixel diff, same histogram) is not a cut."""
        st_key = FilmQCEngine._stat_cache_key(Path(clip_path))
        hc_key = (
            (*st_key, float(FilmQCEngine.HARD_CUT_MIN_BHATT), float(FilmQCEngine.HARD_CUT_MIN_GRAY_DIFF), id(cv2.VideoCapture))
            if st_key is not None
            else None
        )
        if hc_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                cached = FilmQCEngine._HARD_CUTS_CACHE.get(hc_key)
                if cached is not None:
                    FilmQCEngine._CACHE_STATS["hard_cuts_hits"] += 1
                    return copy.deepcopy(cached)

        cap = cv2.VideoCapture(str(clip_path))
        if not cap.isOpened():
            raise OSError(f"cannot open {clip_path}")
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
            prev_h = prev_g = None
            cuts: List[Dict[str, Any]] = []
            i = 0
            while cap.grab():
                ok, frame = cap.retrieve()
                if not ok:
                    break
                small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
                hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
                hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
                cv2.normalize(hist, hist, norm_type=cv2.NORM_L1)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
                if prev_h is not None:
                    bh = float(cv2.compareHist(prev_h.astype(np.float32), hist.astype(np.float32), cv2.HISTCMP_BHATTACHARYYA))
                    gd = float(np.mean(np.abs(gray - prev_g)))
                    if bh >= FilmQCEngine.HARD_CUT_MIN_BHATT and gd >= FilmQCEngine.HARD_CUT_MIN_GRAY_DIFF:
                        cuts.append({"t": round(i / fps, 3), "bhatt": round(bh, 3), "gray_diff": round(gd, 1)})
                prev_h, prev_g = hist, gray
                i += 1
            res_hc = {"cuts": cuts, "fps": round(fps, 3), "frames": i}
            if hc_key is not None:
                with FilmQCEngine._CACHE_LOCK:
                    FilmQCEngine._CACHE_STATS["hard_cuts_misses"] += 1
                    if len(FilmQCEngine._HARD_CUTS_CACHE) >= FilmQCEngine._MAX_VIDEO_FEATURE_CACHE:
                        FilmQCEngine._HARD_CUTS_CACHE.pop(next(iter(FilmQCEngine._HARD_CUTS_CACHE)))
                    FilmQCEngine._HARD_CUTS_CACHE[hc_key] = copy.deepcopy(res_hc)
            return res_hc
        finally:
            cap.release()

    @classmethod
    def fit_window_to_cuts(
        cls,
        cuts: List[Dict[str, Any]],
        trim_in: float,
        trim_out: float,
        duration: float,
        *,
        has_dialogue: bool,
        speech_start_s: Optional[float],
        speech_end_s: Optional[float],
        min_keep_s: float,
    ) -> Dict[str, Any]:
        """Window-aware verdict on hard cuts, in the same spirit as the face gate: a cut outside ``[trim_in, trim_out)``
        is harmless; one inside is rescued by moving the window into the longest cut-free segment that still holds
        the speech (dialogue) or ``min_keep_s`` of picture (no dialogue), else REJECT.

        Returns ``{"action": none|trimmed|reject, "trim_in", "trim_out", "inside": [cut t], "reason"}``."""
        eps = 0.05
        inside = [float(c["t"]) for c in cuts if trim_in + eps < float(c["t"]) < trim_out - eps]
        res: Dict[str, Any] = {"action": "none", "trim_in": trim_in, "trim_out": trim_out, "inside": inside, "reason": None}
        if not inside:
            return res
        m = cls.HARD_CUT_MARGIN_S
        edges = [trim_in] + inside + [trim_out]
        need_lo = need_hi = None
        if has_dialogue and speech_start_s is not None and speech_end_s is not None:
            need_lo, need_hi = float(speech_start_s) - 0.05, float(speech_end_s) + 0.05
        best = None
        for k in range(len(edges) - 1):
            lo = edges[k] + (m if k > 0 else 0.0)
            hi = edges[k + 1] - (m if k < len(edges) - 2 else 0.0)
            if need_lo is not None:
                # The first segment starts at the engine's own trim_in, which may already sit after the speech start
                # (settled-in / early-transition trim): that start is not this cut's doing, so only the end must fit.
                if (k > 0 and lo > need_lo) or hi < need_hi:
                    continue                       # the segment must hold the whole spoken line
                length = hi - lo
                if length < max(min_keep_s, 1.5):
                    continue
            else:
                # no speech to anchor: the segment may grow back to the original length, bounded by the next cut/clip end
                nxt = [float(c["t"]) for c in cuts if float(c["t"]) > lo + eps]
                hi = min(duration, (nxt[0] - m) if nxt else duration, lo + (trim_out - trim_in))
                length = hi - lo
                if length < min_keep_s:
                    continue
            if best is None or length > best[2]:
                best = (lo, hi, length)
        if best is None:
            res.update(action="reject", reason=(
                f"hard cut at {', '.join(f'{t:.2f}s' for t in inside)} inside the kept window "
                f"[{trim_in:.2f}, {trim_out:.2f}] and no cut-free segment holds the "
                f"{'line' if need_lo is not None else f'{min_keep_s:.1f}s of picture'}"))
            return res
        res.update(action="trimmed", trim_in=round(best[0], 2), trim_out=round(best[1], 2),
                   reason=f"hard cut at {', '.join(f'{t:.2f}s' for t in inside)}; window moved to the cut-free segment")
        return res

    @classmethod
    def find_repeated_copy(cls, words: List[Dict[str, Any]], expected: str) -> Optional[Dict[str, Any]]:
        """First back-to-back repeat in the timed ASR words: ``{"n", "first_start_s", "first_end_s", "second_start_s"}``.

        A line of <=3 words repeats when the whole line is heard twice in a row; a longer line when an n-gram (n >= 3)
        is. A repeat the script itself contains ("no, no, no") is ignored."""
        toks: List[Tuple[str, float, float]] = []
        for w in words or []:
            for t in cls._short_tokens(w.get("word") or w.get("text") or ""):
                toks.append((t, float(w.get("start", 0.0)), float(w.get("end", 0.0))))
        exp = cls._short_tokens(expected)
        if len(toks) < 2 or not exp:
            return None
        ref_s = " ".join(exp)
        if len(exp) <= cls.SHORT_LINE_MAX_WORDS:
            sizes, min_sim = [len(exp)], cls.SHORT_LINE_MIN_SIMILARITY
        else:
            sizes = list(range(min(8, len(toks) // 2), cls.REPEAT_LONG_MIN_WORDS - 1, -1))
            min_sim = cls.REPEAT_LONG_MIN_SIMILARITY
        for n in sizes:
            for i in range(0, len(toks) - 2 * n + 1):
                a = " ".join(t[0] for t in toks[i:i + n])
                b = " ".join(t[0] for t in toks[i + n:i + 2 * n])
                if cls._char_similarity(a, b) < min_sim:
                    continue
                if ref_s.count(a) >= 2:
                    continue                       # the script repeats it too
                covers = cls._char_similarity(" ".join(t[0] for t in toks[:i + n]), ref_s)
                return {"n": n, "first_start_s": toks[i][1], "first_end_s": toks[i + n - 1][2],
                        "second_start_s": toks[i + n][1], "covers_line": round(covers, 3)}
        return None

    # ----------------- 3F. CUT REVIEW (world_rules.cut_review_v1): REACTION TAIL OF A TURN LINE -----------------
    REACTION_TAIL_S = 2.0            # picture kept after the speech of a scene-turn line (other lines keep 0.60 s)

    @classmethod
    def turn_tail_shot_ids(cls, shots: List[Dict[str, Any]], project_dir: Path,
                           bible: Optional[Dict[str, Any]]) -> Set[str]:
        """Shots that get `reaction_tail_s`: the last spoken shot of every scene-turn beat; empty unless
        `world_rules.cut_review_v1` is JSON true. A turn is authored on the beat in beats.json (`scene_turn`) or listed
        in `scene_turns` of a director pass report that matches the current beats and bible."""
        rules = (bible or {}).get("world_rules")
        if not isinstance(rules, dict) or rules.get("cut_review_v1") is not True:
            return set()
        from muse_studio.core import director_wiring

        def _load(name: str) -> Any:
            try:
                return json.loads((Path(project_dir) / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None

        data = _load("beats.json")
        beats = data.get("beats") if isinstance(data, dict) else data
        if not isinstance(beats, list):
            return set()
        turns = {str(b.get("beat_id")) for b in beats if isinstance(b, dict) and b.get("beat_id")
                 and str(b.get("scene_turn")).strip().lower() in ("true", "yes", "1")}
        if director_wiring.report_matches(Path(project_dir), beats, bible):
            rows = (_load(director_wiring.REPORT_NAME) or {}).get("scene_turns") or []
            turns |= {str(r.get("beat_id")) for r in rows if isinstance(r, dict) and r.get("beat_id")}
        last: Dict[str, str] = {}
        for s in shots:
            if str(s.get("beat_id")) in turns and cls.is_spoken_line(s.get("dialogue") or s.get("dialogue_text")):
                last[str(s.get("beat_id"))] = s.get("shot_id")
        return set(last.values())

    @classmethod
    def reaction_tail_out_s(cls, trim_out: float, *, speech_end_s: float, tail_s: float, duration: float,
                            caps: Tuple[Optional[float], ...], cuts: List[Dict[str, Any]],
                            pauses: List[Dict[str, Any]]) -> float:
        """Trim-out of a turn line: `tail_s` after the speech, bounded by what the other gates left clean (`caps`, the
        next hard cut, words after a pause that the ASR check dropped). Never shorter than ``trim_out``."""
        limits = [float(duration), float(speech_end_s) + float(tail_s)]
        limits += [float(c) for c in caps if c is not None]
        limits += [float(c["t"]) - cls.HARD_CUT_MARGIN_S for c in cuts if float(c["t"]) >= trim_out - 0.05]
        limits += [float(p["end"]) - 0.15 for p in pauses if float(p["start"]) >= float(speech_end_s) - 0.05]
        return max(trim_out, round(min(limits), 2))

    @staticmethod
    def fit_window_before_drift(trim_in: float, trim_out: float, cap_s: float, *, min_keep_s: float, has_dialogue: bool,
                                speech_start_s: Optional[float], speech_end_s: Optional[float],
                                cuts: Optional[List[Dict[str, Any]]]) -> Optional[Tuple[float, float]]:
        """take_drift_gate: the pre-drift window ``[in, cap_s]`` of a take whose window reaches a drifted span, or None
        when no usable one exists (the window is then left as it is and Gate 3F rejects the take). The trim's head is kept
        when the rest is long enough, else the window starts at 0; either way it must hold ``min_keep_s`` and the whole
        line, and a head given back must be known cut-free."""
        new_out = float(cap_s)
        new_in = float(trim_in) if new_out - float(trim_in) >= min_keep_s - 1e-6 else 0.0
        if new_out - new_in < min_keep_s - 1e-6:
            return None
        if has_dialogue and (speech_end_s is None or float(speech_end_s) > new_out
                             or float(speech_start_s or 0.0) < new_in):
            return None
        if new_in < float(trim_in) and (cuts is None or any(new_in < float(c["t"]) < new_out for c in cuts)):
            return None
        return round(new_in, 2), round(new_out, 2)

    # ----------------- 4. TỔNG HỢP & PHÁN QUYẾT QC 5 CỔNG (VERDICT) -----------------
    @staticmethod
    def is_spoken_line(text: Optional[str]) -> bool:
        """A line is dialogue when it holds at least one letter or digit once punctuation and whitespace are stripped:
        "No." and "Go!" are spoken lines (they take the ASR path), "" / " " / "..." are silent."""
        return bool(re.sub(r"[\W_]+", "", text or ""))

    @staticmethod
    def fallback_trim_target_s(shot_spec: Dict[str, Any], clip_duration_s: float) -> float:
        """Trim target of a non-dialogue clip: the shot's `target_trim_duration_s` (a `long_shots` silent shot always
        carries its 8 s), else 3.5 s for a <=5.5 s clip and 7.5 s for a longer one."""
        raw = shot_spec.get("target_trim_duration_s")
        if raw:
            return float(raw)
        return 3.5 if clip_duration_s <= 5.5 else 7.5

    @staticmethod
    def min_duration_for_shot(shot_spec: Dict[str, Any]) -> float:
        """Shortest clip / kept window accepted for a shot: 2.5 s (<=5.5 s shot, or a silent shot whose short trim of
        <=5 s is cut from a 10 s take), 3.0 s otherwise. Only a long SILENT clip (a >5.5 s silent shot with a trim
        target >=6.5 s) raises it to 60% of the target, capped at 5.0 s; dialogue and narrated shots (10 s clip,
        7.5 s trim) keep 3.0 s."""
        dur = float(shot_spec.get("duration_s", 10.0))
        trim = shot_spec.get("target_trim_duration_s")
        silent = shot_spec.get("audio_mode") == "SILENT_ACTION"
        short_trim_of_long_clip = bool(silent and shot_spec.get("short_use") and trim and 0 < float(trim) <= 5.0)
        base = 2.5 if dur <= 5.5 or short_trim_of_long_clip else 3.0
        if trim and float(trim) >= 6.5 and dur > 5.5 and silent:
            return max(base, min(5.0, round(0.6 * float(trim), 2)))
        return base

    @staticmethod
    def detect_freeze_spans(clip_path: Path, duration: float) -> Optional[List[Dict[str, float]]]:
        """Frozen-picture spans of the whole take (ffmpeg freezedetect, -60 dB, >= 0.5 s); None = not measured."""
        st_key = FilmQCEngine._stat_cache_key(Path(clip_path))
        fz_key = (*st_key, round(float(duration), 3), id(subprocess.run)) if st_key is not None else None
        if fz_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                cached = FilmQCEngine._FREEZE_SPANS_CACHE.get(fz_key)
                if cached is not None:
                    FilmQCEngine._CACHE_STATS["freeze_spans_hits"] += 1
                    return copy.deepcopy(cached)
        try:
            proc = subprocess.run(
                ["ffmpeg", "-v", "info", "-hide_banner", "-threads", "2", "-i", str(clip_path), "-vf",
                 "freezedetect=n=-60dB:d=0.5", "-an", "-f", "null", "-"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
            )
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        spans = trim_quality_mod.parse_freezedetect(proc.stderr, duration)
        if fz_key is not None:
            with FilmQCEngine._CACHE_LOCK:
                FilmQCEngine._CACHE_STATS["freeze_spans_misses"] += 1
                if len(FilmQCEngine._FREEZE_SPANS_CACHE) >= FilmQCEngine._MAX_VIDEO_FEATURE_CACHE:
                    FilmQCEngine._FREEZE_SPANS_CACHE.pop(next(iter(FilmQCEngine._FREEZE_SPANS_CACHE)))
                FilmQCEngine._FREEZE_SPANS_CACHE[fz_key] = copy.deepcopy(spans)
        return spans

    @classmethod
    def _trim_facts(cls, clip_path: Path, shot_spec: Dict[str, Any], metrics: Dict[str, Any], *, duration: float,
                    has_dialogue: bool, is_walking_shot: bool, motion_res: Dict[str, Any],
                    spatial_res: Dict[str, Any], has_hand_action: bool, drift_samples: Any, drift_kf: Any,
                    drift_exc: Any, line: Any = None, face_raw: Any = None) -> None:
        """trim_by_quality_v1: record the measured facts of the whole take (see core/trim_quality.py) in
        ``metrics["trim_facts"]``. The window is never moved here: the reviewer picks it, ``trim_quality`` validates it."""
        tw = metrics.get("trim_window") or {}
        unmeasured: List[str] = []
        spatial = spatial_res
        if has_dialogue:
            # Gate 3C judges a dialogue take only around its line: measure grid stability over the whole take
            try:
                spatial = cls.analyze_spatial_continuity(
                    clip_path, has_dialogue=False, is_walking_shot=is_walking_shot,
                    allow_camera_motion=bool(shot_spec.get("allow_camera_motion")))
            except Exception as e:
                spatial = {}
                unmeasured.append(f"grid stability: {type(e).__name__}"[:120])
        freeze = cls.detect_freeze_spans(clip_path, duration)
        spans: Any = []
        if shot_spec.get("take_drift_gate"):
            if drift_exc is not None or not drift_samples:
                unmeasured.append("take drift not measured")
            else:
                try:
                    from studio_face import take_drift as _td
                    spans = _td.drift_spans(shot_spec, drift_samples, drift_kf)
                except Exception as e:
                    unmeasured.append(f"take drift: {type(e).__name__}"[:120])
            td = metrics.get("take_drift") or {}
            if td.get("unchecked") or td.get("status") != "PASS":
                unmeasured.append("take drift unchecked")
        cur = (float(tw.get("trim_in_s") or 0.0), float(tw.get("trim_out_s") or duration))
        face_forbidden: List[Dict[str, Any]] = []
        if isinstance(shot_spec.get("face_gate"), dict):
            face_now = metrics.get("face_identity") or {}
            if face_raw is None or face_raw.get("status") == "NOT_RUN" or face_now.get("status") == "NOT_RUN":
                unmeasured.append("face identity not run")
            elif face_raw.get("characters"):
                try:
                    face_forbidden, why = cls._face_span_facts(face_raw, str(face_now.get("status")), cur, duration)
                except Exception as e:
                    face_forbidden, why = [], f"face identity: {type(e).__name__}"[:120]
                if why:
                    unmeasured.append(why)
        metrics[trim_quality_mod.FACTS_KEY] = trim_quality_mod.hard_facts(
            duration_s=duration, current=cur,
            has_dialogue=has_dialogue, hard_cuts=None if "hard_cuts_error" in metrics else metrics.get("hard_cuts"),
            hard_cut_margin_s=cls.HARD_CUT_MARGIN_S, motion=None if "motion_error" in metrics else motion_res,
            spatial=spatial, dialogue=metrics.get("dialogue_qc"), stray=metrics.get("stray_speech_qc"),
            freeze_spans=freeze, drift_spans=spans, drift_cap_s=tw.get("drift_cap_s"),
            face_hint_s=metrics.get("face_identity_suggested_trim_out_s"), has_hand_action=has_hand_action,
            unmeasured=unmeasured, line=line if has_dialogue else None,
            asr_words=(metrics.get("dialogue_qc") or {}).get("words") if has_dialogue else None,
            extra_forbidden=face_forbidden)

    FACE_SCAN_STEP_S = 0.25

    @classmethod
    def _face_span_facts(cls, face_raw: Dict[str, Any], status: str, cur: Tuple[float, float],
                         duration: float) -> Tuple[List[Dict[str, Any]], str]:
        """trim_by_quality_v1: the span around today's window where the face verdict stays ``status`` with no drift
        hint inside (re-judged from the kept samples, as the reaction tail does). Outside it is forbidden. Returns
        ``(forbidden, unmeasured_reason)``."""
        from studio_face import face_identity as _fid
        tol = trim_quality_mod.TOL_S

        def same(a: float, b: float) -> bool:
            judged = _fid.rejudge(face_raw, needed_s=b, from_s=a)
            hint = judged.get("suggested_trim_out_s")
            return judged.get("status") == status and (hint is None or float(hint) >= b - tol)

        step = cls.FACE_SCAN_STEP_S
        a_ok, b_ok = cur
        while b_ok < duration - tol:
            nxt = min(duration, b_ok + step)
            if not same(cur[0], nxt):
                break
            b_ok = nxt
        while a_ok > tol:
            nxt = max(0.0, a_ok - step)
            if not same(nxt, cur[1]):
                break
            a_ok = nxt
        if (a_ok, b_ok) != cur and not same(a_ok, b_ok):
            return [], "face identity: a longer window changes the verdict"
        out = []
        if a_ok > tol:
            out.append({"start_s": 0.0, "end_s": round(a_ok, 3), "kind": "face_identity"})
        if b_ok < duration - tol:
            out.append({"start_s": round(b_ok, 3), "end_s": round(duration, 3), "kind": "face_identity"})
        return out, ""

    @classmethod
    def evaluate_generated_clip(
        cls,
        clip_path: Path,
        shot_spec: Dict[str, Any],
        min_duration_s: float = 3.0,
        strip_output_path: Optional[Path] = None
    ) -> Dict[str, Any]:
        """Hậu kiểm toàn diện 1 clip qua 5 Gate, trả về verdict + cửa sổ cắt tối ưu `[trim_in_s, trim_out_s]`."""
        clip_path = Path(clip_path)
        defects: List[str] = []
        warnings: List[str] = []
        metrics: Dict[str, Any] = {}
        world_rules = shot_spec.get("world_rules")
        g7 = isinstance(world_rules, dict) and world_rules.get("gap_g7_v1") is True

        # Gate 1A: FFprobe specs
        probe_info, probe_err = cls.probe_clip(clip_path)
        if probe_err:
            return {
                "verdict": "REJECT",
                "defect_code": "PROBE_FAILED",
                "defects": [probe_err],
                "warnings": [],
                "metrics": {"quality_score": 0.0},
            }

        metrics["probe"] = probe_info
        duration = float(probe_info["duration"])

        if probe_info["size_bytes"] < 100 * 1024:
            defects.append(f"DEFECT_TINY_FILE: File quá nhỏ ({probe_info['size_bytes']} bytes), nghi ngờ clip rỗng.")
        if duration < min_duration_s:
            defects.append(f"DEFECT_DURATION_SHORT: Thời lượng video quá ngắn ({duration:.2f}s < {min_duration_s:.2f}s).")
        aspect = probe_info["width"] / max(1, probe_info["height"])
        if abs(aspect - (16.0 / 9.0)) > 0.05:
            defects.append(f"DEFECT_ASPECT_RATIO: Tỉ lệ khung hình không chuẩn 16:9 ({probe_info['width']}x{probe_info['height']}).")

        # Gate 1B: Full Stream Decode
        decode_ok, decode_msg = cls.verify_full_decode(clip_path)
        if not decode_ok:
            defects.append(f"DEFECT_CORRUPT_STREAM: {decode_msg}")

        is_offscreen_vo = is_native_offscreen_vo(shot_spec)
        speech_field, expected_dialogue = clip_speech(shot_spec)
        has_dialogue = cls.is_spoken_line(expected_dialogue)
        raw_lip_vis = str(shot_spec.get("lip_visibility") or "").strip().lower()
        lip_shot = shot_spec
        if raw_lip_vis == "clear":
            raw_lip_vis = "on_camera"
            lip_shot = {**shot_spec, "lip_visibility": raw_lip_vis}
        elif (
            raw_lip_vis == "none" and has_dialogue and not is_offscreen_vo
            and shot_spec.get("model_first_authored") is True
            and not (shot_spec.get("camera_contract") or {}).get("forbid_faces")
        ):
            # Legacy model-first rows collapsed reaction coverage and no-visible-lips into the same value.
            raw_lip_vis, listener_id = model_first_dialogue_coverage(
                str(shot_spec.get("speaker_id") or ""), shot_spec.get("characters_present") or [],
                shot_spec.get("primary_character_id"),
                off_lip_reaction=shot_spec.get("dialogue_lip_mode") == "off_lip",
            )
            lip_shot = {**shot_spec, "lip_visibility": raw_lip_vis, "on_camera_listener": listener_id}
        elif not raw_lip_vis:
            has_split_listener = (
                bool(shot_spec.get("on_camera_listener"))
                or (
                    "voice_character_id" in shot_spec
                    and bool(shot_spec.get("voice_character_id"))
                    and shot_spec.get("voice_character_id") != shot_spec.get("primary_character_id")
                )
            )
            raw_lip_vis = "offscreen_speaker" if has_split_listener else "on_camera"
        is_on_camera_lips = has_dialogue and (not is_offscreen_vo) and (raw_lip_vis == "on_camera")
        staging_kind = (shot_spec.get("staging") or {}).get("kind")

        # Gate 2 & Gate 3 (Luma / Freeze / Flicker)
        motion_res: Dict[str, Any] = {}
        try:
            motion_res = cls.analyze_temporal_motion_and_freeze(clip_path, sample_fps=4, has_dialogue=is_on_camera_lips)
            metrics["motion"] = motion_res
            if motion_res.get("is_frozen") and (staging_kind != "state_insert" or motion_res.get("error")):
                defects.append("DEFECT_FROZEN_VIDEO: Video bị đơ thành ảnh tĩnh (năng lượng chuyển động < 0.4).")
            if motion_res.get("partial_freeze_speech"):
                defects.append("DEFECT_PARTIAL_FREEZE: Nhân vật đơ cứng trong cửa sổ thoại (0.5s-4.5s).")
            if motion_res.get("has_flicker"):
                defects.append(
                    f"DEFECT_FLICKER_OR_JUMPCUT: Phát hiện nhảy sáng / giật cắt cảnh đột ngột (delta Y={motion_res.get('max_luma_jump')} > 60)."
                )
            if motion_res.get("has_internal_cut"):
                defects.append(
                    f"DEFECT_INTERNAL_SCENE_CUT: Phát hiện cắt nhảy bối cảnh nội bộ trong 1 shot (hist_corr={motion_res.get('min_hist_corr')} < 0.55)."
                )
            if motion_res.get("has_black_out"):
                defects.append("DEFECT_BLACK_FRAMES: Phát hiện quá nhiều khung hình đen trong clip.")
            bt = motion_res.get("burned_text") or {}
            if bt.get("detected"):
                defects.append(
                    f"DEFECT_BURNED_TEXT: text is drawn into the picture (caption row, {bt.get('glyphs')} glyphs at "
                    f"y={bt.get('y_px')}px, {bt.get('first_s')}s-{bt.get('last_s')}s); a take with burned-in text cannot ship."
                )
            ew = exposure_mod.exposure_warning(motion_res.get("mean_y_limited"), "take", clip_path.stem)
            if ew:
                warnings.append(
                    f"EXPOSURE_LOW: take mean Y {ew['mean_y']} (limited range) < {ew['threshold']:g}; "
                    "the master grade lifts it, check that the shot still reads."
                )
        except Exception as me:
            metrics["motion_error"] = str(me)

        # Gate 3B: Optical Flow (Camera drift trên góc nền trên & head motion cho cảnh tĩnh)
        action_lower = (shot_spec.get("action_summary") or "").lower()
        has_body_motion_verb = any(
            v in action_lower for v in ("walk", "step", "fasten", "lift", "turn", "stand", "snatch", "nod", "shake", "enter", "exit", "pull", "push")
        )
        try:
            flow_res = cls.analyze_optical_flow(clip_path)
            metrics["optical_flow"] = flow_res
            icm_qc = shot_spec.get("intentional_camera_motion")
            native_3d_cam = isinstance(icm_qc, dict) and icm_qc.get("native_3d") is True
            if (
                flow_res.get("camera_drift_px", 0.0) > 28.0
                and (shot_spec.get("allow_camera_motion") is not True)
                and (not native_3d_cam)
            ):
                defects.append(
                    f"DEFECT_CAMERA_DRIFT: Camera tự lia/trôi nền quá ngưỡng khóa máy ({flow_res['camera_drift_px']}px > 28px)."
                )
            if (
                abs(float(flow_res.get("camera_zoom_pct", 0.0))) > 14.0
                and (shot_spec.get("allow_camera_motion") is not True)
                and (not native_3d_cam)
                and str(shot_spec.get("continuity_role") or "") != "character_exit"
            ):
                defects.append(
                    f"DEFECT_CAMERA_DRIFT: Camera tự zoom xuyên tâm quá ngưỡng khóa tĩnh ({flow_res['camera_zoom_pct']:+.1f}% > 14%)."
                )
            if (
                not has_dialogue
                and not has_body_motion_verb
                and (shot_spec.get("allow_camera_motion") is not True)
                and (not native_3d_cam)
                and (flow_res.get("nod_range_pct", 0.0) > 25.0 or flow_res.get("shake_range_pct", 0.0) > 25.0)
            ):
                defects.append(
                    f"DEFECT_UNLICENSED_HEAD_MOTION: Đầu lắc/gật bất thường ở cảnh tĩnh (nod={flow_res['nod_range_pct']}%, shake={flow_res['shake_range_pct']}%)."
                )
        except Exception as fe:
            metrics["optical_flow_error"] = str(fe)

        # Gate 4B: Actor Visual Consistency & Face Detection
        try:
            ff_raw = shot_spec.get("first_frame_path")
            ref_p = Path(ff_raw) if ff_raw and Path(ff_raw).is_file() else None
            actor_res = cls.analyze_actor_visual_consistency(clip_path, reference_image_path=ref_p)
            metrics["actor_consistency"] = actor_res
            id_sim = actor_res.get("identity_similarity")
            if id_sim is not None:
                if id_sim < 0.20:
                    warnings.append(
                        f"VISUAL_IDENTITY_DRIFT_WARNING: Độ tương đồng thị giác thấp so với ảnh gốc (identity_similarity={id_sim:.3f} < 0.20)."
                    )
                if (shot_spec.get("enforce_identity_qc") is True) and id_sim < 0.25:
                    defects.append(
                        f"DEFECT_VISUAL_IDENTITY_DRIFT: Nhân vật/bối cảnh lệch nghiêm trọng so với ảnh tham chiếu (identity_similarity={id_sim:.3f} < 0.25)."
                    )
        except Exception as ae:
            metrics["actor_consistency_error"] = str(ae)

        # Gate 4C: take identity vs the character anchor (SFace). Analysed here, decided after the trim window.
        face_gate_ctx = shot_spec.get("face_gate")
        face_gate_res: Optional[Dict[str, Any]] = None
        if isinstance(face_gate_ctx, dict):
            try:
                from studio_face import face_identity as _fid
                face_gate_res = _fid.run_gate(clip_path, face_gate_ctx)
            except Exception as fe:   # recorded, never a silent PASS
                face_gate_res = {"status": "NOT_RUN", "reason": f"GATE_ERROR: {type(fe).__name__}: {fe}"[:200]}

        # Gate 5: Faster-Whisper ASR (chạy trước Gate 4 trim để biết chính xác speech_end_s)
        speech_start_s = None
        speech_end_s = None
        repeat_cap_out_s: Optional[float] = None
        if has_dialogue:
            # WP R2's cleaning key belongs to dialogue, so it cannot replace a distinct voiceover.
            spoken = (
                expected_spoken_text(shot_spec, expected_dialogue) if speech_field == "dialogue" else expected_dialogue
            )
            has_asr_wr = g7 or (isinstance(world_rules, dict) and world_rules.get("asr_currency_norm_v1") is True)
            asr_res = (cls.verify_native_dialogue(clip_path, spoken, world_rules=world_rules) if has_asr_wr
                       else cls.verify_native_dialogue(clip_path, spoken))
            metrics["dialogue_qc"] = asr_res
            speech_start_s = asr_res.get("speech_start_s")
            speech_end_s = asr_res.get("speech_end_s")
            if asr_res.get("passed") and asr_res.get("words"):
                # the line said twice in a row: keep the first copy (the window is cut before the second one)
                repeat = cls.find_repeated_copy(asr_res["words"], spoken)
                if repeat is not None:
                    asr_res["repeat"] = repeat
                    gap = float(repeat["second_start_s"]) - float(repeat["first_end_s"])
                    if gap < cls.REPEAT_MIN_GAP_S:
                        defects.append(
                            f"DEFECT_REPEATED_LINE: dòng thoại bị lặp liền nhau ({repeat['n']} từ, copy 2 bắt đầu "
                            f"{float(repeat['second_start_s']):.2f}s ngay sau copy 1) — không cắt tách được."
                        )
                    elif float(repeat.get("covers_line", 1.0)) < cls.REPEAT_COVER_MIN:
                        defects.append(
                            f"DEFECT_REPEATED_LINE: {repeat['n']} từ lặp giữa câu (copy 1 mới đọc "
                            f"{float(repeat['covers_line']):.0%} câu thoại) — cắt trước copy 2 sẽ mất phần còn lại của câu."
                        )
                    else:
                        speech_end_s = float(repeat["first_end_s"])
                        repeat_cap_out_s = round(float(repeat["second_start_s"]) - 0.05, 2)
            if asr_res.get("spoken_stage_direction"):
                defects.append("DEFECT_SPOKEN_STAGE_DIRECTION: AI đọc thành tiếng chỉ dẫn sân khấu ('brief pause'/'short pause').")
            elif not asr_res.get("passed", False):
                wer_val = asr_res.get("wer", 1.0)
                guard = asr_res.get("meaning_guard") if isinstance(asr_res.get("meaning_guard"), dict) else {}
                if guard.get("passed") is False:
                    defects.append(
                        "DEFECT_DIALOGUE_MISMATCH: meaning changed against the script ("
                        + "; ".join(guard.get("reasons") or []) + f"), heard {str(asr_res.get('transcript') or '')[:80]!r}."
                    )
                elif asr_res.get("mode") == "short_line":
                    defects.append(
                        f"DEFECT_DIALOGUE_MISMATCH: Lời thoại ngắn không khớp kịch bản "
                        f"(similarity {asr_res.get('similarity', 0.0):.2f} < {cls.SHORT_LINE_MIN_SIMILARITY})."
                    )
                else:
                    defects.append(f"DEFECT_DIALOGUE_MISMATCH: Lời thoại nhận diện không khớp kịch bản (WER {wer_val * 100:.1f}% > 15%).")
            warnings.extend(asr_res.get("warnings") or [])

        # Gate 5B: Audio Signal Quality & Ventriloquist Lip-Sync Check
        try:
            audio_res = cls.analyze_audio_signal_and_lipsync(
                clip_path,
                has_dialogue=is_on_camera_lips,
                speech_start_s=speech_start_s,
                speech_end_s=speech_end_s,
            )
            metrics["audio_lipsync"] = audio_res
            clip_ratio = float(audio_res.get("clipping_ratio", 0.0))
            if clip_ratio > 0.05:
                warnings.append(f"AUDIO_CLIPPING_WARNING: Tín hiệu âm thanh bị quá tải/xén đỉnh (clipping_ratio={clip_ratio:.3f}).")
            if clip_ratio > 0.20:
                defects.append(f"DEFECT_AUDIO_CLIPPING: Tín hiệu âm thanh bị vỡ nghiêm trọng (clipping_ratio={clip_ratio:.3f} > 0.20).")

            if has_dialogue:
                rms_val = float(audio_res.get("rms_dbfs", -100.0))
                if rms_val < -55.0:
                    defects.append(
                        f"DEFECT_SILENT_DIALOGUE_TRACK: Clip có lời thoại nhưng luồng âm thanh câm (rms_dbfs={rms_val:.2f} < -55.0 dBFS)."
                    )
                if is_on_camera_lips:
                    mouth_e = audio_res.get("mouth_motion_energy")
                    if mouth_e is not None and float(mouth_e) < 0.15:
                        warnings.append("VENTRILOQUIST_LIPSYNC_WARNING: Có tiếng thoại nhưng vùng mặt/khẩu hình gần như bất động")
                        if shot_spec.get("enforce_lipsync_qc") is True:
                            defects.append(
                                f"DEFECT_LIPSYNC_FROZEN_MOUTH: Khẩu hình bất động trong cửa sổ thoại (mouth_motion_energy={float(mouth_e):.3f} < 0.15)."
                            )
        except Exception as ale:
            metrics["audio_lipsync_error"] = str(ale)

        # Gate 5D: per-speaker lip check (studio_face.speaker_lip) or listener-silence check for non-lipsync dialogue coverage.
        if is_offscreen_vo and has_dialogue:
            metrics["speaker_lip"] = {"status": "SKIPPED_BY_DESIGN", "reason": "NATIVE_OFFSCREEN_VO"}
        elif has_dialogue and raw_lip_vis == "distant_wide":
            metrics["speaker_lip"] = {"status": "SKIPPED_BY_DESIGN", "reason": "DISTANT_WIDE"}
        elif has_dialogue and raw_lip_vis in ("offscreen_speaker", "back_of_speaker"):
            if not isinstance(face_gate_ctx, dict):
                metrics["speaker_lip"] = {"status": "NOT_RUN", "reason": f"NO_FACE_GATE_CONTEXT_{raw_lip_vis.upper()}"}
            else:
                try:
                    from studio_face import speaker_lip as _sl
                    ls_res = _sl.listener_silence_check(clip_path, lip_shot, face_gate_ctx, speech_start_s, speech_end_s)
                except Exception as lse:
                    ls_res = {"status": "NOT_RUN", "reason": f"CHECK_ERROR: {type(lse).__name__}: {lse}"[:200]}
                metrics["speaker_lip"] = ls_res
                ls_msg = _sl.warning_message(ls_res) if ls_res.get("status") not in ("NOT_RUN", "PASS") else None
                if ls_msg:
                    warnings.append(ls_msg)
                    if shot_spec.get("enforce_speaker_lip_qc") is True:
                        defects.append(f"DEFECT_{ls_msg}")
        elif is_on_camera_lips and not isinstance(face_gate_ctx, dict):
            metrics["speaker_lip"] = {"status": "NOT_RUN", "reason": "NO_FACE_GATE_CONTEXT"}
            if shot_spec.get("enforce_speaker_lip_qc") is True:
                warnings.append("SPEAKER_LIP_NOT_RUN: enforce_speaker_lip_qc is set but the shot has no face_gate context")
        elif is_on_camera_lips:
            try:
                from studio_face import speaker_lip as _sl
                sl_chars = shot_spec.get("characters")
                if not (isinstance(sl_chars, list) and sl_chars and all(isinstance(c, dict) for c in sl_chars)):
                    sl_chars = _sl.chars_from_ctx(shot_spec, face_gate_ctx)
                sl_res = _sl.speaker_lip_check(clip_path, lip_shot, sl_chars, face_gate_ctx,
                                               speech_start_s, speech_end_s)
            except Exception as sle:   # recorded, never a silent PASS
                sl_res = {"status": "NOT_RUN", "reason": f"CHECK_ERROR: {type(sle).__name__}: {sle}"[:200]}
            metrics["speaker_lip"] = sl_res
            sl_msg = _sl.warning_message(sl_res) if sl_res.get("status") not in ("NOT_RUN", "PASS") else None
            if sl_res.get("status") == "NOT_RUN" and shot_spec.get("enforce_speaker_lip_qc") is True:
                warnings.append(f"SPEAKER_LIP_NOT_RUN: {sl_res.get('reason')}"[:200])
            if sl_msg:
                warnings.append(sl_msg)
                if shot_spec.get("enforce_speaker_lip_qc") is True:
                    defects.append(f"DEFECT_{sl_msg}")

        # Gate 5C: stray speech on a shot without dialogue. Kept out of speech_start_s/speech_end_s on purpose: those
        # drive the dialogue trim, lip-sync window and defensive cut, which a silent shot must not get.
        if not has_dialogue:
            rms_known = metrics.get("audio_lipsync", {}).get("rms_dbfs") if isinstance(metrics.get("audio_lipsync"), dict) else None
            stray = cls.detect_stray_speech(clip_path, rms_dbfs=rms_known)
            metrics["stray_speech_qc"] = stray
            n_lex = len(stray.get("lexical_words") or [])
            heard = (stray.get("transcript") or "").strip()
            if (n_lex >= cls.STRAY_SPEECH_DEFECT_WORDS
                    and float(stray.get("confident_share") or 0.0) >= cls.STRAY_SPEECH_MIN_CONFIDENT_SHARE
                    and shot_spec.get("allow_background_speech") is not True):
                defects.append(
                    f"DEFECT_STRAY_SPEECH: Shot không có thoại nhưng nghe thấy {n_lex} từ rõ ({heard[:80]!r})."
                )
                if g7 and str(shot_spec.get("audio_mode") or "").upper() in ("SILENT", "SILENT_ACTION"):
                    planned = shot_spec.get("target_trim_duration_s", shot_spec.get("duration_s"))
                    candidate = cls._speech_free_trim_candidate(stray.get("words") or [], duration, planned)
                    if candidate is not None:
                        metrics["stray_speech_trim_candidate"] = candidate
            elif int(stray.get("confident_words") or 0) > 0:
                warnings.append(f"STRAY_SPEECH_WARNING: Shot không có thoại có âm giống tiếng nói ({heard[:80]!r}).")
            elif stray.get("error"):
                warnings.append(f"STRAY_SPEECH_UNCHECKED: {stray['error']}")

        # Gate 4: Giải phẫu bàn tay & Defensive Cut Point
        prompt_text = (shot_spec.get("prompt") or shot_spec.get("compiled_prompt") or shot_spec.get("text") or "").lower()
        has_hand_action = any(w in prompt_text for w in ["hand", "finger", "phone", "badge", "hold", "touch", "grip", "throttle", "intercom"])
        defensive_trim_out_s = None

        if has_hand_action:
            metrics["hand_audit_required"] = True
            if shot_spec.get("has_hand_defect") or shot_spec.get("reject_hand"):
                defects.append("DEFECT_ANATOMICAL_HAND_MUTATION: Phát hiện dị tật ngón tay/ngón dính/ngón thừa trong tương tác đồ vật.")
            spike_t = motion_res.get("hand_spike_time_s")
            if spike_t is not None:
                if speech_end_s is not None and spike_t > speech_end_s + 0.35:
                    defensive_trim_out_s = round(max(speech_end_s + 0.45, spike_t - 0.15), 2)
                    warnings.append(f"DEFENSIVE_TRIM_APPLIED: Phát hiện biến động vùng tay tại {spike_t}s sau thoại, cắt bảo vệ tại {defensive_trim_out_s}s.")
                else:
                    warnings.append(f"HAND_SPIKE_DETECTED: Biến động mạnh vùng tương tác tay tại {spike_t}s — cần kiểm tra contact strip.")

        # Gate 3C: Spatial Continuity 3x3 HSV Grid & Auto-Settle Trim (chạy sau ASR để biết speech_start/end)
        dyn_text = f"{action_lower} {(shot_spec.get('narration') or '').lower()}"
        is_walking_shot = any(
            w in dyn_text
            for w in (
                "walk", "enter", "exit", "corridor", "concourse", "step", "pace",
                "lift", "sky", "cloud", "applause", "cheer", "watch", "crowd",
                "graduation ring", "gleaming",
            )
        )
        spatial_res: Dict[str, Any] = {}
        try:
            spatial_res = cls.analyze_spatial_continuity(
                clip_path,
                has_dialogue=has_dialogue,
                speech_start_s=speech_start_s,
                speech_end_s=speech_end_s,
                min_duration_s=min_duration_s,
                is_walking_shot=is_walking_shot,
                allow_camera_motion=bool(shot_spec.get("allow_camera_motion")),
            )
            metrics["spatial_continuity"] = spatial_res
            if spatial_res.get("has_internal_cut"):
                defects.append(
                    f"DEFECT_INTERNAL_SCENE_CUT: Phát hiện cắt nhảy/biến đổi bố cục nội bộ (span_grid_corr={spatial_res.get('span_grid_corr')})."
                )
        except Exception as se:
            metrics["spatial_continuity_error"] = str(se)

        # A merged business+line beat (compiler `pre_action_s`, opt-in projects only) must keep the whole business, so
        # neither the speech-start trim nor the early-transition / settle trims may move trim_in past the clip start.
        pre_action_s = shot_spec.get("pre_action_s")
        keeps_business = bool(
            has_dialogue and isinstance(pre_action_s, (int, float)) and not isinstance(pre_action_s, bool)
            and pre_action_s > 0 and shot_spec.get("pre_action_synthetic") is not True
        )

        editorial_v5_qc = isinstance(world_rules, dict) and world_rules.get("editorial_continuity_v5") is True

        # Tính toán cửa sổ cắt tối ưu cho hậu kỳ (khử khoảng chết 2 đầu; siết nhịp Anchor + Micro-Cut ở v5)
        if staging_kind == "source_action":
            # The whole clip, except for a short use cut from a 10 s request (`short_use`, set by the compiler only when the
            # project opted in to the 10 s request): its authored hold (target_trim 5 s) is the used window, so the
            # request changed and the window did not. Every other source action keeps its whole clip, as before.
            hold = shot_spec.get("target_trim_duration_s")
            hold = float(hold) if isinstance(hold, (int, float)) and not isinstance(hold, bool) and hold > 0 else None
            trim_in = 0.0
            trim_out = hold if shot_spec.get("short_use") and hold is not None and duration > hold + 0.5 else duration
        elif has_dialogue and speech_end_s is not None:
            cinema_v2_qc = isinstance(world_rules, dict) and world_rules.get("cinema_staging_v2") is True
            head_pad = 0.14 if editorial_v5_qc else (0.18 if cinema_v2_qc else 0.25)
            is_anchor_finale = bool(
                shot_spec.get("is_climax_closeup")
                or shot_spec.get("is_scene_turn")
                or str(shot_spec.get("transition_out") or "cut").strip().lower() not in ("", "cut")
            )
            tail_pad = (
                (0.55 if is_anchor_finale else 0.28)
                if editorial_v5_qc
                else ((0.50 if is_anchor_finale else 0.34) if cinema_v2_qc else 0.60)
            )
            trim_in = max(0.0, round((speech_start_s or 0.0) - head_pad, 2))
            if keeps_business:
                if cinema_v2_qc and speech_start_s is not None:
                    lead_allow = min(float(pre_action_s or 0.75), 0.85)
                    trim_in = max(0.0, round(float(speech_start_s) - lead_allow, 2))
                else:
                    trim_in = 0.0   # business before the line: the kept window opens with the business (pre-speech window)
            trim_out = min(duration, round(speech_end_s + tail_pad, 2))
            if defensive_trim_out_s is not None:
                trim_out = min(trim_out, defensive_trim_out_s)
            trim_out = max(trim_in + 1.5, trim_out)
        else:
            target_dur = cls.fallback_trim_target_s(shot_spec, duration)
            if (
                editorial_v5_qc
                and shot_spec.get("target_trim_duration_s") is None
                and str(shot_spec.get("shot_role") or "") != "establishing"
            ):
                craft_low = str(shot_spec.get("shot_craft") or "").strip().lower()
                frm_low = str(shot_spec.get("framing") or "").strip().lower()
                if craft_low in ("macro_prop_insert", "overhead_90_tabletop", "pillow_atmospheric_cutaway") or "insert" in frm_low:
                    target_dur = min(target_dur, 2.2)
            trim_in = 0.0
            trim_out = min(duration, target_dur)

        # Enforce settled_in_s on pre-speech spatial cuts (editorial_continuity_v5 dialogue): either advance trim_in past
        # the pre-speech cut or flag DEFECT_INTERNAL_SCENE_CUT when the jump cut intrudes into spoken words.
        settled_in_raw = spatial_res.get("settled_in_s") if isinstance(spatial_res, dict) else None
        if (
            editorial_v5_qc
            and has_dialogue
            and isinstance(settled_in_raw, (int, float))
            and not isinstance(settled_in_raw, bool)
            and settled_in_raw > 0
        ):
            settled_in = float(settled_in_raw)
            can_trim_past_cut = (
                staging_kind != "source_action"
                and not keeps_business
                and (speech_start_s is None or settled_in <= float(speech_start_s) + 0.05)
                and (trim_out - settled_in) >= max(1.5, min_duration_s)
            )
            if can_trim_past_cut:
                trim_in = max(trim_in, round(settled_in, 2))
                trim_out = min(duration, max(trim_in + 1.5, trim_out))
            elif trim_in < settled_in - 0.05 and not spatial_res.get("has_internal_cut"):
                spatial_res["has_internal_cut"] = True
                defects.append(
                    f"DEFECT_INTERNAL_SCENE_CUT: Phát hiện cắt nhảy bố cục trước thoại tại {settled_in:.2f}s không thể cắt bỏ an toàn."
                )

        # Cut-on-motion head trim (editorial_continuity_v5): shave static I2V keyframe inertia [0..0.28s] when headroom permits
        editorial_v5_qc = isinstance(world_rules, dict) and world_rules.get("editorial_continuity_v5") is True
        onset_val = float(motion_res.get("motion_onset_s") or 0.0) if isinstance(motion_res, dict) else 0.0
        if (
            editorial_v5_qc
            and 0.08 <= onset_val <= 0.35
            and staging_kind != "source_action"
            and not keeps_business
            and str(shot_spec.get("shot_role") or "") != "establishing"
        ):
            shave = round(min(onset_val, 0.28), 2)
            if has_dialogue and speech_start_s is not None and float(speech_start_s) >= 0.55:
                safe_in = round(min(shave, float(speech_start_s) - 0.22), 2)
                if safe_in > trim_in and (trim_out - safe_in) >= max(1.5, min_duration_s):
                    trim_in = safe_in
            elif not has_dialogue and trim_in == 0.0 and duration >= trim_out + shave:
                trim_in = shave
                trim_out = round(min(duration, trim_out + shave), 2)

        # Gate 3D (`L073`): Unattended Background Fixture / Window Anomaly Detection inside `[0 .. trim_out]`
        if (
            (isinstance(world_rules, dict) and world_rules.get("cinema_staging_v2") is True)
            or shot_spec.get("lock_static_camera") is True
        ) and not (shot_spec.get("allow_camera_motion") is True):
            try:
                fboxes_qc = (metrics.get("actor_consistency") or {}).get("face_boxes") if isinstance(metrics.get("actor_consistency"), dict) else None
                drift_qc = float((metrics.get("optical_flow") or {}).get("camera_drift_px", 0.0)) if isinstance(metrics.get("optical_flow"), dict) else 0.0
                bg_anom = cls.analyze_unattended_background_motion(
                    clip_path,
                    shot_spec,
                    face_boxes=fboxes_qc,
                    drift_px=drift_qc,
                    max_t=trim_out,
                )
                metrics["unattended_bg_motion"] = bg_anom
                if bg_anom.get("triggered"):
                    t_anom = float(bg_anom.get("first_anom_s") or 0.0)
                    cand_bg_out = round(max(0.0, t_anom - 0.15), 2)
                    need_min_bg = float(shot_spec.get("needed_duration_s") or shot_spec.get("target_trim_duration_s") or min_duration_s or 2.0)
                    can_def_trim = (
                        (has_dialogue and speech_end_s is not None and cand_bg_out >= float(speech_end_s) + 0.25 and (cand_bg_out - trim_in) >= 1.5)
                        or (not has_dialogue and (cand_bg_out - trim_in) >= max(1.2, need_min_bg * 0.72))
                    )
                    if can_def_trim and cand_bg_out < trim_out:
                        trim_out = cand_bg_out
                        defensive_trim_out_s = cand_bg_out if defensive_trim_out_s is None else min(defensive_trim_out_s, cand_bg_out)
                        warnings.append(
                            f"DEFENSIVE_BG_TRIM_APPLIED: Phát hiện vật thể/ánh sáng nền tự chuyển động tại {t_anom:.2f}s, cắt bảo vệ tại {trim_out:.2f}s."
                        )
                    else:
                        defects.append(
                            f"DEFECT_UNATTENDED_BACKGROUND_MOTION: Vật thể nền/cửa tủ/cửa sổ tự chuyển động không người tác động tại {t_anom:.2f}s ({bg_anom.get('confirmed')})."
                        )
            except Exception as bge:
                metrics["unattended_bg_motion_error"] = str(bge)

        # Resolve v3 specialty window caps up front (enforced before and after reaction tail, never silently truncating speech)
        v3_qc_on = (
            isinstance(world_rules, dict)
            and (
                (
                    world_rules.get("cinema_camera_craft_v3") is True
                    and isinstance(shot_spec.get("resolved_camera_craft"), dict)
                )
                or (
                    world_rules.get("model_first_contracts_v1") is True
                    and isinstance(shot_spec.get("camera_contract"), dict)
                )
            )
        )
        v3_caps_eval: Optional[Tuple[float, float]] = None
        if v3_qc_on:
            try:
                from muse_studio.core import cinema_grammar_v3 as _cg3_eval
                v3_caps_eval = _cg3_eval.effective_window_caps(shot_spec)
            except Exception as _ce:
                metrics["camera_trajectory_v3_error"] = str(_ce)
                defects.append(f"DEFECT_CAMERA_TRAJECTORY_UNVERIFIED: Không đọc được hợp đồng v3 ({_ce}).")

        early_cut_s = motion_res.get("early_transition_cut_s")
        if staging_kind != "source_action" and not keeps_business and early_cut_s is not None and (
            not has_dialogue or speech_start_s is None or speech_start_s >= 1.10
        ):
            trim_in = max(trim_in, float(early_cut_s))
            trim_out = min(duration, max(trim_in + 1.5, trim_out))
            warnings.append("EARLY_TRANSITION_TRIMMED: Cắt bỏ chuyển trạng thái đầu clip trước 1.25s.")

        if has_dialogue:
            if spatial_res.get("settled_in_s") is not None and not keeps_business:
                trim_in = max(trim_in, float(spatial_res["settled_in_s"]))
                trim_out = min(duration, max(trim_in + 1.5, trim_out))
        elif staging_kind != "source_action":
            if (
                spatial_res.get("settled_in_s") is not None
                and spatial_res.get("settled_out_s") is not None
                and not spatial_res.get("has_internal_cut")
            ):
                s_in = float(spatial_res["settled_in_s"])
                s_out = float(spatial_res["settled_out_s"])
                trim_in = s_in
                trim_out = min(duration, s_out, s_in + target_dur)
                if s_in > 0.25:
                    warnings.append(f"AUTO_SETTLE_TRIM: Đã cắt bỏ chuyển trạng thái đầu clip [0..{s_in:.2f}s].")

        # Preserve Gate 3B/3D `defensive_trim_out_s` clamp against later `early_cut_s` / `AUTO_SETTLE_TRIM` overwrites (`L085`)
        if defensive_trim_out_s is not None and trim_out > defensive_trim_out_s:
            trim_out = defensive_trim_out_s
            need_min_post = float(shot_spec.get("needed_duration_s") or shot_spec.get("target_trim_duration_s") or min_duration_s or 2.0)
            if (trim_out - trim_in) < max(1.2, need_min_post * 0.72) and not any(
                "DEFECT_UNATTENDED_BACKGROUND_MOTION" in d for d in defects
            ):
                defects.append(
                    f"DEFECT_UNATTENDED_BACKGROUND_MOTION: Sau cắt bảo vệ nền tại {defensive_trim_out_s:.2f}s cửa sổ còn lại quá ngắn ({max(0.0, trim_out - trim_in):.2f}s)."
                )

        if repeat_cap_out_s is not None and trim_out > repeat_cap_out_s:
            trim_out = repeat_cap_out_s
            warnings.append(f"REPEATED_LINE_TRIMMED: dòng thoại lặp, cắt trước copy thứ hai tại {trim_out:.2f}s.")
            if trim_out - trim_in < 1.0:
                defects.append(
                    f"DEFECT_REPEATED_LINE: sau khi cắt bỏ copy lặp chỉ còn {max(0.0, trim_out - trim_in):.2f}s (< 1.0s)."
                )

        # Gate 3D: hard cut (instant scene change) inside the kept window. A cut in a discarded head/tail is harmless;
        # one inside moves the window into the cut-free segment that still holds the line, else REJECT.
        if staging_kind != "source_action":
            try:
                hc = cls.detect_hard_cuts(clip_path)
                fit = cls.fit_window_to_cuts(
                    hc["cuts"], trim_in, trim_out, duration,
                    has_dialogue=has_dialogue, speech_start_s=speech_start_s, speech_end_s=speech_end_s,
                    min_keep_s=float(min_duration_s),
                )
                metrics["hard_cuts"] = {"cuts": hc["cuts"], "inside_window": fit["inside"], "action": fit["action"]}
                if fit["action"] == "reject":
                    defects.append(f"DEFECT_HARD_CUT: {fit['reason']}.")
                elif fit["action"] == "trimmed":
                    trim_in, trim_out = float(fit["trim_in"]), float(fit["trim_out"])
                    warnings.append(f"HARD_CUT_TRIMMED: {fit['reason']} [{trim_in:.2f}, {trim_out:.2f}].")
            except Exception as ce:   # recorded, never a silent PASS
                metrics["hard_cuts_error"] = f"{type(ce).__name__}: {ce}"[:200]
                warnings.append(f"HARD_CUT_UNCHECKED: {metrics['hard_cuts_error']}")

        # take_drift_gate (per-shot key, absent = OFF): no trim may keep a drifted span. The clip is measured once here;
        # a window that reaches a span is cut back to the pre-drift part, or left as it is for Gate 3F to reject.
        drift_samples = drift_kf = drift_cap_s = drift_exc = None
        if shot_spec.get("take_drift_gate"):
            try:
                from studio_face import kf_drift as _kd, take_drift as _td
                kf_raw = shot_spec.get("first_frame_path")
                drift_kf = _kd.frame_stats(Path(str(kf_raw))) if kf_raw and Path(str(kf_raw)).is_file() else None
                drift_samples = _td.analyse_clip(clip_path, absolute=_td.absolute_enabled(shot_spec))
                spans = _td.drift_spans(shot_spec, drift_samples, drift_kf)
                drift_cap_s = _td.pre_drift_cap_s(spans)
                if drift_cap_s is not None and staging_kind != "source_action" and trim_out > spans[0]["from_s"]:
                    fitted = cls.fit_window_before_drift(
                        trim_in, trim_out, drift_cap_s, min_keep_s=float(min_duration_s), has_dialogue=has_dialogue,
                        speech_start_s=speech_start_s, speech_end_s=speech_end_s,
                        cuts=(metrics.get("hard_cuts") or {}).get("cuts"))
                    if fitted is not None:
                        warnings.append(
                            f"TAKE_DRIFT_TRIMMED: origin=MODEL, drift from {spans[0]['from_s']}s; window "
                            f"[{trim_in:.2f}, {trim_out:.2f}] cut back to the pre-drift [{fitted[0]:.2f}, {fitted[1]:.2f}].")
                        trim_in, trim_out = fitted
            except Exception as te:   # recorded by Gate 3F, never silent
                drift_exc = te

        if v3_caps_eval is not None:
            v3_max_out = round(min(v3_caps_eval[1], trim_in + v3_caps_eval[0]), 2)
            if has_dialogue and speech_end_s is not None and float(speech_end_s) > v3_max_out + 0.05:
                defects.append(
                    f"DEFECT_SPECIALTY_SPEECH_OVERFLOW: Thoại kết thúc tại {float(speech_end_s):.2f}s vượt trần "
                    f"shot specialty ({v3_max_out:.2f}s; max_keep={v3_caps_eval[0]:.2f}s, max_end={v3_caps_eval[1]:.2f}s)."
                )
            trim_out = round(min(trim_out, v3_max_out), 2)
            if trim_out <= trim_in:
                trim_in = max(0.0, round(trim_out - min(1.0, v3_caps_eval[0]), 2))

        metrics["trim_window"] = {
            "trim_in_s": round(trim_in, 2),
            "trim_out_s": round(trim_out, 2),
            "defensive_trim_out_s": defensive_trim_out_s,
            "trimmed_duration_s": round(max(0.1, trim_out - trim_in), 2),
        }
        if drift_cap_s is not None:   # take_drift_gate_v1: a later stage must not stretch the window into the drift
            metrics["trim_window"]["drift_cap_s"] = round(float(drift_cap_s), 2)

        face_gate_raw = face_gate_res   # the un-windowed result: the reaction tail re-judges a longer window from it
        if face_gate_res is not None:
            if face_gate_res.get("characters"):
                # only the kept window [trim_in, trim_out) is judged: a drift that starts at/after trim_out is a trim hint,
                # drift in a discarded prefix is ignored
                try:
                    from studio_face import face_identity as _fid
                    face_gate_res = _fid.rejudge(face_gate_res, needed_s=float(trim_out), from_s=float(trim_in))
                except Exception as fe:
                    face_gate_res = {"status": "NOT_RUN", "reason": f"GATE_ERROR: {type(fe).__name__}: {fe}"[:200]}
            metrics["face_identity"] = face_gate_res
            if face_gate_res.get("status") == "NOT_RUN":
                # explicit, never a PASS by omission
                warnings.append(f"FACE_GATE_NOT_RUN: {face_gate_res.get('reason') or 'unknown'}")
            if face_gate_res.get("status") == "UNVERIFIED_BY_DESIGN":
                # opening_state puts the face back-to-camera / down / edge-cropped: not a PASS, not a REJECT, said out loud
                warnings.append(f"FACE_UNVERIFIED_BY_DESIGN: {face_gate_res.get('reason') or 'no reason recorded'}")
            if face_gate_res.get("status") == "UNVERIFIED_PROFILE":
                # gap_g4_v1: a turned / small face with no matching profile reference: held for review, never a PASS
                warnings.append("FACE_UNVERIFIED_PROFILE: " + "; ".join(face_gate_res.get("warnings") or
                                                                       ["no matching profile reference"]))
            if face_gate_res.get("status") == "INCONCLUSIVE_SMALL_FACE":
                # drift judged on small faces (wide shot / head down) with a keyframe that matches the anchor: not a PASS,
                # not a REJECT -> the agent checks identity visually (review_flags in qc_audit_report.json)
                _ic = face_gate_res.get("inconclusive_characters") or []
                _hr = [((face_gate_res.get("characters") or {}).get(c) or {}).get("median_face_hr") for c in _ic]
                warnings.append(f"FACE_IDENTITY_INCONCLUSIVE_SMALL_FACE: {','.join(_ic)} similarity below threshold on faces "
                                f"only {_hr} of frame height; keyframe matches the anchor, check identity visually.")
            if face_gate_res.get("status") == "IDENTITY_INCONCLUSIVE":
                # identity_v1 (set only when the shot's face_gate block carries it): too few measurable faces in the
                # kept window: held as a defect, never a PASS; a signed judge verdict on the kept window releases it
                from studio_face import face_identity as _fid
                defects.append(_fid.inconclusive_message(face_gate_res))
            if face_gate_res.get("status") == "REJECT":
                from studio_face import face_identity as _fid
                defects.append(_fid.defect_message(face_gate_res))
            elif face_gate_res.get("suggested_trim_out_s") is not None:
                suggested = float(face_gate_res["suggested_trim_out_s"])
                metrics["face_identity_suggested_trim_out_s"] = suggested
                if suggested > trim_in + 1.0:
                    trim_out = min(trim_out, suggested)
                    metrics["trim_window"]["trim_out_s"] = round(trim_out, 2)
                    metrics["trim_window"]["trimmed_duration_s"] = round(max(0.1, trim_out - trim_in), 2)

        # cut_review_v1 (C06): a turn line keeps the listener's reaction. Only a shot marked from
        # `turn_tail_shot_ids` carries `reaction_tail_s`; the longer window never changes a verdict.
        tail_s = shot_spec.get("reaction_tail_s")
        if (tail_s and has_dialogue and speech_end_s is not None and staging_kind != "source_action" and not defects
                and "hard_cuts_error" not in metrics):
            v3_tail_caps = (v3_caps_eval[1], round(trim_in + v3_caps_eval[0], 3)) if v3_caps_eval is not None else ()
            out_s = cls.reaction_tail_out_s(
                trim_out, speech_end_s=speech_end_s, tail_s=float(tail_s), duration=duration,
                caps=(defensive_trim_out_s, repeat_cap_out_s, metrics.get("face_identity_suggested_trim_out_s"),
                      drift_cap_s, *v3_tail_caps),
                cuts=(metrics.get("hard_cuts") or {}).get("cuts") or [],
                pauses=(metrics.get("dialogue_qc") or {}).get("pauses") or [])
            if out_s > trim_out and (face_gate_raw or {}).get("characters"):
                # same face verdict and no drift inside the longer window, else the shorter window stays
                try:
                    from studio_face import face_identity as _fid
                    judged = _fid.rejudge(face_gate_raw, needed_s=out_s, from_s=float(trim_in))
                    hint = judged.get("suggested_trim_out_s")
                    if judged.get("status") != face_gate_res.get("status") or (hint is not None and float(hint) < out_s):
                        out_s = trim_out
                    else:
                        face_gate_res = metrics["face_identity"] = judged
                except Exception as fe:   # recorded, the judged window is kept
                    metrics["reaction_tail_error"] = f"{type(fe).__name__}: {fe}"[:200]
                    out_s = trim_out
            if out_s > trim_out:
                metrics["reaction_tail"] = {"base_trim_out_s": round(trim_out, 2), "trim_out_s": out_s}
                trim_out = out_s
                metrics["trim_window"]["trim_out_s"] = round(trim_out, 2)
                metrics["trim_window"]["trimmed_duration_s"] = round(max(0.1, trim_out - trim_in), 2)

        # Gate 3E (`cinema_camera_craft_v3` Phase 2A): evaluate over FINAL `[trim_in, trim_out]` (fail closed on error/invalid)
        if v3_qc_on:
            needs_contract = True
            try:
                from muse_studio.core import cinema_grammar_v3 as _cg3_e3
                needs_contract = _cg3_e3.trajectory_contract_for(shot_spec) is not None
                traj_res = cls.analyze_camera_trajectory(clip_path, shot_spec, min_t=trim_in, max_t=trim_out)
                metrics["camera_trajectory_v3"] = traj_res
                if needs_contract and not traj_res.get("valid"):
                    defects.append(
                        f"DEFECT_CAMERA_TRAJECTORY_UNVERIFIED: Không thể kiểm chứng quỹ đạo camera v3 "
                        f"(reason={traj_res.get('reason') or 'invalid'})."
                    )
                for td in traj_res.get("defects") or []:
                    defects.append(str(td))
                for tw in traj_res.get("warnings") or []:
                    warnings.append(str(tw))
            except Exception as tre:
                metrics["camera_trajectory_v3_error"] = str(tre)
                if needs_contract:
                    defects.append(f"DEFECT_CAMERA_TRAJECTORY_UNVERIFIED: Lỗi ngoại lệ khi kiểm chứng camera v3 ({tre}).")

        # Gate 3E-Object (`L-PREVIEW-002`): moving-camera unattended stationary object / parked-vehicle motion check
        # Runs independently of `cinema_camera_craft_v3` so legitimate camera moves remain enabled while self-moving
        # parked vehicles/machines are still caught across the full kept window `[trim_in, trim_out]`.
        if shot_spec.get("allow_camera_motion") is True:
            try:
                from muse_studio.core import machine_causality as _mc_eval

                if _mc_eval.requires_stationary_object_qc(shot_spec):
                    mco_res = cls.analyze_moving_camera_object_motion(
                        clip_path, shot_spec, min_t=trim_in, max_t=trim_out
                    )
                    metrics["moving_camera_object_qc"] = mco_res
                    for mcd in mco_res.get("defects") or []:
                        defects.append(str(mcd))
                    for mcw in mco_res.get("warnings") or []:
                        warnings.append(str(mcw))
            except Exception as mce:
                metrics["moving_camera_object_qc_error"] = str(mce)
                warnings.append(f"MOVING_CAM_OBJECT_QC_ERROR: {mce}")

        # Gate 3F: take drift (world_rules.take_drift_gate_v1, per-shot key `take_drift_gate`; absent = OFF, nothing runs).
        # The KEPT window (after trim / reaction tail) is judged against the keyframe / plan: size by chained ORB zoom since
        # the first frame, light by luma vs the planned time of day and the keyframe. A trip is a REJECT with origin MODEL;
        # a trim that dropped a head and kept the drifted tail is recorded as origin PIPELINE (S510: trim [0..4.5] kept a
        # drifted tail and QC passed it). Not-judged / unreadable is recorded, never a silent PASS.
        if shot_spec.get("take_drift_gate"):
            try:
                if drift_exc is not None:
                    raise drift_exc
                from studio_face import take_drift as _td
                tres = _td.judge(shot_spec, drift_samples, (float(trim_in), float(trim_out)), drift_kf)
                metrics["take_drift"] = tres
                for line in _td.defect_text(tres):
                    defects.append(f"DEFECT_{line}")
                warnings.extend(_td.pipeline_text(tres))
                if tres.get("version") in (_td.G4_VERSION, _td.G4_CRAFT_VERSION):   # gap_g4_v1 only: OFF stays identical
                    warnings.extend(f"TAKE_SIZE_WARN: {w}" for w in tres.get("warnings") or [])
                # group 15: not judged (unreadable / reference lost under a PASS) is recorded as `unchecked`; the lane
                # autopilot forces a review on it (FLAGGED TAKE_DRIFT_UNCHECKED), a PASS alone never keeps it
                unchecked = _td.unchecked_reason(tres)
                if unchecked:
                    tres["unchecked"] = unchecked
                    warnings.append(f"TAKE_DRIFT_UNCHECKED: {unchecked}")
            except Exception as te:   # recorded, never silent
                reason = f"{type(te).__name__}: {te}"[:200]
                metrics["take_drift"] = {"status": "NOT_RUN", "reason": reason, "unchecked": reason}
                warnings.append(f"TAKE_DRIFT_UNCHECKED: {reason}")

        # Gate 3E: wardrobe drift (torso colour under the tracked face changes inside the kept window). Colour is a coarse
        # signal, so a hit is a REVIEW warning for the agent's eyes (never a defect, never an automatic trim).
        if face_gate_res is not None and face_gate_res.get("status") != "NOT_RUN" and not defects:
            try:
                from studio_face import wardrobe as _wd
                kf_img = None
                kf_path = shot_spec.get("first_frame_path")
                if kf_path and Path(str(kf_path)).is_file():
                    kf_img = cv2.imread(str(kf_path))
                wres = _wd.judge(_wd.analyse_clip(clip_path, kf_img), from_s=float(trim_in), to_s=float(trim_out))
                metrics["wardrobe"] = {**wres, "version": _wd.ANALYSIS_VERSION}
                if wres["status"] == "REVIEW":
                    warnings.append(_wd.flag_message(wres))
            except Exception as we:   # recorded, never silent
                metrics["wardrobe"] = {"status": "NOT_RUN", "reason": f"{type(we).__name__}: {we}"[:200]}
                warnings.append(f"WARDROBE_UNCHECKED: {metrics['wardrobe']['reason']}")

        if strip_output_path is not None:
            ts_points = [
                max(0.2, trim_in + 0.3),
                round((trim_in + trim_out) * 0.5, 2),
                max(0.4, trim_out - 0.3),
                max(0.5, duration - 0.4),
            ]
            strip_p = cls.generate_qc_strip(
                clip_path,
                strip_output_path,
                timestamps=ts_points,
                label_prefix=str(shot_spec.get("shot_id") or shot_spec.get("id") or ""),
            )
            if strip_p:
                metrics["qc_strip"] = str(strip_p)

        # trim_by_quality_v1 (world_rules flag, per-shot key `trim_by_quality`; absent = OFF, nothing runs): record the
        # measured facts of the whole take for the reviewer's window pick. Metrics only: no warning, no window change.
        if shot_spec.get("trim_by_quality") and not defects:
            try:
                cls._trim_facts(clip_path, shot_spec, metrics, duration=duration, has_dialogue=has_dialogue,
                                is_walking_shot=is_walking_shot, motion_res=motion_res, spatial_res=spatial_res,
                                has_hand_action=has_hand_action, drift_samples=drift_samples, drift_kf=drift_kf,
                                drift_exc=drift_exc, line=(speech_start_s, speech_end_s), face_raw=face_gate_raw)
            except Exception as e:   # no facts = no picked window can validate; the QC window stays
                metrics[trim_quality_mod.FACTS_KEY] = {"error": f"{type(e).__name__}: {e}"[:200]}

        verdict = "PASS" if len(defects) == 0 else "REJECT"
        result: Dict[str, Any] = {
            "verdict": verdict,
            "shot_id": shot_spec.get("shot_id") or shot_spec.get("id"),
            "allow_camera_motion": bool(shot_spec.get("allow_camera_motion")),
            "defects_count": len(defects),
            "defects": defects,
            "warnings": warnings,
            "metrics": metrics,
        }
        metrics["quality_score"] = round(cls.compute_take_quality_score(result), 2)
        return result

    @staticmethod
    def compute_take_quality_score(qc_result: Dict[str, Any]) -> float:
        """Chấm điểm chất lượng định lượng 0.0..100.0 cho take đạt PASS (Multi-Take Best-of-N)."""
        if qc_result.get("verdict") != "PASS":
            return 0.0

        metrics = qc_result.get("metrics") or {}
        warnings = qc_result.get("warnings") or []
        allow_motion = bool(qc_result.get("allow_camera_motion"))

        if "dialogue_qc" in metrics and metrics["dialogue_qc"] is not None:
            wer = float(metrics["dialogue_qc"].get("wer", 0.0))
            wer_score = (1.0 - min(1.0, max(0.0, wer))) * 40.0
        else:
            wer_score = 40.0

        spatial = metrics.get("spatial_continuity")
        if spatial is not None:
            span_grid_corr = float(spatial.get("span_grid_corr", 0.0))
            if allow_motion and not spatial.get("has_internal_cut"):
                span_grid_corr = max(span_grid_corr, 0.88)
        else:
            span_grid_corr = 1.0
        spatial_score = max(0.0, min(1.0, span_grid_corr)) * 25.0

        flow = metrics.get("optical_flow") or {}
        if allow_motion:
            jitter = max(float(flow.get("nod_range_pct", 0.0)), float(flow.get("shake_range_pct", 0.0)))
            camera_score = 20.0 if jitter <= 25.0 else max(0.0, 20.0 - (jitter - 25.0) * 0.8)
        else:
            camera_drift_px = max(0.0, float(flow.get("camera_drift_px", 0.0)))
            camera_score = max(0.0, 20.0 - camera_drift_px * 0.6)

        bonus_score = max(0.0, 15.0 - 3.0 * len(warnings))

        total = wer_score + spatial_score + camera_score + bonus_score
        return round(float(np.clip(total, 0.0, 100.0)), 2)

    @classmethod
    def select_best_candidate(
        cls,
        candidate_paths: List[Path],
        shot_spec: Dict[str, Any],
        min_duration_s: float = 3.0,
        strip_output_path: Optional[Path] = None,
    ) -> Tuple[Optional[Path], Dict[str, Any], List[Dict[str, Any]]]:
        """Chấm toàn bộ các ứng viên hiện có, chọn take PASS điểm cao nhất và sinh Contact Strip cho bản được chọn."""
        existing = [Path(p) for p in (candidate_paths or []) if p is not None and Path(p).is_file()]
        if not existing:
            empty_res: Dict[str, Any] = {
                "verdict": "REJECT",
                "defect_code": "NO_CANDIDATES",
                "shot_id": shot_spec.get("shot_id") or shot_spec.get("id"),
                "defects_count": 1,
                "defects": ["Không tìm thấy file ứng viên video nào tồn tại trên ổ đĩa."],
                "warnings": [],
                "metrics": {"quality_score": 0.0},
            }
            return None, empty_res, []

        evaluated: List[Tuple[Path, Dict[str, Any]]] = []
        for cand_p in existing:
            res = cls.evaluate_generated_clip(
                cand_p,
                shot_spec=shot_spec,
                min_duration_s=min_duration_s,
                strip_output_path=None,
            )
            res["candidate_path"] = str(cand_p)
            evaluated.append((cand_p, res))
        return cls.choose_best_result(evaluated, shot_spec, strip_output_path=strip_output_path)

    @classmethod
    def choose_best_result(
        cls,
        evaluated: List[Tuple[Path, Dict[str, Any]]],
        shot_spec: Dict[str, Any],
        strip_output_path: Optional[Path] = None,
        reuse_strip_for: Optional[Path] = None,
    ) -> Tuple[Optional[Path], Dict[str, Any], List[Dict[str, Any]]]:
        """Best-of-N selection over already evaluated candidates (`[(path, evaluate_generated_clip result)]`, in
        candidate order): the PASS take with the highest quality score wins, else the last candidate is reported.

        `reuse_strip_for`: the clip an existing `strip_output_path` file was rendered from with this same evaluation
        (the caller proves that). When the strip target is that clip and the file exists, it is kept, not re-rendered."""
        all_results: List[Dict[str, Any]] = [r for _, r in evaluated]
        passed = [(p, r) for p, r in evaluated if r.get("verdict") == "PASS"]
        if passed:
            def _inconclusive(r: Dict[str, Any]) -> bool:      # a small-face take is not a face-gate PASS: clean takes win
                return any(str(w).startswith("FACE_IDENTITY_INCONCLUSIVE_SMALL_FACE") for w in r.get("warnings") or [])
            winner_path, chosen_res = max(
                passed,
                key=lambda item: (not _inconclusive(item[1]),
                                  float((item[1].get("metrics") or {}).get("quality_score", 0.0))),
            )
            strip_target_clip = winner_path
        else:
            winner_path = None
            strip_target_clip, chosen_res = evaluated[-1]

        if (strip_output_path is not None and reuse_strip_for is not None and Path(strip_output_path).is_file()
                and (chosen_res.get("metrics") or {}).get("probe")
                and Path(reuse_strip_for).resolve() == Path(strip_target_clip).resolve()):
            chosen_res.setdefault("metrics", {})["qc_strip"] = str(Path(strip_output_path))
        elif strip_output_path is not None:
            m = chosen_res.get("metrics") or {}
            probe = m.get("probe") or {}
            if probe:
                dur = float(probe.get("duration", 0.0))
                tw = m.get("trim_window") or {}
                trim_in = float(tw.get("trim_in_s", 0.0))
                trim_out = float(tw.get("trim_out_s", dur))
                ts_points = [
                    max(0.2, trim_in + 0.3),
                    round((trim_in + trim_out) * 0.5, 2),
                    max(0.4, trim_out - 0.3),
                    max(0.5, dur - 0.4),
                ]
                strip_p = cls.generate_qc_strip(
                    strip_target_clip,
                    Path(strip_output_path),
                    timestamps=ts_points,
                    label_prefix=str(shot_spec.get("shot_id") or shot_spec.get("id") or ""),
                )
                if strip_p:
                    chosen_res.setdefault("metrics", {})["qc_strip"] = str(strip_p)

        return winner_path, chosen_res, all_results
