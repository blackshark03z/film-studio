"""G6 post: read-only shared scene keys and VO-aware laps, offline only."""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import types
import wave
from pathlib import Path

import numpy as np
import pytest

from muse_studio.core import exposure, jl_speech as jl, scene_grade as sg
from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.master_assembler import MasterAssembler
from test_next13_mediums import assemble_to_stem  # existing offline PCM fixture


BASE = "ba10dc77c4a86b054689e05a4f51d10151f63c6c"


@pytest.fixture(scope="module")
def base_assembler():
    source = subprocess.run(
        ["git", "show", f"{BASE}:src/muse_studio/core/master_assembler.py"],
        capture_output=True, check=True, encoding="utf-8",
    ).stdout
    module = types.ModuleType("muse_studio.core._g6_base_master")
    module.__package__ = "muse_studio.core"
    exec(compile(source, "<G6 base master_assembler>", "exec"), module.__dict__)
    return module.MasterAssembler.assemble_project.__func__


def test_scene_grade_infers_shared_boundaries_without_stamping(assemble_to_stem):
    base = {"chapter_id": "CH1", "location": "ROOM", "audio_mode": "AMBIENT_ONLY"}
    shots = [
        dict(base, shot_id="A", beat_id="b1", color_mood="warm", lighting_mood="day"),
        dict(base, shot_id="B", beat_id="b2", color_mood="cold", lighting_mood="night"),
        dict(base, shot_id="C", beat_id="b3", color_mood="green", action_summary="Three hours later, he returns."),
        dict(base, shot_id="D", beat_id="b4", color_mood="warm"),
        dict(base, shot_id="E", beat_id="b5", location="YARD", color_mood="cold"),
        dict(base, shot_id="F", beat_id="b6", color_mood="cold"),
    ]
    original = copy.deepcopy(shots)
    grades, _, _ = assemble_to_stem(shots, {"scene_grade_v1": True, "gap_g6_v1": True})
    assert [m for m, _ in grades] == ["warm", "warm", "green", "green", "cold", "cold"]
    assert shots == original


def test_boundary_inference_includes_unusable_shots_and_preserves_authored_ids(assemble_to_stem, monkeypatch):
    shots = [
        {"shot_id": "A", "location": "ROOM"},
        {"shot_id": "missing_clip", "location": "YARD"},
        {"shot_id": "B", "location": "ROOM"},
    ]
    keys = sg.inferred_scene_ids(shots)
    assert keys[id(shots[0])] != keys[id(shots[2])]
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda p: p.name != "missing_clip.mp4" and exists(p))
    shots[0]["color_mood"], shots[2]["color_mood"] = "warm", "cold"
    grades, _, _ = assemble_to_stem(shots, {"scene_grade_v1": True, "gap_g6_v1": True})
    assert [m for m, _ in grades] == ["warm", "cold"]
    authored = [dict(s, scene_id="SC1", color_mood=m) for s, m in zip(shots, ["warm", "warm", "cold"])]
    grades, _, _ = assemble_to_stem(authored, {"scene_grade_v1": True, "gap_g6_v1": True})
    assert [m for m, _ in grades] == ["warm"] * 2


