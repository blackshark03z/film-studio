"""assemble_prewarm_v1 (SO6): normalise the settled colour scenes into the build dir's clip cache while takes are still
arriving, so the final pass finds warm clips. Invariants: the prewarm only ever fills the SAME cache the final pass reads
(keys from the real Phase A), so output bytes are identical ON/OFF; any trim / take / grade change is a plain miss; one
writer per build dir; a clip is never visible half-written; flag OFF changes nothing.

Synthetic clips only: no project state, no provider, no browser.
"""
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio.core import exposure as MA_exposure
from muse_studio.core.master_assembler import MasterAssembler as MA
from test_assemble_fast import _clip, _project, _sha

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
NIGHT = ("N1", "N2")   # scene (CH01, LOC_A, night); D1 is the day scene


def _bible(prewarm: bool, fast: bool = True):
    wr = {}
    if fast:
        wr["assemble_fast_v1"] = True
    if prewarm:
        wr["assemble_prewarm_v1"] = True
    return {"film_title": "Prewarm Barn", "world_rules": wr}


def _run(tmp: Path, out_dir: Path, bible, *, open_shots=None, qc=None, bright="a0a0a0", drop=()):
    manifest, clips = _project(tmp, bright)
    clips = {k: v for k, v in clips.items() if k not in drop}
    return MA.assemble_project(
        shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out_dir / "m.mp4", story_bible=bible,
        qc_reports=qc, enable_film_grain=True, export_stems=True, prewarm_open_shots=open_shots,
    )


def _norm_dir(out_dir: Path) -> Path:
    return out_dir / "_build_m" / "normalized_clips"


def _norm_shas(out_dir: Path) -> dict:
    return {p.name: _sha(p) for p in sorted(_norm_dir(out_dir).glob("norm_*.mp4"))}


def _video_md5(p: Path) -> str:
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                         capture_output=True, text=True, check=True).stdout
    return out.strip()


# ---------- invariant: ON == OFF (bytes of the normalised clips = the master's video, loudness, verdicts) ----------

@needs_ffmpeg
def test_prewarmed_final_equals_unprewarmed_final(tmp_path: Path):
    off = _run(tmp_path / "a", tmp_path / "off", _bible(prewarm=False))
    pre = _run(tmp_path / "b", tmp_path / "on", _bible(prewarm=True), open_shots=[])
    assert pre["prewarm"]["clips"] == 3 and pre["prewarm"]["encoded"] == 3 and "master_mp4" not in pre
    assert not (tmp_path / "on" / "m.mp4").exists()                      # a prewarm never writes a master
    on = _run(tmp_path / "b", tmp_path / "on", _bible(prewarm=True))
    norm = on["assemble_fast"]["normalise"]
    assert norm["cache_hits"] == 3 and all(v["how"] == "hit" for v in norm["per_clip"].values())
    assert _norm_shas(tmp_path / "on") == _norm_shas(tmp_path / "off")   # the same encoded bytes
    assert _video_md5(Path(on["master_mp4"])) == _video_md5(Path(off["master_mp4"]))
    for k in ("integrated_lufs", "true_peak_dbfs"):
        assert on["ebur128"][k] == pytest.approx(off["ebur128"][k], abs=0.1), k
    assert on["loudness_ok"] == off["loudness_ok"] and abs(on["duration_s"] - off["duration_s"]) <= 0.05

    def kinds(ws):
        return sorted(w["code"] if isinstance(w, dict) else str(w).split(":")[0] for w in ws)
    assert kinds(on["qc_warnings"]) == kinds(off["qc_warnings"])        # same QC verdicts
    assert on["exposure"]["relifted"] == off["exposure"]["relifted"]
    assert on["exposure"]["clip_mean_y"] == off["exposure"]["clip_mean_y"]


# ---------- invariant: only settled scenes are prewarmed ----------

