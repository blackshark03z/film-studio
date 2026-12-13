"""assemble_fast_v1 (speed WP S1): flag OFF is byte-identical to the pre-flag assembler; flag ON keeps the master's
length, streams and loudness, caches normalised clips by content, and probes exposure before the one encode.

Synthetic clips only: no project state, no provider, no browser.
Regenerate the OFF golden (only from the pre-flag code, i.e. when the OFF path is meant to change):
    MUSE_ASSEMBLE_GOLDEN_REGEN=1 pytest src/muse_studio/tests/test_assemble_fast.py -k golden
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import pytest

from muse_studio.core import exposure as ex
from muse_studio.core.delivery_packager import DeliveryPackager
from muse_studio.core.master_assembler import MasterAssembler

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
GOLDEN = Path(__file__).parent / "fixtures" / "assemble_fast_off_golden.json"


def _clip(path: Path, rgb_hex: str, secs: int = 3, freq: int = 440) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c=0x{rgb_hex}:s=320x180:r=24:d={secs}",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={secs}",
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


def _project(tmp: Path, bright: str = "a0a0a0"):
    src = tmp / "src"
    src.mkdir(parents=True, exist_ok=True)
    clips = {
        "N1": _clip(src / "dark.mp4", "2a2a2a", secs=4, freq=330),      # below the night floor: relifted
        "D1": _clip(src / "bright.mp4", bright, secs=3, freq=550),    # above its floor: untouched
        "N2": _clip(src / "vdark.mp4", "101010", secs=3, freq=440),     # lift cap: stays dark (warning)
    }
    shots = [
        {"shot_id": "N1", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "night barn",
         "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "D1", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "flat overcast morning",
         "audio_mode": "NATIVE_DIALOGUE"},
        {"shot_id": "N2", "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "dusk",
         "audio_mode": "NATIVE_DIALOGUE"},
    ]
    return {"shots": shots}, clips


def _assemble(tmp: Path, out_dir: Path, fast: bool, bright: str = "a0a0a0"):
    manifest, clips = _project(tmp, bright)
    bible = {"film_title": "Golden Barn", "world_rules": {"assemble_fast_v1": True} if fast else {}}
    return MasterAssembler.assemble_project(
        shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out_dir / "m.mp4", story_bible=bible,
        enable_film_grain=True, export_stems=True,
    )


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _record(tmp: Path):
    """Records every ffmpeg/ffprobe command line, with run-specific paths replaced by placeholders."""
    calls = []
    real_run, real_co = subprocess.run, subprocess.check_output
    tmp_s = [str(tmp), str(tmp).replace("\\", "/")]
    td = re.compile(re.escape(tempfile.gettempdir()) + r"[\\/]tmp[A-Za-z0-9_]+", re.IGNORECASE)

    def norm(cmd):
        out = []
        for a in cmd:
            s = str(a)
            for t in tmp_s:
                s = s.replace(t, "<T>")
            out.append(td.sub("<TD>", s).replace("\\", "/"))
        return " ".join(out)

    def run(cmd, *a, **k):
        calls.append(norm(cmd))
        return real_run(cmd, *a, **k)

    def check_output(cmd, *a, **k):
        calls.append(norm(cmd))
        return real_co(cmd, *a, **k)

    subprocess.run, subprocess.check_output = run, check_output
    return calls


def _child_assemble(tmp: Path, out_dir: Path, fast: bool) -> dict:
    """Runs one assemble in a child interpreter (subprocess recording stays out of the pytest process)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    subprocess.run(
        [sys.executable, str(Path(__file__)), str(tmp), str(out_dir), "1" if fast else "0"],
        env=env, check=True, capture_output=True,
    )
    return json.loads((out_dir / "child.json").read_text(encoding="utf-8"))


def _ffmpeg_version() -> str:
    return subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0]


# ---------- invariant 1: flag OFF == pre-flag assembler (commands + output bytes) ----------

