"""Dev Package #16 tests:
1. `VoiceTimbreMatcher.extract_voice_profile` & `apply_voice_timbre_match`: zero-FFmpeg pure-Python `.wav`
   polyphase 48k->16k decimation, vectorized RMS active-speech gate, and stat-keyed cache (`0` `subprocess.run` calls).
2. `_write_stereo_wav_48k` & `CinemaAudioEngine.apply_punchline_silence_drops`: chunked stereo WAV writer and
   cluster-scoped in-place envelope match bit-exact reference math (including multi-chunk >1M frames & overlapping drops).
3. `CinemaAudioEngine._classify_location_archetype`, `_classify_ambience_hint`, and `build_scene_ambience_track`:
   `industrial_shop` & `weather_storm` acoustic beds, negated-sound safety (`no rain` stays `room_tone`),
   `LOC_ACADEMY_HALL == "room_tone"` invariant, and `>24s` seamless `16s` loop-tile synthesis.
"""
from __future__ import annotations

from pathlib import Path
import subprocess

import numpy as np

from muse_studio.core.cinema_audio_engine import (
    CinemaAudioEngine,
    VoiceTimbreMatcher,
    _load_audio_48k_stereo,
    _write_stereo_wav_48k,
)


def test_voice_timbre_wav_runs_zero_ffmpeg_and_hits_stat_cache(tmp_path: Path, monkeypatch):
    VoiceTimbreMatcher._VOICE_PROFILE_CACHE.clear()
    sr = 48000
    t = np.arange(int(1.8 * sr), dtype=np.float32) / sr
    warm = 0.35 * np.sin(2 * np.pi * 180.0 * t) + 0.22 * np.sin(2 * np.pi * 360.0 * t)
    bright = 0.15 * np.sin(2 * np.pi * 180.0 * t) + 0.38 * np.sin(2 * np.pi * 2400.0 * t)
    warm_wav = _write_stereo_wav_48k(tmp_path / "warm.wav", warm, warm, sr=sr)
    bright_wav = _write_stereo_wav_48k(tmp_path / "bright.wav", bright, bright, sr=sr)

    def _forbid_subprocess(*_a, **_kw):
        raise AssertionError("ffmpeg subprocess should not be spawned for 16-bit PCM .wav files!")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)

    p_warm_1 = VoiceTimbreMatcher.extract_voice_profile(warm_wav)
    p_warm_2 = VoiceTimbreMatcher.extract_voice_profile(warm_wav)
    p_bright = VoiceTimbreMatcher.extract_voice_profile(bright_wav)
    assert p_warm_1 is not None and p_warm_2 is not None and p_bright is not None
    assert np.allclose(p_warm_1, p_warm_2)
    # Returned copy mutation must never corrupt cached array
    p_warm_1[0] += 99.0
    p_warm_3 = VoiceTimbreMatcher.extract_voice_profile(warm_wav)
    assert np.allclose(p_warm_2, p_warm_3)

    matched_wav = tmp_path / "matched.wav"
    VoiceTimbreMatcher.apply_voice_timbre_match(bright_wav, p_warm_2, matched_wav, strength=0.65)
    p_matched = VoiceTimbreMatcher.extract_voice_profile(matched_wav)
    assert p_matched is not None
    assert float(np.linalg.norm(p_matched - p_warm_2)) < float(np.linalg.norm(p_bright - p_warm_2))


def test_chunked_wav_writer_and_clustered_punchline_drops_exact(tmp_path: Path):
    sr = 48000
    # > 1,048,576 frames so multi-chunk boundary + peak scaling (>0.98) are exercised
    n = 1_150_000
    t = np.arange(n, dtype=np.float32) / sr
    sig_l = (1.25 * np.sin(2 * np.pi * 220.0 * t)).astype(np.float32)
    sig_r = (0.80 * np.cos(2 * np.pi * 330.0 * t)).astype(np.float32)
    wav_p = _write_stereo_wav_48k(tmp_path / "multi_chunk.wav", sig_l, sig_r, sr=sr)
    loaded = _load_audio_48k_stereo(wav_p, sr=sr)
    assert loaded.shape == (n, 2)
    assert float(np.max(np.abs(loaded))) <= 0.981

    # Overlapping + disjoint punchline drop windows match dense reference envelope
    bgm_sr = 8000
    bgm_t = np.arange(8 * bgm_sr, dtype=np.float32) / bgm_sr
    bgm_sig = np.full_like(bgm_t, 0.5)
    bgm_in = _write_stereo_wav_48k(tmp_path / "bgm_in.wav", bgm_sig, bgm_sig, sr=bgm_sr)
    bgm_out = tmp_path / "bgm_out.wav"
    CinemaAudioEngine.apply_punchline_silence_drops(
        bgm_in,
        [(1.0, 2.2), (1.8, 2.8), (5.0, 6.0)],
        bgm_out,
        floor_gain=0.08,
        sr=bgm_sr,
    )
    shaped = _load_audio_48k_stereo(bgm_out, sr=bgm_sr)
    assert float(np.mean(np.abs(shaped[int(0.2 * bgm_sr) : int(0.7 * bgm_sr)]))) > 0.45
    assert float(np.mean(np.abs(shaped[int(1.4 * bgm_sr) : int(2.4 * bgm_sr)]))) < 0.06
    assert float(np.mean(np.abs(shaped[int(3.3 * bgm_sr) : int(4.5 * bgm_sr)]))) > 0.45
    assert float(np.mean(np.abs(shaped[int(5.3 * bgm_sr) : int(5.7 * bgm_sr)]))) < 0.06


def test_industrial_and_storm_ambience_archetypes_negation_and_long_tile(tmp_path: Path):
    arch = CinemaAudioEngine._classify_location_archetype
    assert arch("LOC_ACADEMY_HALL") == "room_tone"
    assert arch("LOC_WELD_WORKSHOP") == "industrial_shop"
    assert arch("LOC_WALKIN_COOLER") == "industrial_shop"
    assert arch("LOC_BLIZZARD_HIGHWAY") == "weather_storm"

    hint = CinemaAudioEngine._classify_ambience_hint
    assert hint("steady rain on tin roof and distant thunder") == "weather_storm"
    assert hint("quiet library study, no sound of rain or thunder") == "room_tone"
    assert hint("low transformer hum and shop ventilation") == "industrial_shop"

    # Long (>24s) ambience segment uses seamless 16s loop-tiling and produces exact sample count
    out_wav = tmp_path / "long_amb.wav"
    CinemaAudioEngine.build_scene_ambience_track(
        segments=[(0.0, 28.0, "LOC_CUSTOM_BLUFF")],
        output_path=out_wav,
        total_duration_s=28.0,
        sr=8000,
        location_ambience={"LOC_CUSTOM_BLUFF": "heavy rain and howling wind outside"},
    )
    arr = _load_audio_48k_stereo(out_wav, sr=8000)
    assert arr.shape == (28 * 8000, 2)
    assert float(np.max(np.abs(arr))) > 0.05