@needs_ffmpeg
def test_open_shot_keeps_its_scene_waiting(tmp_path: Path):
    out = tmp_path / "o"
    r = _run(tmp_path, out, _bible(prewarm=True), open_shots=["N2"])      # night scene still has a shot in production
    assert r["prewarm"]["scenes_done"] == ["CH01|LOC_A|day"]
    assert r["prewarm"]["scenes_waiting"] == ["CH01|LOC_A|night"] and r["prewarm"]["clips"] == 1
    assert sorted(_norm_shas(out)) == ["norm_D1.mp4"]
    done = _run(tmp_path, out, _bible(prewarm=True), open_shots=[])      # N2 settled: night scene + D1 hit
    assert done["prewarm"]["clips"] == 3 and done["prewarm"]["cache_hits"] == 1


# ---------- invariant: trim / re-pick / grade-tag input changes invalidate the prewarmed clip ----------

@needs_ffmpeg
def test_trim_repick_and_grade_change_invalidate(tmp_path: Path):
    out = tmp_path / "o"
    _run(tmp_path, out, _bible(prewarm=True), open_shots=[])
    warm = _norm_shas(out)

    def per_clip(res):
        return {k: v["how"] for k, v in res["assemble_fast"]["normalise"]["per_clip"].items()}

    same = per_clip(_run(tmp_path, out, _bible(prewarm=True)))
    assert set(same.values()) == {"hit"}
    # a trim change on D1 (the day scene's only shot): D1 re-encodes, the night scene still hits
    qc = {"D1": {"metrics": {"trim_window": {"trim_in_s": 0.5, "trim_out_s": 2.5}}}}
    trimmed = per_clip(_run(tmp_path, out, _bible(prewarm=True), qc=qc))
    assert trimmed["D1"] != "hit" and trimmed["N1"] == "hit" and trimmed["N2"] == "hit"
    # a re-pick (other take content under the same shot id) invalidates that clip
    repick = per_clip(_run(tmp_path, out, _bible(prewarm=True), qc=qc, bright="b8b8b8"))
    assert repick["D1"] != "hit"
    # a changed grade input: the shot's mood decides the exposure floor / grade -> miss
    manifest, clips = _project(tmp_path)
    manifest["shots"][1]["lighting_mood"] = "golden hour sunset"
    res = MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out / "m.mp4",
                              story_bible=_bible(prewarm=True), qc_reports=qc, enable_film_grain=True, export_stems=True)
    assert per_clip(res)["D1"] != "hit"
    assert warm["norm_N1.mp4"] == _norm_shas(out)["norm_N1.mp4"]        # untouched clips keep their bytes


@needs_ffmpeg
def test_scene_median_change_invalidates_the_whole_scene(tmp_path: Path):
    """The grade is a scene median: a late take landing in a prewarmed scene must never be served a stale clip."""
    out = tmp_path / "o"
    manifest, clips = _project(tmp_path)
    clips2 = {k: v for k, v in clips.items() if k != "N2"}                # N2 arrives after the night scene was prewarmed
    bible = _bible(prewarm=True)
    first = MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips2, output_mp4=out / "m.mp4",
                                story_bible=bible, enable_film_grain=True, export_stems=True, prewarm_open_shots=[])
    assert first["prewarm"]["clips"] == 2
    full = MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out / "m.mp4",
                               story_bible=bible, enable_film_grain=True, export_stems=True)
    how = {k: v["how"] for k, v in full["assemble_fast"]["normalise"]["per_clip"].items()}
    assert how["N2"] != "hit"                                               # new clip: encoded
    off = _run(tmp_path / "x", tmp_path / "off", _bible(prewarm=False))
    assert _norm_shas(out) == _norm_shas(tmp_path / "off")                 # whatever hit or missed, bytes are OFF's


# ---------- invariant: one writer per build dir; a visible clip is never half-written ----------

def test_build_lock_is_exclusive_and_final_waits_for_prewarm(tmp_path: Path):
    wd = tmp_path / "w"
    with MA._build_lock(wd, 0.0) as a:
        assert a is True
        with MA._build_lock(wd, 0.0) as b:                                  # a second prewarm yields
            assert b is False
        t0 = time.monotonic()
        with MA._build_lock(wd, 0.6) as c:                                  # the final pass waits, then times out
            assert c is False and time.monotonic() - t0 >= 0.5
        got = []

        def final():
            with MA._build_lock(wd, 10.0) as g:
                got.append(g)
        th = threading.Thread(target=final)
        th.start()
        time.sleep(0.8)
        assert th.is_alive() and not got                                    # still waiting while the prewarm runs
    th.join(timeout=10)
    assert got == [True]                                                    # got the lock once the prewarm finished