@needs_ffmpeg
def test_flag_off_matches_golden_commands_and_bytes(tmp_path: Path):
    out_dir = tmp_path / "out"
    child = _child_assemble(tmp_path, out_dir, fast=False)
    assert "assemble_fast" not in child["report"]
    # The M&E/mix bus graph (amix over looped inputs) is not bit-deterministic in ffmpeg itself, even run to run on
    # the pre-flag code, so the master/M&E bytes cannot be compared. Identical command lines + identical bytes of every
    # deterministic output (normalised clips = the master's video, dialogue stem, subtitles) is the golden.
    outputs = {name: _sha(out_dir / name) for name in ("m.srt", "m.dialogue_stem.wav", "m.dialogue_stem.m4a")}
    outputs.update({
        p.name: _sha(p) for p in sorted((out_dir / "_build_m" / "normalized_clips").glob("norm_*.mp4"))
    })
    got = {"ffmpeg": _ffmpeg_version(), "commands": sorted(Counter(child["calls"]).items()), "outputs": outputs}
    if os.environ.get("MUSE_ASSEMBLE_GOLDEN_REGEN") == "1":
        GOLDEN.write_text(json.dumps(got, indent=1), encoding="utf-8")
        pytest.skip("golden regenerated")
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    if golden["ffmpeg"] != got["ffmpeg"]:
        pytest.skip(f"golden recorded with {golden['ffmpeg']!r}, this machine has {got['ffmpeg']!r}")
    assert [list(c) for c in got["commands"]] == golden["commands"]
    assert got["outputs"] == golden["outputs"]


# ---------- invariant 2: flag ON keeps length, streams, loudness, exposure outcome, stems ----------

def _streams(p: Path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,sample_rate,channels",
         "-of", "json", str(p)], capture_output=True, text=True, check=True,
    ).stdout
    return sorted(json.dumps(s, sort_keys=True) for s in json.loads(out)["streams"])


@needs_ffmpeg
def test_native_post_preserves_picture_and_omits_automatic_footsteps(tmp_path: Path):
    manifest, clips = _project(tmp_path)
    manifest["shots"][0]["action_summary"] = "He walks across the room."
    mp4 = tmp_path / "out" / "m.mp4"
    report = MasterAssembler.assemble_project(
        shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=mp4, native_post=True,
        story_bible={"world_rules": {"foley_on_action_v1": True}}, enable_film_grain=False,
    )
    assert report["native_post"] and report["foley_log"] == dict.fromkeys(clips, [])
    assert report["stem_ok"] and "foley_timing" not in report

    def video(path):
        data = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=nb_frames,start_time", "-of", "json", str(path),
        ])
        return json.loads(data)["streams"][0]

    picture = video(mp4)
    assert float(picture["start_time"]) == 0
    assert int(picture["nb_frames"]) == sum(int(video(s["norm_clip"])["nb_frames"]) for s in report["shot_timeline"])
    assert any('"audio"' in s for s in _streams(mp4))


@needs_ffmpeg
def test_flag_on_keeps_length_streams_loudness_and_exposure(tmp_path: Path):
    off = _assemble(tmp_path / "a", tmp_path / "off", fast=False)
    on = _assemble(tmp_path / "b", tmp_path / "on", fast=True)
    assert "assemble_fast" not in off and on["assemble_fast"]["version"] == MasterAssembler.FAST_NORM_CACHE_VERSION
    assert abs(on["duration_s"] - off["duration_s"]) <= 0.05
    assert _streams(Path(on["master_mp4"])) == _streams(Path(off["master_mp4"]))
    for k in ("integrated_lufs", "true_peak_dbfs"):
        assert abs(on["ebur128"][k] - off["ebur128"][k]) <= 0.1, k
    assert on["loudness_ok"] == off["loudness_ok"]
    assert on["stem_ok"] == off["stem_ok"] is True
    # same exposure decisions: N1 relifted, D1 untouched, N2 at the lift cap; means within one Y step
    assert sorted(on["exposure"]["relifted"]) == sorted(off["exposure"]["relifted"])
    assert on["exposure"]["relift_skipped"] == off["exposure"]["relift_skipped"]
    for sid, y in off["exposure"]["clip_mean_y"].items():
        assert abs(on["exposure"]["clip_mean_y"][sid] - y) <= 1.0, sid
    def kinds(ws):
        return sorted(w["code"] if isinstance(w, dict) else str(w).split(":")[0] for w in ws)
    assert kinds(on["qc_warnings"]) == kinds(off["qc_warnings"])
    norm = on["assemble_fast"]["normalise"]
    # the probe decided the relift before the one encode: no clip needed the encode-measure-re-encode fallback
    assert norm["cache_hits"] == 0 and norm["fallback_relifts"] == 0
    assert norm["probe_relifts"] == len(on["exposure"]["relifted"]) >= 1


