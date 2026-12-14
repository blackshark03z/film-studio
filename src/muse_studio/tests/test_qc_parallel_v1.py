"""SPEED WP S2 (story_bible world_rules.qc_parallel_v1): qc-audit evaluates outside the project lock (phase A, results
shared through `qc_eval_store/` with one OS-locked claim per content key) and takes the lock only to merge and write
(phase B). Concurrent audits never evaluate a key twice, lose no update and merge deterministically; a crash in phase
A or B is safe; flag OFF is byte-identical to before (golden). The engine is stubbed: no ffmpeg, no ASR, no provider."""
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core.autoprod_orchestrator import _render_fingerprint
from muse_studio.core.film_qc_engine import FilmQCEngine, QC_ENGINE_VERSION
from muse_studio.tests.test_parallel_pool_nx6 import _seed_manifest_project
from muse_studio.tests.test_review6_fixes import _audit, _make_batch, _shots

GOLDEN = Path(__file__).with_name("golden") / "qc_parallel_off_report.json"
SCORES = {"A1": 80.0, "B1": 70.0, "C1": 60.0, "D1": 85.0, "B2": 75.0}


def _stub_eval(monkeypatch, scores=SCORES, hold=0.0):
    calls = []
    lock = threading.Lock()

    def fake(clip_path, shot_spec=None, min_duration_s=3.0, strip_output_path=None, **kw):
        tag = Path(clip_path).read_bytes()[:8].rstrip(b"\x00").decode()
        with lock:
            calls.append((tag, (shot_spec or {}).get("shot_id")))
        if hold:
            time.sleep(hold)
        score = scores.get(tag)
        if score is None:
            return {"verdict": "REJECT", "defects": ["BLUR"], "metrics": {"quality_score": 0.0}}
        return {"verdict": "PASS", "defects": [], "metrics": {"quality_score": score}}

    monkeypatch.setattr(FilmQCEngine, "evaluate_generated_clip", staticmethod(fake))
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: None))
    return calls


def _project(root: Path, n: int = 2, flag=None):
    proj = _seed_manifest_project(root, num_shots=n)
    if flag is not None:
        bp = proj / "story_bible.json"
        bible = json.loads(bp.read_text(encoding="utf-8"))
        bible["world_rules"] = {"qc_parallel_v1": flag}
        bp.write_text(json.dumps(bible, indent=2), encoding="utf-8")
    shots = _shots(proj)
    sids = sorted(shots)
    for i, sid in enumerate(sids):
        tag = "ABCD"[i].encode() + b"1"
        _make_batch(proj, f"POOL_{i}_R01_B01", sid, tag, fingerprint=_render_fingerprint(shots[sid], False))
    return proj, sids


def _run(proj: Path, *extra) -> int:
    return cli.main(["qc-audit", str(proj), "--no-ui-sync", *extra])


def _norm(proj: Path, raw: str) -> str:
    for p in (str(proj), proj.as_posix()):
        raw = raw.replace(json.dumps(p)[1:-1], "<P>")
    return raw


def _result(proj: Path) -> dict:
    """The decision part of the report (counters aside), with the project path normalized."""
    doc = json.loads(_norm(proj, (proj / "qc_audit_report.json").read_text(encoding="utf-8")))
    doc.pop("qc_cache", None)
    return doc


def _cache_keys(proj: Path) -> set:
    return set(json.loads((proj / cli.QC_AUDIT_CACHE_FILE).read_text(encoding="utf-8"))["entries"])


# ---- flag OFF: golden (byte-identical to the code before qc_parallel_v1) -----------------------------------------------
def _cache_doc(proj: Path) -> str:
    """The cache file's bytes with each key masked: a key hashes the shot record, which holds this run's absolute tmp
    paths, so keys differ between pytest sessions. Everything else (order, entries, formatting) is compared."""
    raw = (proj / cli.QC_AUDIT_CACHE_FILE).read_text(encoding="utf-8")
    return _norm(proj, re.sub(r'"[0-9a-f]{64}": \{', '"<KEY>": {', raw))


