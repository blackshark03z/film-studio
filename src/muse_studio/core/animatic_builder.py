"""
Animatic Previs Builder (Pre-Production Storyboard Timeline & Creative Edit Gate)
Builds a lightweight 1280x720 @ 12fps MP4 animatic + sidecar SRT + `animatic_report.json` from `shots_manifest.json`:
- Uses existing `first_frame_path` (`approved_still`) or synthesizes a clean PIL storyboard slate (`placeholder_slate`).
- Renders a Director HUD top bar purely via Pillow (`shot_id | chapter_id | view | framing | speaker | dur`).
- Default legacy mode (`scratch_audio=False`): soft 48kHz stereo cue click/beep + silence (100% backward-compatible).
- Creative Animatic mode (`scratch_audio=True`, auto-enabled when `world_rules.model_first_contracts_v1` or
  `world_rules.scratch_audio_animatic_v1` is `true`):
  * Synthesizes timed per-character scratch dialogue locally ($0 cost via Windows SAPI5 batch TTS with deterministic
    per-character voice/pitch differentiation, falling back to harmonic syllable-cadence speech envelope on non-Windows).
  * Mixes essential procedural sound cues (rain/room-tone/train/door cues), J/L-cut dialogue overlaps, per-cut sound
    bridges, and true-zero `silence_pocket_s` drops across the full timeline.
  * Emits `animatic_report.json` enforcing an honest verdict tier:
      - `CREATIVE_ANIMATIC_ELIGIBLE`: 0 placeholder slates + timed scratch dialogue + 0 clipped spoken lines.
      - `PLACEHOLDER_TIMING_ONLY`: any synthetic text slate or click-only track present (ordering/duration check only).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import wave
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _animatic_tmp_root() -> Optional[str]:
    for cand in (os.environ.get("FILMSTUDIO_TMP"), r"D:\film-work\_tmp"):
        if cand:
            p = Path(cand)
            if p.drive and Path(p.anchor).exists():
                try:
                    p.mkdir(parents=True, exist_ok=True)
                    return str(p)
                except OSError:
                    pass
    return None


def _female_hint(char_obj: Mapping[str, Any]) -> bool:
    probe = " ".join([
        str(char_obj.get("gender") or ""),
        str(char_obj.get("look_verbatim") or ""),
        str(char_obj.get("voice_profile") or ""),
        str(char_obj.get("description") or ""),
    ]).lower()
    if any(w in probe for w in ("woman", "female", "she ", "her ", "mother", "daughter", "sister", "actress", "soprano", "alto")):
        return True
    return False


def _pitch_ratio_for_char(cid: str, char_obj: Mapping[str, Any]) -> float:
    """Deterministic subtle pitch-shift ratio (0.88..1.10) giving distinct character vocal separation."""
    probe = f"{char_obj.get('look_verbatim') or ''} {char_obj.get('voice_profile') or ''}".lower()
    if any(k in probe for k in ("64-year-old", "65-year-old", "70-year-old", "78-year-old", "elder", "retired", "baritone", "deep", "gravel")):
        return 0.90
    h = int(hashlib.sha256(cid.encode("utf-8")).hexdigest()[:4], 16)
    offsets = (-0.05, -0.02, 0.02, 0.05, 0.08)
    return 1.0 + offsets[h % len(offsets)]


def _resample_linear_mono(arr: np.ndarray, src_sr: int, dst_sr: int, pitch_ratio: float = 1.0) -> np.ndarray:
    """Fast linear resampler + subtle pitch shift keeping duration stable enough for scratch previs."""
    if len(arr) == 0:
        return np.zeros(0, dtype=np.float32)
    eff_ratio = (float(dst_sr) / max(1.0, float(src_sr))) / max(0.82, min(1.18, float(pitch_ratio)))
    out_len = max(1, int(round(len(arr) * eff_ratio)))
    x_old = np.linspace(0.0, 1.0, num=len(arr), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


class AnimaticBuilder:
    """Renders pre-production storyboard animatics before full AI video generation."""

    FRAME_W = 1280
    FRAME_H = 720
    SAMPLE_RATE = 48000

    @staticmethod
    @lru_cache(maxsize=16)
    def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        candidates = ["arialbd.ttf", "segoeuib.ttf", "consolab.ttf"] if bold else ["arial.ttf", "segoeui.ttf", "consola.ttf"]
        for name in candidates:
            try:
                return ImageFont.truetype(name, size)
            except Exception:
                continue
        return ImageFont.load_default()

    @staticmethod
    def _format_srt_timestamp(seconds: float) -> str:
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
    def _effective_vo_text(shot: Mapping[str, Any]) -> str:
        """Return spoken VO text only when the shot actually owns voiceover (M02: SILENT_ACTION checked FIRST)."""
        am = str(shot.get("audio_mode") or "").strip().upper()
        if am == "SILENT_ACTION":
            return ""
        vo = str(shot.get("voiceover_text") or "").strip()
        if vo:
            return vo
        return str(shot.get("narration") or "").strip()

    @classmethod
    def _synthesize_storyboard_slate(
        cls,
        shot: Dict[str, Any],
        loc_fallback: str = "UNKNOWN LOCATION",
    ) -> Image.Image:
        img = Image.new("RGB", (cls.FRAME_W, cls.FRAME_H), (22, 28, 40))
        draw = ImageDraw.Draw(img)

        grid_color = (40, 50, 68)
        for gx in (cls.FRAME_W // 3, (cls.FRAME_W * 2) // 3):
            draw.line([(gx, 52), (gx, cls.FRAME_H - 28)], fill=grid_color, width=1)
        for gy in (cls.FRAME_H // 3, (cls.FRAME_H * 2) // 3):
            draw.line([(60, gy), (cls.FRAME_W - 60, gy)], fill=grid_color, width=1)
        draw.rectangle([60, 66, cls.FRAME_W - 60, cls.FRAME_H - 36], outline=(68, 86, 115), width=2)

        font_title = cls._load_font(30, bold=True)
        font_meta = cls._load_font(21, bold=False)
        font_body = cls._load_font(22, bold=False)

        shot_id = str(shot.get("shot_id") or "SHOT")
        loc_name = str(shot.get("location_name") or shot.get("location") or loc_fallback)
        framing = str(shot.get("framing") or "Medium Shot")
        gaze = str(shot.get("gaze") or "looking screen-right")
        action = str(shot.get("action_summary") or "")

        draw.text((96, 104), f"STORYBOARD SLATE [PLACEHOLDER]  //  {shot_id}", fill=(238, 244, 252), font=font_title)
        draw.text((96, 156), f"LOCATION: {loc_name}", fill=(148, 197, 255), font=font_meta)
        draw.text((96, 192), f"FRAMING:  {framing}    |    AXIS GAZE: {gaze}", fill=(185, 205, 228), font=font_meta)

        y_cursor = 256
        draw.text((96, y_cursor), "ACTION:", fill=(234, 179, 8), font=font_meta)
        y_cursor += 34
        for line in textwrap.wrap(action, width=68)[:5]:
            draw.text((96, y_cursor), line, fill=(226, 232, 240), font=font_body)
            y_cursor += 32

        dlg = (shot.get("dialogue") or cls._effective_vo_text(shot)).strip()
        if dlg:
            y_cursor += 18
            speaker = shot.get("speaker") or "VO"
            draw.text((96, y_cursor), f"{speaker.upper()}:", fill=(125, 211, 252), font=font_meta)
            y_cursor += 30
            for line in textwrap.wrap(f'"{dlg}"', width=68)[:4]:
                draw.text((96, y_cursor), line, fill=(203, 213, 225), font=font_body)
                y_cursor += 30

        return img

    @classmethod
    def _render_frame_with_hud(
        cls,
        shot: Dict[str, Any],
        project_dir: Path,
        dur_s: float,
        loc_map: Dict[str, str],
    ) -> Tuple[Image.Image, bool]:
        """Return `(rendered_image, used_real_board)`."""
        ff_raw = shot.get("first_frame_path")
        base_img: Optional[Image.Image] = None
        used_real_board = False
        if ff_raw:
            cand = Path(ff_raw)
            if not cand.is_absolute():
                cand = project_dir / ff_raw
            if cand.exists() and cand.is_file():
                try:
                    with Image.open(cand) as im:
                        base_img = im.convert("RGB").resize(
                            (cls.FRAME_W, cls.FRAME_H), Image.Resampling.LANCZOS
                        )
                        used_real_board = True
                except Exception:
                    base_img = None

        if base_img is None:
            loc_id = str(shot.get("location") or "")
            base_img = cls._synthesize_storyboard_slate(
                shot, loc_fallback=loc_map.get(loc_id, loc_id or "SET")
            )

        draw = ImageDraw.Draw(base_img)
        hud_h = 46
        draw.rectangle([0, 0, cls.FRAME_W, hud_h], fill=(14, 18, 26))
        draw.line([(0, hud_h), (cls.FRAME_W, hud_h)], fill=(59, 130, 246), width=2)

        shot_id = str(shot.get("shot_id") or "SHOT")
        chapter_id = str(shot.get("chapter_id") or "CH01")
        framing = str(shot.get("framing") or "MCU")
        vo_txt = cls._effective_vo_text(shot)
        speaker = str(shot.get("speaker") or ("VO" if vo_txt else "SILENT"))
        hud_line = f"{shot_id} | {chapter_id} | {framing} | {speaker} | {dur_s:.1f}s"
        if shot.get("view_id"):
            hud_line += f" | {shot['view_id']}"
        if shot.get("ots_shoulder_cid"):
            hud_line += " | OTS"
        if str(shot.get("dialogue_lip_mode") or "").lower() in ("off_lip", "elevated_spatial_geography", "ots_listener_reaction"):
            hud_line += " | OFF-LIP"
        if float(shot.get("silence_pocket_s") or 0.0) > 0:
            hud_line += " | SILENCE-POCKET"
        if not used_real_board:
            hud_line += " | SLATE"

        font_hud = cls._load_font(18, bold=True)
        draw.text((18, 12), hud_line, fill=(241, 245, 249), font=font_hud)
        return base_img, used_real_board

    @classmethod
    def _write_click_plus_silence_wav(cls, wav_path: Path, duration_s: float) -> Path:
        total_samples = max(int(round(duration_s * cls.SAMPLE_RATE)), 2400)
        samples = np.zeros(total_samples, dtype=np.float32)

        beep_len = min(int(0.04 * cls.SAMPLE_RATE), total_samples)
        if beep_len > 0:
            t = np.arange(beep_len, dtype=np.float32) / cls.SAMPLE_RATE
            envelope = np.hanning(beep_len).astype(np.float32)
            samples[:beep_len] = 0.12 * np.sin(2.0 * np.pi * 880.0 * t) * envelope

        return cls._write_stereo_wav(wav_path, samples)

    @classmethod
    def _write_stereo_wav(cls, wav_path: Path, mono_or_stereo: np.ndarray) -> Path:
        if mono_or_stereo.ndim == 1:
            pcm_mono = np.clip(mono_or_stereo * 32767.0, -32768, 32767).astype(np.int16)
            pcm_stereo = np.column_stack((pcm_mono, pcm_mono)).ravel()
        else:
            pcm_stereo = np.clip(mono_or_stereo * 32767.0, -32768, 32767).astype(np.int16).ravel()
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(cls.SAMPLE_RATE)
            wf.writeframes(pcm_stereo.tobytes())
        return wav_path

    @classmethod
    def _fallback_syllable_speech(cls, text: str, f0_hz: float = 135.0) -> np.ndarray:
        """Deterministic syllable-cadence vocal formant synth fallback when OS TTS is unavailable."""
        words = [w for w in text.strip().split() if w]
        if not words:
            return np.zeros(0, dtype=np.float32)
        chunks: List[np.ndarray] = []
        sr = cls.SAMPLE_RATE
        for w in words:
            syl_s = max(0.16, min(0.52, 0.11 + 0.038 * len(w)))
            n = int(round(syl_s * sr))
            t = np.arange(n, dtype=np.float32) / sr
            env = np.maximum(0.0, np.sin(np.pi * np.linspace(0.0, 1.0, n, dtype=np.float32))) ** 0.65
            sig = (
                0.55 * np.sin(2.0 * np.pi * f0_hz * t)
                + 0.28 * np.sin(2.0 * np.pi * (2.0 * f0_hz) * t)
                + 0.14 * np.sin(2.0 * np.pi * (3.0 * f0_hz) * t)
            ) * env * 0.22
            gap = np.zeros(int(0.045 * sr), dtype=np.float32)
            chunks.extend([sig.astype(np.float32), gap])
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)

    @classmethod
    def _synthesize_scratch_dialogue_batch(
        cls,
        shots: Sequence[Mapping[str, Any]],
        bible: Mapping[str, Any],
        tmp_dir: Path,
    ) -> Tuple[Dict[int, np.ndarray], str]:
        """Synthesize per-shot scratch dialogue mono float32 @ 48kHz with distinct character voices."""
        char_map: Dict[str, Mapping[str, Any]] = {
            str(c.get("id")): c for c in (bible.get("characters") or []) if isinstance(c, Mapping) and c.get("id")
        }
        name_to_id: Dict[str, str] = {
            str(c.get("name") or "").strip().lower(): str(c.get("id"))
            for c in (bible.get("characters") or [])
            if isinstance(c, Mapping) and c.get("id") and c.get("name")
        }

        jobs: List[Dict[str, Any]] = []
        for idx, sh in enumerate(shots):
            line = str(sh.get("dialogue") or cls._effective_vo_text(sh)).strip()
            if not line:
                continue
            cid = str(sh.get("speaker_id") or "").strip()
            if not cid and sh.get("speaker"):
                cid = name_to_id.get(str(sh.get("speaker")).strip().lower(), "")
            c_obj = char_map.get(cid, {})
            is_fem = _female_hint(c_obj)
            rate = -1 if _pitch_ratio_for_char(cid or f"SPK_{idx}", c_obj) < 0.94 else 0
            out_wav = tmp_dir / f"tts_raw_{idx:03d}.wav"
            jobs.append({
                "idx": idx,
                "cid": cid or f"SPK_{idx}",
                "text": line,
                "female": is_fem,
                "rate": rate,
                "wav": str(out_wav),
            })

        result_pcm: Dict[int, np.ndarray] = {}
        if not jobs:
            return result_pcm, "none"

        engine_used = "syllable_fallback"
        if sys.platform == "win32":
            jobs_json = tmp_dir / "tts_jobs.json"
            jobs_json.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
            ps_script = tmp_dir / "run_sapi_batch.ps1"
            ps_script.write_text(
                "param([string]$JobsPath)\n"
                "Add-Type -AssemblyName System.Speech\n"
                "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
                "$voices = $synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo }\n"
                "$femVoice = ($voices | Where-Object { $_.Gender -eq 'Female' } | Select-Object -First 1).Name\n"
                "$maleVoice = ($voices | Where-Object { $_.Gender -eq 'Male' } | Select-Object -First 1).Name\n"
                "$items = Get-Content -Raw -Encoding UTF8 $JobsPath | ConvertFrom-Json\n"
                "foreach ($it in $items) {\n"
                "  if ($it.female -and $femVoice) { $synth.SelectVoice($femVoice) }\n"
                "  elseif ($maleVoice) { $synth.SelectVoice($maleVoice) }\n"
                "  $synth.Rate = [int]$it.rate\n"
                "  $synth.SetOutputToWaveFile([string]$it.wav)\n"
                "  $synth.Speak([string]$it.text)\n"
                "}\n"
                "$synth.Dispose()\n",
                encoding="utf-8",
            )
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), str(jobs_json)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=45,
                    check=True,
                )
                engine_used = "windows_sapi5"
            except Exception:
                engine_used = "syllable_fallback"

        for jb in jobs:
            idx = int(jb["idx"])
            cid = str(jb["cid"])
            c_obj = char_map.get(cid, {})
            wav_p = Path(jb["wav"])
            arr_48k: Optional[np.ndarray] = None
            if engine_used == "windows_sapi5" and wav_p.is_file() and wav_p.stat().st_size > 100:
                try:
                    with wave.open(str(wav_p), "rb") as wf:
                        sr_in = wf.getframerate()
                        ch_in = wf.getnchannels()
                        sw_in = wf.getsampwidth()
                        raw_b = wf.readframes(wf.getnframes())
                    if sw_in == 2:
                        pcm = np.frombuffer(raw_b, dtype=np.int16).astype(np.float32) / 32768.0
                    elif sw_in == 1:
                        pcm = (np.frombuffer(raw_b, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
                    else:
                        pcm = np.zeros(0, dtype=np.float32)
                    if ch_in > 1 and len(pcm) >= ch_in:
                        pcm = pcm.reshape(-1, ch_in).mean(axis=1)
                    # Trim leading/trailing digital silence from SAPI5
                    nz = np.flatnonzero(np.abs(pcm) > 0.008)
                    if len(nz) > 0:
                        pad = int(0.02 * sr_in)
                        pcm = pcm[max(0, int(nz[0]) - pad) : min(len(pcm), int(nz[-1]) + pad)]
                    p_ratio = _pitch_ratio_for_char(cid, c_obj)
                    arr_48k = _resample_linear_mono(pcm, sr_in, cls.SAMPLE_RATE, pitch_ratio=p_ratio)
                except Exception:
                    arr_48k = None
            if arr_48k is None or len(arr_48k) == 0:
                f0 = 195.0 if jb["female"] else (112.0 if _pitch_ratio_for_char(cid, c_obj) < 0.94 else 136.0)
                arr_48k = cls._fallback_syllable_speech(str(jb["text"]), f0_hz=f0)
            # Normalize peak to clean previs dialogue level (-8 dBFS ~ 0.39)
            pk = float(np.max(np.abs(arr_48k))) if len(arr_48k) > 0 else 0.0
            if pk > 1e-4:
                arr_48k = arr_48k * (0.39 / pk)
            result_pcm[idx] = arr_48k
        return result_pcm, engine_used

    @classmethod
    def _build_scratch_timeline_wavs(
        cls,
        shots: Sequence[Mapping[str, Any]],
        durs: Sequence[float],
        bible: Mapping[str, Any],
        tmp_dir: Path,
    ) -> Tuple[List[Path], Dict[str, Any]]:
        """Render full scratch-audio + essential sound-cue timeline with J/L-cut overlaps & silence pockets."""
        sr = cls.SAMPLE_RATE
        total_s = float(sum(durs))
        total_n = max(int(round(total_s * sr)), 2400)
        dlg_bus = np.zeros(total_n, dtype=np.float32)
        bed_bus = np.zeros(total_n, dtype=np.float32)

        speech_map, tts_engine = cls._synthesize_scratch_dialogue_batch(shots, bible, tmp_dir)
        rng = np.random.default_rng(20261212)

        # Starts & ends per shot
        starts_s: List[float] = []
        acc = 0.0
        for d in durs:
            starts_s.append(acc)
            acc += d

        per_shot_audio: List[Dict[str, Any]] = []
        clipping_shots: List[str] = []

        for idx, (sh, dur) in enumerate(zip(shots, durs)):
            sid = str(sh.get("shot_id") or f"SHOT_{idx + 1:03d}")
            t0 = starts_s[idx]
            t1 = t0 + dur
            i0 = max(0, min(total_n, int(round(t0 * sr))))
            i1 = max(i0, min(total_n, int(round(t1 * sr))))
            n_seg = i1 - i0

            # Soft 25ms cut-marker tick at shot boundary (very subtle -28 dB so it doesn't mask J/L cuts)
            tick_n = min(int(0.025 * sr), n_seg)
            if tick_n > 0:
                tt = np.arange(tick_n, dtype=np.float32) / sr
                bed_bus[i0 : i0 + tick_n] += 0.035 * np.sin(2.0 * np.pi * 760.0 * tt) * np.hanning(tick_n).astype(np.float32)

            # Essential ambient & offscreen sound cues (rain / room tone / train horn / door latch) + sound_bridge_prelap_s
            ed = sh.get("editorial_sound") if isinstance(sh.get("editorial_sound"), Mapping) else {}
            prelap_s = max(0.0, min(2.0, float(sh.get("sound_bridge_prelap_s") or ed.get("sound_bridge_prelap_s") or 0.0)))
            amb_i0 = max(0, int(round((t0 - prelap_s) * sr)))
            amb_n = i1 - amb_i0
            if amb_n > 200:
                loc_probe = f"{sh.get('location') or ''} {sh.get('location_name') or ''} {ed.get('offscreen_sound_cue') or ''}".lower()
                white = rng.standard_normal(amb_n).astype(np.float32)
                if "rain" in loc_probe or "platform" in loc_probe or "exterior" in loc_probe:
                    # Filtered rain / wet air texture
                    kernel = np.ones(11, dtype=np.float32) / 11.0
                    amb = np.convolve(white, kernel, mode="same") * 0.042
                else:
                    # Warm low-frequency interior room tone
                    kernel = np.ones(36, dtype=np.float32) / 36.0
                    amb = np.convolve(white, kernel, mode="same") * 0.024
                fade = min(int(0.18 * sr), amb_n // 3)
                if fade > 4:
                    amb[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
                    amb[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
                bed_bus[amb_i0:i1] += amb

                cue_txt = str(ed.get("offscreen_sound_cue") or "").lower()
                if "train" in cue_txt or "horn" in cue_txt:
                    hn = min(int(1.25 * sr), amb_n)
                    ht = np.arange(hn, dtype=np.float32) / sr
                    henv = np.maximum(0.0, np.sin(np.pi * np.linspace(0.0, 1.0, hn, dtype=np.float32))) ** 0.8
                    horn = (0.55 * np.sin(2.0 * np.pi * 277.2 * ht) + 0.45 * np.sin(2.0 * np.pi * 349.2 * ht)) * henv * 0.065
                    bed_bus[i0 : i0 + hn] += horn.astype(np.float32)
                elif "door" in cue_txt or "latch" in cue_txt:
                    dn = min(int(0.16 * sr), amb_n)
                    dt_a = np.arange(dn, dtype=np.float32) / sr
                    latch = np.exp(-dt_a * 28.0) * np.sin(2.0 * np.pi * 145.0 * dt_a) * 0.14
                    bed_bus[i0 : i0 + dn] += latch.astype(np.float32)

            # Place scratch speech with pause_before_s, J-cut prelap, and L-cut trail
            pcm_sp = speech_map.get(idx)
            perf = sh.get("performance_card") if isinstance(sh.get("performance_card"), Mapping) else {}
            p_before = max(0.0, float(perf.get("pause_before_s") or 0.12))
            j_pre = max(0.0, min(1.5, float(sh.get("j_cut_prelap_s") or ed.get("j_cut_prelap_s") or 0.0)))
            raw_l_trail = max(0.0, min(2.0, float(sh.get("l_cut_trail_s") or ed.get("l_cut_trail_s") or 0.0)))
            # Final shot has no subsequent picture to L-cut over; cap effective trail to 0.0 so EOF speech truncation is never masked
            l_trail = 0.0 if idx == len(shots) - 1 else raw_l_trail

            spoken_s = 0.0
            fits = True
            if pcm_sp is not None and len(pcm_sp) > 0:
                spoken_s = round(len(pcm_sp) / float(sr), 3)
                sp_start_s = max(0.0, t0 + p_before - j_pre)
                avail_s = (t1 + l_trail) - sp_start_s
                if spoken_s > avail_s + 0.10:
                    # Gently time-compress up to 1.22x if slightly tight; beyond that flag clipping!
                    ratio = spoken_s / max(0.25, avail_s)
                    if ratio <= 1.24:
                        new_len = max(1, int(round(len(pcm_sp) / ratio)))
                        pcm_sp = np.interp(
                            np.linspace(0.0, 1.0, new_len, endpoint=False),
                            np.linspace(0.0, 1.0, len(pcm_sp), endpoint=False),
                            pcm_sp,
                        ).astype(np.float32)
                        spoken_s = round(len(pcm_sp) / float(sr), 3)
                    else:
                        fits = False
                        clipping_shots.append(sid)
                sp_i0 = max(0, min(total_n, int(round(sp_start_s * sr))))
                sp_i1 = min(total_n, sp_i0 + len(pcm_sp))
                if sp_i1 > sp_i0:
                    dlg_bus[sp_i0:sp_i1] += pcm_sp[: sp_i1 - sp_i0]

            per_shot_audio.append({
                "shot_id": sid,
                "duration_s": round(dur, 3),
                "spoken_duration_s": spoken_s,
                "speech_fits_window": fits,
                "j_cut_prelap_s": round(j_pre, 3),
                "l_cut_trail_s": round(l_trail, 3),
                "sound_bridge_prelap_s": round(prelap_s, 3),
                "silence_pocket_s": round(float(sh.get("silence_pocket_s") or ed.get("silence_pocket_s") or 0.0), 3),
            })

        # Carve true-zero silence pockets on the ambient/cue bed so turning lines land in stark silence
        for idx, (sh, dur) in enumerate(zip(shots, durs)):
            ed = sh.get("editorial_sound") if isinstance(sh.get("editorial_sound"), Mapping) else {}
            pocket_s = max(0.0, float(sh.get("silence_pocket_s") or ed.get("silence_pocket_s") or 0.0))
            if pocket_s > 0.0:
                p0 = max(0, min(total_n, int(round(starts_s[idx] * sr))))
                p1 = max(p0, min(total_n, int(round(min(starts_s[idx] + dur, starts_s[idx] + pocket_s) * sr))))
                bed_bus[p0:p1] = 0.0

        full_mix = np.clip(dlg_bus + bed_bus, -0.96, 0.96)
        seg_wavs: List[Path] = []
        for idx, dur in enumerate(durs, start=1):
            i0 = max(0, min(total_n, int(round(starts_s[idx - 1] * sr))))
            i1 = max(i0 + 240, min(total_n, int(round((starts_s[idx - 1] + dur) * sr))))
            seg_arr = full_mix[i0:i1]
            need_n = max(int(round(dur * sr)), 240)
            if len(seg_arr) < need_n:
                seg_arr = np.pad(seg_arr, (0, need_n - len(seg_arr)))
            else:
                seg_arr = seg_arr[:need_n]
            wav_p = tmp_dir / f"audio_{idx:03d}.wav"
            cls._write_stereo_wav(wav_p, seg_arr)
            seg_wavs.append(wav_p)

        return seg_wavs, {
            "tts_engine": tts_engine,
            "spoken_shots_count": len(speech_map),
            "speech_clipping_shots": clipping_shots,
            "per_shot_audio": per_shot_audio,
        }

    @classmethod
    def build_animatic(
        cls,
        project_dir: Path,
        output_mp4: Optional[Path] = None,
        fps: int = 12,
        scratch_audio: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Build a 1280x720 animatic preview MP4, sidecar SRT, and `animatic_report.json`."""
        try:
            from studio_face.cpu_governor import apply_worker_governor

            apply_worker_governor(set_cv2=True)
        except Exception:
            pass
        project_dir = Path(project_dir)
        manifest_path = project_dir / "shots_manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"Không tìm thấy shots_manifest.json tại {manifest_path}")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        shots: List[Dict[str, Any]] = manifest.get("shots") or []
        if not shots:
            raise ValueError("shots_manifest.json không có shot nào để dựng animatic.")

        bible_path = project_dir / "story_bible.json"
        bible: Dict[str, Any] = {}
        loc_map: Dict[str, str] = {}
        if bible_path.exists():
            try:
                bible = json.loads(bible_path.read_text(encoding="utf-8"))
                loc_map = {
                    str(loc.get("id")): str(loc.get("name") or loc.get("id"))
                    for loc in bible.get("locations", [])
                    if loc.get("id")
                }
            except Exception:
                bible = {}
                loc_map = {}

        if scratch_audio is None:
            wr = bible.get("world_rules") if isinstance(bible.get("world_rules"), Mapping) else {}
            scratch_on = bool(wr.get("model_first_contracts_v1") is True or wr.get("scratch_audio_animatic_v1") is True)
        else:
            scratch_on = bool(scratch_audio)

        fps = max(1, int(fps))
        out_mp4 = Path(output_mp4) if output_mp4 else (project_dir / "ANIMATIC" / "animatic_preview.mp4")
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        srt_out = out_mp4.with_suffix(".srt")
        report_out = out_mp4.with_name("animatic_report.json")

        srt_blocks: List[str] = []
        cur_time = 0.0
        durs: List[float] = []
        real_boards = 0
        placeholder_slates = 0
        board_sources: Dict[str, str] = {}

        for shot in shots:
            raw_trim = shot.get("target_trim_duration_s")
            if raw_trim:
                dur = float(raw_trim)
            elif manifest.get("long_shots"):
                dur = min(float(shot.get("duration_s", 4.0)), 7.5)
            else:
                dur = min(float(shot.get("duration_s", 4.0)), 4.0)
            durs.append(max(0.5, dur))

        with tempfile.TemporaryDirectory(prefix="muse_animatic_", dir=_animatic_tmp_root()) as tmp_dir:
            tmp_p = Path(tmp_dir)
            seg_jobs: List[Tuple[List[str], Path]] = []

            audio_meta: Dict[str, Any] = {
                "tts_engine": "click_only",
                "spoken_shots_count": 0,
                "speech_clipping_shots": [],
                "per_shot_audio": [],
            }
            if scratch_on:
                seg_wavs, audio_meta = cls._build_scratch_timeline_wavs(shots, durs, bible, tmp_p)
            else:
                seg_wavs = [
                    cls._write_click_plus_silence_wav(tmp_p / f"audio_{idx:03d}.wav", dur)
                    for idx, dur in enumerate(durs, start=1)
                ]

            # Encode audio once across the edit. Concatenating per-shot AAC
            # repeats encoder priming and moves dialogue away from its cut.
            mix = tmp_p / "timeline.wav"
            with wave.open(str(mix), "wb") as dst:
                dst.setparams((2, 2, cls.SAMPLE_RATE, 0, "NONE", "not compressed"))
                for wav_p in seg_wavs:
                    with wave.open(str(wav_p), "rb") as src:
                        if src.getparams()[:3] != dst.getparams()[:3]:
                            raise ValueError("Animatic segment audio format differs from the timeline")
                        dst.writeframesraw(src.readframes(src.getnframes()))

            frames_written = 0
            for idx, (shot, dur) in enumerate(zip(shots, durs), start=1):
                sid = str(shot.get("shot_id") or f"S{idx:03d}")
                frame_img, used_real = cls._render_frame_with_hud(shot, project_dir, dur, loc_map)
                if used_real:
                    real_boards += 1
                    board_sources[sid] = "approved_still"
                else:
                    placeholder_slates += 1
                    board_sources[sid] = "placeholder_slate"

                frame_png = tmp_p / f"frame_{idx:03d}.png"
                frame_img.save(frame_png, format="PNG")
                seg_mp4 = tmp_p / f"seg_{idx:03d}.mp4"
                end_frame = round((cur_time + dur) * fps)
                frame_count = max(1, end_frame - frames_written)
                frames_written += frame_count

                cmd_seg = [
                    "ffmpeg", "-y",
                    "-loop", "1",
                    "-framerate", str(fps),
                    "-i", str(frame_png),
                    "-frames:v", str(frame_count),
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-threads", "2",
                    "-pix_fmt", "yuv420p",
                    "-r", str(fps),
                    "-vf", "scale=1280:720:flags=bilinear,format=yuv420p",
                    "-an",
                    str(seg_mp4),
                ]
                seg_jobs.append((cmd_seg, seg_mp4))

                start_ts = cls._format_srt_timestamp(cur_time)
                end_ts = cls._format_srt_timestamp(cur_time + dur)
                cur_time += dur

                dlg = (shot.get("dialogue") or "").strip()
                narr = cls._effective_vo_text(shot)
                spk = (shot.get("speaker") or "").strip()
                if dlg:
                    cue_line = f"[{spk}] {dlg}" if spk else dlg
                elif narr:
                    cue_line = f"[VO] {narr}"
                else:
                    cue_line = f"[{sid}] {shot.get('action_summary') or ''}".strip()

                srt_blocks.append(f"{idx}\n{start_ts} --> {end_ts}\n{cue_line}\n")

            def _encode_seg(job: Tuple[List[str], Path]) -> Path:
                cmd_seg, seg_mp4 = job
                subprocess.run(cmd_seg, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
                return seg_mp4

            seg_workers = min(4, max(1, os.cpu_count() or 2), max(1, len(seg_jobs)))
            if seg_workers > 1:
                with ThreadPoolExecutor(max_workers=seg_workers) as pool:
                    seg_files = list(pool.map(_encode_seg, seg_jobs))
            else:
                seg_files = [_encode_seg(job) for job in seg_jobs]

            concat_txt = tmp_p / "concat_list.txt"
            concat_txt.write_text(
                "\n".join(f"file '{p.resolve().as_posix()}'" for p in seg_files) + "\n",
                encoding="utf-8",
            )
            cmd_concat = [
                "ffmpeg", "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_txt),
                "-i", str(mix),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart",
                str(out_mp4),
            ]
            subprocess.run(cmd_concat, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

        srt_out.write_text("\n".join(srt_blocks), encoding="utf-8")

        probe = json.loads(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out_mp4)],
                text=True,
            )
        )
        streams = probe.get("streams", [])
        v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not v_stream or not a_stream:
            raise RuntimeError(f"Animatic MP4 thiếu luồng video hoặc audio: {out_mp4}")

        probed_dur = float(probe.get("format", {}).get("duration") or cur_time)
        creative_eligible = (
            scratch_on
            and placeholder_slates == 0
            and len(audio_meta.get("speech_clipping_shots") or []) == 0
        )
        verdict_tier = "CREATIVE_ANIMATIC_ELIGIBLE" if creative_eligible else "PLACEHOLDER_TIMING_ONLY"
        report_doc = {
            "schema": "animatic_report_v2",
            "animatic_mp4": str(out_mp4),
            "animatic_srt": str(srt_out),
            "shots_count": len(shots),
            "duration_s": round(probed_dur, 3),
            "scratch_audio_enabled": scratch_on,
            "tts_engine": audio_meta.get("tts_engine"),
            "real_boards_count": real_boards,
            "placeholder_slates_count": placeholder_slates,
            "speech_clipping_shots": audio_meta.get("speech_clipping_shots") or [],
            "animatic_verdict_tier": verdict_tier,
            "board_sources": board_sources,
            "per_shot_audio": audio_meta.get("per_shot_audio") or [],
        }
        from .native_readiness import file_digest, host_project, input_digest

        if host_project(project_dir, bible):

            report_doc["inputs_sha256"] = input_digest(project_dir, manifest)
            report_doc["preview_sha256"] = file_digest(out_mp4)
        report_out.write_text(json.dumps(report_doc, indent=2, ensure_ascii=False), encoding="utf-8")

        return {
            "success": True,
            "animatic_mp4": str(out_mp4),
            "animatic_srt": str(srt_out),
            "animatic_report": str(report_out),
            "shots_count": len(shots),
            "duration_s": round(probed_dur, 3),
            "scratch_audio_enabled": scratch_on,
            "real_boards_count": real_boards,
            "placeholder_slates_count": placeholder_slates,
            "animatic_verdict_tier": verdict_tier,
        }