# ---------- invariant 3: normalised clips are cached by content; any change or tampering re-encodes ----------

@needs_ffmpeg
def test_flag_on_cache_hit_then_miss_on_input_change_or_tamper(tmp_path: Path):
    out = tmp_path / "on"
    first = _assemble(tmp_path, out, fast=True)
    norm_dir = out / "_build_m" / "normalized_clips"
    before = {p.name: _sha(p) for p in norm_dir.glob("norm_*.mp4")}
    assert len(before) == 3 and first["assemble_fast"]["normalise"]["cache_hits"] == 0

    second = _assemble(tmp_path, out, fast=True)
    assert second["assemble_fast"]["normalise"]["cache_hits"] == 3
    cache = second["assemble_fast"]["cache"]   # bounded: 3 clips + 3 sidecars of the current cut, in the build dir
    assert Path(cache["dir"]) == norm_dir and cache["files"] == 6 and cache["pruned"] == 0
    assert cache["bytes"] == sum(p.stat().st_size for p in norm_dir.glob("norm_*") if p.is_file())
    assert {p.name: _sha(p) for p in norm_dir.glob("norm_*.mp4")} == before
    assert second["exposure"]["relifted"] == first["exposure"]["relifted"]
    assert abs(second["ebur128"]["integrated_lufs"] - first["ebur128"]["integrated_lufs"]) <= 0.1

    # tamper one normalised clip: its recorded bytes no longer match -> re-encoded, others still hit
    victim = sorted(norm_dir.glob("norm_*.mp4"))[0]
    victim.write_bytes(victim.read_bytes()[:-100])
    third = _assemble(tmp_path, out, fast=True)
    assert third["assemble_fast"]["normalise"]["cache_hits"] == 2
    assert _sha(victim) == before[victim.name]

    # change one source clip's content (same path): its key changes -> re-encoded, others still hit
    colour_file = norm_dir / "colour_stats.fastcache.json"
    colour_before = json.loads(colour_file.read_text(encoding="utf-8"))["entries"]
    assert len(colour_before) == 3
    fourth = _assemble(tmp_path, out, fast=True, bright="a4a4a4")
    assert fourth["assemble_fast"]["normalise"]["cache_hits"] == 2
    assert fourth["assemble_fast"]["normalise"]["per_clip"]["D1"]["how"] != "hit"
    # colour stats: keyed by clip content, rewritten with the current cut only (the old D1 entry is gone)
    colour_after = json.loads(colour_file.read_text(encoding="utf-8"))["entries"]
    assert len(colour_after) == 3 and len(set(colour_after) & set(colour_before)) == 2
    d1_sha = _sha(tmp_path / "src" / "bright.mp4")
    assert colour_after[d1_sha] == list(MasterAssembler._measure_clip_color_stats(tmp_path / "src" / "bright.mp4"))


def test_cache_prune_keeps_only_current_cut(tmp_path: Path):
    d = tmp_path / "normalized_clips"
    d.mkdir()
    for n in ("norm_A.mp4", "norm_A.mp4.fastcache.json", "norm_B.mp4", "norm_B.mp4.fastcache.json",
              "norm_C.mp4.fastcache.json.tmp", "00_opening_title.mp4", "notes.txt"):
        (d / n).write_bytes(b"x" * 10)
    (d / "norm_dir").mkdir()
    (d / "norm_dir" / "norm_Z.mp4").write_bytes(b"z")
    st = MasterAssembler._fast_cache_prune(d, [d / "norm_A.mp4"])
    left = sorted(p.name for p in d.iterdir())
    assert left == ["00_opening_title.mp4", "norm_A.mp4", "norm_A.mp4.fastcache.json", "norm_dir", "notes.txt"]
    assert (d / "norm_dir" / "norm_Z.mp4").exists()   # never recurses
    assert st == {"dir": str(d), "files": 2, "bytes": 20, "pruned": 3}