@needs_ffmpeg
def test_prewarm_yields_to_a_held_build_dir(tmp_path: Path):
    out = tmp_path / "o"
    (out / "_build_m").mkdir(parents=True)
    with MA._build_lock(out / "_build_m", 0.0) as held:
        assert held
        r = _run(tmp_path, out, _bible(prewarm=True), open_shots=[])
    assert r["prewarm"] == {"skipped": "build_dir_locked"} and not _norm_dir(out).exists() or not list(
        _norm_dir(out).glob("norm_*"))


@needs_ffmpeg
def test_reader_never_sees_a_half_written_clip(tmp_path: Path):
    out = tmp_path / "o"
    seen = {}
    stop = threading.Event()
    nd = _norm_dir(out)

    def watch():
        while not stop.is_set():
            for p in list(nd.glob("norm_*.mp4")) if nd.exists() else []:
                if p.name.endswith(".tmp.mp4"):
                    continue
                try:
                    seen.setdefault(p.name, set()).add(_sha(p))
                except OSError:
                    pass
            time.sleep(0.002)
    th = threading.Thread(target=watch)
    th.start()
    try:
        _run(tmp_path, out, _bible(prewarm=True), open_shots=[])
    finally:
        stop.set()
        th.join()
    final = _norm_shas(out)
    assert seen and set(seen) <= set(final)
    for name, shas in seen.items():
        assert shas == {final[name]}, f"{name}: a reader saw bytes other than the finished clip"
    assert not list(nd.glob("*.tmp.mp4"))                                   # no temp file left behind


def test_atomic_encode_cmd_writes_a_tmp_mp4(tmp_path: Path):
    out = tmp_path / "norm_S1.mp4"
    cmd, tmp = MA._atomic_encode_cmd(["ffmpeg", "-i", "a.mp4", str(out)], out)
    assert tmp.name == f"norm_S1.{os.getpid()}.tmp.mp4" and cmd[-1] == str(tmp) and cmd[:-1] == ["ffmpeg", "-i", "a.mp4"]
    with pytest.raises(RuntimeError):
        MA._atomic_encode_cmd(["ffmpeg", "-i", "a.mp4", "other.mp4"], out)


def test_final_prune_removes_an_orphaned_tmp_clip(tmp_path: Path):
    nd = tmp_path / "normalized_clips"
    nd.mkdir()
    for name in ("norm_A.mp4", "norm_A.mp4.fastcache.json", "norm_A.4242.tmp.mp4", "norm_GONE.mp4"):
        (nd / name).write_bytes(b"x" * 300)
    rep = MA._fast_cache_prune(nd, [nd / "norm_A.mp4"])
    assert sorted(p.name for p in nd.iterdir()) == ["norm_A.mp4", "norm_A.mp4.fastcache.json"] and rep["pruned"] == 2


# ---------- invariant: flag OFF changes nothing ----------

@needs_ffmpeg
def test_flag_off_has_no_lock_tmp_or_prewarm_path(tmp_path: Path):
    calls = []
    real_run = subprocess.run

    def run(cmd, *a, **k):
        calls.append([str(c) for c in cmd])
        return real_run(cmd, *a, **k)
    subprocess.run = run
    try:
        res = _run(tmp_path, tmp_path / "o", _bible(prewarm=False))
        skipped = _run(tmp_path, tmp_path / "p", _bible(prewarm=False), open_shots=[])   # a prewarm call with the flag OFF
    finally:
        subprocess.run = real_run
    assert not (tmp_path / "o" / "_build_m" / MA.PREWARM_LOCK_NAME).exists()
    assert not any(c and c[-1].endswith(".tmp.mp4") for c in calls)
    assert skipped == {"success": True, "prewarm": {"skipped": "flag_off"}}
    assert not (tmp_path / "p" / "_build_m").exists() or not list((tmp_path / "p" / "_build_m").rglob("*.mp4"))
    assert res["assemble_fast"]["normalise"]["cache_hits"] == 0


