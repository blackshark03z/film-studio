"""
Cinema Delivery Packager (v4 Post-Production):
- Opening Title & End Credits 1080p24 Slate Renderer (`render_slate_clip`)
- Word-Accurate Netflix-Spec SRT (`<= 42` chars/line, max 2 lines) & i18n JSON (`build_srt_entries`, `export_i18n_template`)
- Lossless FFMETADATA1 Chapter Muxing & YouTube `.chapters.txt` (`embed_chapters_and_export_txt`)
- CapCut Desktop Draft Project Exporter (`export_capcut_draft_project`)
- Commercial Promo & Distribution Kit: Trailer, Face-Centered 9:16 Vertical Shorts & 1080p Poster (`build_delivery_kit`)
"""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import minimum_filter1d, uniform_filter1d


def _run_subproc(cmd: Any, **kwargs: Any) -> Any:
    try:
        from studio_face.cpu_governor import run_governed_subprocess

        return run_governed_subprocess(cmd, run_fn=subprocess.run, **kwargs)
    except ImportError:  # pragma: no cover
        return subprocess.run(cmd, **kwargs)

_VIDEO_INFO_LOCK = threading.Lock()
_MAX_VIDEO_INFO_CACHE = 512
_VIDEO_INFO_CACHE: Dict[Tuple[str, int, int], Tuple[float, int, int]] = {}
_HAAR_TLS = threading.local()


class PromoGateError(ValueError):
    """A rendered promo missed the loudness / true-peak gate."""