@needs_ffmpeg
def test_cache_key_tracks_input_content_not_path(tmp_path: Path):
    a = _clip(tmp_path / "a.mp4", "2a2a2a", secs=2)
    b = _clip(tmp_path / "b.mp4", "2a2a2a", secs=2)           # same bytes, other path
    c = _clip(tmp_path / "c.mp4", "2b2b2b", secs=2)           # other bytes
    assert _sha(a) == _sha(b) != _sha(c)

    def job(src: Path, out: str):
        return {"cmd_norm": ["ffmpeg", "-y", "-i", str(src), "-vf", "null", str(tmp_path / out)],
                "base_vf": "null", "floor_y": 40.0, "grade_args": [1, 2, "m", True, False, False, 2.0],
                "vc_shot": {"shot_id": "X"}, "clip_dur": 2.0, "raw_clip": src, "trim_in": 0.0,
                "add_fade_in": False}

    k = MasterAssembler._fast_norm_cache_key
    assert k(job(a, "o1.mp4"), False, "v") == k(job(b, "o2.mp4"), False, "v")
    assert k(job(a, "o1.mp4"), False, "v") != k(job(c, "o1.mp4"), False, "v")
    assert k(job(a, "o1.mp4"), False, "v") != k(job(a, "o1.mp4"), True, "v")     # scene grade
    assert k(job(a, "o1.mp4"), False, "v") != k(job(a, "o1.mp4"), False, "w")    # ffmpeg build
    j = job(a, "o1.mp4")
    j["floor_y"] = 41.0
    assert k(j, False, "v") != k(job(a, "o1.mp4"), False, "v")


# ---------- invariant 4: the fast meters read the same numbers as the OFF meters ----------

@needs_ffmpeg
def test_ebur128_gain_meter_and_audio_only_measures_match(tmp_path: Path):
    clip = _clip(tmp_path / "c.mp4", "505050", secs=6, freq=500)
    wav = tmp_path / "c.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(clip), "-ac", "2", "-ar", "48000", str(wav)], check=True)
    ref = DeliveryPackager.measure_constant_gain(wav, -16.0, -1.5)
    fast = DeliveryPackager.measure_constant_gain_ebur128(wav, -16.0, -1.5)
    assert ref is not None and fast is not None and set(fast) == set(ref)
    assert abs(fast["input_i"] - ref["input_i"]) <= 0.1
    assert abs(fast["input_tp"] - ref["input_tp"]) <= 0.1
    assert abs(fast["gain_db"] - ref["gain_db"]) <= 0.1 and fast["peak_limited"] == ref["peak_limited"]
    full = MasterAssembler.measure_ebur128(clip)
    ao = MasterAssembler.measure_ebur128(clip, audio_only=True)
    assert full == ao
    assert MasterAssembler._null_residual_db(clip, [wav]) == MasterAssembler._null_residual_db(
        clip, [wav], audio_only=True)


@needs_ffmpeg
@pytest.mark.parametrize("expr,dur", [
    ("if(lt(t,10),0.1,0.8)*sin(2*PI*1000*t)", 10.05),   # loud burst in the last 50 ms (after the last 100 ms frame)
    ("0.0004*sin(2*PI*1000*t)", 6.0),                    # very quiet: linear true peak rounds to 0.000
    ("0.0104*sin(2*PI*1000*t)", 6.0),                    # quiet: linear true peak rounds to 0.010
])
def test_ebur128_gain_meter_edge_cases_match_loudnorm(tmp_path: Path, expr: str, dur: float):
    wav = tmp_path / "e.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"aevalsrc='{expr}|{expr}':s=48000:d={dur}", "-c:a", "pcm_f32le", str(wav)], check=True)
    ref = DeliveryPackager.measure_constant_gain(wav, -16.0, -1.5)
    fast = DeliveryPackager.measure_constant_gain_ebur128(wav, -16.0, -1.5)
    gate = MasterAssembler.measure_ebur128(wav)   # the delivery loudness gate's own meter
    assert ref is not None and fast is not None
    # integrated: the gate's number (ebur128 drops a trailing partial 400 ms block; loudnorm does not)
    assert abs(fast["input_i"] - gate["integrated_lufs"]) <= 0.051
    # true peak: every sample counts, as in loudnorm
    assert abs(fast["input_tp"] - ref["input_tp"]) <= 0.1
    assert fast["peak_limited"] == ref["peak_limited"]