def test_prewarm_needs_assemble_fast(tmp_path: Path):
    r = MA.assemble_project(shots_manifest={"shots": []}, clip_paths_by_shot={}, output_mp4=tmp_path / "m.mp4",
                            story_bible=_bible(prewarm=True, fast=False), prewarm_open_shots=[])
    assert r == {"success": True, "prewarm": {"skipped": "flag_off"}}


# ---------- autopilot hook ----------

def _fake_autopilot(lane_autopilot, on: bool, video, calls):
    la = lane_autopilot
    me = SimpleNamespace(video=video, py="py", muse=Path("D:/film/muse"), _jsonl=lambda *a, **k: True, st={"stop": ""})
    me._assemble_prewarm_on = lambda: on

    def cmd(argv):
        calls.append(list(argv))
        return 0, "{}"
    me.muse_cmd = cmd
    me.kick = lambda: la.Ctx._kick_assemble_prewarm(me)
    return me


def test_autopilot_kick_is_flagged_single_flight_and_debounced(lane_autopilot):
    calls = []
    video = {"S1": {"status": "PASS"}, "S2": {"status": "PENDING"}, "S3": {"status": "FLAGGED"}}
    me = _fake_autopilot(lane_autopilot, False, video, calls)
    me.kick()
    assert calls == [] and not hasattr(me, "_prewarm_thread")             # flag OFF: nothing runs
    me = _fake_autopilot(lane_autopilot, True, video, calls)
    me.kick()
    me._prewarm_thread.join(timeout=5)
    assert len(calls) == 1 and calls[0][-4:] == ["assemble-prewarm", str(me.muse), "--open-shots", "S2"]
    me.kick()                                                             # same passed set: no second run
    assert len(calls) == 1
    video["S2"]["status"] = "PASS"
    me.kick()
    me._prewarm_thread.join(timeout=5)
    assert len(calls) == 2 and calls[1][-1] == ""                         # nothing open any more


def test_autopilot_kick_never_raises(lane_autopilot):
    video = {"S1": {"status": "PASS"}}

    def boom(argv):
        raise RuntimeError("x")
    me = _fake_autopilot(lane_autopilot, True, video, [])
    me.muse_cmd = boom
    me.kick()
    me._prewarm_thread.join(timeout=5)                                    # the failure is swallowed


@needs_ffmpeg
def test_hook_argv_through_the_real_cli_fills_the_cache_the_plain_final_reads(lane_autopilot, tmp_path: Path):
    """The exact argv the autopilot builds (no --output / --allow-unproven-audit): exit 0, and the build dir it fills is
    the one a plain `assemble <project>` uses, so the final pass hits every settled clip."""
    la = lane_autopilot
    manifest, clips = _project(tmp_path)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps(_bible(prewarm=True)), encoding="utf-8")
    (proj / "qc_audit_report.json").write_text(json.dumps({
        "passed_clips": {k: str(v) for k, v in clips.items()},
        "per_shot_qc": {k: {"fingerprint": ""} for k in clips},    # hand-placed takes: assemble with a note
    }), encoding="utf-8")
    src = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(src), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    def cli(*args):
        return subprocess.run([sys.executable, "-m", "muse_studio.cli", *args], env=env, capture_output=True,
                              text=True, encoding="utf-8")
    seen = []
    me = _fake_autopilot(lane_autopilot, True, {k: {"status": "PASS"} for k in clips}, seen)
    me.muse = proj
    la.Ctx._kick_assemble_prewarm(me)
    me._prewarm_thread.join(timeout=5)
    argv = seen[0][seen[0].index("assemble-prewarm"):]            # what the hook runs after "<py> -m muse_studio.cli"
    pre = cli(*argv)
    assert pre.returncode == 0, pre.stderr[-400:]
    rep = json.loads(pre.stdout[pre.stdout.index("{"):])["prewarm"]
    assert rep["clips"] == 3 and rep["encoded"] == 3
    final = cli("assemble", str(proj))
    assert final.returncode == 0, final.stdout[-400:] + final.stderr[-400:]
    norm = json.loads(final.stdout[final.stdout.index("{"):])["assemble_fast"]["normalise"]
    assert norm["cache_hits"] == 3