def _off_scenario(root: Path, monkeypatch) -> dict:
    """Full audit, a new take for shot 2, then a scoped audit of shot 1: the report and cache bytes after each audit."""
    _stub_eval(monkeypatch)
    proj, sids = _project(root / "proj")
    out = {}
    assert _run(proj) == 0
    out["full_report"] = _norm(proj, (proj / "qc_audit_report.json").read_text(encoding="utf-8"))
    out["full_cache"] = _cache_doc(proj)
    _make_batch(proj, "POOL_1_R02_B01", sids[1], b"B2", fingerprint=_render_fingerprint(_shots(proj)[sids[1]], False))
    assert _run(proj, "--shots", sids[0]) == 0
    out["scoped_report"] = _norm(proj, (proj / "qc_audit_report.json").read_text(encoding="utf-8"))
    out["scoped_cache"] = _cache_doc(proj)
    out["store"] = (proj / "qc_eval_store").exists()
    return out


def test_flag_off_matches_the_golden_bytes_and_never_prefetches(tmp_path, monkeypatch):
    if os.environ.get("S2_WRITE_GOLDEN"):   # run once against the pre-S2 code to (re)write the golden
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(_off_scenario(tmp_path, monkeypatch), indent=1), encoding="utf-8")
        return

    def boom(*a, **k):
        raise AssertionError("phase A ran with the flag off")
    monkeypatch.setattr(cli, "_qc_prefetch", boom)
    # The pinned scenario is cold even if a preceding integration test loaded Whisper.
    monkeypatch.setattr(FilmQCEngine, "whisper_device", staticmethod(lambda: None))
    got = _off_scenario(tmp_path, monkeypatch)
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    # Compare exact report/cache bytes against the original fixture plus the
    # current cache version and G13's required hash of each selected take.
    for scope in ("full", "scoped"):
        for kind in ("report", "cache"):
            key = f"{scope}_{kind}"
            old = '"engine_version": "2026-11-26.8"'
            assert expected[key].count(old) == 1
            expected[key] = expected[key].replace(old, f'"engine_version": "{QC_ENGINE_VERSION}"')
        key = f"{scope}_report"
        report = json.loads(expected[key])
        for row in report["per_shot_qc"].values():
            assert "sha256" not in row
            row["sha256"] = row["copy_sha256"]
        expected[key] = json.dumps(report, ensure_ascii=False, indent=2)
    assert got == expected
    assert got["store"] is False