@needs_ffmpeg
def test_probe_luma_matches_encoded_mean(tmp_path: Path):
    src = _clip(tmp_path / "s.mp4", "404040", secs=3)
    out = tmp_path / "o.mp4"
    cmd = ["ffmpeg", "-y", "-i", str(src), "-filter_complex", "[0:v]eq=gamma=1.3[v];[0:a]anull[aout]",
           "-map", "[v]", "-map", "[aout]", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)]
    y_probe = MasterAssembler._probe_norm_luma(cmd, 3.0)
    subprocess.run(cmd, check=True, capture_output=True)
    y_enc = ex.mean_luma_limited(out)
    assert y_probe is not None and y_enc is not None
    assert abs(y_probe - y_enc) <= MasterAssembler.EXPOSURE_TOLERANCE_Y / 2


def test_probe_luma_single_sink_scaled_timeout_and_timeout_is_none(monkeypatch):
    """The probe maps only the luma sink (audio -> anullsink, no stdin) with a clip-scaled timeout; a hung probe
    returns None so the caller falls back to encode + measure (the flag-OFF relift rule)."""
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(subprocess, "run", fake_run)
    cmd = ["ffmpeg", "-y", "-i", "in.mp4", "-filter_complex", "[0:v]null[v];[0:a]anull[aout]",
           "-map", "[v]", "-map", "[aout]", "out.mp4"]
    assert MasterAssembler._probe_norm_luma(cmd, 3.5) is None
    probe, kw = seen["cmd"], seen["kw"]
    assert probe.count("-map") == 1 and probe[probe.index("-map") + 1] == "[lumav]"
    assert probe[probe.index("-filter_complex") + 1].endswith(";[aout]anullsink")
    assert "-nostdin" in probe and kw["stdin"] is subprocess.DEVNULL
    assert kw["timeout"] == 60.0
    MasterAssembler._probe_norm_luma(cmd, 10.0)
    assert seen["kw"]["timeout"] == 150.0


@needs_ffmpeg
def test_parallel_phase_a_gives_the_sequential_audio_and_commands(tmp_path: Path, monkeypatch):
    """Phase A ON (parallel extractions + replayed timbre lock) == OFF: same dialogue / J/L / timbre-matched wavs
    byte for byte and the same normalise command lines. One character speaks in three shots (one profile, two
    matches); trims leave a head and a tail so pre/post J/L wavs are cut; stale J/L files from a last run exist."""
    src = tmp_path / "src"
    src.mkdir()
    clips = {
        "A1": _clip(src / "a1.mp4", "909090", secs=4, freq=300),
        "A2": _clip(src / "a2.mp4", "989898", secs=4, freq=520),
        "A3": _clip(src / "a3.mp4", "8c8c8c", secs=4, freq=760),
    }
    shots = [
        {"shot_id": sid, "chapter_id": "CH01", "location": "LOC_A", "lighting_mood": "flat overcast morning",
         "audio_mode": "NATIVE_DIALOGUE", "primary_character_id": "C1"}
        for sid in clips
    ]
    qc = {sid: {"metrics": {"trim_window": {"trim_in_s": 0.5, "trim_out_s": 3.4}}} for sid in clips}
    calls = []
    real_run = subprocess.run

    def run(cmd, *a, **k):
        calls.append([str(x) for x in cmd])
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", run)
    outs = {}
    for name, fast in (("off", False), ("on", True)):
        out_dir = tmp_path / name
        audio = out_dir / "_build_m" / "audio"
        audio.mkdir(parents=True)
        for sid in clips:   # stale J/L files: never taken unless this run wrote them
            (audio / f"pre_{sid}.wav").write_bytes(b"stale" * 100)
        calls.clear()
        bible = {"film_title": "Phase A", "characters": [{"id": "C1", "name": "Ana", "role": "Farmer"}],
                 "world_rules": {"assemble_fast_v1": True} if fast else {}}
        MasterAssembler.assemble_project(
            shots_manifest={"shots": shots}, clip_paths_by_shot=clips, output_mp4=out_dir / "m.mp4",
            story_bible=bible, qc_reports=qc, enable_film_grain=True, export_stems=False,
        )
        enc = sorted(
            " ".join(c).replace(str(out_dir), "<O>").replace("\\", "/")
            for c in calls if "libx264" in c and any("norm_" in x for x in c) and "-f" not in c[-3:]
        )
        wavs = {p.name: _sha(p) for p in audio.iterdir()
                if p.name.startswith(("dlg_", "pre_", "post_")) and p.suffix == ".wav"}
        outs[name] = (enc, wavs)
    off_enc, off_wavs = outs["off"]
    on_enc, on_wavs = outs["on"]
    assert sum(n.startswith("dlg_matched_") for n in off_wavs) == 2
    assert sum(n.startswith("post_") for n in off_wavs) == 3
    assert on_wavs == off_wavs
    # ON encodes with FAST_NORM_X264 (quality-matched faster preset); everything else in the command is OFF's
    assert all("-preset faster -crf 17" in c for c in on_enc)
    assert len(off_enc) == 3 and [c.replace("-preset faster -crf 17", "-preset medium -crf 18") for c in on_enc] == off_enc
    assert all("dlg_matched_A1" not in c for c in on_enc) and sum("dlg_matched_" in c for c in on_enc) == 2