# ---------- Astra round 1 fixes ----------

@needs_ffmpeg
def test_final_refuses_to_go_on_after_the_lock_wait_times_out(tmp_path: Path, monkeypatch):
    out = tmp_path / "o"
    (out / "_build_m").mkdir(parents=True)
    monkeypatch.setattr(MA, "PREWARM_LOCK_WAIT_S", 0.3)
    with MA._build_lock(out / "_build_m", 0.0) as held:
        assert held
        with pytest.raises(RuntimeError, match="still locked"):
            _run(tmp_path, out, _bible(prewarm=True))                        # a final pass: no prewarm_open_shots
    assert not _norm_dir(out).exists() or not list(_norm_dir(out).glob("norm_*"))


@needs_ffmpeg
def test_final_fails_loud_when_a_clip_vanishes_while_it_waits(tmp_path: Path, monkeypatch):
    manifest, clips = _project(tmp_path)

    @contextlib.contextmanager
    def lock_then_remove(work_dir, wait_s):
        Path(clips["N2"]).unlink()                                            # promote-take --cut during the wait
        yield True
    monkeypatch.setattr(MA, "_build_lock", staticmethod(lock_then_remove))
    with pytest.raises(RuntimeError, match="vanished"):
        MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=tmp_path / "o" / "m.mp4",
                            story_bible=_bible(prewarm=True))


@needs_ffmpeg
def test_a_raw_clip_swapped_during_the_encode_is_not_published(tmp_path: Path, monkeypatch):
    manifest, clips = _project(tmp_path)
    out = tmp_path / "o"
    real_run = subprocess.run
    swapped = []

    def run(cmd, *a, **k):
        res = real_run(cmd, *a, **k)
        c = [str(x) for x in cmd]
        if c and c[-1].endswith(".tmp.mp4") and "norm_D1" in c[-1] and not swapped:
            shutil.copyfile(clips["N1"], clips["D1"])                         # a re-pick lands after the key was taken
            swapped.append(1)
        return res
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="raw clip changed"):
        MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out / "m.mp4",
                            story_bible=_bible(prewarm=True), enable_film_grain=True, prewarm_open_shots=[])
    nd = _norm_dir(out)
    assert swapped and not (nd / "norm_D1.mp4").exists() and not (nd / "norm_D1.mp4.fastcache.json").exists()
    assert not list(nd.glob("*.tmp.mp4"))


@needs_ffmpeg
def test_unmeasured_luma_is_not_cached_by_a_prewarm(tmp_path: Path, monkeypatch):
    out = tmp_path / "o"
    monkeypatch.setattr(MA_exposure, "mean_luma_limited", lambda *a, **k: None)
    pre = _run(tmp_path, out, _bible(prewarm=True), open_shots=[])
    assert pre["prewarm"]["clips"] == 3
    assert not list(_norm_dir(out).glob("norm_*.fastcache.json"))                  # nothing cached with y=None
    monkeypatch.undo()
    final = _run(tmp_path, out, _bible(prewarm=True))
    assert final["assemble_fast"]["normalise"]["cache_hits"] == 0            # the final measures it itself


def test_stale_matched_wav_is_not_handed_back_by_a_silent_converter(tmp_path: Path):
    import numpy as np
    dlg = tmp_path / "dlg_S1.wav"
    matched = tmp_path / "dlg_matched_S1.wav"
    MA._write_stereo_wav(dlg, np.zeros(48000, dtype=np.float32), sr=48000)
    MA._write_stereo_wav(matched, np.full(24000, 0.25, dtype=np.float32), sr=48000)   # an earlier run's output
    job = {"shot_id": "S1", "dlg_wav": dlg,
           "cmd_norm": ["ffmpeg", "-y", "-ss", "0", "-t", "1", "-i", "raw.mp4", "-i", str(dlg), "out.mp4"]}
    conv = f'"{sys.executable}" -c pass'                                        # exits 0, writes nothing
    MA._fast_phase_a_finish([dict(job, cmd_norm=list(job["cmd_norm"]))], [], [], [(0, "C1", conv, matched)],
                            {"C1": np.zeros(16)}, 1)                          # flag OFF (default): as before, byte for byte
    import wave

    def frames(p):
        with wave.open(str(p), "rb") as w:
            return w.getnframes()
    assert frames(matched) == 24000                                             # OFF: the old file is still taken (as on main)
    MA._fast_phase_a_finish([job], [], [], [(0, "C1", conv, matched)], {"C1": np.zeros(16)}, 1, fresh_matches=True)
    assert frames(matched) == 48000 and job["dlg_wav"] == matched               # prewarm flag ON: rebuilt from this cut's wav


