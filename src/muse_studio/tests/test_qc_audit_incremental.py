"""qc-audit is incremental: a candidate's QC result is cached on (engine version, clip SHA-256, shot record, render
fingerprint, min duration); only uncached candidates are evaluated, `--full` re-evaluates everything, and the project
lock is waited for (bounded) instead of refusing at once. The engine is stubbed: no ffmpeg, no ASR, no provider."""
import json
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core import stage_timings
from muse_studio.core.autoprod_orchestrator import SessionConflictError, SessionLock, _render_fingerprint
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.tests.test_parallel_pool_nx6 import _seed_manifest_project
from muse_studio.tests.test_review6_fixes import _audit, _make_batch, _shots


def _counting_eval(monkeypatch, scores):
    """Stub evaluate_generated_clip: score by the clip's leading tag; records (tag, shot_id) per call."""
    calls = []

    def fake(clip_path, shot_spec=None, min_duration_s=3.0, strip_output_path=None, **kw):
        tag = Path(clip_path).read_bytes()[:8].rstrip(b"\x00").decode()
        calls.append((tag, (shot_spec or {}).get("shot_id")))
        score = scores.get(tag)
        if score is None:
            return {"verdict": "REJECT", "defects": ["BLUR"], "metrics": {"quality_score": 0.0}}
        return {"verdict": "PASS", "defects": [], "metrics": {"quality_score": score}}

    monkeypatch.setattr(FilmQCEngine, "evaluate_generated_clip", staticmethod(fake))
    monkeypatch.setattr(FilmQCEngine, "get_whisper_model", classmethod(lambda cls, *a, **k: None))
    return calls


def _verdicts(proj: Path):
    out = {}
    for sid, rec in _audit(proj)["per_shot_qc"].items():
        out[sid] = (rec.get("verdict"), rec.get("candidate_path"), rec.get("take"),
                    sorted((c["candidate_path"], c["verdict"], c.get("quality_score")) for c in rec["candidates"]))
    return out


def _project(tmp_path: Path):
    """Two shots, each with one current-design batch take (tags A1 / B1)."""
    proj = _seed_manifest_project(tmp_path / "proj", num_shots=2)
    shots = _shots(proj)
    sids = sorted(shots)
    clips = {}
    for sid, tag, bid in zip(sids, (b"A1", b"B1"), ("POOL_A_R01_B01", "POOL_B_R01_B01")):
        clips[sid] = _make_batch(proj, bid, sid, tag, fingerprint=_render_fingerprint(shots[sid], False))
    return proj, sids, clips


def _run(proj: Path, capsys, *extra) -> int:
    rc = cli.main(["qc-audit", str(proj), *extra])
    capsys.readouterr()
    return rc


SCORES = {"A1": 80.0, "B1": 70.0, "A2": 90.0, "B2": 75.0}