def test_fast_encode_settings_swaps_only_the_normalise_preset():
    """ON swaps exactly the OFF normalise "-preset medium -crf 18" for FAST_NORM_X264; nothing else moves, and a
    command without it is returned unchanged (a copy: the input list is never mutated)."""
    cmd = ["ffmpeg", "-i", "a.mp4", "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "18",
           "-threads", "2", "out.mp4"]
    got = MasterAssembler._fast_encode_settings(cmd)
    assert got == cmd[:7] + list(MasterAssembler.FAST_NORM_X264) + cmd[11:]
    assert cmd[8] == "medium"
    other = ["ffmpeg", "-i", "a.mp4", "-preset", "slow", "-crf", "18", "o.mp4"]
    assert MasterAssembler._fast_encode_settings(other) == other


def _sine_cmd(out: Path, secs: float = 0.5):
    return ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}",
            "-ar", "48000", "-ac", "2", str(out)]


@needs_ffmpeg
def test_phase_a_finish_takes_jl_only_from_a_successful_run_and_never_collides(tmp_path: Path, monkeypatch):
    """Codex r2 #2/#3: a failed pre/post run never hands over a stale file from an earlier assemble; a timbre-matched
    wav whose name is another shot's dialogue input (shot "matched_A") goes to its own sub-folder."""
    audio = tmp_path / "audio"
    audio.mkdir()
    stale = audio / "pre_A.wav"
    stale.write_bytes(b"stale" * 200)                      # > 200 bytes, left by a last run
    good_post = audio / "post_A.wav"
    fail_cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(tmp_path / "missing.mp4"), str(stale)]
    dlg = {sid: audio / f"dlg_{sid}.wav" for sid in ("REF", "A", "matched_A")}
    for w in dlg.values():
        subprocess.run(_sine_cmd(w), check=True)
    jobs = [
        {"shot_id": sid, "dlg_wav": w, "pre_lap_wav": None, "post_lap_wav": None,
         "cmd_norm": ["ffmpeg", "-y", "-ss", "0", "-t", "1", "-i", "raw.mp4", "-i", str(w), "out.mp4"]}
        for sid, w in dlg.items()
    ]
    a_cmds = [(fail_cmd, False), (_sine_cmd(good_post), False)]
    a_laps = [(1, "pre_lap_wav", stale), (1, "post_lap_wav", good_post)]
    a_timbre = [(0, "C1", None, audio / "dlg_matched_REF.wav"), (1, "C1", None, audio / "dlg_matched_A.wav")]
    from muse_studio.core import master_assembler as ma
    written = []
    monkeypatch.setattr(ma.VoiceTimbreMatcher, "extract_voice_profile", staticmethod(lambda w: {"p": 1}))

    def fake_match(src, prof, out, strength=0.65, voice_converter_cmd=None):
        written.append(Path(out))
        shutil.copyfile(src, out)

    monkeypatch.setattr(ma.VoiceTimbreMatcher, "apply_voice_timbre_match", staticmethod(fake_match))
    dlg_matched_a_before = _sha(dlg["matched_A"])
    MasterAssembler._fast_phase_a_finish(jobs, a_cmds, a_laps, a_timbre, {}, 2)
    assert jobs[1]["pre_lap_wav"] is None and jobs[1]["post_lap_wav"] == good_post
    assert written == [audio / "timbre_matched" / "dlg_matched_A.wav"]
    assert jobs[1]["dlg_wav"] == written[0] and jobs[1]["cmd_norm"][9] == str(written[0])
    assert _sha(dlg["matched_A"]) == dlg_matched_a_before and jobs[2]["dlg_wav"] == dlg["matched_A"]


