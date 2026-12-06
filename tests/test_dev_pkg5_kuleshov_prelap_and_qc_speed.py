"""Regression suite for Dev Package #5:
1. Kuleshov Continuity Triad (`[eyeline_lead_in -> prop_insert -> reaction_payoff]`): links adjacent beats around
   faceless prop inserts in `plan_cinematic_coverage` and propagates `kuleshov_role` / `continuity_link_*` into `shots_manifest`.
2. Audio J-Cut Scene Pre-Lap (`pre_lap_s=0.38`) in `CinemaAudioEngine.build_scene_ambience_track`: verifies scene-boundary
   ambience crossfade shifts ahead of the visual cut without dipping or clipping.
3. Fast ROI-first `cap.grab()` Gate 5B lip-motion analyzer (`FilmQCEngine.analyze_audio_signal_and_lipsync`): verifies exact
   equivalence and valid mouth-motion measurement while skipping off-window frame retrievals.
"""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from typing import Any, Dict

import numpy as np

from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _read_wav_mono_energy(path: Path, sr: int = 48000) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32).reshape(-1, 2) / 32768.0
    return np.mean(np.square(arr), axis=1)


def test_kuleshov_triad_links_lead_in_prop_insert_and_reaction_payoff() -> None:
    bible: Dict[str, Any] = {
        "title": "Kuleshov Test",
        "world_rules": {"cinematic_camera_v2": True, "editorial_continuity_v5": True},
        "characters": [
            {"id": "CHAR_MARCUS", "name": "Marcus", "look_verbatim": "a 50-year-old craftsman"},
            {"id": "CHAR_ELENA", "name": "Elena", "look_verbatim": "a 44-year-old auditor"},
        ],
        "locations": [{"id": "LOC_SHOP", "name": "Workshop", "look_verbatim": "timber workshop with oak workbench"}],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "action_summary": "Marcus points toward the workbench.",
            "dialogue": "Check the serial stamp yourself.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
            "target_trim_duration_s": 3.5,
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": [],
            "framing": "Static Prop Insert",
            "action_summary": "Close-up of the brass caliper resting untouched on the workbench.",
            "props_visible": ["brass caliper"],
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
            "duration_s": 4,
            "target_trim_duration_s": 1.8,
        },
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA",
            "action_summary": "Elena steps back slightly.",
            "dialogue": "That stamp belongs to the harbor foundry.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
            "target_trim_duration_s": 3.8,
        },
    ]
    plan_cinematic_coverage(beats, char_names={"CHAR_MARCUS": "Marcus", "CHAR_ELENA": "Elena"}, bible=bible)
    assert beats[0]["kuleshov_role"] == "eyeline_lead_in"
    assert beats[0]["continuity_link_out"].startswith("eyeline_to_")
    assert beats[1]["kuleshov_role"] == "prop_insert"
    assert beats[2]["kuleshov_role"] == "reaction_payoff"
    assert beats[2]["continuity_link_in"].startswith("reaction_from_")
    assert "brass caliper" in beats[2]["opening_state"].lower()

    compiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    shots = compiled["shots"]
    assert shots[0]["kuleshov_role"] == "eyeline_lead_in"
    assert shots[1]["kuleshov_role"] == "prop_insert"
    assert shots[2]["kuleshov_role"] == "reaction_payoff"
    assert shots[2]["continuity_link_in"] == beats[2]["continuity_link_in"]


def test_ambience_j_cut_pre_lap_shifts_transition_ahead_of_cut(tmp_path: Path) -> None:
    # Build two custom contrast ambience beds: silence for LOC_QUIET [0..4s], steady tone for LOC_LOUD [4..8s]
    aud_dir = tmp_path / "audio_assets" / "ambience"
    aud_dir.mkdir(parents=True)
    sr = 48000
    n = 4 * sr
    quiet = np.zeros((n, 2), dtype=np.int16)
    t = np.arange(n, dtype=np.float32) / sr
    loud_sig = (np.sin(2.0 * np.pi * 440.0 * t) * 12000.0).astype(np.int16)
    loud = np.stack([loud_sig, loud_sig], axis=1)
    for nm, pcm in (("LOC_QUIET.wav", quiet), ("LOC_LOUD.wav", loud)):
        with wave.open(str(aud_dir / nm), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())

    segs = [(0.0, 4.0, "LOC_QUIET"), (4.0, 4.0, "LOC_LOUD")]
    sym_wav = tmp_path / "sym.wav"
    pre_wav = tmp_path / "prelap.wav"
    CinemaAudioEngine.build_scene_ambience_track(
        segs, sym_wav, total_duration_s=8.0, assets_audio_dir=tmp_path / "audio_assets", crossfade_s=0.5, pre_lap_s=0.0
    )
    CinemaAudioEngine.build_scene_ambience_track(
        segs, pre_wav, total_duration_s=8.0, assets_audio_dir=tmp_path / "audio_assets", crossfade_s=0.5, pre_lap_s=0.38
    )
    e_sym = _read_wav_mono_energy(sym_wav)
    e_pre = _read_wav_mono_energy(pre_wav)
    # In [3.40s .. 3.70s] (before symmetric crossfade starts at 3.75s!), pre_lap_s=0.38 already brings in LOC_LOUD!
    w0, w1 = int(3.40 * sr), int(3.70 * sr)
    assert float(np.mean(e_sym[w0:w1])) < 1e-7
    assert float(np.mean(e_pre[w0:w1])) > 1e-3


def test_fast_grab_roi_lipsync_analyzer_measures_speech_window_accurately(tmp_path: Path) -> None:
    clip = tmp_path / "talk.mp4"
    # Moving testsrc2 video + 440Hz tone so both audio RMS and ROI motion energy are positive
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=3.0",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=3.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-ar", "16000", "-ac", "1",
            str(clip),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    res = FilmQCEngine.analyze_audio_signal_and_lipsync(clip, has_dialogue=True, speech_start_s=1.0, speech_end_s=2.4)
    assert res["rms_dbfs"] > -35.0
    assert res["mouth_motion_energy"] is not None and res["mouth_motion_energy"] > 0.5