@needs_ffmpeg
def test_prewarm_never_calls_an_outside_audio_service(tmp_path: Path, monkeypatch):
    manifest, clips = _project(tmp_path)
    manifest["shots"][0].update({"audio_mode": "HYBRID_VO", "voiceover_text": "hello there"})
    tts = []
    monkeypatch.setattr(MA, "_generate_edge_tts", staticmethod(lambda *a, **k: tts.append(a) or False))
    out = tmp_path / "o"
    r = MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out / "m.mp4",
                            story_bible=_bible(prewarm=True), prewarm_open_shots=[])
    assert r == {"success": True, "prewarm": {"skipped": "external_audio_provider"}} and tts == []
    # a configured voice converter (it may call a provider) is skipped the same way
    manifest, clips = _project(tmp_path)
    for s in manifest["shots"]:
        s["primary_character_id"] = "C1"
    bible = {**_bible(prewarm=True),
             "characters": [{"id": "C1", "name": "Ana", "voice_converter_cmd": "conv {input} {output}"}]}
    r = MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out / "m.mp4",
                            story_bible=bible, prewarm_open_shots=[])
    assert r == {"success": True, "prewarm": {"skipped": "external_audio_provider"}}


def test_direct_prewarm_cli_with_the_flag_off_touches_nothing(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": []}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"film_title": "X", "world_rules": {}}), encoding="utf-8")
    (proj / "qc_audit_report.json").write_text("{ not json", encoding="utf-8")   # would fail a parse
    src = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(src), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    p = subprocess.run([sys.executable, "-m", "muse_studio.cli", "assemble-prewarm", str(proj), "--open-shots", ""],
                       env=env, capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-300:]
    assert json.loads(p.stdout[p.stdout.index("{"):]) == {"success": True, "prewarm": {"skipped": "flag_off"}}
    assert sorted(x.name for x in proj.iterdir()) == ["qc_audit_report.json", "shots_manifest.json", "story_bible.json"]


def test_autopilot_kick_waits_for_work_and_re_kicks_when_a_scene_opens_up(lane_autopilot):
    calls = []
    video = {"S1": {"status": "PENDING"}}
    me = _fake_autopilot(lane_autopilot, True, video, calls)
    me.kick()                                                                 # no PASS take yet: nothing to prewarm
    assert calls == [] and not hasattr(me, "_prewarm_thread")
    video.update({"S1": {"status": "PASS"}, "S2": {"status": "PENDING"}})
    me.kick()
    me._prewarm_thread.join(timeout=5)
    assert len(calls) == 1 and calls[0][-1] == "S2"
    video["S2"]["status"] = "FLAGGED"                                         # same PASS set, S2 no longer open
    me.kick()
    me._prewarm_thread.join(timeout=5)
    assert len(calls) == 2 and calls[1][-1] == ""
    me.st["stop"] = "STOP_DISK"
    video["S3"] = {"status": "PASS"}
    me.kick()
    assert len(calls) == 2                                                    # a stopped lane starts nothing


def test_autopilot_kick_survives_a_thread_that_cannot_start(lane_autopilot, monkeypatch):
    la = lane_autopilot
    class Boom:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("cannot start new thread")
    monkeypatch.setattr(la.threading, "Thread", Boom)
    me = _fake_autopilot(lane_autopilot, True, {"S1": {"status": "PASS"}}, [])
    me.kick()                                                                 # must not raise
    assert me._prewarm_thread is None and me._prewarm_sig is None


@needs_ffmpeg
def test_a_raw_clip_restored_after_a_swap_is_still_caught_by_mtime(tmp_path: Path, monkeypatch):
    manifest, clips = _project(tmp_path)
    out = tmp_path / "o"
    real_run = subprocess.run
    orig = Path(clips["D1"]).read_bytes()
    done = []

    def run(cmd, *a, **k):
        res = real_run(cmd, *a, **k)
        c = [str(x) for x in cmd]
        if c and c[-1].endswith(".tmp.mp4") and "norm_D1" in c[-1] and not done:
            shutil.copyfile(clips["N1"], clips["D1"])                         # A -> B
            time.sleep(0.05)
            Path(clips["D1"]).write_bytes(orig)                               # B -> A: same bytes, new mtime
            done.append(1)
        return res
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="raw clip changed"):
        MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=out / "m.mp4",
                            story_bible=_bible(prewarm=True), enable_film_grain=True, prewarm_open_shots=[])
    assert not (_norm_dir(out) / "norm_D1.mp4").exists()