# ---- (a) an unchanged second run evaluates nothing and reports the same verdicts ----------------------------------
def test_second_run_unchanged_evaluates_zero(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert sorted(calls) == sorted([("A1", sids[0]), ("B1", sids[1])])
    first = _verdicts(proj)
    assert _audit(proj)["qc_cache"]["evaluated"] == 2

    calls.clear()
    assert _run(proj, capsys) == 0  # the canonical verified_clips copies are new candidates now, byte-identical
    assert calls == [], f"unchanged candidates were evaluated again: {calls}"
    second = _verdicts(proj)
    cache = _audit(proj)["qc_cache"]
    assert cache["evaluated"] == 0 and cache["reused"] == 4 and cache["full"] is False

    calls.clear()
    assert _run(proj, capsys) == 0
    assert calls == []
    third = _verdicts(proj)
    assert third == second, "a fully cached run changed the per-shot result"
    for sid in sids:  # the first audit had no canonical copies yet: same verdict and take, and its candidates remain
        assert first[sid][0] == third[sid][0] and first[sid][2] == third[sid][2]
        assert set(first[sid][3]) <= set(third[sid][3])
    rows = [r for r in stage_timings.read_rows(proj) if r.get("stage") == "qc_audit"]
    assert [(r.get("qc_evaluated"), r.get("qc_reused")) for r in rows] == [(2, 0), (0, 4), (0, 4)]


def test_cached_run_matches_full_run(tmp_path: Path, monkeypatch, capsys):
    proj, _, _ = _project(tmp_path)
    _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert _run(proj, capsys) == 0
    cached_report = _audit(proj)
    assert _run(proj, capsys, "--full") == 0
    full_report = _audit(proj)
    for key in ("per_shot_qc", "passed_clips", "failed_or_missing", "render_fingerprints"):
        assert cached_report.get(key) == full_report.get(key), key


# ---- (b) a changed clip / changed shot field / bumped engine version re-evaluates only what changed ----------------
def test_changed_clip_sha_reevaluates_only_that_candidate(tmp_path: Path, monkeypatch, capsys):
    proj, sids, clips = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert _run(proj, capsys) == 0
    calls.clear()
    clips[sids[1]].write_bytes(b"B2" + b"\x00" * (110 * 1024))  # new bytes for shot 2's batch take
    assert _run(proj, capsys) == 0
    assert calls == [("B2", sids[1])]
    assert _audit(proj)["qc_cache"]["evaluated"] == 1


def test_changed_dialogue_reevaluates_only_that_shot(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert _run(proj, capsys) == 0
    calls.clear()
    mpath = proj / "shots_manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    for s in manifest["shots"]:
        if s["shot_id"] == sids[0]:
            s["dialogue"] = "We leave at dawn."
            new_fp = _render_fingerprint(s, False)
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    sidecar = proj / "BATCHES_V2" / "POOL_A_R01_B01" / "render_fingerprints.json"
    sidecar.write_text(json.dumps({"batch_id": "POOL_A_R01_B01", "shots": {sids[0]: new_fp}}), encoding="utf-8")
    assert _run(proj, capsys) == 0
    # Only shot 1's take is evaluated again (its canonical copy is of the old design now); shot 2 is untouched.
    assert calls == [("A1", sids[0])]
    assert _audit(proj)["qc_cache"]["evaluated"] == 1


def test_bumped_engine_version_reevaluates(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert _run(proj, capsys) == 0
    calls.clear()
    monkeypatch.setattr(cli, "QC_ENGINE_VERSION", cli.QC_ENGINE_VERSION + "-bumped")
    assert _run(proj, capsys) == 0
    assert sorted(calls) == sorted([("A1", sids[0]), ("B1", sids[1])])
    assert _audit(proj)["qc_cache"]["engine_version"].endswith("-bumped")
    calls.clear()
    assert _run(proj, capsys) == 0
    assert calls == []


# ---- (c) --full re-evaluates every candidate ------------------------------------------------------------------------
def test_full_reevaluates_all(tmp_path: Path, monkeypatch, capsys):
    proj, sids, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    assert _run(proj, capsys) == 0
    assert _run(proj, capsys) == 0
    calls.clear()
    assert _run(proj, capsys, "--full") == 0
    # 4 candidates (2 batch takes + 2 canonical copies); byte-identical copies of one shot share one evaluation
    assert sorted(calls) == sorted([("A1", sids[0]), ("B1", sids[1])])
    cache = _audit(proj)["qc_cache"]
    assert cache["full"] is True and cache["evaluated"] == 2 and cache["reused"] == 2


def test_corrupt_cache_file_is_ignored(tmp_path: Path, monkeypatch, capsys):
    proj, _, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    (proj / cli.QC_AUDIT_CACHE_FILE).write_text("{not json", encoding="utf-8")
    assert _run(proj, capsys) == 0
    assert len(calls) == 2
    assert json.loads((proj / cli.QC_AUDIT_CACHE_FILE).read_text(encoding="utf-8"))["entries"]


# ---- (d) lock: wait then succeed; timeout -> exit 3 -------------------------------------------------------------------
class _FakeLock:
    """SessionLock stand-in whose acquire() is refused `busy` times before it succeeds."""
    busy = 0
    acquired = 0
    released = 0

    def __init__(self, project_dir, session_tag="autoprod"):
        self.session_tag = session_tag

    def acquire(self):
        if _FakeLock.busy > 0:
            _FakeLock.busy -= 1
            raise SessionConflictError("held by pool_videos (pid 1)")
        _FakeLock.acquired += 1

    def release(self):
        _FakeLock.released += 1


@pytest.fixture
def fake_lock(monkeypatch):
    _FakeLock.busy, _FakeLock.acquired, _FakeLock.released = 0, 0, 0
    monkeypatch.setattr(cli, "SessionLock", _FakeLock)
    return _FakeLock


def test_lock_wait_backoff_is_bounded(fake_lock):
    fake_lock.busy = 8
    now = [0.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    lock, waited = cli._acquire_lock_with_wait(Path("."), "qc_audit", 600.0, sleep=sleep, clock=lambda: now[0])
    assert isinstance(lock, _FakeLock) and fake_lock.acquired == 1
    assert sleeps == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]
    assert waited == sum(sleeps)


def test_lock_wait_times_out(fake_lock):
    fake_lock.busy = 10 ** 6
    now = [0.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    with pytest.raises(SessionConflictError):
        cli._acquire_lock_with_wait(Path("."), "qc_audit", 45.0, sleep=sleep, clock=lambda: now[0])
    assert sum(sleeps) == pytest.approx(45.0) and fake_lock.acquired == 0


def test_qc_audit_waits_for_lock_then_succeeds(tmp_path: Path, monkeypatch, capsys, fake_lock):
    proj, _, _ = _project(tmp_path)
    _counting_eval(monkeypatch, SCORES)
    fake_lock.busy = 1  # refused once, then free after the first 1 s backoff
    rc = cli.main(["qc-audit", str(proj)])
    err = capsys.readouterr().err
    assert rc == 0 and "project lock busy" in err
    assert fake_lock.acquired == 1 and fake_lock.released == 1
    row = [r for r in stage_timings.read_rows(proj) if r.get("stage") == "qc_audit"][-1]
    assert row.get("exit_code") == 0 and row.get("lock_wait_s", 0) >= 0.9


def test_qc_audit_lock_timeout_exits_3(tmp_path: Path, monkeypatch, capsys, fake_lock):
    proj, _, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    fake_lock.busy = 10 ** 6
    rc = cli.main(["qc-audit", str(proj), "--lock-wait-s", "0"])
    assert rc == 3 and "qc-audit refused" in capsys.readouterr().err
    assert calls == [] and not (proj / "qc_audit_report.json").exists()
    row = [r for r in stage_timings.read_rows(proj) if r.get("stage") == "qc_audit"][-1]
    assert row.get("exit_code") == 3


def test_qc_audit_real_lock_held_refuses_after_wait(tmp_path: Path, monkeypatch, capsys):
    proj, _, _ = _project(tmp_path)
    calls = _counting_eval(monkeypatch, SCORES)
    with SessionLock(proj, session_tag="pool_videos"):
        rc = cli.main(["qc-audit", str(proj), "--lock-wait-s", "1.5"])
    assert rc == 3 and "project lock busy" in capsys.readouterr().err
    assert calls == []
