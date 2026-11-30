"""SPEED WP S2 (qc_parallel_v1): N lane-qc workers run the QC of different waves at once, never two on one job dir.
OFF = one lane-qc thread, plan dict unchanged. Fake runners only: no broker, no browser, no provider."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from film_pipeline.agentic import lane_runner as LR
from test_lane_runner import make_plan, run, states_of, wave
from test_s1_autopilot import World, _no_real_probe_db  # noqa: F401  (autouse fixture re-exported)
from test_wp1_qc_async import DEFERRED, QcFake, _job, _prior_state


class ConcFake(QcFake):
    """Records how many plain QC intakes run at once (overall and per job); each holds for `hold` seconds, or until
    `barrier` (when set) is passed by every party."""

    def __init__(self, hold: float = 0.15, barrier: threading.Barrier = None) -> None:
        super().__init__()
        self.hold, self.barrier = hold, barrier
        self.live: Dict[str, int] = {}
        self.max_live = 0
        self.max_per_job = 0
        self.barrier_ok: List[bool] = []
        self.threads: set = set()

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "film_pipeline.cli" and a[3:5] == ["lane", "intake"] and "--lane-exit-code" not in a:
            jd = _job(a)
            with self.lock:
                self.live[jd] = self.live.get(jd, 0) + 1
                self.max_live = max(self.max_live, sum(self.live.values()))
                self.max_per_job = max(self.max_per_job, self.live[jd])
                self.threads.add(threading.current_thread().name)
            try:
                if self.barrier is not None:
                    try:
                        self.barrier.wait()
                        self.barrier_ok.append(True)
                    except threading.BrokenBarrierError:
                        self.barrier_ok.append(False)
                else:
                    time.sleep(self.hold)
                return super().__call__(argv, cwd, env, stdin_text, err_path)
            finally:
                with self.lock:
                    self.live[jd] -= 1
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def _bible(plan_tmp: Path, on: bool) -> None:
    muse = plan_tmp / "muse"
    muse.mkdir(exist_ok=True)
    (muse / "story_bible.json").write_text(json.dumps({"world_rules": {"qc_parallel_v1": on}}), encoding="utf-8")


@pytest.fixture(autouse=True)
def _reprobe_off(monkeypatch):
    """These tests pin the plan dict of the flag-OFF shape; the parallel re-probe (default ON since slice2 fixes) adds
    ``world_rules.send_pacing_v1`` to it, which is not what they test."""
    monkeypatch.setenv("AFP_PACING_REPROBE_V1", "0")


# ---- plan --------------------------------------------------------------------------------------------------------------
def test_flag_off_leaves_the_plan_dict_unchanged(tmp_path):
    base = make_plan(tmp_path, [wave("v1")], qc_async=True)
    assert "qc_workers" not in base and "world_rules" not in base
    _bible(tmp_path, False)
    assert make_plan(tmp_path, [wave("v1")], qc_async=True) == base
    assert make_plan(tmp_path, [wave("v1")], qc_async=True, qc_workers=5) == base   # ignored when off
    assert LR._qc_parallel_on(base) is False


def test_flag_from_the_story_bible_only(tmp_path):
    _bible(tmp_path, True)
    p = make_plan(tmp_path, [wave("v1")], qc_async=True)
    assert p["world_rules"] == {"qc_parallel_v1": True} and p["qc_workers"] == LR.QC_WORKERS_DEFAULT
    p = make_plan(tmp_path, [wave("v1")], world_rules={"speed_t_v1": True}, qc_workers=2)
    assert p["world_rules"] == {"speed_t_v1": True, "qc_parallel_v1": True} and p["qc_workers"] == 2
    # the plan's own world_rules never turn it on: qc-audit reads only the bible, both must agree
    _bible(tmp_path, False)
    p = make_plan(tmp_path, [wave("v1")], world_rules={"speed_t_v1": True, "qc_parallel_v1": True}, qc_workers=2)
    assert "qc_workers" not in p and p["world_rules"] == {"speed_t_v1": True} and LR._qc_parallel_on(p) is False


@pytest.mark.parametrize("bad", [0, 9, True, 2.0, "3"])
def test_bad_qc_workers_rejected_when_on(tmp_path, bad):
    _bible(tmp_path, True)
    with pytest.raises(LR.PlanError):
        make_plan(tmp_path, [wave("v1")], qc_workers=bad)


# ---- workers -----------------------------------------------------------------------------------------------------------
def test_two_waves_qc_in_parallel_when_on(tmp_path):
    _bible(tmp_path, True)
    fake = ConcFake(barrier=threading.Barrier(2, timeout=10))
    plan = make_plan(tmp_path, [wave("v1"), wave("v2")], accounts=("A", "B"), qc_async=True)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "DONE", "v2": "DONE"}
    assert fake.barrier_ok == [True, True], "the two waves' QC never ran at the same time"
    assert fake.max_live == 2 and fake.max_per_job == 1
    assert fake.threads <= {f"lane-qc-{n}" for n in range(1, LR.QC_WORKERS_DEFAULT + 1)}
    assert sorted(_job(c["argv"]) for c in fake.of("qc")) == ["v1", "v2"]   # each wave QC'd once
    assert out["waves"]["v1"]["qc_intake_code"] == "OK" and out["waves"]["v2"]["qc_intake_code"] == "OK"


def test_qc_stays_serial_when_off(tmp_path):
    fake = ConcFake(hold=0.2)
    plan = make_plan(tmp_path, [wave("v1"), wave("v2"), wave("v3")], accounts=("A", "B", "C"), qc_async=True)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "DONE", "v2": "DONE", "v3": "DONE"}
    assert fake.max_live == 1 and fake.threads == {"lane-qc"}


def test_qc_workers_cap_concurrency(tmp_path):
    _bible(tmp_path, True)
    fake = ConcFake(hold=0.3)
    waves = [wave(f"v{i}") for i in range(1, 5)]
    plan = make_plan(tmp_path, waves, accounts=("A", "B", "C", "D"), qc_async=True, qc_workers=2)
    out = run(plan, fake)
    assert set(states_of(out).values()) == {"DONE"}
    assert fake.max_live <= 2 and fake.max_per_job == 1
    assert sorted(_job(c["argv"]) for c in fake.of("qc")) == ["v1", "v2", "v3", "v4"]


def test_pick_never_takes_a_job_dir_in_flight(tmp_path):
    _bible(tmp_path, True)
    plan = make_plan(tmp_path, [wave("v1"), wave("k1", "stills")], qc_async=True)
    r = LR.LaneRunner(plan, runner=QcFake(), sleep=lambda s: None, base_env={})
    r._qc_queue = [{"wid": "k1", "jd": "jA", "bg": True}, {"wid": "v1", "jd": "jA", "bg": False},
                   {"wid": "k1", "jd": "jB", "bg": True}]
    first = r._qc_pick()
    assert first == {"wid": "v1", "jd": "jA", "bg": False}   # wave item before background items
    assert r._qc_pick() == {"wid": "k1", "jd": "jB", "bg": True}   # jA is in flight: skipped
    assert r._qc_pick() is None and r._qc_queue == [{"wid": "k1", "jd": "jA", "bg": True}]
    r._qc_inflight.discard("jA")
    assert r._qc_pick() == {"wid": "k1", "jd": "jA", "bg": True}


def test_resume_requeues_a_qc_pending_wave_once_when_on(tmp_path):
    _bible(tmp_path, True)
    plan = make_plan(tmp_path, [wave("v1"), wave("v2")], accounts=("A",), qc_async=True, resume=True)
    custody = tmp_path / "custody.json"
    custody.write_text(json.dumps({"ok": True, "code": "OK", "state": "SETTLED", "post": DEFERRED}), encoding="utf-8")
    _prior_state(tmp_path, plan, "v1", str(custody))
    fake = ConcFake(hold=0.05)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "DONE", "v2": "DONE"}
    assert out["waves"]["v1"]["qc_intake_code"] == "OK"
    qcs = [_job(c["argv"]) for c in fake.of("qc")]
    assert qcs.count("v1") == 1 and fake.max_per_job == 1
    assert not [c for c in fake.of("pool_runner") if "job-v1" in " ".join(c["argv"])]   # v1 never resent
    state = json.loads((Path(plan["logs_dir"]) / "runner_state.json").read_text(encoding="utf-8"))
    assert state["waves"]["v1"]["state"] == "DONE"


# ---- runner_state.json with N QC threads -------------------------------------------------------------------------------
def test_an_older_state_snapshot_never_replaces_a_newer_one_when_on(tmp_path):
    _bible(tmp_path, True)
    plan = make_plan(tmp_path, [wave("v1")], qc_async=True)
    r = LR.LaneRunner(plan, runner=QcFake(), sleep=lambda s: None, base_env={})
    r.logs.mkdir(parents=True, exist_ok=True)
    seq = iter(range(1, 100))
    r.summary = lambda: {"n": next(seq)}

    class GateLock:   # holds the first saver (snapshot 1) back until the second saver (snapshot 2) has written
        def __init__(self) -> None:
            self.lock, self.go = threading.Lock(), threading.Event()

        def __enter__(self):
            if threading.current_thread().name == "slow-saver":
                assert self.go.wait(5)
            self.lock.acquire()

        def __exit__(self, *a):
            self.lock.release()
    gate = GateLock()
    r._save_lock = gate
    t = threading.Thread(target=r._save_state, name="slow-saver")
    t.start()
    deadline = time.monotonic() + 5
    while r._save_seq < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert r._save_state() is True   # snapshot 2, written
    gate.go.set()
    t.join(5)
    state = json.loads((Path(plan["logs_dir"]) / "runner_state.json").read_text(encoding="utf-8"))
    assert state == {"n": 2} and r._saved_seq == 2   # snapshot 1 arrived late and was dropped


def test_state_save_is_unchanged_when_off(tmp_path):
    plan = make_plan(tmp_path, [wave("v1")], qc_async=True)
    r = LR.LaneRunner(plan, runner=QcFake(), sleep=lambda s: None, base_env={})
    r.logs.mkdir(parents=True, exist_ok=True)
    r.summary = lambda: {"n": 1}
    r._save_state_serialized = lambda: (_ for _ in ()).throw(AssertionError("serialized path used when off"))
    assert r._save_state() is True
    assert json.loads((Path(plan["logs_dir"]) / "runner_state.json").read_text(encoding="utf-8")) == {"n": 1}


# ---- intake scoped qc-audit timeout (closes the S2 open Medium) ----------------------------------------------------
def test_scoped_qc_timeout_scales_with_workers_only_when_on(monkeypatch, tmp_path):
    import subprocess as sp
    from film_pipeline.agentic import lane_intake as LI
    seen: dict = {}

    def fake_run(argv, **kw):
        seen["timeout"] = kw.get("timeout")
        return sp.CompletedProcess(argv, 0, "ok\n", "")
    monkeypatch.setattr(LI.subprocess, "run", fake_run)
    assert LI.qc_scoped_timeout(6) == LI.qc_scoped_timeout(6, 1) == 750          # OFF formula unchanged
    assert LI.qc_scoped_timeout(1, 3) == (90 + 300 + 60) * 3 == 1350
    assert LI.qc_scoped_timeout(6, 3) == LI.STEP_TIMEOUT_S == 1800.0              # capped
    assert LI.QC_PARALLEL_WORKERS == LR.QC_WORKERS_DEFAULT
    (tmp_path / "qc_audit_report.json").write_text(json.dumps({
        "per_shot_qc": {}, "failed_or_missing": [],
        "qc_cache": {"engine_version": LI._qc_engine_version()}}), encoding="utf-8")
    shots = ["S1", "S2", "S3", "S4", "S5", "S6"]
    LI.run_muse_cli("qc-audit", tmp_path, shots=shots)                           # no bible: OFF
    assert seen["timeout"] == 750
    bible = tmp_path / "story_bible.json"
    for rules in ({"qc_parallel_v1": False}, {"qc_parallel_v1": "true"}, {}):
        bible.write_text(json.dumps({"world_rules": rules}), encoding="utf-8")
        LI.run_muse_cli("qc-audit", tmp_path, shots=shots)
        assert seen["timeout"] == 750, rules
    bible.write_text(json.dumps({"world_rules": {"qc_parallel_v1": True}}), encoding="utf-8")
    LI.run_muse_cli("qc-audit", tmp_path, shots=shots)
    assert seen["timeout"] == 1800.0
    LI.run_muse_cli("qc-audit", tmp_path, shots=["S1"])
    assert seen["timeout"] == 1350
    LI.run_muse_cli("qc-audit", tmp_path)                                         # full audit: flat timeout as before
    assert seen["timeout"] == LI.STEP_TIMEOUT_S