@needs_ffmpeg
def test_final_fails_loud_when_a_clip_is_replaced_while_it_waits(tmp_path: Path, monkeypatch):
    manifest, clips = _project(tmp_path)

    @contextlib.contextmanager
    def lock_then_replace(work_dir, wait_s):
        shutil.copyfile(clips["N1"], clips["D1"])                             # a re-pick lands during the wait
        yield True
    monkeypatch.setattr(MA, "_build_lock", staticmethod(lock_then_replace))
    with pytest.raises(RuntimeError, match="changed while waiting"):
        MA.assemble_project(shots_manifest=manifest, clip_paths_by_shot=clips, output_mp4=tmp_path / "o" / "m.mp4",
                            story_bible=_bible(prewarm=True))


@needs_ffmpeg
def test_final_with_the_flag_switched_off_still_honours_a_left_over_lock(tmp_path: Path, monkeypatch):
    taken = []
    real = MA._build_lock

    @contextlib.contextmanager
    def spy(work_dir, wait_s):
        taken.append(wait_s)
        with real(work_dir, wait_s) as got:
            yield got
    monkeypatch.setattr(MA, "_build_lock", staticmethod(spy))
    _run(tmp_path, tmp_path / "a", _bible(prewarm=False))                       # never prewarmed: no lock at all
    assert taken == []
    (tmp_path / "b" / "_build_m").mkdir(parents=True)
    (tmp_path / "b" / "_build_m" / MA.PREWARM_LOCK_NAME).write_bytes(b"0")      # left by an earlier flag-ON run
    _run(tmp_path, tmp_path / "b", _bible(prewarm=False))
    assert taken == [MA.PREWARM_LOCK_WAIT_S]


def test_api_prewarm_call_with_the_flag_off_creates_nothing(tmp_path: Path):
    out = tmp_path / "out"
    r = MA.assemble_project(shots_manifest={"shots": []}, clip_paths_by_shot={}, output_mp4=out / "m.mp4",
                            story_bible=_bible(prewarm=False), prewarm_open_shots=[])
    assert r == {"success": True, "prewarm": {"skipped": "flag_off"}} and not out.exists()


def test_colour_stats_of_a_clip_swapped_while_sampling_are_not_cached(tmp_path: Path, monkeypatch):
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"A" * 500)
    nd = tmp_path / "nd"
    nd.mkdir()

    def sample(c):
        Path(c).write_bytes(b"B" * 500)                                       # swapped under the sampler
        return (1.0, 2.0, 3.0, 4.0), True
    monkeypatch.setattr(MA, "_measure_clip_color_samples", staticmethod(sample))
    MA._fast_colour_stats([clip], nd, 1)
    assert json.loads((nd / "colour_stats.fastcache.json").read_text(encoding="utf-8"))["entries"] == {}


def test_direct_prewarm_cli_without_a_manifest_and_flag_off_is_a_no_op(tmp_path: Path):
    src = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(src), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    p = subprocess.run([sys.executable, "-m", "muse_studio.cli", "assemble-prewarm", str(tmp_path), "--open-shots", ""],
                       env=env, capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-300:]
    assert json.loads(p.stdout[p.stdout.index("{"):]) == {"success": True, "prewarm": {"skipped": "flag_off"}}
    assert list(tmp_path.iterdir()) == []