@needs_ffmpeg
def test_black_start_probe_failure_is_not_a_verdict(tmp_path: Path):
    """Codex r2 #1: a decoder failure gives None (not cached), never False; a real check matches the OFF rule."""
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video" * 50)
    raw = _clip(tmp_path / "raw.mp4", "808080", secs=2)
    assert MasterAssembler._fast_unwanted_black_start(bad, raw, 0.0, fade_in_requested=False) is None
    assert MasterAssembler._fast_unwanted_black_start(bad, raw, 0.0, fade_in_requested=True) is False
    blk = _clip(tmp_path / "blk.mp4", "000000", secs=2)
    for norm, src in ((raw, raw), (blk, raw), (blk, blk)):
        assert MasterAssembler._fast_unwanted_black_start(norm, src, 0.0, False) ==             MasterAssembler._unwanted_black_start(norm, src, 0.0, False)
    assert MasterAssembler._fast_unwanted_black_start(blk, raw, 0.0, False) is True
    # norm black + raw probe fails: no verdict to cache, and OFF's rule (used for that run) still warns
    assert MasterAssembler._fast_unwanted_black_start(blk, bad, 0.0, False) is None
    assert MasterAssembler._unwanted_black_start(blk, bad, 0.0, False) is True


@needs_ffmpeg
def test_colour_cache_keeps_only_complete_measurements(tmp_path: Path, monkeypatch):
    """Codex r2 #5: a partial (or fallback) colour measurement is used for this run but never cached."""
    a = _clip(tmp_path / "a.mp4", "606060", secs=2)
    b = _clip(tmp_path / "b.mp4", "a0a0a0", secs=2)
    real = MasterAssembler._measure_clip_color_samples
    monkeypatch.setattr(MasterAssembler, "_measure_clip_color_samples", staticmethod(
        lambda c: (real(c)[0], False) if Path(c).name == "b.mp4" else real(c)))
    stats = MasterAssembler._fast_colour_stats([a, b], tmp_path, 1)
    entries = json.loads((tmp_path / "colour_stats.fastcache.json").read_text(encoding="utf-8"))["entries"]
    assert list(entries) == [_sha(a)] and len(stats) == 2
    assert MasterAssembler._measure_clip_color_stats(a) == real(a)[0] and real(a)[1] is True


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive file system")
def test_cache_prune_is_case_insensitive_on_windows(tmp_path: Path):
    """Codex r2 #4: a shot id that only changed case keeps its clip (same file on Windows)."""
    (tmp_path / "norm_SH01.mp4").write_bytes(b"x")
    stats = MasterAssembler._fast_cache_prune(tmp_path, [tmp_path / "norm_sh01.mp4"])
    assert (tmp_path / "norm_SH01.mp4").exists() and stats["pruned"] == 0


@needs_ffmpeg
def test_fast_loudness_curve_unreadable_audio_is_none(tmp_path: Path):
    """Codex r2 #7: no audio stream -> None on the fast path, as on the scratch-WAV path."""
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=64x36:d=1", str(v)], check=True)
    assert DeliveryPackager.loudness_gain_curve(v, tmp_path / "w.wav", fast=True) is None
    assert DeliveryPackager.loudness_gain_curve(v, tmp_path / "w.wav", fast=False) is None


if __name__ == "__main__":   # child mode for _child_assemble
    _tmp, _out, _fast = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] == "1"
    _calls = _record(_tmp)
    _rep = _assemble(_tmp, _out, fast=_fast)
    (_out / "child.json").write_text(json.dumps({"calls": _calls, "report": _rep}, default=str), encoding="utf-8")