class DeliveryPackager:
    """Renders broadcast slates, Netflix-spec subtitles, chapters, CapCut drafts, and promo kits."""

    TITLE_SAFE_MAX_W = 1680  # 120px left/right action-title safe margin on 1920x1080

    # ----------------- 0. FILM TITLE -----------------
    @staticmethod
    def is_id_like_title(title: Any) -> bool:
        """True when ``title`` looks like a project id, not a title.

        Ids: ``FARMER_AGY_3MIN``, ``farmer25_ap1``, ``farm01``, ``FARM01``, ``FARMER-AGY-3MIN``, ``the-farmer-cut``.
        Titles such as ``Se7en``, ``M3GAN``, ``Catch-22``, ``Spider-Man``, ``Jack-in-the-Box`` or ``1917`` pass.
        """
        t = str(title or "").strip()
        if not t or re.search(r"\s", t):
            return False
        if "_" in t or re.fullmatch(r"[a-z]+\d+[a-z0-9]*|[A-Z]+\d{2,}[A-Z0-9]*", t):
            return True
        parts = [p for p in re.split(r"[-.]+", t) if p]
        if len(parts) < 2 or not re.search(r"[A-Za-z]", t):
            return False
        if any(re.search(r"[A-Za-z]\d{2,}|\d[A-Za-z]{2,}", p) for p in parts):
            return True  # a segment that mixes a word and a number: farmer25-ap1, AGY-3MIN
        if len(parts) >= 3:
            return bool(re.search(r"\d", t)) or t == t.lower() or t == t.upper()
        return False

    @staticmethod
    def resolve_film_title(
        story_bible: Optional[Dict[str, Any]],
        shots_manifest: Optional[Dict[str, Any]] = None,
        fallback: str = "",
    ) -> str:
        """The film title shown on slates/poster: story_bible film title when present, else the project title."""
        bible = story_bible or {}
        rules = bible.get("world_rules") if isinstance(bible.get("world_rules"), dict) else {}
        for src in (bible, rules):
            for key in ("film_title", "release_title", "title"):
                v = str(src.get(key) or "").strip()
                if v:
                    return v
        for src in (bible, shots_manifest or {}):
            v = str(src.get("project_title") or "").strip()
            if v:
                return v
        return str(fallback or "").strip()

    @classmethod
    def assert_presentable_title(cls, title: Any, where: str) -> None:
        """Refuse to print an id-like title on a slate/poster (set story_bible.film_title)."""
        if cls.is_id_like_title(title):
            raise ValueError(
                f"{where}: title {str(title)!r} looks like a project id, not a film title. "
                "Set story_bible.film_title (or world_rules.film_title) to the title that should be printed."
            )

    @staticmethod
    def format_srt_time(seconds: float) -> str:
        seconds = max(0.0, float(seconds))
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        ms = int(round((seconds - int(seconds)) * 1000))
        if ms >= 1000:
            s += 1
            ms -= 1000
            if s >= 60:
                m += 1
                s -= 60
                if m >= 60:
                    h += 1
                    m -= 60
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    @staticmethod
    def _probe_video_info(media_path: Path) -> Tuple[float, int, int]:
        mp = Path(media_path)
        ckey: Optional[Tuple[str, int, int]] = None
        try:
            st = mp.stat()
            ckey = (os.path.normcase(str(mp.resolve())), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            ckey = None
        if ckey is not None:
            with _VIDEO_INFO_LOCK:
                hit = _VIDEO_INFO_CACHE.get(ckey)
                if hit is not None:
                    return hit
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration",
            "-of", "json",
            str(mp),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or not res.stdout.strip():
            return 0.0, 1920, 1080
        data = json.loads(res.stdout)
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        streams = data.get("streams") or []
        w = int(streams[0].get("width") or 1920) if streams else 1920
        h = int(streams[0].get("height") or 1080) if streams else 1080
        info = (dur, w, h)
        if ckey is not None and dur > 0.0:
            with _VIDEO_INFO_LOCK:
                if len(_VIDEO_INFO_CACHE) >= _MAX_VIDEO_INFO_CACHE:
                    _VIDEO_INFO_CACHE.pop(next(iter(_VIDEO_INFO_CACHE)))
                _VIDEO_INFO_CACHE[ckey] = info
        return info

    @staticmethod
    def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
        names = ("arialbd.ttf", "segoeuib.ttf") if bold else ("arial.ttf", "segoeui.ttf")
        for fn in names:
            try:
                return ImageFont.truetype(fn, size)
            except Exception:
                continue
        return ImageFont.load_default()

    @staticmethod
    def _balanced_word_split(words: Sequence[str], n_lines: int) -> List[str]:
        ws = [w for w in words if w]
        if not ws:
            return [""]
        if n_lines <= 1 or len(ws) == 1:
            return [" ".join(ws)]
        if n_lines == 2 or len(ws) == 2:
            best_pair = (" ".join(ws[:-1]), ws[-1])
            best_score = (max(len(best_pair[0]), len(best_pair[1])), abs(len(best_pair[0]) - len(best_pair[1])))
            for i in range(1, len(ws)):
                l1 = " ".join(ws[:i])
                l2 = " ".join(ws[i:])
                sc = (max(len(l1), len(l2)), abs(len(l1) - len(l2)))
                if sc < best_score:
                    best_score = sc
                    best_pair = (l1, l2)
            return [best_pair[0], best_pair[1]]
        # 3 balanced lines
        if len(ws) <= 30:
            best_tri = [ws[0], ws[1], " ".join(ws[2:])]
            best_sc3 = (max(len(x) for x in best_tri), max(len(x) for x in best_tri) - min(len(x) for x in best_tri))
            for i in range(1, len(ws) - 1):
                l1 = " ".join(ws[:i])
                for j in range(i + 1, len(ws)):
                    l2 = " ".join(ws[i:j])
                    l3 = " ".join(ws[j:])
                    m_hi = max(len(l1), len(l2), len(l3))
                    m_lo = min(len(l1), len(l2), len(l3))
                    sc3 = (m_hi, m_hi - m_lo)
                    if sc3 < best_sc3:
                        best_sc3 = sc3
                        best_tri = [l1, l2, l3]
            return best_tri
        third = max(1, len(ws) // 3)
        return [" ".join(ws[:third]), " ".join(ws[third : 2 * third]), " ".join(ws[2 * third :])]

    @classmethod
    def _fit_and_wrap_display_title(
        cls,
        draw: ImageDraw.ImageDraw,
        text: str,
        *,
        max_width: int = 1680,
        start_size: int = 74,
        min_size: int = 34,
        bold: bool = True,
        max_lines: int = 3,
    ) -> Tuple[ImageFont.ImageFont, List[str], int]:
        """Fits and wraps an uppercase display title cleanly inside ``max_width`` on a 1920x1080 canvas.

        Returns ``(font, lines, font_size)``. Short titles stay on 1 line; long 60-85 char drama titles wrap into
        2-3 balanced lines and scale smoothly so glyphs never clip off the left/right edges of slates or posters.
        """
        clean = " ".join(str(text or "").strip().split()) or "UNTITLED PRODUCTION"
        words = clean.split(" ")

        def _fits(lines_cand: Sequence[str], fnt: ImageFont.ImageFont) -> bool:
            for ln in lines_cand:
                bb = draw.textbbox((0, 0), ln, font=fnt)
                if (bb[2] - bb[0]) > max_width:
                    return False
            return True

        # 1. Keep 1 line if it fits at >= 80% of start_size
        s1_floor = max(min_size, int(round(start_size * 0.80)))
        for sz in range(start_size, s1_floor - 1, -2):
            fnt = cls._load_font(sz, bold=bold)
            if _fits([clean], fnt):
                return fnt, [clean], sz

        # 2. Balanced 2-line cinema title block
        if max_lines >= 2 and len(words) >= 2:
            lines2 = cls._balanced_word_split(words, 2)
            s2_top = min(start_size, max(min_size, int(round(start_size * 0.86))))
            s2_floor = max(min_size, int(round(start_size * 0.54)))
            for sz in range(s2_top, s2_floor - 1, -2):
                fnt = cls._load_font(sz, bold=bold)
                if _fits(lines2, fnt):
                    return fnt, lines2, sz

        # 3. Balanced 3-line cinema title block for very long titles
        if max_lines >= 3 and len(words) >= 3:
            lines3 = cls._balanced_word_split(words, 3)
            s3_top = min(start_size, max(min_size, int(round(start_size * 0.72))))
            for sz in range(s3_top, min_size - 1, -2):
                fnt = cls._load_font(sz, bold=bold)
                if _fits(lines3, fnt):
                    return fnt, lines3, sz

        # 4. Hard fallback for unbroken ultra-long tokens: greedy pixel wrap at min_size
        fnt_min = cls._load_font(min_size, bold=bold)
        wrapped: List[str] = []
        cur = ""
        for ch in clean:
            cand = cur + ch
            bb = draw.textbbox((0, 0), cand, font=fnt_min)
            if cur and (bb[2] - bb[0]) > max_width:
                wrapped.append(cur.strip() or cur)
                cur = ch.lstrip()
            else:
                cur = cand
        if cur:
            wrapped.append(cur.strip() or cur)
        return fnt_min, wrapped[: max(1, max_lines)], min_size

    # ----------------- 1. OPENING TITLE & END CREDITS SLATES -----------------
    @classmethod
    def render_slate_clip(
        cls,
        output_mp4: Path,
        kind: str = "opening",
        title: str = "UNTITLED PRODUCTION",
        subtitle: str = "",
        characters: Optional[Sequence[Dict[str, Any]]] = None,
        production_credit: str = "A Muse Studio Cinema v4 Production",
        duration_s: Optional[float] = None,
    ) -> Path:
        """
        Generates a 1920x1080 @ 24fps yuv420p MP4 slate clip with 48kHz stereo silence
        and smooth video fade-in / fade-out.
        """
        cls.assert_presentable_title(title, f"render_slate_clip({kind})")
        output_mp4 = Path(output_mp4)
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        dur = float(duration_s) if duration_s is not None else (2.5 if kind == "opening" else 3.0)

        img = Image.new("RGB", (1920, 1080), (10, 14, 22))
        draw = ImageDraw.Draw(img)

        if kind == "opening":
            t_text = (title or "UNTITLED PRODUCTION").upper()
            f_title, t_lines, f_sz = cls._fit_and_wrap_display_title(
                draw, t_text, max_width=cls.TITLE_SAFE_MAX_W, start_size=68, min_size=34, bold=True, max_lines=3
            )
            line_boxes = [draw.textbbox((0, 0), ln, font=f_title) for ln in t_lines]
            line_ws = [bb[2] - bb[0] for bb in line_boxes]
            line_hs = [max(1, bb[3] - bb[1]) for bb in line_boxes]
            line_gap = max(12, f_sz // 5)
            total_h = sum(line_hs) + line_gap * (len(t_lines) - 1)
            ty_cur = 455 - total_h // 2
            for ln, lw, lh in zip(t_lines, line_ws, line_hs):
                tx = max(60, (1920 - lw) // 2)
                draw.text((tx, ty_cur), ln, font=f_title, fill=(248, 250, 252))
                ty_cur += lh + line_gap
            block_bottom = ty_cur - line_gap
            max_tw = max(line_ws) if line_ws else 240
            rule_w = min(680, max(240, max_tw // 2))
            draw.rectangle(
                [(1920 - rule_w) // 2, block_bottom + 28, (1920 + rule_w) // 2, block_bottom + 31],
                fill=(234, 179, 8),
            )
            if subtitle:
                f_sub, sub_lines, _ = cls._fit_and_wrap_display_title(
                    draw, subtitle, max_width=cls.TITLE_SAFE_MAX_W, start_size=30, min_size=20, bold=False, max_lines=2
                )
                sy = block_bottom + 54
                for s_ln in sub_lines:
                    sb = draw.textbbox((0, 0), s_ln, font=f_sub)
                    sw, sh = sb[2] - sb[0], max(1, sb[3] - sb[1])
                    draw.text((max(60, (1920 - sw) // 2), sy), s_ln, font=f_sub, fill=(186, 198, 216))
                    sy += sh + 8
        else:
            f_hdr = cls._load_font(38, bold=True)
            f_cred = cls._load_font(22, bold=False)

            hdr = "CAST"
            hb = draw.textbbox((0, 0), hdr, font=f_hdr)
            hw = hb[2] - hb[0]
            draw.text(((1920 - hw) // 2, 160), hdr, font=f_hdr, fill=(234, 179, 8))
            draw.rectangle([760, 214, 1160, 216], fill=(71, 85, 105))

            y_cur = 255
            chars = list(characters or [])[:9]
            for c in chars:
                c_name = str(c.get("name") or c.get("id") or "Cast")
                c_role = str(c.get("role") or "Featured Role").split(",")[0].strip()
                line = f"{c_name}   —   {c_role}"
                f_cast, c_lines, _ = cls._fit_and_wrap_display_title(
                    draw, line, max_width=cls.TITLE_SAFE_MAX_W, start_size=28, min_size=18, bold=False, max_lines=1
                )
                lb = draw.textbbox((0, 0), c_lines[0], font=f_cast)
                lw = lb[2] - lb[0]
                draw.text((max(60, (1920 - lw) // 2), y_cur), c_lines[0], font=f_cast, fill=(241, 245, 249))
                y_cur += 54

            if production_credit:
                cb = draw.textbbox((0, 0), production_credit, font=f_cred)
                cw = cb[2] - cb[0]
                draw.text((max(60, (1920 - cw) // 2), 930), production_credit, font=f_cred, fill=(148, 163, 184))

        with tempfile.TemporaryDirectory(prefix=".slate_tmp_", dir=str(output_mp4.parent)) as td:
            slate_png = Path(td) / "slate.png"
            img.save(slate_png, format="PNG")
            fade_out_st = max(0.1, dur - 0.50)
            vf = (
                f"scale=1920:1080:flags=lanczos,fps=24,format=yuv420p,"
                f"fade=t=in:st=0:d=0.40,fade=t=out:st={fade_out_st:.3f}:d=0.45"
            )
            cmd_prefix = [
                "ffmpeg", "-y",
                "-loop", "1", "-t", f"{dur:.3f}", "-i", str(slate_png),
                "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-vf", vf,
            ]
            cmd_tail = [
                "-pix_fmt", "yuv420p", "-r", "24", "-video_track_timescale", "12288",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-shortest", str(output_mp4),
            ]
            from muse_studio.core import cinematic_camera_v2 as _cam_v2_deliv
            _cam_v2_deliv.run_ffmpeg_nvenc_or_x264(
                cmd_prefix + ["-c:v", "h264_nvenc", "-profile:v", "high", "-preset", "p4", "-cq", "18", "-b:v", "0"] + cmd_tail,
                cmd_prefix + ["-c:v", "libx264", "-profile:v", "high", "-preset", "fast", "-crf", "18"] + cmd_tail,
                out_path=output_mp4, min_bytes=1, capture_output=False,
            )

        return output_mp4

    # ----------------- 2. WORD-ACCURATE NETFLIX-SPEC SRT -----------------
    @staticmethod
    def _wrap_lines_42(text: str, max_chars: int = 42) -> List[str]:
        tokens = text.strip().split()
        if not tokens:
            return []
        lines: List[str] = []
        cur = ""
        for tok in tokens:
            while len(tok) > max_chars:
                if cur:
                    lines.append(cur)
                    cur = ""
                lines.append(tok[:max_chars])
                tok = tok[max_chars:]
            if not cur:
                cur = tok
            elif len(cur) + 1 + len(tok) <= max_chars:
                cur = f"{cur} {tok}"
            else:
                lines.append(cur)
                cur = tok
        if cur:
            lines.append(cur)
        return lines

    SRT_MAX_S = 7.0
    SRT_MIN_S = 5.0 / 6.0
    SRT_GAP_S = 2.0 / 24.0
    SRT_HOLD_S = 0.5
    SRT_MAX_CPS = 20.0

    @classmethod
    def build_srt_entries(
        cls,
        timeline_shots: Sequence[Dict[str, Any]],
        max_line_chars: int = 42,
        max_lines: int = 2,
        include_narration: bool = False,
    ) -> Tuple[List[str], List[Dict[str, Any]]]:
        """
        Builds Netflix-spec SRT blocks (`<= 42` chars/line, max 2 lines) accounting for `trim_in_s`
        and Whisper word timestamps when available.
        Cues are DIALOGUE (``text`` / ``dialogue``) only: a shot that only carries ``narration`` is not spoken on
        screen, so it gets no cue unless ``include_narration=True``.
        Returns `(srt_blocks, i18n_cues)`.
        """
        srt_blocks: List[str] = []
        i18n_cues: List[Dict[str, Any]] = []
        cue_idx = 1
        pending: List[Dict[str, Any]] = []

        for item in timeline_shots:
            raw_text = str(
                item.get("text") or item.get("dialogue") or (item.get("narration") if include_narration else "") or ""
            ).strip()
            if not raw_text:
                continue

            sid = str(item.get("shot_id") or f"SH_{cue_idx:03d}")
            speaker = str(item.get("speaker") or "").strip()
            speaker_prefix = f"{speaker}: " if speaker else ""
            tl_start = float(item.get("timeline_start_s", 0.0))
            seg_dur = max(0.4, float(item.get("seg_dur_s", 3.0)))
            trim_in = float(item.get("trim_in_s", 0.0))
            words = list(item.get("words") or [])

            src_tokens = raw_text.split()
            if words and src_tokens:
                n_w = len(words)
                n_t = len(src_tokens)
                timed_tokens: List[Tuple[str, float, float]] = []
                for ti, tok in enumerate(src_tokens):
                    wi_st = min(n_w - 1, int(round(ti * (n_w - 1) / max(1, n_t - 1)))) if n_t > 1 else 0
                    wi_en = min(n_w - 1, int(round((ti + 1) * n_w / n_t)) - 1) if n_t > 1 else (n_w - 1)
                    wi_en = max(wi_st, wi_en)
                    w_st_rel = max(0.0, min(seg_dur, float(words[wi_st].get("start", 0.0)) - trim_in))
                    w_en_rel = max(w_st_rel + 0.04, min(seg_dur, float(words[wi_en].get("end", w_st_rel + 0.2)) - trim_in))
                    timed_tokens.append((tok, tl_start + w_st_rel, tl_start + w_en_rel))

                groups: List[Tuple[str, float, float]] = []
                cur_toks: List[str] = []
                cur_st = timed_tokens[0][1]
                cur_en = timed_tokens[0][2]
                first_group = True

                for ti, (tok, t_st, t_en) in enumerate(timed_tokens):
                    pref = speaker_prefix if first_group else ""
                    cand_text = pref + (" ".join(cur_toks + [tok]))
                    cand_lines = cls._wrap_lines_42(cand_text, max_chars=max_line_chars)
                    pause_gap = (t_st - cur_en) if cur_toks else 0.0
                    punct_break = bool(cur_toks and cur_toks[-1].endswith((".", "!", "?", ";")) and pause_gap >= 0.45)

                    if cur_toks and (len(cand_lines) > max_lines or punct_break):
                        grp_text = (speaker_prefix if first_group else "") + " ".join(cur_toks)
                        groups.append((grp_text, cur_st, cur_en))
                        first_group = False
                        cur_toks = [tok]
                        cur_st = t_st
                        cur_en = t_en
                    else:
                        if not cur_toks:
                            cur_st = t_st
                        cur_toks.append(tok)
                        cur_en = max(cur_en, t_en)

                if cur_toks:
                    grp_text = (speaker_prefix if first_group else "") + " ".join(cur_toks)
                    groups.append((grp_text, cur_st, cur_en))
            else:
                # Fallback to segment bounds when Whisper word timestamps are unavailable
                ut_st = tl_start + 0.15
                ut_en = tl_start + max(0.8, seg_dur - 0.15)
                if ut_en <= ut_st:
                    ut_st = tl_start
                    ut_en = tl_start + seg_dur

                chunks_text: List[str] = []
                cur_toks = []
                first_group = True
                for tok in src_tokens:
                    pref = speaker_prefix if first_group else ""
                    cand = pref + " ".join(cur_toks + [tok])
                    if cur_toks and len(cls._wrap_lines_42(cand, max_chars=max_line_chars)) > max_lines:
                        chunks_text.append((speaker_prefix if first_group else "") + " ".join(cur_toks))
                        first_group = False
                        cur_toks = [tok]
                    else:
                        cur_toks.append(tok)
                if cur_toks:
                    chunks_text.append((speaker_prefix if first_group else "") + " ".join(cur_toks))

                total_chars = max(1, sum(len(c) for c in chunks_text))
                span = max(0.2, ut_en - ut_st)
                cursor = ut_st
                groups = []
                for ci, c_txt in enumerate(chunks_text):
                    c_dur = span * (len(c_txt) / total_chars)
                    c_end = ut_en if ci == len(chunks_text) - 1 else (cursor + c_dur)
                    groups.append((c_txt, cursor, c_end))
                    cursor = c_end

            word_timed = bool(words and src_tokens)
            for grp_text, g_st, g_en in groups:
                lines = cls._wrap_lines_42(grp_text, max_chars=max_line_chars)[:max_lines]
                if not lines:
                    continue
                pending.append({
                    "sid": sid, "speaker": speaker, "prefix": speaker_prefix, "text": grp_text, "lines": lines,
                    "st": g_st, "en": max(g_st + 0.20, g_en), "word_timed": word_timed,
                })

        # Cue timing (Netflix English style): never overlap (across shots too), max 7 s, min 5/6 s when the gap
        # allows, 2-frame gap, reading speed <= 20 chars/s (extend into free gap; else warn).
        pending.sort(key=lambda c: c["st"])   # stable: equal starts keep timeline order
        for k, c in enumerate(pending):
            limit = (pending[k + 1]["st"] - cls.SRT_GAP_S) if k + 1 < len(pending) else None
            body = c["text"][len(c["prefix"]):] if c["prefix"] and c["text"].startswith(c["prefix"]) else c["text"]
            chars = len(" ".join(body.split()))
            target = c["en"] + (cls.SRT_HOLD_S if c["word_timed"] else 0.0)
            target = max(target, c["st"] + max(cls.SRT_MIN_S, chars / cls.SRT_MAX_CPS))
            end = min(target, c["st"] + cls.SRT_MAX_S)
            if limit is not None:
                end = min(end, limit)
            warns: List[str] = []
            if end < c["st"] + 0.04:
                end = c["st"] + 0.04
                warns.append("OVERLAP_FORCED")
            if chars / max(end - c["st"], 1e-6) > cls.SRT_MAX_CPS + 1e-9:
                cps = chars / max(end - c["st"], 1e-6)
                warns.append(f"CPS_OVER_{cps:.1f}")
            c["en"] = end
            c["warnings"] = warns

        for c in pending:
            g_st, g_en, grp_text, lines = c["st"], c["en"], c["text"], c["lines"]
            st_srt = cls.format_srt_time(g_st)
            en_srt = cls.format_srt_time(g_en)
            formatted_body = "\n".join(lines)
            srt_blocks.append(f"{cue_idx}\n{st_srt} --> {en_srt}\n{formatted_body}\n")
            cue = {
                "cue_id": cue_idx,
                "shot_id": c["sid"],
                "speaker": c["speaker"] or None,
                "start_s": round(g_st, 3),
                "end_s": round(g_en, 3),
                "start_srt": st_srt,
                "end_srt": en_srt,
                "source_text": grp_text,
                "formatted_lines": lines,
                "translations": {},
            }
            if c["warnings"]:
                cue["timing_warnings"] = c["warnings"]
            i18n_cues.append(cue)
            cue_idx += 1

        return srt_blocks, i18n_cues

    @staticmethod
    def sdh_enabled(story_bible: Any) -> bool:
        try:
            from . import sdh_subtitles
        except ImportError:
            from core import sdh_subtitles
        return sdh_subtitles.enabled(story_bible)

    @classmethod
    def build_sdh_entries(
        cls,
        timeline_shots: Sequence[Dict[str, Any]],
        *,
        max_line_chars: int = 42,
        max_lines: int = 2,
        include_narration: bool = False,
        **kwargs: Any,
    ) -> List[str]:
        """Builds Netflix-spec SDH `.sdh.srt` blocks without changing `build_srt_entries` output."""
        try:
            from . import sdh_subtitles
        except ImportError:
            from core import sdh_subtitles
        return sdh_subtitles.build_sdh_entries(
            timeline_shots,
            max_line_chars=max_line_chars,
            max_lines=max_lines,
            include_narration=include_narration,
            **kwargs,
        )

    @staticmethod
    def export_i18n_template(
        cues: Sequence[Dict[str, Any]],
        output_json: Path,
        project_title: str = "",
        source_language: str = "en",
    ) -> Path:
        output_json = Path(output_json)
        output_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "project_title": project_title,
            "source_language": source_language,
            "target_languages": ["vi", "es", "fr", "de", "ja"],
            "cues": list(cues),
        }
        output_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return output_json

    # ----------------- 3. FFMETADATA1 CHAPTERS & YOUTUBE CHAPTERS -----------------
    @staticmethod
    def _escape_ffmeta(val: str) -> str:
        out = str(val or "").replace("\\", "\\\\")
        for ch in ("=", ";", "#"):
            out = out.replace(ch, f"\\{ch}")
        return out.replace("\n", " ")

    @staticmethod
    def _format_yt_time(seconds: float) -> str:
        s_int = max(0, int(round(seconds)))
        h = s_int // 3600
        m = (s_int % 3600) // 60
        s = s_int % 60
        if h > 0:
            return f"{h:02d}:{m:02d}:{s:02d}"
        return f"{m:02d}:{s:02d}"

    @classmethod
    def embed_chapters_and_export_txt(
        cls,
        target_mp4: Path,
        chapters: Sequence[Dict[str, Any]],
        project_title: str = "",
        output_mp4: Optional[Path] = None,
    ) -> Path:
        """
        Writes `<stem>.chapters.txt` (`00:00 - CH01: Location`) and losslessly muxes
        `FFMETADATA1` `[CHAPTER]` markers into `output_mp4` (or `target_mp4` in-place).
        """
        target_mp4 = Path(target_mp4)
        dest_mp4 = Path(output_mp4) if output_mp4 else target_mp4
        chapters_txt = dest_mp4.with_name(f"{dest_mp4.stem}.chapters.txt")

        clean_chaps: List[Dict[str, Any]] = []
        for idx, ch in enumerate(chapters):
            st = 0.0 if idx == 0 else max(0.0, float(ch.get("start_s", 0.0)))
            en = max(st + 0.1, float(ch.get("end_s", st + 1.0)))
            title = str(ch.get("title") or f"CH{idx + 1:02d}")
            clean_chaps.append({"start_s": st, "end_s": en, "title": title})

        if not clean_chaps:
            dur, _, _ = cls._probe_video_info(target_mp4)
            clean_chaps = [{"start_s": 0.0, "end_s": max(1.0, dur), "title": "CH01: Opening"}]

        yt_lines = [f"{cls._format_yt_time(c['start_s'])} - {c['title']}" for c in clean_chaps]
        chapters_txt.parent.mkdir(parents=True, exist_ok=True)
        chapters_txt.write_text("\n".join(yt_lines) + "\n", encoding="utf-8")

        meta_lines = [";FFMETADATA1"]
        if project_title:
            meta_lines.append(f"title={cls._escape_ffmeta(project_title)}")
        meta_lines.append("")

        for c in clean_chaps:
            st_ms = int(round(c["start_s"] * 1000))
            en_ms = max(st_ms + 100, int(round(c["end_s"] * 1000)))
            meta_lines.extend([
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={st_ms}",
                f"END={en_ms}",
                f"title={cls._escape_ffmeta(c['title'])}",
                "",
            ])

        with tempfile.TemporaryDirectory() as td:
            ffmeta_p = Path(td) / "ffmeta.txt"
            ffmeta_p.write_text("\n".join(meta_lines), encoding="utf-8")
            tmp_out = Path(td) / "muxed_chapters.mp4"
            _run_subproc(
                [
                    "ffmpeg", "-y",
                    "-i", str(target_mp4),
                    "-f", "ffmetadata", "-i", str(ffmeta_p),
                    "-map", "0",
                    "-map_metadata", "1",
                    "-c", "copy",
                    "-movflags", "+faststart",
                    str(tmp_out),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )
            dest_mp4.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp_out), str(dest_mp4))

        return chapters_txt

    # ----------------- 4. CAPCUT DESKTOP DRAFT PROJECT -----------------
    @classmethod
    def export_capcut_draft_project(
        cls,
        output_mp4: Path,
        clip_segments: Sequence[Dict[str, Any]],
        dialogue_stem_path: Optional[Path] = None,
        me_stem_path: Optional[Path] = None,
        subtitle_cues: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> Path:
        """
        Generates CapCut Desktop Draft directory `<output_mp4.parent>/capcut_draft_<output_mp4.stem>`
        with `draft_content.json` and `draft_meta_info.json`.
        """
        output_mp4 = Path(output_mp4)
        draft_dir = output_mp4.parent / f"capcut_draft_{output_mp4.stem}"
        draft_dir.mkdir(parents=True, exist_ok=True)

        def _uid() -> str:
            return str(uuid.uuid4()).upper()

        videos_mat: List[Dict[str, Any]] = []
        audios_mat: List[Dict[str, Any]] = []
        texts_mat: List[Dict[str, Any]] = []
        transitions_mat: List[Dict[str, Any]] = []
        video_segs: List[Dict[str, Any]] = []

        cursor_us = 0
        has_separate_dlg = bool(dialogue_stem_path and Path(dialogue_stem_path).exists())
        n_segs = len(clip_segments)

        for idx_seg, seg in enumerate(clip_segments):
            c_path = Path(seg["path"]).resolve()
            dur_s = max(0.1, float(seg.get("duration_s", 1.0)))
            src_dur_us = int(round(dur_s * 1_000_000))
            if "start_s" in seg and seg["start_s"] is not None:
                start_us = max(cursor_us, int(round(float(seg["start_s"]) * 1_000_000)))
            else:
                start_us = cursor_us

            ov_out_us = 0
            if idx_seg + 1 < n_segs:
                nxt = clip_segments[idx_seg + 1]
                if "ov_out_s" in seg and seg["ov_out_s"]:
                    ov_out_us = max(0, int(round(float(seg["ov_out_s"]) * 1_000_000)))
                elif "start_s" in nxt and nxt["start_s"] is not None:
                    nxt_start_us = int(round(float(nxt["start_s"]) * 1_000_000))
                    if start_us < nxt_start_us < start_us + src_dur_us:
                        ov_out_us = (start_us + src_dur_us) - nxt_start_us

            tgt_dur_us = max(100_000, src_dur_us - ov_out_us)
            extra_refs: List[str] = []
            if ov_out_us > 0:
                tr_id = _uid()
                transitions_mat.append({
                    "id": tr_id,
                    "type": "transition",
                    "name": "Mix",
                    "effect_id": "27509193",
                    "duration": ov_out_us,
                    "is_overlap": True,
                })
                extra_refs.append(tr_id)

            mat_id = _uid()
            videos_mat.append({
                "id": mat_id,
                "type": "video",
                "path": str(c_path),
                "material_name": c_path.name,
                "width": 1920,
                "height": 1080,
                "duration": src_dur_us,
                "has_audio": True,
            })
            video_segs.append({
                "id": _uid(),
                "material_id": mat_id,
                "source_timerange": {"start": 0, "duration": tgt_dur_us},
                "target_timerange": {"start": start_us, "duration": tgt_dur_us},
                "speed": 1.0,
                "volume": 0.0 if has_separate_dlg else 1.0,
                "visible": True,
                "render_index": 0,
                "extra_material_refs": extra_refs,
            })
            cursor_us = start_us + tgt_dur_us

        total_us = max(cursor_us, 1_000_000)
        tracks: List[Dict[str, Any]] = [
            {"id": _uid(), "type": "video", "attribute": 0, "flag": 0, "segments": video_segs}
        ]

        audio_layer = 0
        for stem_label, stem_p in (("Dialogue Stem", dialogue_stem_path), ("M&E Stem", me_stem_path)):
            if stem_p and Path(stem_p).exists():
                sp = Path(stem_p).resolve()
                mat_id = _uid()
                audios_mat.append({
                    "id": mat_id,
                    "type": "music",
                    "path": str(sp),
                    "name": stem_label,
                    "duration": total_us,
                })
                tracks.append({
                    "id": _uid(),
                    "type": "audio",
                    "attribute": 0,
                    "flag": 0,
                    "segments": [{
                        "id": _uid(),
                        "material_id": mat_id,
                        "source_timerange": {"start": 0, "duration": total_us},
                        "target_timerange": {"start": 0, "duration": total_us},
                        "speed": 1.0,
                        "volume": 1.0,
                        "visible": True,
                        "render_index": audio_layer,
                        "extra_material_refs": [],
                    }],
                })
                audio_layer += 1

        text_segs: List[Dict[str, Any]] = []
        last_txt_end_us = 0
        for idx, cue in enumerate(subtitle_cues or []):
            lines = cue.get("formatted_lines") or [str(cue.get("source_text") or "")]
            txt_val = "\n".join(lines).strip()
            if not txt_val:
                continue
            st_us = max(last_txt_end_us, int(round(float(cue.get("start_s", 0.0)) * 1_000_000)))
            en_us = max(st_us + 200_000, int(round(float(cue.get("end_s", 1.0)) * 1_000_000)))
            dur_us = en_us - st_us
            last_txt_end_us = en_us

            mat_id = _uid()
            texts_mat.append({
                "id": mat_id,
                "type": "subtitle",
                "content": json.dumps({
                    "text": txt_val,
                    "styles": [{
                        "fill": {"content": {"solid": {"color": [1.0, 1.0, 1.0]}}},
                        "size": 7.0,
                        "range": [0, len(txt_val)],
                    }],
                }, ensure_ascii=False),
            })
            text_segs.append({
                "id": _uid(),
                "material_id": mat_id,
                "source_timerange": {"start": 0, "duration": dur_us},
                "target_timerange": {"start": st_us, "duration": dur_us},
                "speed": 1.0,
                "volume": 1.0,
                "visible": True,
                "render_index": 14000 + idx,
                "extra_material_refs": [],
            })

        tracks.append({
            "id": _uid(),
            "type": "text",
            "attribute": 0,
            "flag": 0,
            "segments": text_segs,
        })

        draft_id = _uid()
        draft_content = {
            "id": draft_id,
            "version": 360000,
            "fps": 24.0,
            "duration": total_us,
            "canvas_config": {"width": 1920, "height": 1080, "ratio": "16:9"},
            "materials": {
                "videos": videos_mat,
                "audios": audios_mat,
                "texts": texts_mat,
                "speeds": [],
                "canvases": [],
                "effects": [],
                "transitions": transitions_mat,
                "animations": [],
                "stickers": [],
                "sound_channel_mappings": [],
                "vocal_separations": [],
            },
            "tracks": tracks,
        }

        now_us = int(time.time() * 1_000_000)
        draft_meta = {
            "draft_id": draft_id,
            "draft_name": output_mp4.stem,
            "draft_fold_path": str(draft_dir.resolve()),
            "draft_root_path": str(draft_dir.parent.resolve()),
            "tm_draft_create": now_us,
            "tm_draft_modified": now_us,
            "tm_duration": total_us,
            "draft_materials": [
                {
                    "type": 0,
                    "value": [
                        {"file_Path": m["path"], "duration": m["duration"], "width": 1920, "height": 1080}
                        for m in videos_mat
                    ],
                }
            ],
        }

        (draft_dir / "draft_content.json").write_text(
            json.dumps(draft_content, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (draft_dir / "draft_meta_info.json").write_text(
            json.dumps(draft_meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return draft_dir

    # ----------------- 5. FACE DETECTION & PROMO DELIVERY KIT -----------------
    @staticmethod
    def detect_face_boxes(bgr_img: Optional[np.ndarray]) -> List[List[int]]:
        """
        Detects actor face/head bounding boxes `[x, y, w, h]` in pixel coordinates.
        Uses OpenCV Haar CascadeClassifier if present in the build, with a clean YCrCb
        skin-region connected-components fallback for OpenCV 5.x builds without legacy objdetect.
        """
        if bgr_img is None or bgr_img.size == 0:
            return []

        h, w = bgr_img.shape[:2]
        cascade_cls = getattr(cv2, "CascadeClassifier", None)
        cv2_data = getattr(cv2, "data", None)
        haar_dir = getattr(cv2_data, "haarcascades", "") if cv2_data else ""
        xml_path = os.path.join(haar_dir, "haarcascade_frontalface_default.xml") if haar_dir else ""

        if cascade_cls is not None and xml_path and os.path.exists(xml_path):
            try:
                det = getattr(_HAAR_TLS, "det", None)
                if det is None or getattr(_HAAR_TLS, "xml_path", "") != xml_path:
                    det = cascade_cls(xml_path)
                    _HAAR_TLS.det = det
                    _HAAR_TLS.xml_path = xml_path
                if not det.empty():
                    gray = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY)
                    faces = det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(40, 40))
                    if len(faces) > 0:
                        return [[int(x), int(y), int(fw), int(fh)] for (x, y, fw, fh) in faces]
            except Exception:
                pass

        # OpenCV 5.x fallback: YCrCb skin-chroma head candidate detection in upper 75% of frame
        ycrcb = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2YCrCb)
        mask = cv2.inRange(ycrcb, np.array([35, 133, 77], dtype=np.uint8), np.array([245, 177, 127], dtype=np.uint8))
        mask[int(h * 0.78) :, :] = 0
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        frame_area = float(w * h)
        boxes: List[List[int]] = []
        for lbl in range(1, num_labels):
            bx = int(stats[lbl, cv2.CC_STAT_LEFT])
            by = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            area = float(stats[lbl, cv2.CC_STAT_AREA])
            if area < frame_area * 0.0025 or area > frame_area * 0.22:
                continue
            ar = bw / max(1.0, float(bh))
            fill_ratio = area / max(1.0, float(bw * bh))
            if 0.45 <= ar <= 1.55 and fill_ratio >= 0.42:
                boxes.append([bx, by, bw, bh])

        boxes.sort(key=lambda b: b[2] * b[3], reverse=True)
        return boxes[:4]

    @classmethod
    def extract_clip_face_boxes(
        cls,
        clip_path: Path,
        sample_ts: float = 0.6,
        *,
        known_info: Optional[Tuple[float, int, int]] = None,
    ) -> Tuple[List[List[int]], int]:
        clip_p = Path(clip_path)
        dur, w, _ = known_info if known_info is not None else cls._probe_video_info(clip_p)
        ts = min(max(0.05, sample_ts), max(0.05, dur - 0.05))
        # Fast path: decode target frame directly in-memory via OpenCV VideoCapture (0 subprocesses, 0 temp PNGs).
        cap_cls = getattr(cv2, "VideoCapture", None)
        if cap_cls is not None:
            cap = None
            try:
                cap = cap_cls(str(clip_p))
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_POS_MSEC, float(ts) * 1000.0)
                    ok, bgr = cap.read()
                    if ok and bgr is not None and bgr.size > 0:
                        return cls.detect_face_boxes(bgr), int(bgr.shape[1])
            except Exception:
                pass
            finally:
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
        tmp_parent = str(clip_p.parent) if clip_p.parent.exists() else None
        with tempfile.TemporaryDirectory(prefix=".fb_tmp_", dir=tmp_parent) as td:
            fp = Path(td) / "f.png"
            subprocess.run(
                ["ffmpeg", "-y", "-threads", "2", "-ss", f"{ts:.2f}", "-i", str(clip_p), "-vframes", "1", str(fp)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if fp.exists() and fp.stat().st_size > 0:
                bgr = cv2.imread(str(fp))
                if bgr is not None:
                    return cls.detect_face_boxes(bgr), int(bgr.shape[1])
        return [], w

    @staticmethod
    def _parse_normalized_centers_and_areas(
        face_boxes: Sequence[Any],
        ref_width: int = 1920,
    ) -> List[Tuple[float, float]]:
        out: List[Tuple[float, float]] = []
        rw = max(1.0, float(ref_width))
        for b in face_boxes or []:
            if isinstance(b, dict):
                x = float(b.get("x_norm", b.get("x", 0.0)))
                w = float(b.get("w_norm", b.get("w", b.get("width", 0.0))))
                h = float(b.get("h_norm", b.get("h", b.get("height", w))))
            elif isinstance(b, (list, tuple)) and len(b) >= 4:
                x, _, w, h = float(b[0]), float(b[1]), float(b[2]), float(b[3])
            else:
                continue
            if max(abs(x), abs(w)) <= 1.05:
                cx = x + 0.5 * w
                area = max(1e-4, w * h)
            else:
                cx = (x + 0.5 * w) / rw
                area = max(1.0, w * h) / (rw * rw)
            out.append((max(0.0, min(1.0, cx)), area))
        return out

    @classmethod
    def choose_vertical_crop_cx(
        cls,
        face_boxes: Optional[Sequence[Any]],
        shot_meta: Optional[Dict[str, Any]] = None,
        ref_width: int = 1920,
    ) -> float:
        """Choose normalized horizontal center `cx` (`0.0..1.0`) for `9:16` (`1080x1920` from `3414x1920`) smart crop.

        Avoids the wide two-shot midpoint trap (`0.25` + `0.75` -> `0.50` empty wall between both actors):
        when faces span `<= 0.24` width they fit together inside the `31.6%` crop window so their area-weighted
        centroid is used; when faces are wider apart (`> 0.24`), locks onto the speaking/primary actor's side
        or largest face. Falls back to `blocking.screen_positions` (`0.35` left / `0.65` right) when no face box exists.
        """
        meta = shot_meta or {}
        blk = meta.get("blocking") if isinstance(meta.get("blocking"), dict) else {}
        sp_map = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), dict) else {}
        in_f = blk.get("in_frame") if isinstance(blk.get("in_frame"), list) else (meta.get("characters_present") or [])
        pref_cid = str(
            meta.get("on_camera_listener")
            or meta.get("speaker_id")
            or meta.get("primary_character_id")
            or (in_f[0] if in_f else "")
        ).strip()
        raw_pos = str(sp_map.get(pref_cid) or "").lower()
        pref_side = "left" if "left" in raw_pos else ("right" if "right" in raw_pos else "")

        parsed = cls._parse_normalized_centers_and_areas(face_boxes or [], ref_width=ref_width)
        if parsed:
            cxs = [cx for cx, _ in parsed]
            if (max(cxs) - min(cxs)) <= 0.24:
                total_a = sum(a for _, a in parsed) or 1.0
                return sum(cx * a for cx, a in parsed) / total_a
            if pref_side == "left":
                left_f = [fa for fa in parsed if fa[0] < 0.5]
                if left_f:
                    return max(left_f, key=lambda fa: fa[1])[0]
            elif pref_side == "right":
                right_f = [fa for fa in parsed if fa[0] >= 0.5]
                if right_f:
                    return max(right_f, key=lambda fa: fa[1])[0]
            return max(parsed, key=lambda fa: fa[1])[0]

        if pref_side == "left":
            return 0.35
        if pref_side == "right":
            return 0.65
        return 0.5

    @classmethod
    def choose_face_aware_tag_x(
        cls,
        face_boxes: Optional[Sequence[Any]],
        ref_width: int = 1920,
        default_gaze: str = "",
    ) -> int:
        """
        Selects character tag X (`180` left vs `1220` right on 1080p canvas) on whichever
        screen half has fewer/smaller detected faces so tags never cover a second actor.
        """
        parsed = cls._parse_normalized_centers_and_areas(face_boxes or [], ref_width=ref_width)
        if parsed:
            left_faces = [a for cx, a in parsed if cx < 0.5]
            right_faces = [a for cx, a in parsed if cx >= 0.5]
            if len(left_faces) < len(right_faces):
                return 180
            if len(right_faces) < len(left_faces):
                return 1220
            if sum(left_faces) <= sum(right_faces):
                return 180
            return 1220

        return 1220 if "screen-right" in (default_gaze or "").lower() else 180

    @staticmethod
    def measure_constant_gain(
        media: Path, target_lufs: float = -16.0, true_peak_db: float = -1.5
    ) -> Optional[Dict[str, float]]:
        """loudnorm pass-1 on ``media``: the ONE constant gain (dB) that reaches ``target_lufs`` without the
        true peak passing ``true_peak_db``. ``None`` when the audio is silent / unmeasurable.

        ``peak_limited`` is True when the peak ceiling, not the loudness target, set the gain (the result then
        sits below ``target_lufs`` by ``shortfall_lu``).
        """
        p1 = _run_subproc(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", str(media), "-af",
             f"loudnorm=I={target_lufs}:TP={true_peak_db}:LRA=11:print_format=json", "-f", "null", "-"],
            capture_output=True, text=True,
        )
        found = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', p1.stderr or "", re.DOTALL)
        if not found:
            return None
        try:
            st = json.loads(found[-1])
            in_i = float(st["input_i"])
            in_tp = float(st["input_tp"])
        except Exception:
            return None
        if not np.isfinite(in_i) or not np.isfinite(in_tp):
            return None
        g_lufs = float(target_lufs) - in_i
        g_peak = float(true_peak_db) - in_tp
        gain = min(g_lufs, g_peak)
        return {
            "input_i": in_i, "input_tp": in_tp, "gain_db": round(gain, 3),
            "peak_limited": bool(g_peak < g_lufs), "shortfall_lu": round(max(0.0, g_lufs - gain), 3),
        }

    @staticmethod
    def measure_constant_gain_ebur128(
        media: Path, target_lufs: float = -16.0, true_peak_db: float = -1.5
    ) -> Optional[Dict[str, float]]:
        """``measure_constant_gain`` with the ``ebur128`` meter instead of a loudnorm pass-1 (assemble_fast_v1).

        Same result keys. ebur128 is the meter of the master's loudness gate (``measure_ebur128``), so the gain loop
        converges on the gate's own numbers; it is ~7x faster than loudnorm's 192 kHz analysis. Integrated loudness
        and true peak come from the end-of-file summary, refined to 2 decimals from the per-frame metadata where the
        two agree. ``None`` when silent (gated out) or unreadable.
        """
        return DeliveryPackager._ebur128_gain(["-vn", "-i", str(media)], None, target_lufs, true_peak_db)

    @staticmethod
    def measure_constant_gain_ebur128_pcm(
        pcm: np.ndarray, target_lufs: float = -16.0, true_peak_db: float = -1.5, sr: int = 48000
    ) -> Optional[Dict[str, float]]:
        """``measure_constant_gain_ebur128`` on float32 stereo samples piped to ffmpeg (no scratch WAV). The same
        samples as a float WAV of ``pcm``, so the same numbers."""
        data = np.ascontiguousarray(pcm, dtype=np.float32).tobytes()
        return DeliveryPackager._ebur128_gain(
            ["-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "-"], data, target_lufs, true_peak_db
        )

    @staticmethod
    def _ebur128_gain(
        input_args: List[str], input_bytes: Optional[bytes], target_lufs: float, true_peak_db: float
    ) -> Optional[Dict[str, float]]:
        res = _run_subproc(
            ["ffmpeg", "-hide_banner", "-nostats", *input_args, "-af",
             "ebur128=peak=true:metadata=1,ametadata=mode=print:file=-", "-f", "null", "-"],
            input=input_bytes, capture_output=True,
        )
        if res.returncode != 0:
            return None
        # The end-of-file summary covers every sample (the per-frame metadata stops at the last full 100 ms frame)
        # but has 1 decimal; the metadata has 3 decimals (true peak as a linear value). Use the metadata only where
        # it agrees with the summary to within its rounding, else the summary.
        err = (res.stderr or b"").decode("utf-8", "replace")
        s_i = re.findall(r"^\s*I:\s+(-?[0-9.]+|-inf)\s+LUFS", err, re.MULTILINE)
        s_tp = re.findall(r"^\s*Peak:\s+(-?[0-9.]+|-inf)\s+dBFS", err, re.MULTILINE)
        if not s_i or not s_tp or "inf" in s_i[-1] or "inf" in s_tp[-1]:
            return None
        sum_i, sum_tp = float(s_i[-1]), float(s_tp[-1])
        if sum_i <= -69.95:
            return None   # ebur128 reports -70 LUFS when every block is gated out (silence)
        out = (res.stdout or b"").decode("utf-8", "replace")
        i_vals = re.findall(r"lavfi\.r128\.I=(-?[0-9.]+)", out)
        tp_vals = re.findall(r"lavfi\.r128\.true_peaks_ch\d+=([0-9.]+)", out)
        in_i, in_tp = sum_i, sum_tp
        try:
            if i_vals and abs(float(i_vals[-1]) - sum_i) <= 0.051:
                in_i = round(float(i_vals[-1]), 2)
            tp_lin = max((float(v) for v in tp_vals), default=0.0)
            if tp_lin >= 0.1:   # 3-decimal linear value: < 0.05 dB rounding error from -20 dBFS up
                meta_tp = 20.0 * float(np.log10(tp_lin))
                if abs(meta_tp - sum_tp) <= 0.051:
                    in_tp = round(meta_tp, 2)
        except ValueError:
            pass
        g_lufs = float(target_lufs) - in_i
        g_peak = float(true_peak_db) - in_tp
        gain = min(g_lufs, g_peak)
        return {
            "input_i": in_i, "input_tp": in_tp, "gain_db": round(gain, 3),
            "peak_limited": bool(g_peak < g_lufs), "shortfall_lu": round(max(0.0, g_lufs - gain), 3),
        }

    # Most gain reduction the peak limiter may apply to reach the loudness target; beyond this the result stays
    # quieter (reported as a shortfall) instead of being crushed.
    MAX_LIMITER_REDUCTION_DB = 12.0

    @staticmethod
    def read_pcm_stereo(media: Path, sr: int = 48000) -> np.ndarray:
        """Decodes ``media``'s audio to float32 stereo ``(N, 2)``."""
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(media), "-vn", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-"],
            capture_output=True, check=True,
        ).stdout
        return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)

    @staticmethod
    def write_pcm_stereo(path: Path, pcm: np.ndarray, sr: int = 48000) -> Path:
        """Writes float32 stereo ``(N, 2)`` as a float WAV."""
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "-",
             "-c:a", "pcm_f32le", str(path)],
            input=np.ascontiguousarray(pcm, dtype=np.float32).tobytes(), check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return Path(path)

    @staticmethod
    def limiter_envelope(
        pcm: np.ndarray, gain_db: float, ceiling_db: float, sr: int = 48000, half_window_s: float = 0.03,
        abs_peak: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        """Gain-reduction envelope (``<= 1``) that keeps ``pcm * gain`` under ``ceiling_db`` sample peak.

        Look-ahead minimum filter followed by a moving average of the same half-width: the ramps are smooth and the
        envelope is never above what any sample needs.
        """
        ceiling = 10.0 ** (ceiling_db / 20.0)
        if abs_peak is None:   # ``abs_peak``: this same per-sample max |x| (float64), computed once by the caller
            abs_peak = np.max(np.abs(pcm), axis=1).astype(np.float64)
        peak = abs_peak * (10.0 ** (gain_db / 20.0))
        need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-12))
        size = 2 * max(1, int(round(half_window_s * sr))) + 1
        held = minimum_filter1d(need, size=size, mode="nearest")
        return np.minimum(uniform_filter1d(held, size=size, mode="nearest"), 1.0)

    @classmethod
    def loudness_gain_curve(
        cls, media: Path, work_wav: Path, target_lufs: float = -16.0, true_peak_db: float = -1.5,
        fast: bool = False, preloaded_pcm: Optional[np.ndarray] = None,
        *, max_reduction_db: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """The per-sample gain that brings ``media`` to ``target_lufs`` with true peak ``<= true_peak_db``.

        One constant gain when the peaks allow it; otherwise the same gain plus a peak-limiter envelope. The curve is
        returned (not just applied) so that the SAME curve can be put on the dialogue and M&E stems, which then still
        sum to the mix. ``None`` when the audio is silent / unmeasurable. ``work_wav`` is scratch (removed).
        ``fast`` (assemble_fast_v1): the ebur128 meter (the loudness gate's own) fed by pipe instead of a scratch
        WAV, and the per-sample peak computed once for every limiter pass. Same iteration rule.
        """
        if fast:
            if preloaded_pcm is not None:
                pcm = preloaded_pcm
            else:
                try:
                    pcm = cls.read_pcm_stereo(media)
                except (OSError, ValueError, subprocess.SubprocessError):
                    return None   # no / undecodable audio: unmeasurable, as the scratch-WAV meter reports it
            if pcm.size == 0:
                return None
            first = cls.measure_constant_gain_ebur128_pcm(pcm, target_lufs, true_peak_db)
            abs_peak: Optional[np.ndarray] = np.maximum(np.abs(pcm[:, 0]), np.abs(pcm[:, 1])).astype(np.float64)
        else:
            first = cls.measure_constant_gain(media, target_lufs, true_peak_db)
            abs_peak = None
        if first is None:
            return None
        if not fast:
            pcm = cls.read_pcm_stereo(media)
        eff_max_red = float(cls.MAX_LIMITER_REDUCTION_DB if max_reduction_db is None else max_reduction_db)
        gain = float(target_lufs) - first["input_i"]
        max_gain = float(true_peak_db) - first["input_tp"] + eff_max_red
        gain = min(gain, max_gain)
        ceiling = float(true_peak_db) - 0.3
        needs_limit = first["input_tp"] + gain > float(true_peak_db)
        curve: np.ndarray = np.empty(0)
        out: Optional[Dict[str, float]] = None
        max_red = 0.0
        try:
            for _ in range(6):
                lin = 10.0 ** (gain / 20.0)
                if needs_limit:
                    env = (cls.limiter_envelope(pcm, gain, ceiling, abs_peak=abs_peak) if fast
                           else cls.limiter_envelope(pcm, gain, ceiling))
                    max_red = float(-20.0 * np.log10(max(float(env.min()), 1e-9))) if env.size else 0.0
                    curve = env * lin
                else:
                    curve = np.full(len(pcm), lin)
                if fast:
                    out = cls.measure_constant_gain_ebur128_pcm(
                        pcm * curve[:, None].astype(np.float32), target_lufs, true_peak_db)
                else:
                    cls.write_pcm_stereo(work_wav, pcm * curve[:, None].astype(np.float32))
                    out = cls.measure_constant_gain(work_wav, target_lufs, true_peak_db)
                if out is None:
                    break
                error = float(target_lufs) - out["input_i"]
                over = out["input_tp"] - float(true_peak_db)
                next_gain = min(gain + error, max_gain)
                if over <= 0.0 and (abs(error) <= 0.3 or abs(next_gain - gain) < 0.05):
                    break
                if over > 0.0:
                    ceiling -= over + 0.1
                    needs_limit = True
                gain = next_gain
                needs_limit = needs_limit or first["input_tp"] + gain > float(true_peak_db)
        finally:
            Path(work_wav).unlink(missing_ok=True)
        if out is None:
            return None
        return {
            "curve": curve,
            "mode": "gain+limiter" if needs_limit else "constant-gain",
            "gain_db": round(gain, 3),
            "max_reduction_db": round(max_red, 2),
            "output_i": out["input_i"],
            "output_tp": out["input_tp"],
            "shortfall_lu": round(max(0.0, float(target_lufs) - out["input_i"]), 2),
            "measured_pass1": first,
        }

    @classmethod
    def loudnorm_audio_inplace(
        cls, media: Path, target_lufs: float = -16.0, true_peak_db: float = -1.5
    ) -> Optional[float]:
        """Brings ``media``'s audio to ``target_lufs`` (see ``loudness_gain_curve``), video untouched.

        Returns the gain applied in dB, or None when the audio is silent / could not be measured (file unchanged).
        """
        media = Path(media)
        tmp_wav = media.with_name(media.stem + ".ln_tmp.wav")
        tmp_out = media.with_name(media.stem + ".ln_tmp" + media.suffix)
        # loudness_gain_curve already subtracts 0.3 dB internally, so -0.2 dB here totals 0.5 dB AAC margin.
        ceiling = true_peak_db - 0.2
        eff_target = float(target_lufs)
        max_red = cls.MAX_LIMITER_REDUCTION_DB
        try:
            pcm = cls.read_pcm_stereo(media)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        if pcm.size == 0:
            return None
        res: Optional[Dict[str, Any]] = None
        try:
            for _ in range(5):
                res = cls.loudness_gain_curve(
                    media, tmp_wav, eff_target, ceiling, fast=True, preloaded_pcm=pcm,
                    max_reduction_db=max_red,
                )
                if res is None:
                    return None
                scaled_bytes = np.ascontiguousarray(pcm * res["curve"][:, None].astype(np.float32), dtype=np.float32).tobytes()
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(media), "-f", "f32le", "-ar", "48000", "-ac", "2", "-i", "-",
                     "-map", "0:v:0?", "-map", "1:a:0",
                     "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                     "-movflags", "+faststart", str(tmp_out)],
                    input=scaled_bytes, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                )
                encoded = cls.measure_constant_gain(tmp_out, target_lufs, true_peak_db)
                if encoded is None:
                    break
                if encoded["input_tp"] > true_peak_db:
                    ceiling -= (encoded["input_tp"] - true_peak_db) + 0.3  # lower, re-encode from the original
                    continue
                lu_err = float(target_lufs) - encoded["input_i"]
                if abs(lu_err) > cls.PROMO_LOUDNESS_TOLERANCE_LU - 0.3:
                    eff_target += lu_err
                    if lu_err > 0.0:
                        max_red = max(max_red, 18.0)
                    continue
                break
            os.replace(tmp_out, media)  # ``media`` stays untouched until here, so every attempt starts from it
        finally:
            tmp_wav.unlink(missing_ok=True)
            tmp_out.unlink(missing_ok=True)
        return res["gain_db"]

    PROMO_LOUDNESS_TOLERANCE_LU = 1.5

    @classmethod
    def check_promo_loudness(
        cls, media: Path, target_lufs: float = -16.0, true_peak_db: float = -1.5
    ) -> Tuple[bool, Dict[str, Optional[float]]]:
        """Gate on the ENCODED promo: loudness within tolerance of the target and true peak under the ceiling.

        A silent or unmeasurable file does not pass.
        """
        measured = cls.measure_constant_gain(Path(media), target_lufs, true_peak_db)
        if measured is None or measured["input_i"] <= -69.0:
            return False, {"integrated_lufs": None, "true_peak_dbfs": None}
        ok = (
            abs(measured["input_i"] - float(target_lufs)) <= cls.PROMO_LOUDNESS_TOLERANCE_LU
            and measured["input_tp"] <= float(true_peak_db)
        )
        return ok, {"integrated_lufs": measured["input_i"], "true_peak_dbfs": measured["input_tp"]}

    @classmethod
    def build_delivery_kit(
        cls,
        output_mp4: Path,
        normalized_clips: Sequence[Path],
        shots: Sequence[Dict[str, Any]],
        project_title: str = "MUSE FEATURE FILM",
        qc_reports: Optional[Dict[str, Dict[str, Any]]] = None,
        master_timeline: Optional[Dict[str, Dict[str, float]]] = None,
        target_lufs: float = -16.0,
        true_peak_db: float = -1.5,
    ) -> Dict[str, Any]:
        """
        Generates `<output_mp4.parent>/DELIVERY_KIT/` containing:
          1. `trailer_1080p.mp4` (Opening Title + top climax/key clips trimmed <= 2.5s)
          2. `shorts_vertical_9x16.mp4` (`1080x1920` vertical smart-cropped around actor face X-center)
          3. `poster_1080p.png` (`1920x1080` hero frame with vignette, letterbox bars & bold title)

        ``output_mp4`` is the LOCKED master. With ``master_timeline`` (``{shot_id: {"start_s", "duration_s"}}``) the
        trailer and shorts are cut by time range from that master, so they carry the final mix (not the raw clip
        audio, which has no ambience/foley/M&E balance); each promo is then brought to ``target_lufs`` with true peak
        under ``true_peak_db`` (constant gain, plus a peak limiter only when the peaks demand it). Shots missing from the timeline fall back to their
        normalized clip, reported in ``audio_source``.
        """
        cls.assert_presentable_title(project_title, "build_delivery_kit")
        output_mp4 = Path(output_mp4)
        kit_dir = output_mp4.parent / "DELIVERY_KIT"
        kit_dir.mkdir(parents=True, exist_ok=True)

        trailer_mp4 = kit_dir / "trailer_1080p.mp4"
        shorts_mp4 = kit_dir / "shorts_vertical_9x16.mp4"
        poster_png = kit_dir / "poster_1080p.png"

        timeline = master_timeline or {}
        use_master = bool(timeline) and output_mp4.exists()

        if shots and len(shots) == len(normalized_clips):
            pairs = list(zip(shots, normalized_clips))
        elif shots and use_master and not normalized_clips:
            pairs = [(s, output_mp4) for s in shots if str((s or {}).get("shot_id") or "") in timeline]
        else:
            pairs = [({"shot_id": f"SH_{i:02d}"}, p) for i, p in enumerate(normalized_clips)]
        if not pairs:
            if use_master:
                pairs = [({"shot_id": sid}, output_mp4) for sid in timeline]
            else:
                pairs = [({"shot_id": "MASTER"}, output_mp4)]

        def _promo_dramatic_score(s_m: Dict[str, Any]) -> float:
            sc = 0.0
            if s_m.get("is_climax_closeup"):
                sc += 50.0
            if s_m.get("is_scene_turn"):
                sc += 30.0
            raw_i = s_m.get("dramatic_intensity")
            if isinstance(raw_i, (int, float)) and not isinstance(raw_i, bool):
                val_i = float(raw_i) * 5.0 if 0.0 < float(raw_i) <= 1.0 else float(raw_i)
                sc += max(0.0, min(25.0, val_i * 5.0))
            if str(s_m.get("dialogue") or "").strip():
                sc += 8.0
            blk_s = s_m.get("blocking") if isinstance(s_m.get("blocking"), dict) else {}
            cast_s = blk_s.get("in_frame") if "in_frame" in blk_s else (s_m.get("characters_present") or [])
            craft_s = str(s_m.get("shot_craft") or "").lower()
            frm_s = str(s_m.get("framing") or "").lower()
            if "insert" in frm_s or craft_s in ("macro_prop_insert", "overhead_90_tabletop", "pillow_atmospheric_cutaway"):
                sc -= 25.0
            elif cast_s or s_m.get("primary_character_id"):
                sc += 10.0
            return sc

        MIN_PROMO_SEG_S = 0.25
        probe_memo: Dict[Path, Tuple[float, int, int]] = {}

        def _memo_probe(p_in: Path) -> Tuple[float, int, int]:
            if p_in not in probe_memo:
                probe_memo[p_in] = cls._probe_video_info(p_in)
            return probe_memo[p_in]

        def _clean_master_range(sid_key: str, clip_dur_s: float) -> Optional[Tuple[float, float]]:
            tl_e = timeline.get(sid_key)
            if tl_e is None:
                return None
            raw_tl = tl_e.get("duration_s")
            if raw_tl is None:
                raise PromoGateError(f"invalid master_timeline duration for {sid_key}: None")
            tl_dur_f = float(raw_tl)
            if tl_dur_f <= 0.0:
                return (0.0, 0.0)
            ov_i = max(0.0, float(tl_e.get("ov_in_s") or 0.0))
            ov_o = max(0.0, float(tl_e.get("ov_out_s") or 0.0))
            c_start = float(tl_e["start_s"]) + ov_i
            c_len = min(clip_dur_s, tl_dur_f) - ov_i - ov_o
            return (c_start, c_len)

        def _candidate_tuple(orig_idx: int, s_meta: Dict[str, Any], c_path_raw: Any) -> Optional[Tuple[int, Dict[str, Any], Path, float, int, Optional[Tuple[float, float]]]]:
            c_p = Path(c_path_raw)
            c_dur, c_w, _ = _memo_probe(c_p)
            sid_tl = str((s_meta or {}).get("shot_id") or "")
            clean_rng: Optional[Tuple[float, float]] = None
            if use_master and sid_tl in timeline:
                clean_rng = _clean_master_range(sid_tl, c_dur)
                if clean_rng is not None and clean_rng[1] < MIN_PROMO_SEG_S:
                    return None  # dissolved/short shot has no clean non-overlapping frames
            elif c_dur < MIN_PROMO_SEG_S:
                return None
            return (orig_idx, s_meta, c_p, c_dur, c_w, clean_rng)

        selected: List[Tuple[Dict[str, Any], Path, float, int, Optional[Tuple[float, float]]]] = []
        hero_override: Optional[Tuple[Dict[str, Any], Path, float, int, Optional[Tuple[float, float]]]] = None

        if len(pairs) <= 4:
            climax_indexed = [(i, pr[0], pr[1]) for i, pr in enumerate(pairs) if pr[0].get("is_climax_closeup")]
            other_indexed = [(i, pr[0], pr[1]) for i, pr in enumerate(pairs) if not pr[0].get("is_climax_closeup")]
            for i_orig, s_m, c_raw in (climax_indexed + other_indexed):
                cand = _candidate_tuple(i_orig, s_m, c_raw)
                if cand is not None:
                    selected.append(cand[1:])
                    if len(selected) >= 4:
                        break
        else:
            unique_paths = list(dict.fromkeys(Path(c_raw) for _s_m, c_raw in pairs))
            try:
                from studio_face.cpu_governor import adaptive_worker_cap, apply_worker_governor

                apply_worker_governor(set_cv2=True)
                _dp_p_workers = adaptive_worker_cap(min(6, len(unique_paths)), per_worker_mb=120, reserve_mb=1500)
            except Exception:
                _dp_p_workers = min(6, len(unique_paths))
            if len(unique_paths) > 4:
                with ThreadPoolExecutor(max_workers=_dp_p_workers) as p_pool:
                    for p_u, p_info in zip(unique_paths, p_pool.map(cls._probe_video_info, unique_paths)):
                        probe_memo[p_u] = p_info
            valid_indexed: List[Tuple[int, Dict[str, Any], Path, float, int, Optional[Tuple[float, float]]]] = []
            for i_orig, (s_m, c_raw) in enumerate(pairs):
                cand = _candidate_tuple(i_orig, s_m, c_raw)
                if cand is not None:
                    valid_indexed.append(cand)
            if valid_indexed:
                n_v = len(valid_indexed)
                picked_indices: set[int] = set()
                chosen: List[Tuple[int, Dict[str, Any], Path, float, int, Optional[Tuple[float, float]]]] = []
                # Stratify 1 dramatic highlight per narrative quarter (Hook -> Rising -> Confrontation -> Climax)
                for q in range(4):
                    q0 = (q * n_v) // 4
                    q1 = ((q + 1) * n_v) // 4
                    bucket = [c for c in valid_indexed[q0:q1] if c[0] not in picked_indices]
                    if bucket:
                        best_q = max(bucket, key=lambda c: (_promo_dramatic_score(c[1]), -c[0]))
                        picked_indices.add(best_q[0])
                        chosen.append(best_q)
                if len(chosen) < 4:
                    rem = sorted(
                        [c for c in valid_indexed if c[0] not in picked_indices],
                        key=lambda c: (-_promo_dramatic_score(c[1]), c[0]),
                    )
                    for r_c in rem[: 4 - len(chosen)]:
                        picked_indices.add(r_c[0])
                        chosen.append(r_c)
                chosen.sort(key=lambda c: c[0])
                selected = [c[1:] for c in chosen[:4]]
                best_hero = max(chosen, key=lambda c: (_promo_dramatic_score(c[1]), -c[0]))
                hero_override = best_hero[1:]

        if not selected:
            raise PromoGateError("promo conform failed: no highlight shot has >=0.25s of clean frames")
        conformed: List[str] = []
        fallback_clips: List[str] = []

        with tempfile.TemporaryDirectory(prefix=".kit_tmp_", dir=str(kit_dir)) as td:
            tmp = Path(td)
            # 1. Trailer 1080p (Opening Card <= 2.0s + trimmed highlight clips <= 2.2s each)
            t_open = cls.render_slate_clip(
                tmp / "tr_open.mp4",
                kind="opening",
                title=project_title,
                subtitle="OFFICIAL TRAILER",
                duration_s=2.0,
            )
            tr_parts: List[Path] = [t_open]
            v_parts: List[Path] = []

            from muse_studio.core import cinematic_camera_v2 as _cam_v2_kit

            seg_specs: List[Tuple[int, Dict[str, Any], Path, float, int, Optional[Tuple[float, float]], Path, float, float]] = []
            for idx, (s_meta, c_path, c_dur, c_w, clean_rng) in enumerate(selected):
                sid_tl = str((s_meta or {}).get("shot_id") or "")
                if clean_rng is not None:
                    clean_start, clean_dur = clean_rng
                    seg_len = min(2.2, clean_dur)
                    st_off = max(0.0, (clean_dur - seg_len) * 0.5)
                    src_path = output_mp4
                    src_ss = clean_start + st_off
                    conformed.append(sid_tl)
                else:
                    seg_len = min(2.2, c_dur)
                    st_off = max(0.0, (c_dur - seg_len) * 0.5)
                    src_path = c_path
                    src_ss = st_off
                    fallback_clips.append(sid_tl)
                seg_specs.append((idx, s_meta, c_path, c_dur, c_w, clean_rng, src_path, src_ss, seg_len))

            def _render_promo_pair(item: Tuple[int, Dict[str, Any], Path, float, int, Optional[Tuple[float, float]], Path, float, float]) -> Tuple[int, Path, Path]:
                idx_i, s_meta_i, c_path_i, _c_dur_i, c_w_i, clean_rng_i, src_path_i, src_ss_i, seg_len_i = item
                v_fi = min(0.15, seg_len_i * 0.25)
                v_fo = min(0.18, seg_len_i * 0.25)
                v_fo_st = max(v_fi, seg_len_i - v_fo)
                a_fi = min(0.05, seg_len_i * 0.20)
                a_fo = min(0.10, seg_len_i * 0.25)
                a_fo_st = max(a_fi, seg_len_i - a_fo)
                a_fo_v = min(0.08, seg_len_i * 0.25)
                a_fo_v_st = max(a_fi, seg_len_i - a_fo_v)

                tr_seg_i = tmp / f"tr_{idx_i:02d}.mp4"
                tr_prefix = [
                    "ffmpeg", "-y", "-ss", f"{src_ss_i:.3f}", "-t", f"{seg_len_i:.3f}", "-i", str(src_path_i),
                    "-vf", f"scale=1920:1080:flags=lanczos,fps=24,format=yuv420p,fade=t=in:st=0:d={v_fi:.3f},fade=t=out:st={v_fo_st:.3f}:d={v_fo:.3f}",
                    "-af", f"aformat=sample_rates=48000:channel_layouts=stereo,afade=t=in:st=0:d={a_fi:.3f},afade=t=out:st={a_fo_st:.3f}:d={a_fo:.3f}",
                ]
                tr_tail = [
                    "-pix_fmt", "yuv420p", "-r", "24", "-video_track_timescale", "12288",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    str(tr_seg_i),
                ]
                _cam_v2_kit.run_ffmpeg_nvenc_or_x264(
                    tr_prefix + ["-c:v", "h264_nvenc", "-profile:v", "high", "-preset", "p4", "-cq", "19", "-b:v", "0"] + tr_tail,
                    tr_prefix + ["-c:v", "libx264", "-profile:v", "high", "-preset", "fast", "-crf", "19", "-threads", "2"] + tr_tail,
                    out_path=tr_seg_i, min_bytes=1, capture_output=False,
                )

                sid_i = str(s_meta_i.get("shot_id") or "")
                qc_entry = (qc_reports or {}).get(sid_i, {})
                qc_metrics = qc_entry.get("metrics") or {}
                fb = (
                    qc_entry.get("face_boxes")
                    or qc_metrics.get("face_boxes")
                    or (qc_metrics.get("actor_consistency") or {}).get("face_boxes")
                )
                ref_w = c_w_i
                if not fb:
                    face_src = src_path_i if clean_rng_i is not None else c_path_i
                    face_ts = (src_ss_i + min(0.6, seg_len_i * 0.5)) if clean_rng_i is not None else 0.6
                    fb, ref_w = cls.extract_clip_face_boxes(
                        face_src, sample_ts=face_ts, known_info=_memo_probe(face_src)
                    )
                cx_norm = cls.choose_vertical_crop_cx(fb, shot_meta=s_meta_i, ref_width=ref_w)

                scaled_w = 3414
                crop_x = int(round(cx_norm * scaled_w - 540))
                crop_x = max(0, min(scaled_w - 1080, crop_x))
                crop_x -= crop_x % 2

                v_seg_i = tmp / f"vert_{idx_i:02d}.mp4"
                v_prefix = [
                    "ffmpeg", "-y", "-ss", f"{src_ss_i:.3f}", "-t", f"{seg_len_i:.3f}", "-i", str(src_path_i),
                    "-vf", f"scale={scaled_w}:1920:flags=lanczos,crop=1080:1920:{crop_x}:0,fps=24,format=yuv420p",
                    "-af", f"aformat=sample_rates=48000:channel_layouts=stereo,afade=t=in:st=0:d={a_fi:.3f},afade=t=out:st={a_fo_v_st:.3f}:d={a_fo_v:.3f}",
                ]
                v_tail = [
                    "-pix_fmt", "yuv420p", "-r", "24", "-video_track_timescale", "12288",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    str(v_seg_i),
                ]
                _cam_v2_kit.run_ffmpeg_nvenc_or_x264(
                    v_prefix + ["-c:v", "h264_nvenc", "-profile:v", "high", "-preset", "p4", "-cq", "19", "-b:v", "0"] + v_tail,
                    v_prefix + ["-c:v", "libx264", "-profile:v", "high", "-preset", "fast", "-crf", "19", "-threads", "2"] + v_tail,
                    out_path=v_seg_i, min_bytes=1, capture_output=False,
                )
                return idx_i, tr_seg_i, v_seg_i

            if len(seg_specs) > 1:
                # Cap concurrency at 1..2 pairs via RAM/CPU governor for deterministic GPU & desktop responsiveness
                try:
                    from studio_face.cpu_governor import adaptive_worker_cap as _promo_cap
                    promo_workers = _promo_cap(min(2, len(seg_specs)), per_worker_mb=450)
                except Exception:
                    promo_workers = min(2, len(seg_specs))
                with ThreadPoolExecutor(max_workers=promo_workers) as pool:
                    rendered_pairs = sorted(pool.map(_render_promo_pair, seg_specs), key=lambda r: r[0])
            else:
                rendered_pairs = [_render_promo_pair(seg_specs[0])]

            for _idx_r, tr_seg_r, v_seg_r in rendered_pairs:
                tr_parts.append(tr_seg_r)
                v_parts.append(v_seg_r)

            pid = os.getpid()
            trailer_tmp = kit_dir / f".trailer_1080p.{pid}.tmp.mp4"
            shorts_tmp = kit_dir / f".shorts_vertical_9x16.{pid}.tmp.mp4"
            poster_tmp = kit_dir / f".poster_1080p.{pid}.tmp.png"
            try:
                def _concat_and_loudnorm(list_file: Path, parts: Sequence[Path], dst_tmp: Path, label: str) -> Tuple[str, Optional[float], bool, Dict[str, Optional[float]]]:
                    list_file.write_text(
                        "\n".join(f"file '{str(p.resolve()).replace(chr(92), '/')}'" for p in parts),
                        encoding="utf-8",
                    )
                    _run_subproc(
                        [
                            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
                            "-c", "copy", "-movflags", "+faststart", str(dst_tmp),
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=True,
                    )
                    gain_val = cls.loudnorm_audio_inplace(dst_tmp, target_lufs, true_peak_db)
                    ok_val, metrics_val = cls.check_promo_loudness(dst_tmp, target_lufs, true_peak_db)
                    return label, gain_val, ok_val, metrics_val

                with ThreadPoolExecutor(max_workers=2) as pool:
                    f_tr = pool.submit(_concat_and_loudnorm, tmp / "tr_concat.txt", tr_parts, trailer_tmp, "trailer")
                    f_sh = pool.submit(_concat_and_loudnorm, tmp / "v_concat.txt", v_parts, shorts_tmp, "shorts")
                    _, trailer_gain, ok_tr, m_tr = f_tr.result()
                    _, shorts_gain, ok_sh, m_sh = f_sh.result()

                promo_loudness: Dict[str, Dict[str, Optional[float]]] = {"trailer": m_tr, "shorts": m_sh}
                failed: List[str] = []
                if not ok_tr:
                    failed.append(f"trailer {m_tr}")
                if not ok_sh:
                    failed.append(f"shorts {m_sh}")
                if failed:
                    # Nothing that misses the gate is ever published into kit_dir.
                    trailer_mp4.unlink(missing_ok=True)
                    shorts_mp4.unlink(missing_ok=True)
                    poster_png.unlink(missing_ok=True)
                    raise PromoGateError(
                        f"promo loudness gate failed (target {target_lufs} LUFS +/-{cls.PROMO_LOUDNESS_TOLERANCE_LU}, "
                        f"true peak <= {true_peak_db}): {'; '.join(failed)}"
                    )

                # 3. Hero Poster 1920x1080 PNG (use dramatic climax highlight range when conformed from master)
                hero_entry = hero_override if hero_override is not None else selected[0]
                hero_clip = Path(hero_entry[1])
                hero_clean = hero_entry[4]
                if hero_clean is not None:
                    hero_src = output_mp4
                    hero_ss = hero_clean[0] + hero_clean[1] * 0.5
                else:
                    hero_src = hero_clip
                    h_dur, _, _ = _memo_probe(hero_clip)
                    hero_ss = max(0.2, h_dur * 0.5)
                hero_raw = tmp / "hero_raw.png"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-ss", f"{hero_ss:.2f}",
                        "-i", str(hero_src), "-vframes", "1", str(hero_raw),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
                with Image.open(hero_raw) as im:
                    base_rgb = im.convert("RGB").resize((1920, 1080), Image.Resampling.LANCZOS)

                p_title = (project_title or "MUSE FEATURE FILM").upper()
                probe_draw = ImageDraw.Draw(base_rgb)
                f_poster, p_lines, p_sz = cls._fit_and_wrap_display_title(
                    probe_draw, p_title, max_width=cls.TITLE_SAFE_MAX_W, start_size=74, min_size=36, bold=True, max_lines=3
                )
                arr = np.asarray(base_rgb, dtype=np.float32)
                yy = np.linspace(-1.0, 1.0, 1080, dtype=np.float32)[:, None]
                xx = np.linspace(-1.0, 1.0, 1920, dtype=np.float32)[None, :]
                rad2 = xx * xx + yy * yy
                vignette = np.clip(1.0 - 0.38 * rad2, 0.35, 1.0)
                # Darken lower region softly for 1-3 line title legibility
                grad_top = 0.20 if len(p_lines) >= 2 else 0.35
                bottom_grad = np.clip(1.0 - 0.58 * np.maximum(0.0, (yy - grad_top) / (1.0 - grad_top)), 0.32, 1.0)
                graded = np.clip(arr * (vignette * bottom_grad)[:, :, None], 0.0, 255.0).astype(np.uint8)

                poster = Image.fromarray(graded, mode="RGB")
                draw = ImageDraw.Draw(poster)
                # Cinematic 2.39:1 letterbox bars
                bar_h = 88
                draw.rectangle([0, 0, 1920, bar_h], fill=(8, 10, 15))
                draw.rectangle([0, 1080 - bar_h, 1920, 1080], fill=(8, 10, 15))

                p_boxes = [draw.textbbox((0, 0), ln, font=f_poster) for ln in p_lines]
                p_ws = [bb[2] - bb[0] for bb in p_boxes]
                p_hs = [max(1, bb[3] - bb[1]) for bb in p_boxes]
                p_gap = max(10, p_sz // 5)
                p_total_h = sum(p_hs) + p_gap * (len(p_lines) - 1)
                ty = 1080 - bar_h - p_total_h - (48 if len(p_lines) == 1 else 34)
                for ln, lw, lh in zip(p_lines, p_ws, p_hs):
                    tx = max(60, (1920 - lw) // 2)
                    draw.text((tx + 3, ty + 3), ln, font=f_poster, fill=(0, 0, 0))
                    draw.text((tx, ty), ln, font=f_poster, fill=(248, 250, 252))
                    ty += lh + p_gap
                poster.save(poster_tmp, format="PNG")
                os.replace(trailer_tmp, trailer_mp4)
                os.replace(shorts_tmp, shorts_mp4)
                os.replace(poster_tmp, poster_png)
            finally:
                for leftover in (trailer_tmp, shorts_tmp, poster_tmp):
                    leftover.unlink(missing_ok=True)
                try:
                    from studio_face.cpu_governor import trim_process_working_set

                    trim_process_working_set()
                except Exception:
                    pass

        return {
            "kit_dir": str(kit_dir),
            "trailer_mp4": str(trailer_mp4),
            "shorts_mp4": str(shorts_mp4),
            "poster_png": str(poster_png),
            "audio_source": "locked_master" if (conformed and not fallback_clips) else (
                "mixed_master_and_clips" if conformed else "normalized_clips"
            ),
            "conformed_shots": conformed,
            "clip_fallback_shots": fallback_clips,
            "trailer_gain_db": trailer_gain,
            "shorts_gain_db": shorts_gain,
            "promo_loudness": promo_loudness,
        }

    @classmethod
    def build_overview_contact_sheet(
        cls,
        mp4_path: Path,
        out_jpg: Path,
        *,
        cols: int = 6,
        rows: int = 8,
        max_width: int = 1280,
        keyframes_only: bool = True,
    ) -> Path:
        """Build a <=1280px visual QC contact sheet using `-skip_frame nokey` (~40x faster, low CPU/RAM)."""
        mp4_path = Path(mp4_path)
        out_jpg = Path(out_jpg)
        out_jpg.parent.mkdir(parents=True, exist_ok=True)
        dur, _, _ = cls._probe_video_info(mp4_path)
        total_cells = max(1, int(cols) * int(rows))
        interval = max(0.5, (max(1.0, dur) - 0.15) / float(total_cells))
        cell_w = max(80, int(max_width) // max(1, int(cols)))
        cell_h = max(45, int(round(cell_w * 9.0 / 16.0)))
        vf = f"fps=1/{interval:.4f},scale={cell_w}:{cell_h},tile={cols}x{rows},scale='min({int(max_width)},iw)':-1"
        cmd: List[str] = ["ffmpeg", "-y", "-v", "error", "-threads", "2"]
        if keyframes_only and dur >= 30.0:
            cmd.extend(["-skip_frame", "nokey"])
        cmd.extend(["-i", str(mp4_path), "-vf", vf, "-frames:v", "1", "-q:v", "3", str(out_jpg)])
        low_kw: Dict[str, Any] = {}
        try:
            from studio_face.cpu_governor import subprocess_low_priority_kwargs

            low_kw = subprocess_low_priority_kwargs()
        except Exception:
            pass
        subprocess.run(cmd, check=True, **low_kw)
        return out_jpg

    # ----------------- G18: DELIVERY MANIFEST, RIGHTS LEDGER, VERTICAL SAFE-ZONE & RELEASE SEPARATION -----------------
    DELIVERY_MANIFEST_NAME = "delivery_manifest.json"
    RIGHTS_LEDGER_NAME = "rights_ledger.json"
    DELIVERY_ATTESTATION_NAME = "delivery_attestation.json"
    REQUIRED_KIT_ARTIFACTS: Tuple[str, ...] = ("trailer_mp4", "shorts_mp4", "poster_png")
    VALID_RIGHTS_KINDS = frozenset({"voice", "music", "sfx", "ambience", "foley", "visual", "script", "font"})
    CLEARED_LICENSE_STATUSES = frozenset({"cleared", "original", "cc0", "licensed"})
    VERTICAL_SAFE_ZONE_SPEC: Dict[str, Any] = {
        "width": 1080,
        "height": 1920,
        "top_margin_pct": 15.0,
        "bottom_margin_pct": 20.0,
        "side_margin_pct": 6.0,
        "safe_box_px": [65, 288, 1015, 1536],  # [x_min, y_min, x_max, y_max]
    }

    @staticmethod
    def _file_sha256_safe(path: Path) -> Optional[str]:
        try:
            p = Path(path)
            if not p.is_file():
                return None
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            return h.hexdigest()
        except OSError:
            return None

    @classmethod
    def validate_vertical_safe_zone(cls, layout: Any) -> Dict[str, Any]:
        """Validate 9:16 vertical shorts overlay/subtitle boxes against platform UI safe margins (G18 / H06)."""
        spec = cls.VERTICAL_SAFE_ZONE_SPEC
        xmin, ymin, xmax, ymax = spec["safe_box_px"]
        if layout is None:
            return {"ok": True, "checked": False, "spec": spec, "errors": []}
        if not isinstance(layout, dict):
            return {"ok": False, "checked": True, "spec": spec, "errors": ["vertical_safe_zone must be an object"]}
        w = layout.get("width")
        h = layout.get("height")
        if (
            isinstance(w, bool) or isinstance(h, bool)
            or w != spec["width"] or h != spec["height"]
        ):
            return {"ok": False, "checked": True, "spec": spec, "errors": [f"expected explicit 1080x1920 vertical canvas, got {w!r}x{h!r}"]}
        boxes = layout.get("boxes")
        no_overlays = layout.get("no_overlays") is True
        if boxes is None:
            if no_overlays:
                return {"ok": True, "checked": True, "spec": spec, "boxes_checked": 0, "no_overlays": True, "errors": []}
            return {"ok": False, "checked": True, "spec": spec, "errors": ["vertical_safe_zone requires non-empty boxes list or explicit no_overlays=true"]}
        if not isinstance(boxes, list):
            return {"ok": False, "checked": True, "spec": spec, "errors": ["vertical_safe_zone.boxes must be a list"]}
        if len(boxes) == 0 and not no_overlays:
            return {"ok": False, "checked": True, "spec": spec, "errors": ["vertical_safe_zone.boxes is empty without explicit no_overlays=true"]}
        errors: List[str] = []
        for idx, bx in enumerate(boxes):
            if not isinstance(bx, dict):
                errors.append(f"box[{idx}] is not an object")
                continue
            label = str(bx.get("label") or f"box[{idx}]")
            coords = [bx.get(k) for k in ("x1", "y1", "x2", "y2")]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in coords):
                errors.append(f"{label}: coordinates x1/y1/x2/y2 must be finite numbers")
                continue
            x1, y1, x2, y2 = (float(v) for v in coords)
            if x2 <= x1 or y2 <= y1:
                errors.append(f"{label}: non-positive box [{x1},{y1},{x2},{y2}]")
                continue
            if x1 < xmin or y1 < ymin or x2 > xmax or y2 > ymax:
                errors.append(
                    f"{label}: box [{x1:.0f},{y1:.0f},{x2:.0f},{y2:.0f}] violates 9:16 safe zone [{xmin},{ymin},{xmax},{ymax}]"
                )
        return {"ok": len(errors) == 0, "checked": True, "spec": spec, "boxes_checked": len(boxes), "errors": errors}

    _PLACEHOLDER_STR_LITERALS = frozenset({
        "true", "false", "none", "null", "n/a", "na", "undefined", "nil", "unknown", "tbd", "todo", "-",
    })

    @classmethod
    def _clean_non_placeholder_str(cls, val: Any) -> str:
        if not isinstance(val, str):
            return ""
        s = val.strip()
        if not s or s.lower() in cls._PLACEHOLDER_STR_LITERALS:
            return ""
        return s

    @classmethod
    def validate_rights_ledger(cls, ledger: Any) -> Dict[str, Any]:
        """Validate audio/voice/music/visual rights ledger (G18): every asset must be cleared & commercial_ok=True."""
        if not isinstance(ledger, dict):
            return {"ok": False, "asset_count": 0, "errors": ["rights_ledger missing or not a JSON object"]}
        assets = ledger.get("assets")
        if not isinstance(assets, list) or not assets:
            return {"ok": False, "asset_count": 0, "errors": ["rights_ledger.assets must be a non-empty list"]}
        errors: List[str] = []
        for idx, item in enumerate(assets):
            if not isinstance(item, dict):
                errors.append(f"asset[{idx}] is not an object")
                continue
            raw_aid = item.get("asset_id")
            raw_kind = item.get("kind")
            raw_src = item.get("source")
            raw_lic = item.get("license_status")
            aid = cls._clean_non_placeholder_str(raw_aid)
            kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else ""
            src = cls._clean_non_placeholder_str(raw_src)
            lic = raw_lic.strip().lower() if isinstance(raw_lic, str) else ""
            comm = item.get("commercial_ok")
            if not aid:
                errors.append(f"asset[{idx}]: missing or placeholder asset_id")
            if kind not in cls.VALID_RIGHTS_KINDS:
                errors.append(f"{aid or f'asset[{idx}]'}: invalid kind {kind!r}")
            if not src:
                errors.append(f"{aid or f'asset[{idx}]'}: missing or placeholder source")
            if lic not in cls.CLEARED_LICENSE_STATUSES:
                errors.append(f"{aid or f'asset[{idx}]'}: license_status {lic!r} is not cleared")
            if comm is not True:
                errors.append(f"{aid or f'asset[{idx}]'}: commercial_ok must be true (got {comm!r})")
        return {"ok": len(errors) == 0, "asset_count": len(assets), "errors": errors}

    _SRT_CUE_LINE_RE = re.compile(
        r"^[ \t]*(\d{2}):(\d{2}):(\d{2}),(\d{3})[ \t]+-->[ \t]+(\d{2}):(\d{2}):(\d{2}),(\d{3})[ \t]*$"
    )
    _VTT_CUE_LINE_RE = re.compile(
        r"^[ \t]*(?:(\d{2,}):)?(\d{2}):(\d{2})\.(\d{3})[ \t]+-->[ \t]+(?:(\d{2,}):)?(\d{2}):(\d{2})\.(\d{3})(?:[ \t]+([^\r\n]*))?$"
    )
    _VALID_CARRIER_FIELDS = frozenset({
        "dialogue", "voiceover_text", "scene_card_overlay", "readable_insert",
        "action_card", "title_card", "on_screen_text",
    })

    _MALFORMED_ARROW_LINE_RE = re.compile(
        r"^\s*\d{1,2}:\d{2}(?::\d{2})?[.,]\d{2,3}\s*-+>\s*\d{1,2}:\d{2}"
    )

    @classmethod
    def _parse_subtitle_timing_line(cls, ln: str, *, is_vtt: bool) -> bool:
        if is_vtt:
            m = cls._VTT_CUE_LINE_RE.match(ln)
            if not m:
                return False
            vtt_settings = m.group(9) or ""
            if "-->" in vtt_settings or "->" in vtt_settings:
                return False
            h1 = int(m.group(1) or 0)
            m1, s1, ms1 = int(m.group(2)), int(m.group(3)), int(m.group(4))
            h2 = int(m.group(5) or 0)
            m2, s2, ms2 = int(m.group(6)), int(m.group(7)), int(m.group(8))
        else:
            m = cls._SRT_CUE_LINE_RE.match(ln)
            if not m:
                return False
            h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(g) for g in m.groups())
        if m1 > 59 or s1 > 59 or m2 > 59 or s2 > 59:
            return False
        t1_ms = ((h1 * 60 + m1) * 60 + s1) * 1000 + ms1
        t2_ms = ((h2 * 60 + m2) * 60 + s2) * 1000 + ms2
        return t2_ms > t1_ms

    @classmethod
    def _has_valid_subtitle_cue(cls, text: str, ext: str = ".srt") -> bool:
        """Validate SRT/VTT syntax strictly block-by-block (R4-H07 / R5-M04 / R6-M02):
        - `.vtt` requires a `WEBVTT` header block, skips `NOTE`/`STYLE`/`REGION` blocks (never crediting fake
          timestamps inside comments), and requires `.` millisecond timestamps on every cue block.
        - `.srt` requires every blank-line-separated block to be a valid `,` millisecond cue block (rejecting
          malformed single-arrow `->`, `.` timestamps, or trailing empty/broken cues).
        - EVERY cue block must have 0<=mm<=59, 0<=ss<=59, end_ms > start_ms, AND non-empty caption payload text."""
        clean_text = text[1:] if text.startswith("\ufeff") else text   # R9-M03: one optional BOM, never several
        lines = clean_text.splitlines()
        ext_l = str(ext or ".srt").strip().lower()
        blocks: List[List[str]] = []
        cur_blk: List[str] = []
        for ln in lines:
            if ln.strip() == "":
                if cur_blk:
                    blocks.append(cur_blk)
                    cur_blk = []
            else:
                cur_blk.append(ln)
        if cur_blk:
            blocks.append(cur_blk)
        if not blocks:
            return False

        valid_cues = 0
        if ext_l == ".vtt":
            # R8-M02: the signature is line 0, column 0 (after an optional BOM): no leading blank line, no leading space
            first_raw = lines[0] if lines else ""
            if not (first_raw == "WEBVTT" or first_raw.startswith(("WEBVTT ", "WEBVTT\t"))):
                return False
            hdr0 = blocks[0][0].strip()
            if (
                not (hdr0 == "WEBVTT" or hdr0.startswith(("WEBVTT ", "WEBVTT\t")))
                or "-->" in hdr0
                or "->" in hdr0
            ):
                return False
            for hln in blocks[0][1:]:
                if "-->" in hln or cls._MALFORMED_ARROW_LINE_RE.match(hln):
                    return False
            cue_blocks = blocks[1:]
            for blk in cue_blocks:
                first = blk[0].strip()
                if (
                    first in ("NOTE", "STYLE", "REGION")
                    or first.startswith(("NOTE ", "NOTE\t", "STYLE ", "STYLE\t", "REGION ", "REGION\t"))
                ):
                    continue
                if cls._parse_subtitle_timing_line(blk[0], is_vtt=True):
                    t_idx = 0
                elif (
                    len(blk) >= 2
                    and "-->" not in blk[0]
                    and not cls._MALFORMED_ARROW_LINE_RE.match(blk[0])
                    and cls._parse_subtitle_timing_line(blk[1], is_vtt=True)
                ):
                    t_idx = 1
                else:
                    return False
                payload = blk[t_idx + 1:]
                if not payload or not any(pl.strip() for pl in payload):
                    return False
                if any("-->" in pl or cls._MALFORMED_ARROW_LINE_RE.match(pl) for pl in payload):
                    return False
                valid_cues += 1
            return valid_cues >= 1

        for blk in blocks:
            if cls._parse_subtitle_timing_line(blk[0], is_vtt=False):
                t_idx = 0
            elif len(blk) >= 2 and blk[0].strip().isdigit() and cls._parse_subtitle_timing_line(blk[1], is_vtt=False):
                t_idx = 1
            else:
                return False
            payload = blk[t_idx + 1:]
            if not payload or not any(pl.strip() for pl in payload):
                return False
            if any("-->" in pl or cls._MALFORMED_ARROW_LINE_RE.match(pl) for pl in payload):
                return False
            valid_cues += 1
        return valid_cues >= 1

    @classmethod
    def _live_recompute_story_fact_errors(
        cls,
        project_dir: Path,
        bible: Optional[Dict[str, Any]],
        master_mp4: Path,
        master_lock: Optional[Dict[str, Any]],
        sfa_doc: Dict[str, Any],
    ) -> List[str]:
        """Re-run pure-Python `story_fact_audit.audit_project()` + clamped card/insert readability check live
        against current source, manifest, and master_lock so forged/duplicated/stale `story_fact_audit.json`
        payloads cannot pass (R5-H04)."""
        from . import story_fact_audit as _sfa_live
        errs: List[str] = []
        try:
            live = _sfa_live.audit_project(Path(project_dir), master_path=Path(master_mp4))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return [f"story_fact_audit live recomputation failed ({type(exc).__name__})"]
        for ek in ("srt_error", "lock_error", "audit_error", "timeline_error"):
            if live.get(ek):
                errs.append(f"story_fact_audit live {ek}: {live.get(ek)}")
        if live.get("asr_unverified_shots"):
            errs.append(f"story_fact_audit live has unverified ASR shot(s): {live['asr_unverified_shots']}")
        if str(live.get("verification_status") or "").strip().upper() in ("FAIL", "PARTIAL"):
            errs.append(f"story_fact_audit live verification_status={live.get('verification_status')}")
        live_high = [f for f in (live.get("facts") or []) if isinstance(f, dict) and f.get("severity") == "HIGH"]
        has_condense_full = (Path(project_dir) / "preprod" / "segments_full.json").is_file()
        asr_impacted = bool(live.get("trimmed_out_shots") or live.get("asr_unverified_shots"))
        unplaced = [f for f in live_high if f.get("status") == "MISSING_CARRIER" and not f.get("shot_id")]
        if live.get("source_kind") in ("fountain", "story_facts") or not has_condense_full or asr_impacted:
            dropped = list(unplaced)
        else:
            from .preprod_review import dropped_segment as _drop_seg
            dropped = [f for f in unplaced if _drop_seg(Path(project_dir), f) is not None]
        live_missing = [f for f in live_high if f.get("status") == "MISSING_CARRIER" and f.get("shot_id")] + dropped
        if live_missing:
            errs.append(f"story_fact_audit live recomputation found {len(live_missing)} missing HIGH fact(s)")

        # Re-check clamped card/insert readability against master_lock.super_log & insert_log
        lock_m = master_lock if isinstance(master_lock, dict) else {}
        cards = {
            str(x.get("shot_id")): x for x in (lock_m.get("super_log") or [])
            if isinstance(x, dict) and x.get("kind") == "card"
        }
        inserts: Dict[str, Dict[str, Any]] = {}
        try:
            from studio_face import readable_insert as _ri_l
            if _ri_l.enabled(bible):
                inserts = _sfa_live.parse_insert_log(lock_m)[0]
            ri_field, ri_eps = _ri_l.FIELD, _ri_l.EPS_S
            ri_read_s = _ri_l.read_s
        except Exception:
            ri_field, ri_eps, ri_read_s = "readable_insert", 0.0, _sfa_live.card_read_s
        on_picture = {"scene_card_overlay", ri_field}
        md_raw = lock_m.get("duration_s")
        md_val = float(md_raw) if (isinstance(md_raw, (int, float)) and not isinstance(md_raw, bool) and math.isfinite(float(md_raw)) and float(md_raw) > 0.0) else None
        unreadable_n = 0
        for lf in live_high:
            hits = lf.get("carriers") or [] if lf.get("status") == "CARRIED" else []
            if not hits or any(h.get("field") not in on_picture for h in hits):
                continue

            def _shown_l(h: Dict[str, Any]) -> float:
                c = (inserts if h.get("field") == ri_field else cards).get(str(h.get("shot_id"))) or {}
                t0_r, t1_r = c.get("t0_s"), c.get("t1_s")
                if isinstance(t0_r, bool) or isinstance(t1_r, bool):
                    return 0.0
                try:
                    t0, t1 = float(t0_r), float(t1_r)
                except (TypeError, ValueError):
                    return 0.0
                if not (math.isfinite(t0) and math.isfinite(t1)) or t1 <= t0:
                    return 0.0
                v0 = max(0.0, t0)
                v1 = min(t1, md_val) if md_val is not None else t1
                return max(0.0, v1 - v0)

            def _need_l(h: Dict[str, Any]) -> float:
                c = (inserts if h.get("field") == ri_field else cards).get(str(h.get("shot_id"))) or {}
                txt = str(c.get("text") or "")
                return ri_read_s(txt) if h.get("field") == ri_field else _sfa_live.card_read_s(txt)

            best = max(hits, key=(lambda h: _shown_l(h) - _need_l(h)) if any(h.get("field") == ri_field for h in hits) else _shown_l)
            if _shown_l(best) < _need_l(best) - (ri_eps if best.get("field") == ri_field else 0.0):
                unreadable_n += 1
        if unreadable_n:
            errs.append(f"story_fact_audit live recomputation found {unreadable_n} unreadable card/insert HIGH fact(s)")

        # Verify persisted sfa_doc["facts"] matches live audit_project() facts across BOTH HIGH and MEDIUM rows (R5-H04 / R6-M01)
        live_all = [f for f in (live.get("facts") or []) if isinstance(f, dict)]
        if live_all or "facts" in sfa_doc:
            doc_facts = sfa_doc.get("facts")
            if not isinstance(doc_facts, list):
                errs.append("story_fact_audit missing required facts list for live fact identity check")
            else:
                def _canon_fact_sig(row: Dict[str, Any]) -> Optional[Tuple[Any, ...]]:
                    try:
                        fk = _sfa_live._fact_key(row)
                    except (KeyError, TypeError, ValueError):
                        return None
                    raw_c_sig = row.get("carriers")
                    if raw_c_sig is not None and not isinstance(raw_c_sig, list):
                        return None
                    carriers_sig = tuple(sorted(
                        (str(c.get("shot_id") or "").strip(), str(c.get("field") or "").strip())
                        for c in (raw_c_sig or [])
                        if isinstance(c, dict)
                    ))
                    return (
                        str(row.get("shot_id") or "").strip(),
                        str(row.get("kind") or "").strip().upper(),
                        fk,
                        " ".join(str(row.get("text") or "").split()).strip().lower(),
                        str(row.get("severity") or "").strip().upper(),
                        str(row.get("status") or "").strip().upper(),
                        carriers_sig,
                    )

                doc_sigs: List[Tuple[Any, ...]] = []
                bad_sig = False
                for df in doc_facts:
                    if not isinstance(df, dict):
                        bad_sig = True
                        break
                    cs = _canon_fact_sig(df)
                    if cs is None:
                        bad_sig = True
                        break
                    doc_sigs.append(cs)
                live_sigs = [cs for lf in live_all for cs in (_canon_fact_sig(lf),) if cs is not None]
                if bad_sig:
                    errs.append("story_fact_audit persisted facts contain invalid fact identity fields")
                else:
                    if live_high:
                        doc_high_keys = {s[2] for s in doc_sigs if s[4] == "HIGH"}
                        req_keys = {_sfa_live._fact_key(lf) for lf in live_high}
                        missing_keys = req_keys - doc_high_keys
                        if missing_keys:
                            errs.append(f"story_fact_audit persisted facts missing {len(missing_keys)} live HIGH fact identity key(s)")
                    if sorted(doc_sigs) != sorted(live_sigs):
                        errs.append("story_fact_audit persisted facts disagree with live recomputation")
        return errs

    @classmethod
    def compute_story_source_details(
        cls,
        project_dir: Path,
        bible: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], str, int, Optional[str]]:
        """Compute `(source_sha256, source_kind, min_source_high_count, source_path_str)` for the project's current story source."""
        from . import story_fact_audit as _sfa_src
        pdir = Path(project_dir)

        def _count_high(cues: Optional[List[Tuple[int, str]]]) -> int:
            keys = set()
            for _, txt in cues or []:
                for f in _sfa_src.extract_facts(txt):
                    if f.get("kind") in _sfa_src.HIGH_KINDS:
                        keys.add(_sfa_src._fact_key(f))
            return len(keys)

        srt_p, _ = _sfa_src.resolve_source_srt(pdir)
        if srt_p is not None and Path(srt_p).is_file():
            try:
                cues = _sfa_src._srt_cues(Path(srt_p))
            except (OSError, ValueError):
                cues = []
            return cls._file_sha256_safe(Path(srt_p)), "srt", _count_high(cues), str(Path(srt_p))
        skind, sscript, cues = _sfa_src.resolve_non_srt_source(pdir, bible if isinstance(bible, dict) else {})
        if skind == "fountain" and sscript is not None and Path(sscript).is_file():
            return cls._file_sha256_safe(Path(sscript)), "fountain", _count_high(cues), str(Path(sscript))
        if skind == "story_facts" and isinstance(bible, dict) and isinstance(bible.get("story_facts"), list):
            canon = json.dumps(bible["story_facts"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            return hashlib.sha256(canon.encode("utf-8")).hexdigest(), "story_facts", _count_high(cues), None
        return None, "none", 0, None

    @classmethod
    def compute_story_source_info(
        cls,
        project_dir: Path,
        bible: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], str, int]:
        """Compute `(source_sha256, source_kind, min_source_high_count)` for the project's current story source
        (SRT, Fountain, or bible.story_facts) so stale audits or stripped `facts` lists fail closed (R3-H06 / R4-H06)."""
        sha, kind, hi_cnt, _ = cls.compute_story_source_details(project_dir, bible=bible)
        return sha, kind, hi_cnt

    @classmethod
    def compute_current_story_source_sha256(
        cls,
        project_dir: Path,
        bible: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], str]:
        sha, kind, _ = cls.compute_story_source_info(project_dir, bible=bible)
        return sha, kind

    @classmethod
    def validate_story_fact_audit_doc(
        cls,
        sfa_doc: Any,
        *,
        master_mp4_name: str = "",
        master_sha256: str = "",
        master_lock_sha256: str = "",
        current_source_sha256: str = "",
        has_condense_full: bool = False,
        strict_release: bool = False,
        master_lock: Optional[Dict[str, Any]] = None,
        min_source_high_count: int = 0,
        project_dir: Optional[Path] = None,
        bible: Optional[Dict[str, Any]] = None,
        master_mp4: Optional[Path] = None,
    ) -> Tuple[bool, List[str]]:
        """Validate MASTER_OUTPUT/story_fact_audit.json schema, final master gate status, readability, facts
        consistency (including real locked shot_timeline carrier binding & non-omitted source HIGH facts), source
        freshness, and master_sha256 + master_lock_sha256 binding (R2-H06 / R3-06 / R3-H06 / R4-H06)."""
        if not isinstance(sfa_doc, dict):
            return False, ["story_fact_audit.json must be a JSON object"]
        errs: List[str] = []
        vs = str(sfa_doc.get("verification_status") or "").strip().upper()
        if "missing_high" not in sfa_doc:
            errs.append("story_fact_audit missing required integer field missing_high")
            mh: Optional[int] = None
        else:
            raw_mh = sfa_doc.get("missing_high")
            if type(raw_mh) is not int or raw_mh < 0:
                errs.append(f"story_fact_audit invalid missing_high ({raw_mh!r})")
                mh = None
            else:
                mh = raw_mh
                if mh > 0:
                    errs.append(f"story_fact_audit missing_high={mh}")
        from . import story_fact_audit as _sfa_val
        sfa_skind = str(sfa_doc.get("source_kind") or "").strip().lower()
        timeline_shot_ids = {
            str(r.get("shot_id") or "").strip()
            for r in ((master_lock or {}).get("shot_timeline") or [])
            if isinstance(r, dict) and str(r.get("shot_id") or "").strip()
        }
        has_super_log = isinstance(master_lock, dict) and isinstance(master_lock.get("super_log"), list)
        card_text_map: Dict[str, str] = {
            str(x.get("shot_id") or "").strip(): str(x.get("text") or "")
            for x in ((master_lock or {}).get("super_log") or [])
            if isinstance(x, dict) and x.get("kind") == "card" and str(x.get("shot_id") or "").strip()
        } if has_super_log else {}
        ri_enabled = False
        insert_text_map: Dict[str, str] = {}
        try:
            from studio_face import readable_insert as _ri_v
            ri_enabled = bool(_ri_v.enabled(bible))
        except Exception:
            ri_enabled = False
        if ri_enabled and isinstance(master_lock, dict):
            parsed_ins, ins_err = _sfa_val.parse_insert_log(master_lock)
            if ins_err:
                errs.append(f"story_fact_audit master_lock insert_log invalid: {ins_err}")
            else:
                insert_text_map = {str(k).strip(): str(v.get("text") or "") for k, v in parsed_ins.items()}

        exp_src_sha_pre = str(current_source_sha256 or "").strip().lower()
        has_cur_src = len(exp_src_sha_pre) == 64 and all(ch in "0123456789abcdef" for ch in exp_src_sha_pre)
        cur_resolved_kind = "none"
        cur_resolved_path: Optional[str] = None
        if project_dir is not None:
            _, cur_resolved_kind, _, cur_resolved_path = cls.compute_story_source_details(Path(project_dir), bible=bible)
        if "missing_total" in sfa_doc:
            raw_mt = sfa_doc.get("missing_total")
            if type(raw_mt) is not int or raw_mt < 0:
                errs.append(f"story_fact_audit invalid missing_total ({raw_mt!r})")
        if "missing_by_shot" in sfa_doc and not isinstance(sfa_doc.get("missing_by_shot"), dict):
            errs.append("story_fact_audit missing_by_shot must be an object")
        # R7-M01: validate sfa_doc source_kind, source_script, and source_srt against the actual story source on disk!
        if cur_resolved_kind in ("srt", "fountain", "story_facts"):
            if ("source_kind" in sfa_doc or strict_release) and sfa_skind != cur_resolved_kind:
                errs.append(f"story_fact_audit source_kind ({sfa_skind!r}) disagrees with current story source ({cur_resolved_kind!r})")
        for sp_field, req_kind in (("source_srt", "srt"), ("source_script", "fountain")):
            if sp_field in sfa_doc and sfa_doc[sp_field] is not None:
                raw_spf = sfa_doc[sp_field]
                if not isinstance(raw_spf, str) or not raw_spf.strip():
                    errs.append(f"story_fact_audit {sp_field} must be a non-empty string or null")
                else:
                    cand_spf = Path(raw_spf.strip())
                    if not cand_spf.is_absolute() and project_dir is not None:
                        cand_spf = Path(project_dir) / cand_spf
                    if not cand_spf.is_file():
                        errs.append(f"story_fact_audit {sp_field} does not exist on disk ({raw_spf!r})")
                    elif sfa_skind and sfa_skind != req_kind:
                        errs.append(f"story_fact_audit declares {sp_field} while source_kind={sfa_skind!r}")
                    elif cur_resolved_kind != "none" and cur_resolved_kind != req_kind:
                        errs.append(f"story_fact_audit declares {sp_field} while project source is {cur_resolved_kind!r}")
                    elif cur_resolved_path is not None:
                        try:
                            if os.path.normcase(str(cand_spf.resolve())) != os.path.normcase(str(Path(cur_resolved_path).resolve())):
                                errs.append(f"story_fact_audit {sp_field} disagrees with project story source path")
                        except OSError:
                            errs.append(f"story_fact_audit {sp_field} cannot be resolved")
        # R6-H04: fail closed if bible, preprod/manifest.json, or story_fact_audit declares a story source that is missing on disk!
        if isinstance(bible, dict):
            for src_key in ("source_srt_path", "source_script_path"):
                if src_key in bible and bible[src_key] is not None:
                    raw_sp = bible[src_key]
                    if not isinstance(raw_sp, str) or not raw_sp.strip():
                        errs.append(f"story_fact_audit invalid {src_key} in story_bible.json")
                    else:
                        cand_sp = Path(raw_sp.strip())
                        if not cand_sp.is_absolute() and project_dir is not None:
                            cand_sp = Path(project_dir) / cand_sp
                        if not cand_sp.is_file() or not has_cur_src:
                            errs.append(f"story_fact_audit declared {src_key} missing on disk ({raw_sp!r})")
        if project_dir is not None and (Path(project_dir) / "preprod" / "manifest.json").is_file():
            try:
                pm_doc = json.loads((Path(project_dir) / "preprod" / "manifest.json").read_text(encoding="utf-8-sig"))
                if not isinstance(pm_doc, dict):
                    errs.append("story_fact_audit preprod/manifest.json must be a JSON object")
                elif strict_release and not (isinstance(pm_doc.get("source_path"), str) and pm_doc["source_path"].strip()):
                    # R9-M02: preprod always writes a string source_path; any other shape cannot vouch for the audited source
                    errs.append("story_fact_audit preprod/manifest.json must be an object with a non-empty string source_path")
                elif pm_doc.get("source_path") is not None:
                    raw_pms = pm_doc.get("source_path")
                    if not isinstance(raw_pms, str) or not raw_pms.strip():
                        errs.append("story_fact_audit invalid preprod/manifest.json source_path")
                    else:
                        cand_pms = Path(raw_pms.strip())
                        if not cand_pms.is_absolute():
                            cand_pms = Path(project_dir) / cand_pms
                        if not cand_pms.is_file() or not has_cur_src:
                            errs.append("story_fact_audit declared preprod/manifest.json source_path missing on disk")
                        elif cur_resolved_path is not None:
                            try:
                                if os.path.normcase(str(cand_pms.resolve())) != os.path.normcase(str(Path(cur_resolved_path).resolve())):
                                    errs.append("story_fact_audit preprod/manifest.json source_path disagrees with the audited story source")
                            except OSError:
                                errs.append("story_fact_audit preprod/manifest.json source_path cannot be resolved")
            except (OSError, ValueError):
                errs.append("story_fact_audit preprod/manifest.json unreadable")
        if not has_cur_src:
            if sfa_skind in ("srt", "fountain", "story_facts"):
                errs.append(f"story_fact_audit declares source_kind={sfa_skind!r} but current story source is missing")
            elif sfa_doc.get("source_srt") or sfa_doc.get("source_script"):
                errs.append("story_fact_audit declares source file path but current story source is missing")

        valid_all_kinds = frozenset({"MONEY", "DEADLINE", "STAKE", "NUMBER", "NAME"})
        if "facts" in sfa_doc:
            raw_facts = sfa_doc.get("facts")
            if not isinstance(raw_facts, list):
                errs.append("story_fact_audit facts field must be a list")
            else:
                if "facts_total" in sfa_doc:
                    ft = sfa_doc.get("facts_total")
                    if type(ft) is not int or ft != len(raw_facts):
                        errs.append(f"story_fact_audit facts_total ({ft!r}) disagrees with len(facts)={len(raw_facts)}")
                bad_fact_rows = [i for i, f in enumerate(raw_facts) if not isinstance(f, dict)]
                if bad_fact_rows:
                    errs.append(f"story_fact_audit facts contains non-object row(s) at {bad_fact_rows[:5]}")
                else:
                    missing_shot_high = []
                    missing_unplaced_high = []
                    empty_carried_facts = []
                    ghost_carrier_facts = []
                    bad_status_high = []
                    tampered_identity_facts = []
                    bad_carriers_field_facts = []
                    high_count_in_doc = 0
                    actual_missing_total = 0
                    actual_missing_high = 0
                    for f in raw_facts:
                        if "carriers" in f and f["carriers"] is not None and not isinstance(f["carriers"], list):
                            bad_carriers_field_facts.append(f)
                        sev_f = str(f.get("severity") or "").strip().upper()
                        is_high = sev_f == "HIGH"
                        if is_high:
                            high_count_in_doc += 1
                        elif sev_f != "MEDIUM":
                            bad_status_high.append(f)
                            continue
                        raw_st_cnt = f.get("status")
                        if isinstance(raw_st_cnt, str) and raw_st_cnt.strip().upper() == "MISSING_CARRIER":
                            actual_missing_total += 1
                            if is_high:
                                actual_missing_high += 1
                        # R6-M01: if kind/text/stem/value/key fields are present (or required under strict_release/source),
                        # verify text -> extract_facts() -> _fact_key() consistency so text="deadline" + stem="midnight" fails!
                        has_id_fields = any(k in f for k in ("kind", "text", "stem", "value", "key"))
                        if has_id_fields or has_cur_src or strict_release:
                            f_kind = str(f.get("kind") or "").strip().upper()
                            f_text = f.get("text")
                            exp_sev = "HIGH" if f_kind in _sfa_val.HIGH_KINDS else "MEDIUM"
                            if (
                                f_kind not in valid_all_kinds
                                or exp_sev != sev_f
                                or not isinstance(f_text, str)
                                or not f_text.strip()
                            ):
                                tampered_identity_facts.append(f)
                            else:
                                try:
                                    claimed_fk = _sfa_val._fact_key(f)
                                    extracted_matches = any(
                                        ef.get("kind") == f_kind and _sfa_val._fact_key(ef) == claimed_fk
                                        for probe_txt in (f_text, f"x {f_text}")
                                        for ef in _sfa_val.extract_facts(probe_txt)
                                    )
                                except (KeyError, TypeError, ValueError):
                                    extracted_matches = False
                                if not extracted_matches:
                                    tampered_identity_facts.append(f)
                        raw_st_f = f.get("status")
                        st_f = raw_st_f.strip().upper() if isinstance(raw_st_f, str) else ""
                        if st_f == "MISSING_CARRIER":
                            if is_high:
                                if str(f.get("shot_id") or "").strip():
                                    missing_shot_high.append(f)
                                elif sfa_skind in ("fountain", "story_facts") or not has_condense_full:
                                    missing_unplaced_high.append(f)
                        elif st_f == "CARRIED":
                            c_list = f.get("carriers")
                            if (
                                not isinstance(c_list, list)
                                or not c_list
                                or not all(
                                    isinstance(c, dict)
                                    and isinstance(c.get("shot_id"), str) and c["shot_id"].strip()
                                    and isinstance(c.get("field"), str) and c["field"].strip() in cls._VALID_CARRIER_FIELDS
                                    for c in c_list
                                )
                            ):
                                empty_carried_facts.append(f)
                            elif timeline_shot_ids:
                                def _carrier_valid_in_lock(c_item: Dict[str, Any], fact_row: Dict[str, Any]) -> bool:
                                    csid = c_item["shot_id"].strip()
                                    cfld = c_item["field"].strip()
                                    if csid not in timeline_shot_ids:
                                        return False
                                    if cfld == "scene_card_overlay":
                                        if not has_super_log:
                                            return True
                                        if csid not in card_text_map:
                                            return False
                                        if fact_row.get("kind") in valid_all_kinds and isinstance(fact_row.get("text"), str):
                                            try:
                                                return bool(_sfa_val._carries(fact_row, card_text_map[csid]))
                                            except (KeyError, TypeError, ValueError):
                                                return False
                                        return True
                                    if cfld == "readable_insert":
                                        if not ri_enabled or csid not in insert_text_map:
                                            return False
                                        if fact_row.get("kind") in valid_all_kinds and isinstance(fact_row.get("text"), str):
                                            try:
                                                return bool(_sfa_val._carries(fact_row, insert_text_map[csid]))
                                            except (KeyError, TypeError, ValueError):
                                                return False
                                        return True
                                    return True

                                if not all(_carrier_valid_in_lock(c, f) for c in c_list):
                                    ghost_carrier_facts.append(f)
                        elif st_f == "WAIVED":
                            raw_wv = f.get("waiver")
                            if not isinstance(raw_wv, str) or not raw_wv.strip():
                                if is_high:
                                    bad_status_high.append(f)
                        else:
                            if is_high or strict_release:
                                bad_status_high.append(f)
                    if bad_carriers_field_facts:
                        errs.append(f"story_fact_audit facts list has {len(bad_carriers_field_facts)} fact(s) with non-list carriers")
                    if mh is not None and mh != actual_missing_high:
                        errs.append(f"story_fact_audit missing_high ({mh}) disagrees with facts list ({actual_missing_high})")
                    if "missing_total" in sfa_doc and type(sfa_doc.get("missing_total")) is int and sfa_doc["missing_total"] != actual_missing_total:
                        errs.append(f"story_fact_audit missing_total ({sfa_doc['missing_total']}) disagrees with facts list ({actual_missing_total})")
                    if "missing_by_shot" in sfa_doc and isinstance(sfa_doc.get("missing_by_shot"), dict):
                        if actual_missing_total == 0 and sfa_doc["missing_by_shot"] and not strict_release:
                            errs.append("story_fact_audit missing_by_shot non-empty while 0 facts are MISSING_CARRIER")
                    if strict_release:
                        # R8-M01: under strict release the summary counters are required, and must equal the facts list
                        if "facts_total" not in sfa_doc:
                            errs.append("story_fact_audit facts_total is required under strict release")
                        if "missing_total" not in sfa_doc:
                            errs.append("story_fact_audit missing_total is required under strict release")
                        if "missing_by_shot" not in sfa_doc:
                            errs.append("story_fact_audit missing_by_shot is required under strict release")
                        elif isinstance(sfa_doc.get("missing_by_shot"), dict):
                            exp_mbs: Dict[str, List[str]] = {}
                            for f_m in raw_facts:
                                if isinstance(f_m.get("status"), str) and f_m["status"].strip().upper() == "MISSING_CARRIER":
                                    exp_mbs.setdefault(str(f_m.get("shot_id")), []).append(f"{f_m.get('kind')}:{f_m.get('text')}")
                            got_mbs = {
                                str(k): (sorted(v) if isinstance(v, list) and all(isinstance(x, str) for x in v) else "__bad__")
                                for k, v in sfa_doc["missing_by_shot"].items()
                            }
                            if got_mbs != {k: sorted(v) for k, v in exp_mbs.items()}:
                                errs.append("story_fact_audit missing_by_shot disagrees with the MISSING_CARRIER facts")
                    if tampered_identity_facts:
                        errs.append(f"story_fact_audit facts list has {len(tampered_identity_facts)} fact(s) with invalid or mismatched text/stem identity")
                    if missing_shot_high:
                        errs.append(f"story_fact_audit facts list has {len(missing_shot_high)} missing HIGH shot fact(s)")
                    if missing_unplaced_high:
                        errs.append(f"story_fact_audit facts list has {len(missing_unplaced_high)} missing unplaced HIGH source fact(s)")
                    if empty_carried_facts:
                        errs.append(f"story_fact_audit facts list has {len(empty_carried_facts)} CARRIED fact(s) without valid carriers")
                    if ghost_carrier_facts:
                        errs.append(f"story_fact_audit facts list has {len(ghost_carrier_facts)} CARRIED fact(s) referencing shots or cards/inserts absent from locked master_lock")
                    if bad_status_high:
                        errs.append(f"story_fact_audit facts list has {len(bad_status_high)} fact(s) with invalid or unwaived status")
                    if min_source_high_count > 0 and high_count_in_doc < min_source_high_count:
                        errs.append(
                            f"story_fact_audit facts list has {high_count_in_doc} HIGH fact(s), fewer than {min_source_high_count} required by current story source"
                        )
        elif strict_release and (has_cur_src or min_source_high_count > 0):
            errs.append("story_fact_audit missing required facts list for project with story source")
        if "plan_only" in sfa_doc:
            if type(sfa_doc["plan_only"]) is not bool or sfa_doc["plan_only"] is not False:
                errs.append(f"story_fact_audit plan_only must be boolean false (got {sfa_doc['plan_only']!r})")
        if (
            str(sfa_doc.get("scope") or "").strip().lower() == "plan"
            or (sfa_doc.get("advisory") is True and "gate_ok" not in sfa_doc and "master_sha256" not in sfa_doc)
        ):
            errs.append("story_fact_audit is a plan-only report, not a master gate report")
        if "gate_ok" in sfa_doc:
            if sfa_doc.get("gate_ok") is not True:
                errs.append(f"story_fact_audit master gate_ok={sfa_doc.get('gate_ok')!r}")
        elif strict_release:
            errs.append("story_fact_audit missing master gate_ok=true")
        if "unreadable" in sfa_doc:
            unr = sfa_doc.get("unreadable")
            if not isinstance(unr, list):
                errs.append("story_fact_audit unreadable field must be a list")
            elif unr:
                errs.append(f"story_fact_audit has {len(unr)} unreadable card/insert HIGH fact(s)")
        if "unreadable_high" in sfa_doc:
            uh = sfa_doc.get("unreadable_high")
            if type(uh) is not int or uh != 0:
                errs.append(f"story_fact_audit unreadable_high={uh!r}")
        if "gate_errors" in sfa_doc:
            ge = sfa_doc.get("gate_errors")
            if not isinstance(ge, dict) or ge:
                errs.append(f"story_fact_audit gate_errors present ({ge!r})")
        for ek in ("srt_error", "lock_error", "audit_error", "asr_error", "timeline_error"):
            if sfa_doc.get(ek):
                errs.append(f"story_fact_audit {ek}: {sfa_doc.get(ek)}")
        if "asr_unverified_shots" in sfa_doc:
            unv_asr = sfa_doc.get("asr_unverified_shots")
            if not isinstance(unv_asr, list):
                errs.append("story_fact_audit asr_unverified_shots must be a list")
            elif unv_asr:
                errs.append(f"story_fact_audit has {len(unv_asr)} unverified ASR shot(s)")
        if vs in ("FAIL", "PARTIAL") or (strict_release and vs != "PASS"):
            errs.append(f"story_fact_audit verification_status={vs or 'UNKNOWN'}")

        exp_sha = str(master_sha256 or "").strip().lower()
        exp_sha_ok = len(exp_sha) == 64 and all(ch in "0123456789abcdef" for ch in exp_sha)
        exp_lock_sha = str(master_lock_sha256 or "").strip().lower()
        exp_lock_sha_ok = len(exp_lock_sha) == 64 and all(ch in "0123456789abcdef" for ch in exp_lock_sha)
        exp_src_sha = str(current_source_sha256 or "").strip().lower()
        exp_src_sha_ok = len(exp_src_sha) == 64 and all(ch in "0123456789abcdef" for ch in exp_src_sha)
        exp_mp4 = str(master_mp4_name or "").strip()
        check_binding = strict_release or ("master_sha256" in sfa_doc) or ("master_mp4" in sfa_doc)
        if check_binding:
            sfa_msha = sfa_doc.get("master_sha256")
            sfa_msha_ok = (
                isinstance(sfa_msha, str)
                and len(sfa_msha) == 64
                and sfa_msha == sfa_msha.lower()
                and all(ch in "0123456789abcdef" for ch in sfa_msha)
            )
            if not sfa_msha_ok or (exp_sha_ok and sfa_msha != exp_sha):
                errs.append("story_fact_audit master_sha256 missing or mismatched vs locked master")
            sfa_mp4 = sfa_doc.get("master_mp4")
            if not isinstance(sfa_mp4, str) or not sfa_mp4.strip() or (exp_mp4 and sfa_mp4.strip() != exp_mp4):
                errs.append(f"story_fact_audit master_mp4 missing or mismatched (got {sfa_mp4!r}, expected {exp_mp4!r})")
        if exp_lock_sha_ok and (strict_release or "master_lock_sha256" in sfa_doc):
            sfa_lsha = sfa_doc.get("master_lock_sha256")
            sfa_lsha_ok = (
                isinstance(sfa_lsha, str)
                and len(sfa_lsha) == 64
                and sfa_lsha == sfa_lsha.lower()
                and all(ch in "0123456789abcdef" for ch in sfa_lsha)
            )
            if not sfa_lsha_ok or sfa_lsha != exp_lock_sha:
                errs.append("story_fact_audit master_lock_sha256 missing or stale vs master_lock.json")
        if exp_src_sha_ok and (strict_release or "source_sha256" in sfa_doc):
            sfa_ssha = sfa_doc.get("source_sha256")
            sfa_ssha_ok = (
                isinstance(sfa_ssha, str)
                and len(sfa_ssha) == 64
                and sfa_ssha == sfa_ssha.lower()
                and all(ch in "0123456789abcdef" for ch in sfa_ssha)
            )
            if not sfa_ssha_ok or sfa_ssha != exp_src_sha:
                errs.append("story_fact_audit source_sha256 missing or stale vs current story source")
        elif strict_release and sfa_doc.get("source_sha256"):
            errs.append("story_fact_audit references source_sha256 but current story source is missing")
        if (
            project_dir is not None
            and master_mp4 is not None
            and Path(master_mp4).is_file()
            and has_cur_src
            and isinstance(master_lock, dict)
            and (strict_release or "facts" in sfa_doc)
        ):
            errs.extend(cls._live_recompute_story_fact_errors(Path(project_dir), bible, Path(master_mp4), master_lock, sfa_doc))
        return (len(errs) == 0), errs

    @classmethod
    def validate_delivery_attestation(
        cls,
        project_dir: Path,
        master_mp4: Path,
        master_lock: Dict[str, Any],
        *,
        bible: Optional[Dict[str, Any]] = None,
        strict_release: bool = False,
    ) -> Dict[str, Any]:
        """Validate G18 release attestation bound to locked `master_sha256` while strictly separating
        `deliver` != `upload` != `owner_acceptance`."""
        pdir = Path(project_dir)
        m_sha = str((master_lock or {}).get("sha256") or "").strip().lower()
        errors: List[str] = []
        warnings: List[str] = []

        # 1. Load rights ledger (rights_ledger.json -> delivery_attestation.rights_ledger -> bible.rights_ledger)
        att_path = pdir / cls.DELIVERY_ATTESTATION_NAME
        att_sha = cls._file_sha256_safe(att_path) if att_path.is_file() else None
        att_doc: Optional[Dict[str, Any]] = None
        if att_path.is_file():
            try:
                raw_att = json.loads(att_path.read_text(encoding="utf-8-sig"))
                if not isinstance(raw_att, dict):
                    errors.append(f"{cls.DELIVERY_ATTESTATION_NAME} must be a JSON object")
                else:
                    att_doc = raw_att
            except (OSError, ValueError):
                errors.append(f"{cls.DELIVERY_ATTESTATION_NAME} is unreadable JSON")

        rights_path = pdir / cls.RIGHTS_LEDGER_NAME
        rights_sha = cls._file_sha256_safe(rights_path) if rights_path.is_file() else None
        rights_doc: Any = None
        rights_present = False
        if rights_path.is_file():
            rights_present = True
            try:
                rights_doc = json.loads(rights_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                rights_doc = None
                errors.append(f"{cls.RIGHTS_LEDGER_NAME} is unreadable JSON")
        elif isinstance(att_doc, dict) and "rights_ledger" in att_doc:
            rights_present = True
            rights_doc = att_doc.get("rights_ledger")
        elif isinstance(bible, dict) and "rights_ledger" in bible:
            rights_present = True
            rights_doc = bible.get("rights_ledger")

        rights_res = cls.validate_rights_ledger(rights_doc) if rights_present else {"ok": False, "asset_count": 0, "errors": ["rights_ledger not provided"]}
        if rights_present and not rights_res["ok"]:
            errors.extend(f"rights_ledger: {e}" for e in rights_res["errors"])
        elif not rights_present:
            if strict_release:
                errors.append("rights_ledger missing (required for strict release delivery)")
            else:
                warnings.append("rights_ledger not provided (UNVERIFIED)")

        # 2. AI disclosure metadata
        ai_disc = att_doc.get("ai_disclosure") if isinstance(att_doc, dict) else None
        ai_ok = False
        if ai_disc is not None:
            if not isinstance(ai_disc, dict):
                errors.append("ai_disclosure must be an object")
            else:
                syn = ai_disc.get("synthetic_media")
                lbl = cls._clean_non_placeholder_str(ai_disc.get("disclosure_label"))
                if not isinstance(syn, bool) or not lbl:
                    errors.append("ai_disclosure requires boolean synthetic_media and non-empty string disclosure_label")
                else:
                    ai_ok = True
        elif strict_release:
            errors.append("ai_disclosure missing (required for strict release delivery)")
        else:
            warnings.append("ai_disclosure not provided (UNVERIFIED)")

        # 3. Master lock gates (loudness/stems/story_fact_audit) + creative & poster approval bound to locked master_sha256
        if isinstance(master_lock, dict) and master_lock:
            if master_lock.get("loudness_ok") is False or (strict_release and master_lock.get("loudness_ok") is not True):
                errors.append("master_lock loudness_ok gate not passed")
            if master_lock.get("stem_ok") is False or (strict_release and master_lock.get("stem_ok") is not True):
                errors.append("master_lock stem_ok gate not passed")

        sfa_path = pdir / "MASTER_OUTPUT" / "story_fact_audit.json"
        sfa_sha = cls._file_sha256_safe(sfa_path) if sfa_path.is_file() else None
        ml_file_sha = cls._file_sha256_safe(Path(master_mp4).parent / "master_lock.json") or ""
        cur_src_sha, _, min_src_hi = cls.compute_story_source_info(pdir, bible=bible)
        has_condense = (pdir / "preprod" / "segments_full.json").is_file()
        sfa_verified = False
        if sfa_path.is_file():
            try:
                sfa_doc = json.loads(sfa_path.read_text(encoding="utf-8-sig"))
                sfa_valid, sfa_errs = cls.validate_story_fact_audit_doc(
                    sfa_doc,
                    master_mp4_name=master_mp4.name,
                    master_sha256=m_sha,
                    master_lock_sha256=ml_file_sha,
                    current_source_sha256=cur_src_sha or "",
                    has_condense_full=has_condense,
                    strict_release=strict_release,
                    master_lock=master_lock,
                    min_source_high_count=min_src_hi,
                    project_dir=pdir,
                    bible=bible,
                    master_mp4=master_mp4,
                )
                if not sfa_valid:
                    errors.extend(sfa_errs)
                else:
                    sfa_verified = True
            except (OSError, ValueError, TypeError):
                errors.append("story_fact_audit.json is unreadable JSON")
        elif strict_release:
            errors.append("master story_fact_audit.json missing (required for strict release delivery)")
        else:
            warnings.append("master story_fact_audit.json not provided (UNVERIFIED)")

        disk_m_sha = cls._file_sha256_safe(master_mp4) if Path(master_mp4).is_file() else None
        m_sha_valid = len(m_sha) == 64 and all(ch in "0123456789abcdef" for ch in m_sha)
        if m_sha_valid and disk_m_sha and m_sha != disk_m_sha:
            errors.append("master_lock sha256 does not match master MP4 bytes on disk")
        elif strict_release and not m_sha_valid:
            errors.append("master_lock missing valid 64-hex sha256 (required for strict release delivery)")
        creative = att_doc.get("creative_approval") if isinstance(att_doc, dict) else None
        creative_ok = False
        if creative is not None:
            if not isinstance(creative, dict):
                errors.append("creative_approval must be an object")
            else:
                c_sha = str(creative.get("master_sha256") or "").strip().lower()
                c_by = cls._clean_non_placeholder_str(creative.get("approved_by"))
                if creative.get("approved") is not True or not c_by:
                    errors.append("creative_approval requires approved=true and non-empty non-placeholder string approved_by")
                elif not m_sha_valid or not c_sha or c_sha != m_sha:
                    errors.append(f"creative_approval master_sha256 stale or mismatched (got {c_sha[:12]!r}, locked {m_sha[:12]!r})")
                else:
                    creative_ok = True
        elif strict_release:
            errors.append("creative_approval missing (required for strict release delivery)")
        else:
            warnings.append("creative_approval not provided (UNVERIFIED)")

        poster = att_doc.get("poster_approval") if isinstance(att_doc, dict) else None
        poster_ok = False
        if poster is not None:
            p_by = cls._clean_non_placeholder_str(poster.get("approved_by")) if isinstance(poster, dict) else ""
            if not isinstance(poster, dict) or poster.get("approved") is not True or not p_by:
                errors.append("poster_approval requires approved=true and non-empty non-placeholder string approved_by")
            else:
                p_sha = str(poster.get("master_sha256") or "").strip().lower()
                if not m_sha_valid or not p_sha or p_sha != m_sha:
                    errors.append(f"poster_approval master_sha256 missing or mismatched (got {p_sha[:12]!r}, locked {m_sha[:12]!r})")
                else:
                    poster_ok = True
        elif strict_release:
            errors.append("poster_approval missing (required for strict release delivery)")
        else:
            warnings.append("poster_approval not provided (UNVERIFIED)")

        # 4. Channel subtitles binding & policy (required disposition in strict mode; R3-H07 strict schema + SRT cue validation)
        subs = att_doc.get("subtitles") if isinstance(att_doc, dict) else None
        subs_meta: Dict[str, Any] = {"checked": False}
        subs_ok = False
        if subs is not None:
            if not isinstance(subs, dict):
                errors.append("subtitles spec must be an object")
            else:
                subs_meta["checked"] = True
                raw_burned = subs.get("burned_in_languages")
                burned_valid = isinstance(raw_burned, list) and all(isinstance(x, str) and x.strip() for x in raw_burned)
                if not burned_valid:
                    errors.append("subtitles.burned_in_languages must be a list of strings (use [] when none burned in)")
                forb_raw = subs.get("forbidden_burned_in_languages")
                forb_valid = forb_raw is None or (isinstance(forb_raw, list) and all(isinstance(x, str) for x in forb_raw))
                if not forb_valid:
                    errors.append("subtitles.forbidden_burned_in_languages must be a list of strings")
                    forb_burn: List[str] = []
                else:
                    forb_burn = [x.strip().lower() for x in (forb_raw or []) if x.strip()]
                burned = [x.strip().lower() for x in raw_burned] if burned_valid else []
                overlap_forb = sorted(set(forb_burn) & set(burned))
                if overlap_forb:
                    errors.append(f"subtitles policy violation: forbidden burned-in language(s) {overlap_forb}")
                raw_srt = subs.get("srt_path")
                raw_nsr = subs.get("no_subtitles_reason")
                srt_rel = ""
                if raw_srt is not None:
                    if not isinstance(raw_srt, str) or not raw_srt.strip():
                        errors.append("subtitles.srt_path must be a non-empty string path")
                    else:
                        srt_rel = raw_srt.strip()
                no_sub_reason = ""
                if raw_nsr is not None:
                    if (
                        not isinstance(raw_nsr, str)
                        or len(raw_nsr.strip()) < 5
                        or raw_nsr.strip().lower() in ("true", "false", "none", "null", "n/a", "na")
                    ):
                        errors.append("subtitles.no_subtitles_reason must be a descriptive string (>=5 chars)")
                    else:
                        no_sub_reason = raw_nsr.strip()
                if srt_rel:
                    srt_p = Path(srt_rel) if Path(srt_rel).is_absolute() else (pdir / srt_rel)
                    srt_is_master = False
                    try:
                        srt_is_master = os.path.normcase(str(srt_p.resolve())) == os.path.normcase(str(Path(master_mp4).resolve()))
                    except OSError:
                        srt_is_master = False
                    srt_sha = cls._file_sha256_safe(srt_p) if (srt_p.is_file() and srt_p.stat().st_size > 0) else None
                    raw_srt_sha = subs.get("srt_sha256")
                    exp_srt_sha_ok = (
                        isinstance(raw_srt_sha, str)
                        and len(raw_srt_sha) == 64
                        and raw_srt_sha == raw_srt_sha.lower()
                        and all(ch in "0123456789abcdef" for ch in raw_srt_sha)
                    )
                    if srt_p.suffix.lower() not in (".srt", ".vtt"):
                        errors.append(f"subtitles srt_path must be an .srt or .vtt subtitle file ({srt_p.name})")
                    elif srt_is_master:
                        errors.append("subtitles srt_path cannot alias the master MP4 file")
                    elif not srt_sha:
                        errors.append(f"subtitles srt_path missing, empty, or unreadable ({srt_rel})")
                    elif not exp_srt_sha_ok or raw_srt_sha != srt_sha:
                        errors.append("subtitles srt_sha256 missing or mismatch vs file on disk")
                    else:
                        try:
                            srt_txt = srt_p.read_text(encoding="utf-8")   # R9-M03: the validator owns the single optional BOM
                        except (OSError, UnicodeDecodeError):
                            srt_txt = ""
                        if not cls._has_valid_subtitle_cue(srt_txt, ext=srt_p.suffix.lower()):
                            errors.append(f"subtitles srt_path is not a valid SRT/VTT cue file ({srt_p.name})")
                        else:
                            subs_meta["srt_sha256"] = srt_sha
                            subs_ok = not overlap_forb and burned_valid and forb_valid
                elif no_sub_reason:
                    subs_meta["no_subtitles_reason"] = no_sub_reason
                    subs_ok = not overlap_forb and burned_valid and forb_valid
                elif strict_release and raw_srt is None and raw_nsr is None:
                    errors.append("subtitles must specify srt_path+srt_sha256 or explicit no_subtitles_reason")
        elif strict_release:
            errors.append("subtitles declaration missing (required for strict release delivery)")
        else:
            warnings.append("subtitles declaration not provided (UNVERIFIED)")

        # 5. Vertical 9:16 safe-zone validation
        vsz_in = att_doc.get("vertical_safe_zone") if isinstance(att_doc, dict) else None
        vsz_res = cls.validate_vertical_safe_zone(vsz_in)
        if not vsz_res["ok"]:
            errors.extend(f"vertical_safe_zone: {e}" for e in vsz_res["errors"])
        elif not vsz_res["checked"]:
            if strict_release:
                errors.append("vertical_safe_zone missing (required for strict release delivery)")
            else:
                warnings.append("vertical_safe_zone not provided (UNVERIFIED)")

        # 6. Enforce strict separation: deliver NEVER auto-marks upload or publish acceptance!
        if isinstance(att_doc, dict):
            if str(att_doc.get("upload_status") or "").strip().upper() == "UPLOADED":
                errors.append("deliver cannot mark upload_status=UPLOADED (deliver and upload are separate actions)")
            if str(att_doc.get("publish_acceptance_status") or "").strip().upper() in ("APPROVED", "ACCEPTED", "PUBLISHED"):
                errors.append("deliver cannot auto-approve publish_acceptance_status (Owner acceptance is separate)")

        release_ready = (
            len(errors) == 0
            and rights_res["ok"]
            and ai_ok
            and creative_ok
            and poster_ok
            and subs_ok
            and sfa_verified
            and vsz_res["ok"]
            and vsz_res["checked"]
        )
        return {
            "ok": len(errors) == 0,
            "strict_release": bool(strict_release),
            "release_ready": release_ready,
            "master_mp4": master_mp4.name,
            "master_sha256": m_sha,
            "rights_ledger": rights_res,
            "ai_disclosure_verified": ai_ok,
            "creative_approval_verified": creative_ok,
            "poster_approval_verified": poster_ok,
            "subtitles_verified": subs_ok,
            "story_fact_audit_verified": sfa_verified,
            "subtitles": subs_meta,
            "vertical_safe_zone": vsz_res,
            "evidence_hashes": {
                k: v for k, v in (
                    ("rights_ledger_sha256", rights_sha),
                    ("delivery_attestation_sha256", att_sha),
                    ("story_fact_audit_sha256", sfa_sha),
                ) if v
            },
            "delivery_status": "DELIVERED" if len(errors) == 0 else "REFUSED",
            "upload_status": "NOT_UPLOADED",
            "publish_acceptance_status": "PENDING_OWNER_ACCEPTANCE",
            "errors": errors,
            "warnings": warnings,
        }

    @classmethod
    def write_delivery_manifest(
        cls,
        kit_dir: Path,
        kit: Dict[str, Any],
        attestation: Dict[str, Any],
    ) -> Path:
        """Write `DELIVERY_KIT/delivery_manifest.json` binding kit artifacts + SHA-256 digests, live evidence hashes,
        rights, AI disclosure, safe-zone, and non-conflatable 3-state release statuses to `master_sha256` (G18)."""
        kdir = Path(kit_dir)
        kdir.mkdir(parents=True, exist_ok=True)
        out_p = kdir / cls.DELIVERY_MANIFEST_NAME
        artifacts = {
            "trailer_mp4": kit.get("trailer_mp4"),
            "shorts_mp4": kit.get("shorts_mp4"),
            "poster_png": kit.get("poster_png"),
            "audio_source": kit.get("audio_source"),
        }
        artifacts_sha256: Dict[str, str] = {}
        for ak in ("trailer_mp4", "shorts_mp4", "poster_png"):
            aval = artifacts.get(ak)
            if isinstance(aval, str) and aval.strip():
                ap = Path(aval)
                if ap.is_file() and ap.stat().st_size > 0:
                    asha = cls._file_sha256_safe(ap)
                    if asha:
                        artifacts_sha256[ak] = asha
        manifest = {
            "schema_version": 1,
            "master_mp4": attestation.get("master_mp4"),
            "master_sha256": attestation.get("master_sha256"),
            "delivery_status": "DELIVERED",
            "upload_status": "NOT_UPLOADED",
            "publish_acceptance_status": "PENDING_OWNER_ACCEPTANCE",
            "release_ready": bool(attestation.get("release_ready")),
            "artifacts": artifacts,
            "artifacts_sha256": artifacts_sha256,
            "evidence_hashes": dict(attestation.get("evidence_hashes") or {}),
            "attestation": {
                "rights_ok": bool((attestation.get("rights_ledger") or {}).get("ok")),
                "rights_asset_count": int((attestation.get("rights_ledger") or {}).get("asset_count") or 0),
                "ai_disclosure_verified": bool(attestation.get("ai_disclosure_verified")),
                "creative_approval_verified": bool(attestation.get("creative_approval_verified")),
                "poster_approval_verified": bool(attestation.get("poster_approval_verified")),
                "subtitles_verified": bool(attestation.get("subtitles_verified")),
                "story_fact_audit_verified": bool(attestation.get("story_fact_audit_verified")),
                "vertical_safe_zone_checked": bool((attestation.get("vertical_safe_zone") or {}).get("checked")),
                "vertical_safe_zone_ok": bool(
                    (attestation.get("vertical_safe_zone") or {}).get("ok")
                    and (attestation.get("vertical_safe_zone") or {}).get("checked")
                ),
                "subtitles": attestation.get("subtitles") or {},
                "warnings": list(attestation.get("warnings") or []),
            },
        }
        out_p.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out_p

    @classmethod
    def validate_delivery_manifest_live(
        cls,
        project_dir: Path,
        master_lock: Optional[Dict[str, Any]],
        *,
        bible: Optional[Dict[str, Any]] = None,
        master_verified: bool = True,
        edl_ok: bool = True,
        edl_present: bool = True,
        qc_ok: bool = True,
        qc_status: Optional[str] = None,
        edl_status: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Shared live validator for `effective_profile` (G18 / H05 / R3-06 / R3-H05 / R3-H07 / R4-H05 / R5-H03):
        never trusts persisted approval booleans alone; re-validates QC, EDL presence/freshness, rights/attestation/
        master/story-fact gates, evidence hashes, and 3 distinct non-master kit artifacts."""
        pdir = Path(project_dir)
        deliv_path = pdir / "MASTER_OUTPUT" / "DELIVERY_KIT" / cls.DELIVERY_MANIFEST_NAME
        if not deliv_path.is_file():
            return {"status": "NOT_RUN", "detail": "no DELIVERY_KIT/delivery_manifest.json"}
        try:
            deliv_doc = json.loads(deliv_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {"status": "FAIL", "detail": "delivery_manifest.json unreadable JSON"}
        if not isinstance(deliv_doc, dict) or not deliv_doc:
            return {"status": "FAIL", "detail": "delivery_manifest.json empty or invalid"}
        if not master_verified or not isinstance(master_lock, dict) or not master_lock:
            return {"status": "FAIL", "detail": "delivery_manifest.json master unverified"}
        q_st = str(qc_status or ("PASS" if qc_ok else "FAIL")).strip().upper()
        e_st = str(edl_status or (("PASS" if edl_present else "NOT_RUN") if edl_ok else "FAIL")).strip().upper()
        if not qc_ok or q_st == "FAIL":
            return {"status": "FAIL", "detail": "delivery_manifest.json blocked by failed qc_audit"}
        if not edl_ok or e_st in ("FAIL", "STALE"):
            return {"status": "FAIL", "detail": "delivery_manifest.json blocked by failed or stale edl_lock"}
        if deliv_doc.get("release_ready") is True:
            if q_st != "PASS":
                return {"status": "FAIL", "detail": f"delivery_manifest.json release_ready=true requires qc_audit=PASS (got {q_st})"}
            if e_st != "PASS" or not edl_present:
                return {"status": "FAIL", "detail": f"delivery_manifest.json release_ready=true requires verified edl_lock=PASS (got {e_st})"}
        d_sha = str(deliv_doc.get("master_sha256") or "").strip().lower()
        l_sha = str(master_lock.get("sha256") or "").strip().lower()
        if not d_sha or not l_sha or d_sha != l_sha:
            return {"status": "FAIL", "detail": "delivery_manifest.json master_sha256 stale vs master_lock.json"}
        if str(deliv_doc.get("upload_status") or "").upper() != "NOT_UPLOADED":
            return {"status": "FAIL", "detail": "delivery_manifest.json conflates deliver with upload"}
        if str(deliv_doc.get("publish_acceptance_status") or "").upper() != "PENDING_OWNER_ACCEPTANCE":
            return {"status": "FAIL", "detail": "delivery_manifest.json conflates deliver with Owner acceptance"}
        if str(deliv_doc.get("delivery_status") or "").upper() != "DELIVERED":
            return {"status": "FAIL", "detail": f"delivery_manifest.json delivery_status={deliv_doc.get('delivery_status')!r}"}

        # Verify ALL 3 required delivery kit artifacts exist as DISTINCT non-master files with matching extensions & digests (R2-H05 / R3-H07)
        m_mp4 = pdir / "MASTER_OUTPUT" / str(master_lock.get("master_mp4") or "")
        norm_master = os.path.normcase(str(m_mp4.resolve())) if m_mp4.name else ""
        arts = deliv_doc.get("artifacts")
        arts_sha = deliv_doc.get("artifacts_sha256")
        if not isinstance(arts, dict) or not isinstance(arts_sha, dict):
            return {"status": "FAIL", "detail": "delivery_manifest.json missing artifacts or artifacts_sha256 object"}
        expected_exts = {
            "trailer_mp4": (".mp4",),
            "shorts_mp4": (".mp4",),
            "poster_png": (".png", ".jpg", ".jpeg"),
        }
        seen_resolved: Dict[str, str] = {}
        seen_shas: Dict[str, str] = {}
        for ak in cls.REQUIRED_KIT_ARTIFACTS:
            aval = arts.get(ak)
            if not isinstance(aval, str) or not aval.strip():
                return {"status": "FAIL", "detail": f"delivery_manifest.json missing required kit artifact ({ak})"}
            ap = Path(aval)
            if ap.suffix.lower() not in expected_exts[ak]:
                return {"status": "FAIL", "detail": f"delivered artifact has invalid extension ({ak}: {ap.name})"}
            if not ap.is_file() or ap.stat().st_size <= 0:
                return {"status": "FAIL", "detail": f"delivered artifact missing or empty ({ak}: {ap.name})"}
            norm_res = os.path.normcase(str(ap.resolve()))
            if norm_master and norm_res == norm_master:
                return {"status": "FAIL", "detail": f"delivered artifact {ak} aliases the locked master MP4"}
            if norm_res in seen_resolved:
                return {"status": "FAIL", "detail": f"delivered artifact {ak} aliases {seen_resolved[norm_res]}"}
            seen_resolved[norm_res] = ak
            exp_asha = arts_sha.get(ak)
            exp_asha_ok = (
                isinstance(exp_asha, str)
                and len(exp_asha) == 64
                and exp_asha == exp_asha.lower()
                and all(ch in "0123456789abcdef" for ch in exp_asha)
            )
            cur_asha = cls._file_sha256_safe(ap)
            if not exp_asha_ok or not cur_asha or cur_asha != exp_asha:
                return {"status": "FAIL", "detail": f"delivered artifact sha256 missing or mismatched ({ak})"}
            if cur_asha == l_sha:
                return {"status": "FAIL", "detail": f"delivered artifact {ak} has identical bytes to master MP4"}
            if cur_asha in seen_shas:
                return {"status": "FAIL", "detail": f"delivered artifact {ak} has identical bytes to {seen_shas[cur_asha]}"}
            seen_shas[cur_asha] = ak
        extra_sha_keys = [k for k in arts_sha.keys() if k not in cls.REQUIRED_KIT_ARTIFACTS]
        if extra_sha_keys:
            return {"status": "FAIL", "detail": f"delivery_manifest.json unexpected artifacts_sha256 keys ({extra_sha_keys})"}

        # Re-run live attestation & master-gate validation against current files on disk
        want_strict = bool(deliv_doc.get("release_ready"))
        live_att = cls.validate_delivery_attestation(
            pdir, m_mp4, master_lock, bible=bible, strict_release=want_strict,
        )
        if not live_att["ok"]:
            return {"status": "FAIL", "detail": f"live release validation failed: {'; '.join(live_att['errors'][:3])}"}

        # Verify persisted evidence hashes match current on-disk files
        rec_ev = deliv_doc.get("evidence_hashes") if isinstance(deliv_doc.get("evidence_hashes"), dict) else {}
        cur_ev = live_att.get("evidence_hashes") or {}
        if rec_ev != cur_ev:
            return {"status": "FAIL", "detail": "release evidence files changed since delivery_manifest.json was written"}

        if deliv_doc.get("release_ready") is True and live_att.get("release_ready") is True:
            return {"status": "PASS", "detail": "DELIVERED (PENDING_OWNER_ACCEPTANCE)"}
        return {"status": "PARTIAL", "detail": "delivered locally with unverified rights/disclosure/creative attestation"}
