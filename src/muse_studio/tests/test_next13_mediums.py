"""Assembler regressions for the two open NEXT-13 Medium findings; no provider or encoder calls."""
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from muse_studio.core import exposure
from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.master_assembler import MasterAssembler


class _StemCaptured(Exception):
    pass


@pytest.fixture
def assemble_to_stem(tmp_path, monkeypatch):
    """Exercise assembly through the real PCM stem builder, replacing only external media/TTS I/O."""
    durations = {}
    grades, specs, stems = [], [], []
    real_grade = MasterAssembler._build_di_grade_vf
    real_stem = CinemaAudioEngine.build_dialogue_stem_with_jl_cuts

    def write_wav(path, duration=4.0):
        with wave.open(str(path), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(np.full((round(duration * 48000), 2), 4000, dtype="<i2").tobytes())

    def fake_run(cmd, **kwargs):
        assert cmd[0] == "ffmpeg"
        out = Path(cmd[-1])
        duration = float(cmd[cmd.index("-t") + 1]) if "-t" in cmd else 4.0
        durations[out] = duration
        if out.suffix == ".wav":
            write_wav(out, duration)
        else:
            out.touch()
        return subprocess.CompletedProcess(cmd, 0)

    def probe(path):
        path = Path(path)
        if path.name == "concat_video.mp4":
            return sum(d for p, d in durations.items() if p.parent == path.parent / "normalized_clips")
        return durations.get(path, 4.0)

    def grade(*args, **kwargs):
        result = real_grade(*args, **kwargs)
        grades.append((kwargs["mood"], result))
        return result

    def stem(segments, *args, **kwargs):
        specs.extend(dict(s) for s in segments)
        stems.append(real_stem(segments, *args, **kwargs).read_bytes())
        raise _StemCaptured

    monkeypatch.setattr(MasterAssembler, "_discover_assets_audio_dir", lambda *a: None)
    monkeypatch.setattr(MasterAssembler, "_measure_clip_color_stats", lambda *a: (110.0,) * 4)
    monkeypatch.setattr(MasterAssembler, "_probe_duration", probe)
    monkeypatch.setattr(MasterAssembler, "_probe_has_audio", lambda *a: True)
    monkeypatch.setattr(MasterAssembler, "_unwanted_black_start", lambda *a, **k: False)
    monkeypatch.setattr(exposure, "mean_luma_limited", lambda *a: 110.0)
    monkeypatch.setattr(MasterAssembler, "_build_di_grade_vf", grade)
    monkeypatch.setattr(CinemaAudioEngine, "build_dialogue_stem_with_jl_cuts", stem)
    monkeypatch.setattr(subprocess, "run", fake_run)

    def assemble(shots, rules=None, *, vo_duration=3.0, tts_ok=True, qc=None):
        grades.clear()
        specs.clear()
        durations.clear()
        clips = {}
        for shot in shots:
            path = tmp_path / f"{shot['shot_id']}.mp4"
            path.touch()
            clips[shot["shot_id"]] = path

        def tts(text, path):
            if tts_ok:
                path.touch()
                durations[path] = vo_duration
            return tts_ok

        monkeypatch.setattr(MasterAssembler, "_generate_edge_tts", tts)
        bible = {"film_title": "Medium regression"}
        if rules is not None:
            bible["world_rules"] = rules
        with pytest.raises(_StemCaptured):
            MasterAssembler.assemble_project(
                {"shots": shots}, clips, tmp_path / f"run_{len(stems)}" / "master.mp4",
                story_bible=bible, qc_reports=qc, enable_film_grain=False,
                enable_voice_timbre_lock=False, export_stems=False,
            )
        return list(grades), list(specs), stems[-1]

    return assemble


def test_scene_grade_uses_authored_scenes_across_lighting_changes(assemble_to_stem):
    base = {"chapter_id": "CH01", "location": "LOC_X", "audio_mode": "AMBIENT_ONLY"}
    shots = [
        dict(base, shot_id="A", scene_id="SC01", color_mood="warm"),
        dict(base, shot_id="B", scene_id="SC01", color_mood="cold", lighting_mood="night"),
        dict(base, shot_id="C", scene_id="SC02", color_mood="green"),
        dict(base, shot_id="D", scene_id="SC01", is_flashback=True, color_mood="warm_flashback"),
        dict(base, shot_id="E", chapter_id="CH02", color_mood="cold"),
        dict(base, shot_id="F", chapter_id="CH02", color_mood="warm"),
    ]
    absent, _, _ = assemble_to_stem(shots)
    off, _, _ = assemble_to_stem(shots, {"scene_grade_v1": False})
    assert absent == off  # exact filter strings, including the legacy lighting groups
    on, _, _ = assemble_to_stem(shots, {"scene_grade_v1": True})
    assert [mood for mood, _ in on] == ["warm", "warm", "green", "warm_flashback", "cold", "cold"]


def test_jl_laps_respect_generated_vo_in_both_neighbours(assemble_to_stem):
    shots = [
        {"shot_id": "A", "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "B", "audio_mode": "HYBRID_VO", "voiceover_text": "A generated line."},
        {"shot_id": "C", "audio_mode": "NATIVE_DIALOGUE"},
    ]
    qc = {s["shot_id"]: {"metrics": {
        "trim_window": {"trim_in_s": 1.0, "trim_out_s": 3.0},
        "dialogue_qc": {"words": [{"start": 0.4, "end": 3.6}] if s["shot_id"] != "B" else []},
    }} for s in shots}
    _, absent, absent_bytes = assemble_to_stem(shots, qc=qc)
    _, off, off_bytes = assemble_to_stem(shots, {"jl_speech_v1": False}, qc=qc)
    assert absent_bytes == off_bytes
    assert all("pre_lap_max_s" not in spec and "post_lap_max_s" not in spec for spec in absent + off)
    _, on, _ = assemble_to_stem(shots, {"jl_speech_v1": True}, qc=qc)
    assert on[0]["post_lap_max_s"] == 0.0  # TTS begins immediately after A
    assert on[2]["pre_lap_max_s"] == 0.0   # TTS lasts through B's final frame
    _, short, _ = assemble_to_stem(shots, {"jl_speech_v1": True}, qc=qc, vo_duration=1.0)
    assert short[0]["post_lap_max_s"] == 0.0
    assert short[2]["pre_lap_max_s"] == pytest.approx(0.60)  # actual silence after the short TTS
    _, fallback, _ = assemble_to_stem(shots, {"jl_speech_v1": True}, qc=qc, tts_ok=False)
    assert fallback[0]["post_lap_max_s"] == fallback[2]["pre_lap_max_s"] == pytest.approx(0.60)