def test_explicit_false_flag_is_off(tmp_path, monkeypatch):
    calls = _stub_eval(monkeypatch)
    proj, _ = _project(tmp_path / "p", flag=False)
    monkeypatch.setattr(cli, "_qc_prefetch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("prefetch")))
    assert _run(proj) == 0 and len(calls) == 2 and not (proj / "qc_eval_store").exists()


# ---- flag ON: same result as OFF, store emptied after use ----------------------------------------------------------
def test_on_gives_the_same_result_as_off_and_cleans_the_store(tmp_path, monkeypatch):
    calls = _stub_eval(monkeypatch)
    off, sids = _project(tmp_path / "off")
    on, _ = _project(tmp_path / "on", flag=True)
    for proj in (off, on):
        assert _run(proj) == 0
        _make_batch(proj, "POOL_1_R02_B01", sids[1], b"B2",
                    fingerprint=_render_fingerprint(_shots(proj)[sids[1]], False))
        assert _run(proj, "--shots", sids[1]) == 0
    assert _result(on) == _result(off)
    assert len(_cache_keys(on)) == len(_cache_keys(off))   # the keys themselves differ: the bibles differ
    assert sorted(calls) == sorted([("A1", sids[0]), ("B1", sids[1]), ("B2", sids[1])] * 2)
    assert [p.name for p in (on / "qc_eval_store").iterdir()] == []   # consumed results dropped after the cache write


# ---- two concurrent audits -------------------------------------------------------------------------------------------
def test_two_concurrent_scoped_audits_evaluate_each_key_once_and_merge_like_serial(tmp_path, monkeypatch):
    """No previous report: both scoped audits include every (unknown) shot, the real double-QC case of concurrent
    waves early in a run. Each content key is evaluated once; the final report equals a serial OFF run."""
    calls = _stub_eval(monkeypatch, hold=0.3)
    proj, sids = _project(tmp_path / "on", n=4, flag=True)
    scopes = [",".join(sids[:3]), ",".join(sids[1:])]
    rcs = {}
    start = threading.Barrier(2)

    def one(i):
        start.wait()
        rcs[i] = _run(proj, "--shots", scopes[i], "--lock-wait-s", "60")
    ts = [threading.Thread(target=one, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert rcs == {0: 0, 1: 0}
    assert sorted(calls) == sorted((tag, sid) for tag, sid in zip(("A1", "B1", "C1", "D1"), sids)), calls
    rows = [json.loads(x) for x in (proj / "timings.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = [r for r in rows if r.get("stage") == "qc_audit"]
    assert len(rows) == 2
    # every evaluation ran in phase A (outside the project lock); none under it, none timed out
    assert sum(r["qc_prefetch_evaluated"] for r in rows) == 4
    assert sum(r["qc_eval_locked"] for r in rows) == 0 and sum(r.get("qc_prefetch_left", 0) for r in rows) == 0
    on_result, on_keys = _result(proj), len(_cache_keys(proj))
    assert set(on_result["per_shot_qc"]) == set(sids)   # no lost update: every shot of both audits is in the report
    assert [p.suffix for p in (proj / "qc_eval_store").iterdir() if p.suffix == ".json"] == []

    calls.clear()   # serial OFF reference: the two audits one after the other, in either order
    refs = []
    for order in ((0, 1), (1, 0)):
        ref, _ = _project(tmp_path / f"off{order[0]}", n=4)
        for i in order:
            assert _run(ref, "--shots", scopes[i]) == 0
        refs.append((_result(ref), len(_cache_keys(ref))))
    assert (on_result, on_keys) in refs


def _args(proj: Path, *extra):
    return cli.build_parser().parse_args(["qc-audit", str(proj), "--no-ui-sync", *extra])


def test_a_waiting_audit_reuses_the_holders_result(tmp_path, monkeypatch):
    calls = _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    args = _args(proj)
    first = cli._qc_prefetch(args, {})
    assert len(first) == 2 and len(calls) == 2
    store = proj / cli.QC_EVAL_STORE_DIR
    for key in first:   # another audit holds every key and has not stored a result yet
        (store / f"{key}.json").unlink()
    held = {key: cli._qc_claim(store, key) for key in first}
    assert all(fd is not None for fd in held.values())
    assert cli._qc_claim(store, sorted(first)[0]) is None   # a second claim of a held key fails

    def holder_finishes(_s):
        for key, fd in held.items():
            cli._write_json_atomic(store / f"{key}.json", {"engine_version": cli.QC_ENGINE_VERSION,
                                                           "result": first[key]})
            cli._qc_release(store, key, fd)
    calls.clear()
    stats = {}
    got = cli._qc_prefetch(args, stats, sleep=holder_finishes)
    assert got == first and calls == []
    assert stats["qc_prefetch_waited"] == 2 and stats["qc_prefetch_evaluated"] == 0


def test_a_hung_holder_times_out_and_phase_b_evaluates(tmp_path, monkeypatch):
    calls = _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    args = _args(proj)
    keys = list(cli._qc_prefetch(args, {}))
    store = proj / cli.QC_EVAL_STORE_DIR
    for key in keys:
        (store / f"{key}.json").unlink()
    held = [cli._qc_claim(store, k) for k in keys]
    try:
        now = [0.0]

        def clock():
            now[0] += cli.QC_CLAIM_WAIT_S
            return now[0]
        stats = {}
        got = cli._qc_prefetch(args, stats, sleep=lambda s: None, clock=clock)
        assert got == {} and stats["qc_prefetch_left"] == 2
        calls.clear()
        stats = {}
        assert cli._qc_audit(args, stats, got) == 0   # phase B evaluates what phase A left (budget spent: no wait)
        assert len(calls) == 2 and stats["qc_eval_locked"] == 2 and stats["qc_prefetched"] == 0
        assert stats["qc_claim_timeout"] == 2
        assert set(_audit(proj)["per_shot_qc"]) == set(sids)
    finally:
        for k, fd in zip(keys, held):
            cli._qc_release(store, k, fd)


def test_phase_b_waits_for_a_key_another_audit_is_evaluating(tmp_path, monkeypatch):
    """A take phase A did not see (prefetched = {}) that a concurrent audit is evaluating right now: phase B waits for
    that audit's stored result within the claim budget instead of evaluating it a second time."""
    calls = _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    args = _args(proj)
    first = cli._qc_prefetch(args, {})
    store = proj / cli.QC_EVAL_STORE_DIR
    for key in first:
        (store / f"{key}.json").unlink()
    held = {key: cli._qc_claim(store, key) for key in first}

    def holder():
        time.sleep(0.4)
        for key, fd in held.items():
            cli._write_json_atomic(store / f"{key}.json", {"engine_version": cli.QC_ENGINE_VERSION,
                                                           "result": first[key]})
            cli._qc_release(store, key, fd)
    t = threading.Thread(target=holder)
    calls.clear()
    t.start()
    stats = {}
    try:
        assert cli._qc_audit(args, stats, {}, claim_deadline=time.monotonic() + 30) == 0
    finally:
        t.join()
    assert calls == [] and stats["qc_eval_waited"] == 2 and stats["qc_claim_timeout"] == 0
    assert set(_audit(proj)["per_shot_qc"]) == set(sids)
    assert list(store.glob("*.json")) == []


def test_a_clip_rewritten_while_evaluated_is_not_stored(tmp_path, monkeypatch):
    """The key is the clip's content: a path rewritten during evaluation (another take copied over it) gives a result
    for other bytes, which is dropped (phase B evaluates the current file under the lock)."""
    calls = _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    real = FilmQCEngine.evaluate_generated_clip

    def rewriting(clip_path, **kw):
        res = real(clip_path, **kw)
        data = Path(clip_path).read_bytes()
        if data.startswith(b"A1"):
            Path(clip_path).write_bytes(b"Z1" + data[2:])
        return res
    monkeypatch.setattr(FilmQCEngine, "evaluate_generated_clip", staticmethod(rewriting))
    stats = {}
    got = cli._qc_prefetch(_args(proj), stats)
    assert len(got) == 1 and stats["qc_prefetch_changed"] == 1 and stats["qc_prefetch_evaluated"] == 1
    assert len(list((proj / cli.QC_EVAL_STORE_DIR).glob("*.json"))) == 1
    assert sorted(t for t, _ in calls) == ["A1", "B1"]


def test_full_with_flag_on_skips_phase_a_but_still_waits_on_held_keys(tmp_path, monkeypatch):
    """`--full` ignores the cache (no phase A) but another audit's phase A runs unlocked: phase B still claims each
    key, so a key that audit is evaluating is awaited, not evaluated a second time; the report is written atomically."""
    calls = _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    first = cli._qc_prefetch(_args(proj), {})
    store = proj / cli.QC_EVAL_STORE_DIR
    for key in first:
        (store / f"{key}.json").unlink()
    held = {key: cli._qc_claim(store, key) for key in first}

    def holder():
        time.sleep(0.4)
        for key, fd in held.items():
            cli._write_json_atomic(store / f"{key}.json", {"engine_version": cli.QC_ENGINE_VERSION,
                                                           "result": first[key]})
            cli._qc_release(store, key, fd)
    monkeypatch.setattr(cli, "_qc_prefetch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("phase A ran")))
    atomic = []
    real_shared = cli._qc_write_json_shared
    monkeypatch.setattr(cli, "_qc_write_json_shared", lambda p, d, **k: (atomic.append(Path(p).name),
                                                                          real_shared(p, d, **k))[1])
    t = threading.Thread(target=holder)
    calls.clear()
    t.start()
    try:
        assert _run(proj, "--full") == 0
    finally:
        t.join()
    assert calls == [] and set(_audit(proj)["per_shot_qc"]) == set(sids)
    assert "qc_audit_report.json" in atomic and cli.QC_AUDIT_CACHE_FILE in atomic


def test_full_audit_cleanup_never_drops_a_claim_that_is_held(tmp_path):
    """An old claim file (left by a crash) re-locked by a live audit keeps its old mtime: the orphan cleanup must not
    unlink it (on POSIX a new claimant would then lock a fresh file at the same path and evaluate the key twice)."""
    store = tmp_path / "p" / cli.QC_EVAL_STORE_DIR
    store.mkdir(parents=True)
    old = time.time() - 2 * cli.QC_STORE_ORPHAN_S
    for name in ("held.claim", "free.claim", "orphan.json"):
        (store / name).write_bytes(b"")
        os.utime(store / name, (old, old))
    fd = cli._qc_claim(store, "held")
    assert fd is not None
    try:
        cli._qc_store_cleanup(tmp_path / "p", set(), True)
        assert (store / "held.claim").exists()
        assert not (store / "free.claim").exists() and not (store / "orphan.json").exists()
    finally:
        cli._qc_release(store, "held", fd)


# ---- crash / resume ------------------------------------------------------------------------------------------------------
_CRASH = r"""
import os, sys, time
from pathlib import Path
import muse_studio.cli as cli
from muse_studio.core.film_qc_engine import FilmQCEngine
def fake(clip_path, shot_spec=None, min_duration_s=3.0, strip_output_path=None, **kw):
    tag = Path(clip_path).read_bytes()[:8].rstrip(b"\x00").decode()
    if tag == "B1":
        time.sleep(1.0)
        os._exit(17)   # killed mid-evaluation, its claim still held
    return {"verdict": "PASS", "defects": [], "metrics": {"quality_score": 80.0}}
FilmQCEngine.evaluate_generated_clip = staticmethod(fake)
FilmQCEngine.get_whisper_model = classmethod(lambda cls, *a, **k: None)
cli.main(["qc-audit", sys.argv[1], "--no-ui-sync"])
"""


def test_a_crash_mid_phase_a_is_resumed_without_re_evaluating_and_its_claim_is_free(tmp_path, monkeypatch):
    proj, sids = _project(tmp_path / "p", flag=True)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    cp = subprocess.run([sys.executable, "-c", _CRASH, str(proj)], env=env, capture_output=True, timeout=300)
    assert cp.returncode == 17, cp.stderr.decode(errors="replace")[-2000:]
    assert not (proj / "qc_audit_report.json").exists()
    store = proj / cli.QC_EVAL_STORE_DIR
    assert len(list(store.glob("*.json"))) == 1   # A1 finished before the crash
    calls = _stub_eval(monkeypatch)
    assert _run(proj) == 0
    assert calls == [("B1", sids[1])], calls   # A1 came from the store; B1's dead claim did not block
    assert set(_audit(proj)["per_shot_qc"]) == set(sids)
    assert list(store.glob("*.json")) == []


def test_a_crash_in_phase_b_keeps_the_prefetched_results(tmp_path, monkeypatch):
    calls = _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    real = cli._qc_audit

    def crash(*a, **k):
        raise RuntimeError("killed under the lock")
    monkeypatch.setattr(cli, "_qc_audit", crash)
    with pytest.raises(RuntimeError):
        _run(proj)
    assert len(calls) == 2 and not (proj / "qc_audit_report.json").exists()
    monkeypatch.setattr(cli, "_qc_audit", real)
    calls.clear()
    assert _run(proj) == 0
    assert calls == [] and set(_audit(proj)["per_shot_qc"]) == set(sids)
    assert _audit(proj)["qc_cache"]["evaluated"] == 2


# ---- UI projection (ON): one at a time, atomic ---------------------------------------------------------------------------
def test_ui_projection_waits_for_the_ui_lock_and_writes_valid_json_when_on(tmp_path, monkeypatch):
    _stub_eval(monkeypatch)
    proj, sids = _project(tmp_path / "p", flag=True)
    assert _run(proj) == 0
    ui = tmp_path / "ui_projects"
    monkeypatch.setattr(cli, "PROJECTS_DIR", ui)
    monkeypatch.setattr(cli, "UI_SYNC_LOCK_WAIT_S", 0.4)
    ui.mkdir()
    fd = os.open(str(ui / ".proj_test.ui.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        assert cli._os_trylock(fd)   # another projection of this project is running
        with pytest.raises(TimeoutError):
            cli.sync_project_to_web_ui(proj, "proj_test")
        cli._os_unlock(fd)
    finally:
        os.close(fd)
    out = [None, None]

    def one(i):
        out[i] = cli.sync_project_to_web_ui(proj, "proj_test")
    ts = [threading.Thread(target=one, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert out[0] == out[1] and out[0] is not None
    doc = json.loads(Path(out[0]).read_text(encoding="utf-8"))   # whole JSON, never a torn write
    assert isinstance(doc, dict)