def test_boundary_unavailable_grades_each_shot_on_its_own_and_warns(assemble_to_stem, monkeypatch, caplog):
    from studio_face import scene_boundary

    def unavailable(*args):
        raise ValueError("incomplete boundary data")

    monkeypatch.setattr(scene_boundary, "scene_ids", unavailable)
    shots = [{"shot_id": sid, "color_mood": m} for sid, m in [("A", "warm"), ("B", "cold")]]
    with caplog.at_level("WARNING"):
        grades, _, _ = assemble_to_stem(shots, {"scene_grade_v1": True, "gap_g6_v1": True})
    assert [m for m, _ in grades] == ["warm", "cold"]
    assert any("scene boundary inference failed" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("speech_flag,cap", [(False, 0.26), (True, 0.60)])
def test_vo_protects_both_neighbours_independently_of_jl_flag(assemble_to_stem, speech_flag, cap):
    shots = [
        {"shot_id": "A", "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "B", "audio_mode": "HYBRID_VO", "voiceover_text": "Offline voice."},
        {"shot_id": "C", "audio_mode": "NATIVE_DIALOGUE"},
    ]
    qc = {s["shot_id"]: {"metrics": {
        "trim_window": {"trim_in_s": 1.0, "trim_out_s": 3.0},
        # Contradictory raw-clip ASR for B must not change VO placement.
        "dialogue_qc": {"words": [{"start": 0.4, "end": 3.6}] if s["shot_id"] != "B"
                        else [{"start": 3.8, "end": 3.9}]},
    }} for s in shots}
    original = copy.deepcopy((shots, qc))
    rules = {"gap_g6_v1": True, "jl_speech_v1": speech_flag}
    _, full, _ = assemble_to_stem(shots, rules, qc=qc, vo_duration=3.0)
    assert full[0]["post_lap_max_s"] == full[2]["pre_lap_max_s"] == 0.0
    assert full[1]["pre_lap_wav"] is None and full[1]["post_lap_wav"] is None
    _, short, _ = assemble_to_stem(shots, rules, qc=qc, vo_duration=1.0)
    assert short[0]["post_lap_max_s"] == 0.0
    assert short[2]["pre_lap_max_s"] == pytest.approx(cap)
    _, unknown, _ = assemble_to_stem(shots, rules, qc=qc, tts_ok=False)
    # Failed TTS keeps the raw audio, so B's own (out-of-window) ASR decides: the head is free.
    assert unknown[0]["post_lap_max_s"] == pytest.approx(cap)
    assert unknown[2]["pre_lap_max_s"] == pytest.approx(cap)
    _, unmeasured, _ = assemble_to_stem(shots, rules, qc=qc, vo_duration=0.0)
    assert unmeasured[0]["post_lap_max_s"] == unmeasured[2]["pre_lap_max_s"] == 0.0
    assert (shots, qc) == original


def test_vo_placement_uses_kept_window_offset_and_duration():
    words = jl.placed_vo_words(trim_in=2.0, offset_s=0.4, duration_s=1.3)
    assert jl.window_speech_edges(words, 2.0, 2.0) == (0.4, 1.7)
    assert jl.next_head_free_s(words, 2.0, 2.0) == 0.4
    assert jl.prev_tail_free_s(words, 2.0, 2.0) == pytest.approx(0.3)


@pytest.mark.parametrize("flag", [None, False, "true", 1])
@pytest.mark.parametrize("existing_flags", [False, True])
def test_non_true_flag_matches_base_graphs_specs_and_pcm(
    assemble_to_stem, base_assembler, monkeypatch, flag, existing_flags,
):
    shots = [
        {"shot_id": "A", "location": "ROOM", "color_mood": "warm"},
        {"shot_id": "B", "location": "ROOM", "lighting_mood": "night", "color_mood": "cold",
         "audio_mode": "HYBRID_VO", "voiceover_text": "Offline voice."},
        {"shot_id": "C", "location": "ROOM", "color_mood": "green", "action_summary": "Later, she returns."},
    ]
    rules = {"scene_grade_v1": existing_flags, "jl_speech_v1": existing_flags}
    qc = {s["shot_id"]: {"metrics": {"trim_window": {"trim_in_s": 1.0, "trim_out_s": 3.0}}} for s in shots}
    with monkeypatch.context() as ctx:
        ctx.setattr(MasterAssembler, "assemble_project", classmethod(base_assembler))
        base = assemble_to_stem(shots, rules, qc=qc)
    if flag is not None:
        rules["gap_g6_v1"] = flag
    current = assemble_to_stem(shots, rules, qc=qc)
    assert current[0] == base[0]  # full filter strings
    assert current[2] == base[2]  # actual PCM bytes
    # The fixture uses a fresh output folder per call; compare filenames and all numeric caps.
    normalize = lambda specs: [{k: v.name if isinstance(v, Path) else v for k, v in s.items()} for s in specs]
    assert normalize(current[1]) == normalize(base[1])


def _with_source_custody(baseline, clips):
    """Extend both pinned one-second timelines with the later source custody fields."""
    report, files, *_ = baseline
    lock = json.loads(files["master_lock.json"])
    assert lock["shot_timeline"] == report["shot_timeline"]
    assert [row["shot_id"] for row in report["shot_timeline"]] == ["A", "B"]
    for i, row in enumerate(report["shot_timeline"]):
        assert row["start_s"] == i and row["duration_s"] == 1.0
        tail = {k: row.pop(k) for k in ("ov_in_s", "ov_out_s", "norm_clip")}
        row.update(end_s=float(i + 1), duration_s=row.pop("duration_s"), trim_in_s=0.0, trim_out_s=1.0, speed_factor=1.0,
                   clip_sha256=hashlib.sha256(clips[row["shot_id"]].read_bytes()).hexdigest(), **tail)
    lock["shot_timeline"] = report["shot_timeline"]
    files["master_lock.json"] = json.dumps(lock, indent=2, ensure_ascii=False).replace("\n", os.linesep).encode()
    return baseline


def test_flag_off_report_and_sidecar_dicts_match_base_with_stubbed_media(tmp_path, monkeypatch, base_assembler):
    """Full assembler control flow even on hosts without ffmpeg; this is not encoded-media proof."""
    def wav(path):
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            f.writeframes(np.zeros((48000, 2), dtype="<i2").tobytes())
        return Path(path)

    def run(cmd, **kwargs):
        assert cmd[0] == "ffmpeg"
        dst = Path(cmd[-1])
        if dst.suffix == ".wav":
            wav(dst)
        else:
            dst.write_bytes(b"stub media")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(MasterAssembler, "_discover_assets_audio_dir", lambda *a: None)
    monkeypatch.setattr(MasterAssembler, "_probe_duration", lambda *a: 1.0)
    monkeypatch.setattr(MasterAssembler, "_probe_has_audio", lambda *a: True)
    monkeypatch.setattr(MasterAssembler, "_measure_clip_color_stats", lambda *a: (110.0,) * 4)
    monkeypatch.setattr(MasterAssembler, "_unwanted_black_start", lambda *a, **k: False)
    monkeypatch.setattr(MasterAssembler, "measure_ebur128", lambda *a: {})
    monkeypatch.setattr(exposure, "mean_luma_limited", lambda *a: 110.0)
    monkeypatch.setattr(DeliveryPackager, "loudness_gain_curve", lambda *a: None)
    monkeypatch.setattr(DeliveryPackager, "read_pcm_stereo", lambda *a: np.zeros((48000, 2), dtype=np.float32))
    monkeypatch.setattr(DeliveryPackager, "write_pcm_stereo", lambda p, *a: wav(p))
    monkeypatch.setattr(CinemaAudioEngine, "build_scene_ambience_track", lambda *a, **k: wav(k["output_path"]))
    monkeypatch.setattr(CinemaAudioEngine, "build_foley_track", lambda *a, **k: wav(k["output_path"]))
    clips = {sid: tmp_path / f"{sid}.mp4" for sid in ("A", "B")}
    for path in clips.values():
        path.touch()
    manifest = {"shots": [{"shot_id": sid, "chapter_id": "CH1", "color_mood": mood}
                          for sid, mood in [("A", "warm"), ("B", "cold")]]}
    bible = {"film_title": "G6 offline report", "music_policy": "none",
             "world_rules": {"scene_grade_v1": True, "jl_speech_v1": True}}
    output = tmp_path / "output" / "master.mp4"

    def render(assemble):
        report = assemble(MasterAssembler, manifest, clips, output, story_bible=bible,
                          enable_film_grain=False, export_stems=False)
        sidecars = {p.name: p.read_bytes() for p in output.parent.iterdir() if p.is_file() and p != output}
        return report, sidecars

    baseline = _with_source_custody(render(base_assembler), clips)
    for flag in (None, False, "true", 1):
        if flag is not None:
            bible["world_rules"]["gap_g6_v1"] = flag
        assert render(MasterAssembler.assemble_project.__func__) == baseline


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_flag_off_full_master_report_and_sidecars_match_base(tmp_path, monkeypatch, base_assembler):
    from test_scene_grade_v1 import _clip

    clips = {sid: _clip(tmp_path / f"{sid}.mp4", dur=1.0) for sid in ("A", "B")}
    manifest = {"shots": [
        {"shot_id": "A", "chapter_id": "CH1", "location": "ROOM", "color_mood": "warm"},
        {"shot_id": "B", "chapter_id": "CH1", "location": "ROOM", "color_mood": "cold", "lighting_mood": "night"},
    ]}
    bible = {"film_title": "G6 offline parity", "music_policy": "none",
             "world_rules": {"scene_grade_v1": True, "jl_speech_v1": True}}
    output = tmp_path / "output" / "master.mp4"
    monkeypatch.setattr(MasterAssembler, "_discover_assets_audio_dir", lambda *a: None)
    real_run = subprocess.run
    graphs = []

    def spy(cmd, *args, **kwargs):
        for key in ("-filter_complex", "-vf", "-af"):
            if key in cmd:
                graphs.append(cmd[cmd.index(key) + 1])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)

    def render(assemble):
        graphs.clear()
        report = assemble(MasterAssembler, manifest, clips, output, story_bible=bible,
                          enable_film_grain=False, export_stems=False)
        files = {p.name: p.read_bytes() for p in output.parent.iterdir() if p.is_file()}
        return report, files, sorted(graphs)

    baseline = _with_source_custody(render(base_assembler), clips)
    for flag in (None, False):
        if flag is not None:
            bible["world_rules"]["gap_g6_v1"] = flag
        assert render(MasterAssembler.assemble_project.__func__) == baseline


def test_scene_grade_keys_distinct_scenes_that_share_an_authored_id(assemble_to_stem):
    base = {"chapter_id": "CH1", "location": "ROOM", "audio_mode": "AMBIENT_ONLY", "scene_id": "SC1"}
    shots = [
        dict(base, shot_id="A", color_mood="warm"),
        dict(base, shot_id="B", color_mood="cold", action_summary="Three hours later, he returns."),
    ]
    assert sg.inferred_scene_ids(shots) == {id(shots[0]): "SC1", id(shots[1]): "SC1~2"}
    grades, _, _ = assemble_to_stem(shots, {"scene_grade_v1": True, "gap_g6_v1": True})
    assert [m for m, _ in grades] == ["warm", "cold"]


def test_failed_tts_keeps_raw_asr_words_for_laps(assemble_to_stem):
    def jobs(audio_mode):
        shots = [
            {"shot_id": "A", "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "B", "audio_mode": audio_mode, "voiceover_text": "Offline voice."},
            {"shot_id": "C", "audio_mode": "NATIVE_DIALOGUE"},
        ]
        qc = {s["shot_id"]: {"metrics": {
            "trim_window": {"trim_in_s": 1.0, "trim_out_s": 3.0},
            "dialogue_qc": {"words": [{"start": 1.5, "end": 2.0}]},
        }} for s in shots}
        rules = {"gap_g6_v1": True, "jl_speech_v1": True}
        return assemble_to_stem(shots, rules, qc=qc, tts_ok=False)

    _, failed, _ = jobs("HYBRID_VO")
    _, raw, _ = jobs("NATIVE_DIALOGUE")
    laps = lambda specs: [(s["pre_lap_max_s"], s["post_lap_max_s"]) for s in specs]
    assert laps(failed)[0] == laps(raw)[0] and laps(failed)[2] == laps(raw)[2]
    assert failed[0]["post_lap_max_s"] > 0.0 and failed[2]["pre_lap_max_s"] > 0.0
