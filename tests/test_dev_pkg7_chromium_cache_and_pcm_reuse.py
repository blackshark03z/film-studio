"""Regression suite for Dev Package #7:
1. Off-C: Chromium HTTP/media disk cache redirection & 16 MB quota cap (`AccountManager.chromium_disk_cache_args`):
   keeps persistent profile HTTP/media caches on `<TEMP>/muse_chromium_cache/<profile>` instead of C: drive profile folders.
2. Shared stat-keyed 16 kHz PCM LRU cache (`FilmQCEngine._decode_pcm16k`): decodes audio once across Gate 5 (Whisper ASR),
   Gate 5B (RMS/clipping/lipsync), and Gate 5C (stray speech), eliminating redundant FFmpeg/PyAV audio decodes.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from muse_studio.core.account_manager import AccountManager
from muse_studio.core.film_qc_engine import FilmQCEngine


def test_chromium_disk_cache_args_redirect_to_temp_with_16mb_cap(tmp_path: Path, monkeypatch) -> None:
    cache_root = tmp_path / "d_drive_cache"
    monkeypatch.setenv("MUSE_HTTP_CACHE_DIR", str(cache_root))
    prof = tmp_path / "profiles" / "acc_demo01"
    args = AccountManager.chromium_disk_cache_args(prof)
    assert any(a.startswith("--disk-cache-dir=") and "acc_demo01" in a for a in args)
    assert "--disk-cache-size=16777216" in args
    assert "--media-cache-size=16777216" in args
    assert (cache_root / "acc_demo01").is_dir()


def test_pcm16k_lru_cache_reuses_single_ffmpeg_decode_across_asr_and_gate5b(tmp_path: Path) -> None:
    FilmQCEngine.clear_caches()
    clip = tmp_path / "dlg_sample.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x202020:s=320x180:r=12:d=1.5",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=1.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-ar", "16000", "-ac", "1",
            str(clip),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )

    seen_src = {}

    class _FakeModel:
        def transcribe(self, src, **kwargs):
            seen_src["type"] = type(src)
            seen_src["len"] = len(src) if isinstance(src, np.ndarray) else 0
            seg = SimpleNamespace(
                text="steady weld",
                words=[
                    SimpleNamespace(word="steady", start=0.2, end=0.6, probability=0.98),
                    SimpleNamespace(word="weld", start=0.65, end=1.1, probability=0.97),
                ],
            )
            return [seg], None

    with patch.object(FilmQCEngine, "get_whisper_model", return_value=_FakeModel()):
        asr = FilmQCEngine.verify_native_dialogue(clip, "steady weld")
        assert asr["passed"] is True
        assert seen_src["type"] is np.ndarray and seen_src["len"] > 16000

        # Gate 5B now hits _PCM16K_CACHE with zero additional ffmpeg decode
        stats_mid = FilmQCEngine.cache_stats()
        assert stats_mid["pcm16k_misses"] == 1
        assert stats_mid["pcm16k_hits"] == 0

        sig = FilmQCEngine.analyze_audio_signal_and_lipsync(clip, has_dialogue=True, speech_start_s=0.2, speech_end_s=1.1)
        assert sig["rms_dbfs"] > -35.0
        stats_after = FilmQCEngine.cache_stats()
        assert stats_after["pcm16k_misses"] == 1
        assert stats_after["pcm16k_hits"] == 1
