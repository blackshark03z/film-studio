"""Multi-account lane runner (throughput work): work stealing, acquire-before-prepare, requeue instead of drop,
halt, dependencies. Everything runs on a fake command runner: no broker, no browser, no provider, no ~/.afp."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

import pytest

from film_pipeline.agentic import lane_runner as LR

TOKEN = uuid4().hex  # Unique redaction sentinel for this fake broker process.


@pytest.fixture(autouse=True)
def _host_free_space_is_not_an_input(monkeypatch):
    """The D21 gate refuses a wave below a 5 GB floor and, by default, probes the REAL drive of the scratch dirs. A run on
    a nearly full host (or beside other pytest runs) then refused every wave (NOT_RUN, stop_reason LOW_DISK) and ~150
    tests failed that pass alone. Every runner these tests build without its own ``disk_probe`` sees a roomy drive;
    the tests of the gate itself pass their own probe or ``min_free_gb``."""
    monkeypatch.setattr(LR, "_free_bytes", lambda path: 500 * 1024 ** 3)


class Fake:
    """Command runner that answers each step of the lane flow; ``acquire`` / ``producer`` are overridable."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.lock = threading.Lock()
        self.acquire: Callable[[str, str], Dict[str, Any]] = lambda acct, wave: {
            "ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
        self.producer_rc: Callable[[str, str], int] = lambda acct, wave: 0
        self.prepare_ok = True
        self.spec_ok = True
        self.intake_code = "OK"
        self.intake_extra: Callable[[str, int], Dict[str, Any]] = lambda wave, n: {}   # n = this job's intake call no.
        # whole-response override for an intake call (None = the normal answer), e.g. an ERROR without ``post``
        self.intake_override: Callable[[str, int], Optional[Dict[str, Any]]] = lambda wave, n: None
        # L63 re-probe: accounts-verify exit code, the `muse_studio.lane accounts` rows, and the broker probe answer
        self.verify_rc = 0
        self.rows: Dict[str, Dict[str, Any]] = {}
        self.probe_rc = 0
        self.probes: List[str] = []   # accounts the fake broker holds a fresh probe for (one entry per probe call)
        self.jobs_root = "/jobs"      # where prepare puts the job dirs (a tmp dir when a test writes files into them)

    @staticmethod
    def _opt(argv, name):
        return argv[list(argv).index(name) + 1]

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        mod = a[2]
        verb = a[3] if mod == "film_pipeline.cli" else ""
        sub = a[4] if mod == "film_pipeline.cli" and verb in ("broker", "lane") else ""
        with self.lock:
            self.calls.append({"mod": mod, "verb": verb, "sub": sub, "argv": a, "stdin": stdin_text, "env": dict(env)})
        if mod == "muse_studio.cli" and a[3] == "accounts-verify":
            return self.verify_rc, "[*] verify"
        if mod == "muse_studio.lane" and a[3] == "accounts":
            return 0, json.dumps(list(self.rows.values()))
        if (verb, sub) == ("broker", "probe"):
            with self.lock:
                self.probes.append(self._opt(a, "--account"))
            return self.probe_rc, json.dumps({"ok": self.probe_rc == 0, "code": "OK" if self.probe_rc == 0 else "ERR"})
        if mod == "muse_studio.cli":
            out = {"ok": self.spec_ok, "broker_children": ["K1", "K2"] if self.spec_ok else [],
                   "code": "SPEC" if not self.spec_ok else "OK"}
            return 0, json.dumps(out)
        if (verb, sub) == ("broker", "acquire"):
            acct, lk = self._opt(a, "--account"), self._opt(a, "--lease-key")
            wave = lk.split("-")[2]
            res = self.acquire(acct, wave)
            return 0, json.dumps(res)
        if (verb, sub) == ("lane", "prepare"):
            if not self.prepare_ok:
                return 3, json.dumps({"ok": False, "code": "SHOT_VERSION_BUSY", "reason": "busy"})
            wid = Path(self._opt(a, "--spec")).name.split("-")[0]
            return 0, json.dumps({"ok": True, "job_dir": f"job-{wid}", "job_dir_path": f"{self.jobs_root}/job-{wid}",
                                  "batch_request": f"{self.jobs_root}/job-{wid}/br.json"})
        if mod == "muse_studio.pool_runner":
            acct = self._opt(a, "--account")
            wave = a[4].rsplit("job-", 1)[1]
            return self.producer_rc(acct, wave), ""
        if (verb, sub) == ("lane", "intake"):
            job = self._opt(a, "--job")
            with self.lock:
                n = sum(1 for c in self.calls if c["sub"] == "intake" and self._opt(c["argv"], "--job") == job)
            over = self.intake_override(job.split("job-")[1], n)
            if over is not None:
                return 0, json.dumps(over)
            return 0, json.dumps({"ok": True, "code": self.intake_code, "state": "SETTLED",
                                  "children": [{"slot_id": "s1", "state": "RESULT"}],
                                  **self.intake_extra(job.split("job-")[1], n)})
        if (verb, sub) == ("broker", "release"):
            return 0, json.dumps({"ok": True, "code": "OK"})
        raise AssertionError(f"unexpected command {a}")

    def of(self, sub: str) -> List[Dict[str, Any]]:
        return [c for c in self.calls if c["sub"] == sub or c["mod"].endswith(sub)]


def make_plan(tmp: Path, waves: List[Dict[str, Any]], accounts=("A", "B"), **extra: Any) -> Dict[str, Any]:
    muse = tmp / "muse"
    muse.mkdir(exist_ok=True)
    raw = {"film_root": str(tmp / "film"), "muse_film": str(muse), "muse_tag": "tag", "python": "py",
           "logs_dir": str(tmp / "logs"), "accounts": list(accounts), "waves": waves,
           "backoff_s": 1, "max_wait_s": 5, "max_account_waits": 3, **extra}
    return LR.load_plan(raw)


def wave(wid: str, kind: str = "video", **kw: Any) -> Dict[str, Any]:
    return {"wave_id": wid, "kind": kind, "ids": ["s1", "s2"], **kw}


def run(plan, fake, sleeps=None):
    sl = sleeps if sleeps is not None else []
    return LR.LaneRunner(plan, runner=fake, sleep=lambda s: sl.append(s), base_env={}).run()


def test_happy_path_all_waves_done_across_accounts(tmp_path):
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2"), wave("w3")]), fake)
    assert out["counts"]["DONE"] == 3 and not out["stop_reason"]
    # every wave ran spec -> acquire -> prepare -> producer -> intake, in that order, per wave
    assert len(fake.of("acquire")) == 3 and len(fake.of("prepare")) == 3 and len(fake.of("intake")) == 3
    assert len(fake.of("pool_runner")) == 3
    seq = [c["sub"] or c["mod"] for c in fake.calls]
    assert seq.index("acquire") < seq.index("prepare") < seq.index("muse_studio.pool_runner") < seq.index("intake")


def test_acquire_comes_before_prepare_and_refusal_leaves_no_job(tmp_path):
    fake = Fake()
    fake.acquire = lambda a, w: {"ok": False, "code": "NO_ACCOUNT_LEASE",
                                 "reason": "pinned account A is busy (lease K1 ACTIVE)"} if a == "A" else {
        "ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",), max_account_waits=2), fake)
    assert fake.of("prepare") == []             # no prepared job left behind
    assert out["waves"]["w1"]["state"] == "NOT_RUN"   # reported, never silently dropped


def test_refused_wave_is_taken_by_another_account(tmp_path):
    fake = Fake()
    fake.acquire = lambda a, w: ({"ok": False, "code": "NO_ACCOUNT_LEASE",
                                  "reason": "pinned account A is busy (lease K1 ACTIVE)"} if a == "A" else
                                 {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["counts"]["DONE"] == 2
    assert {w["account"] for w in out["waves"].values()} == {"B"}


def test_quarantined_account_is_retired_and_others_finish(tmp_path):
    fake = Fake()
    fake.acquire = lambda a, w: ({"ok": False, "code": "NO_ACCOUNT_LEASE",
                                  "reason": "pinned account A is busy (lease K9 QUARANTINED_PENDING_RECONCILE)"}
                                 if a == "A" else {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2"), wave("w3")]), fake)
    assert out["counts"]["DONE"] == 3
    assert out["accounts"]["A"]["retired"] and not out["accounts"]["B"]["retired"]


def test_cooldown_is_waited_then_wave_reruns(tmp_path):
    fake = Fake()
    seen = {"n": 0}

    def acq(a, w):
        seen["n"] += 1
        if seen["n"] == 1:
            return {"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": "pinned account A cools down for 30 s"}
        return {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
    fake.acquire = acq
    sleeps: List[float] = []
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",), max_wait_s=100), fake, sleeps)
    assert out["counts"]["DONE"] == 1 and sleeps == [31.0]


def test_prepare_failure_releases_lease_with_token_on_stdin(tmp_path):
    fake = Fake()
    fake.prepare_ok = False
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert out["waves"]["w1"]["state"] == "FAILED"
    (rel,) = fake.of("release")
    assert json.loads(rel["stdin"]) == {"lease_token": TOKEN} and "--token-stdin" in rel["argv"]
    assert fake.of("pool_runner") == []


def test_token_only_on_stdin_and_never_in_logs_or_argv(tmp_path):
    fake = Fake()
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), producer_env={"STUDIO_RUNTIME_MANIFEST": "m.json"})
    run(plan, fake)
    assert all(TOKEN not in " ".join(c["argv"]) for c in fake.calls)
    (prod,) = fake.of("pool_runner")
    assert json.loads(prod["stdin"]) == {"lease_token": TOKEN}
    assert prod["env"]["STUDIO_LANE_MODE"] == "1" and prod["env"]["STUDIO_RUNTIME_MANIFEST"] == "m.json"
    for f in Path(plan["logs_dir"]).iterdir():
        assert TOKEN not in f.read_text(encoding="utf-8"), f.name


def test_dependency_order_and_skip_on_failure(tmp_path):
    fake = Fake()
    fake.producer_rc = lambda a, w: 1 if w == "w1" else 0
    waves = [wave("w1"), wave("w2", after=["w1"]), wave("w3")]
    out = run(make_plan(tmp_path, waves), fake)
    st = {k: v["state"] for k, v in out["waves"].items()}
    assert st == {"w1": "FAILED", "w2": "SKIPPED", "w3": "DONE"}


def test_dependent_waits_for_dependency_then_runs(tmp_path):
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("k1", "stills"), wave("v1", after=["k1"])]), fake)
    assert out["counts"]["DONE"] == 2
    order = [LR.LaneRunner._cmd.__name__ and c["argv"] for c in fake.of("acquire")]
    kinds = [a[a.index("--job-kind") + 1] for a in order]
    assert kinds == ["stills", "video"]


def test_halt_stops_new_waves_but_lets_running_finish(tmp_path):
    fake = Fake()
    fake.producer_rc = lambda a, w: LR.EXIT_HALTED if w == "w1" else 0
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2", after=["w1"])], accounts=("A",)), fake)
    assert out["stop_reason"] and out["waves"]["w2"]["state"] in ("SKIPPED", "NOT_RUN")
    assert len(fake.of("intake")) == 1          # the running wave still got its intake


def test_halt_refusal_at_acquire_requeues_and_stops(tmp_path):
    fake = Fake()
    fake.acquire = lambda a, w: {"ok": False, "code": "PRODUCTION_HALT", "reason": "halted"}
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["stop_reason"].startswith("PRODUCTION_HALT")
    assert out["counts"]["DONE"] == 0 and out["counts"]["NOT_RUN"] == 2 and fake.of("prepare") == []


def test_wave_fatal_acquire_code_fails_wave_only(tmp_path):
    fake = Fake()
    fake.acquire = lambda a, w: ({"ok": False, "code": "TAKE_REUSED", "reason": "x"} if w == "w1" else
                                 {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["waves"]["w1"]["state"] == "FAILED" and out["waves"]["w2"]["state"] == "DONE"


def test_pinned_wave_only_runs_on_its_accounts(tmp_path):
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1", accounts=["B"]), wave("w2", accounts=["B"])]), fake)
    assert {w["account"] for w in out["waves"].values()} == {"B"}


def test_pre_gate_failure_fails_wave_before_spec(tmp_path):
    fake = Fake()
    raw_wave = wave("w1", pre=["py", "-m", "film_pipeline.cli", "x"])

    def runner(argv, cwd, env, stdin, err):
        if list(argv)[3] == "x":
            return 1, ""
        return fake(argv, cwd, env, stdin, err)
    plan = make_plan(tmp_path, [raw_wave], accounts=("A",))
    out = LR.LaneRunner(plan, runner=runner, sleep=lambda s: None, base_env={}).run()
    assert out["waves"]["w1"]["state"] == "FAILED" and fake.calls == []


def test_timing_rows_and_state_file_written(tmp_path):
    fake = Fake()
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    run(plan, fake)
    rows = [json.loads(x) for x in (Path(plan["muse_film"]) / "timings.jsonl").read_text("utf-8").splitlines()]
    stages = [r["stage"] for r in rows]
    for s in ("lane_spec", "lane_acquire", "lane_prepare", "lane_producer", "lane_intake", "lane_run"):
        assert s in stages
    assert all(r["schema"] == 1 for r in rows)
    state = json.loads((Path(plan["logs_dir"]) / "runner_state.json").read_text("utf-8"))
    assert state["counts"]["DONE"] == 1


@pytest.mark.parametrize("bad", [
    {"waves": [wave("a", after=["zz"])]},
    {"waves": [wave("a", after=["b"]), wave("b", after=["a"])]},
    {"waves": [wave("a"), wave("a")]},
    {"waves": [wave("a", kind="audio")]},
    {"waves": [wave("a", accounts=["Z"])]},
])
def test_bad_plans_rejected(tmp_path, bad):
    with pytest.raises(LR.PlanError):
        make_plan(tmp_path, bad["waves"])


def test_run_plan_exit_codes(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text("{not json", encoding="utf-8")
    out, code = LR.run_plan(p)
    assert code == 2 and out["code"] == "USAGE"


# ---- async submit-then-collect (L47 receipt path) -----------------------------------------------------------------
class AsyncFake(Fake):
    """Producer gives up waiting after submit (rc 1, SUBMITTED_NO_RESULT); recover-result answers per script."""

    def __init__(self) -> None:
        super().__init__()
        self.producer_rc = lambda acct, wave: 1
        self.recover: Callable[[str, int], int] = lambda wave, n: 0   # exit code of recover-result by poll number
        self.reconcile_code = "OK"
        self.polls: Dict[str, int] = {}

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "muse_studio.pool_runner" and a[3] == "recover-result":
            wave = a[4].rsplit("job-", 1)[1]
            with self.lock:
                self.calls.append({"mod": a[2], "verb": "", "sub": "recover-result", "argv": a, "stdin": stdin_text,
                                   "env": dict(env)})
                self.polls[wave] = n = self.polls.get(wave, 0) + 1
            rc = self.recover(wave, n)
            status = {0: "RECOVERED", 3: "NO_RESULT", 4: "BLOCKED"}.get(rc, "UNPACK_FAILED")
            return rc, json.dumps({"status": status})
        if a[2] == "film_pipeline.cli" and a[3] == "lane" and a[4] == "intake" and "--reconcile-late-result" in a:
            with self.lock:
                self.calls.append({"mod": a[2], "verb": "lane", "sub": "reconcile", "argv": a, "stdin": stdin_text,
                                   "env": dict(env)})
            ok = self.reconcile_code == "OK"
            job = self._opt(a, "--job")
            return (0 if ok else 3), json.dumps({"ok": ok, "code": self.reconcile_code, "state": "REGISTERED",
                                                 "children": [{"slot_id": "s1", "state": "REGISTERED"}],
                                                 **self.intake_extra(job.split("job-")[1], 0)})
        return super().__call__(argv, cwd, env, stdin_text, err_path)


@pytest.fixture
def submitted(monkeypatch):
    monkeypatch.setattr(LR.LaneRunner, "_submitted_no_result", staticmethod(lambda jd: True))


def aplan(tmp, waves, **kw):
    return make_plan(tmp, waves, async_collect=True, submit_wait_s=30, collect_interval_s=10, collect_deadline_s=100,
                     **kw)


def test_async_wave_submits_then_collects_through_recover_result(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 3 if n < 3 else 0       # two NO_RESULT polls, then the zip is there
    sleeps: List[float] = []
    out = run(aplan(tmp_path, [wave("w1")], accounts=("A",)), fake, sleeps)
    assert out["counts"]["DONE"] == 1 and out["waves"]["w1"]["collected"] is True
    prod = fake.of("videos") or [c for c in fake.calls if c["argv"][3] == "videos"]
    assert prod[0]["env"]["MUSE_VIDEO_TIMEOUT_S"] == "30" and prod[0]["env"]["MUSE_KF_TIMEOUT_S"] == "30"
    assert len(fake.of("recover-result")) == 3 and len(fake.of("reconcile")) == 1
    assert not fake.of("release")                              # the reconcile settles the lease, no manual release
    assert [a for a in fake.calls if a["mod"] == "muse_studio.pool_runner" and a["argv"][3] == "videos"].__len__() == 1


def test_async_never_resends_while_waiting(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 3 if n < 4 else 0
    run(aplan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    sends = [c for c in fake.calls if c["mod"] == "muse_studio.pool_runner" and c["argv"][3] in ("videos", "keyframes")]
    assert len(sends) == 1 and len(fake.of("acquire")) == 1


def test_async_other_accounts_keep_working_while_one_collects(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 3 if (wave == "w1" and n < 5) else 0
    out = run(aplan(tmp_path, [wave("w1"), wave("w2"), wave("w3")]), fake)
    assert out["counts"]["DONE"] == 3
    assert out["waves"]["w1"]["account"] != out["waves"]["w2"]["account"] or out["waves"]["w1"]["account"] != \
        out["waves"]["w3"]["account"]


def test_async_deadline_reports_uncollected_with_the_manual_commands(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 3
    t = {"now": 0.0}
    plan = aplan(tmp_path, [wave("w1")], accounts=("A",))
    r = LR.LaneRunner(plan, runner=fake, sleep=lambda s: t.__setitem__("now", t["now"] + s),
                      clock=lambda: t["now"], base_env={})
    out = r.run()
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["uncollected"] is True and "lane intake --job" in w1["collect_with"]
    assert out["accounts"]["A"]["retired"]                     # the lease is still held: no new batch on this account
    assert not fake.of("reconcile")


def test_async_blocked_collect_stops_new_waves(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 4
    out = run(aplan(tmp_path, [wave("w1"), wave("w2", after=["w1"])], accounts=("A",)), fake)
    assert out["waves"]["w1"]["state"] == "FAILED" and out["waves"]["w2"]["state"] in ("SKIPPED", "NOT_RUN")
    assert "halt" in out["stop_reason"].lower()


def test_async_reconcile_refused_is_reported_failed(tmp_path, submitted):
    fake = AsyncFake()
    fake.reconcile_code = "RECONCILE_REFUSED"
    out = run(aplan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and "RECONCILE_RECONCILE_REFUSED" in w1["reason"] and w1["collect_with"]


def test_async_off_keeps_the_blocking_flow(tmp_path):
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    prod = [c for c in fake.calls if c["mod"] == "muse_studio.pool_runner"]
    assert "MUSE_VIDEO_TIMEOUT_S" not in prod[0]["env"] and out["counts"]["DONE"] == 1


def test_async_only_a_submitted_no_result_batch_is_collected(tmp_path):
    """A producer failure that is not 'sent, no result' (lane_result missing) is not collected: normal intake."""
    fake = AsyncFake()
    out = run(aplan(tmp_path, [wave("w1")], accounts=("A",)), fake)   # no lane_result.json on disk
    assert out["waves"]["w1"]["state"] == "FAILED" and not fake.of("recover-result")


def test_wave_that_never_gets_an_account_is_reported_not_dropped(tmp_path):
    """The old vchain2.sh rc=13 case: every acquire is refused -> the wave is NOT_RUN with a reason, exit 1."""
    fake = Fake()
    fake.acquire = lambda a, w: {"ok": False, "code": "NO_ACCOUNT_LEASE",
                                 "reason": f"pinned account {a} is busy (lease KX ACTIVE)"}
    out = run(make_plan(tmp_path, [wave("w1")], max_account_waits=2), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "NOT_RUN" and w1["reason"]
    plan_file = tmp_path / "p.json"
    plan_file.write_text(json.dumps({"film_root": "f", "muse_film": str(tmp_path / "muse"), "muse_tag": "t",
                                     "python": "py", "logs_dir": str(tmp_path / "l2"), "accounts": ["A"],
                                     "waves": [wave("w1")], "max_account_waits": 1, "backoff_s": 1}))
    _, code = LR.run_plan(plan_file, runner=fake)
    assert code == 1


def test_parallel_waves_run_on_different_accounts_at_the_same_time(tmp_path):
    fake = Fake()
    gate = threading.Barrier(2, timeout=5)
    seen: List[str] = []

    def prod(acct, w):
        seen.append(acct)
        gate.wait()                      # both producers must be running together or this times out
        return 0
    fake.producer_rc = prod
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["counts"]["DONE"] == 2 and sorted(seen) == ["A", "B"]


# ---- review fixes: custody after an exception, and DONE only on a verified broker settlement -------------------------
class Boom(Fake):
    """Raises (like a failed subprocess start or an unwritable log) at one step of wave w1, once."""

    def __init__(self, at: str) -> None:
        super().__init__()
        self.at, self.fired = at, False

    def _wave_of(self, a):
        verb = a[3] if a[2] == "film_pipeline.cli" else ""
        sub = a[4] if verb in ("broker", "lane") else ""
        if (verb, sub) == ("broker", "acquire"):
            return "acquire", self._opt(a, "--lease-key").split("-")[2]
        if (verb, sub) == ("lane", "prepare"):
            return "prepare", Path(self._opt(a, "--spec")).name.split("-")[0]
        if a[2] == "muse_studio.pool_runner":
            return "producer", a[4].rsplit("job-", 1)[1]
        return "", ""

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        step, wid = self._wave_of(list(argv))
        if step == self.at and wid == "w1" and not self.fired:
            self.fired = True
            with self.lock:
                self.calls.append({"mod": "BOOM", "verb": "", "sub": step, "argv": list(argv), "stdin": stdin_text,
                                   "env": {}})
            raise OSError(f"cannot start {step}")
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_exception_before_producer_releases_the_lease(tmp_path):
    """Proven unsent (prepare blew up after acquire): the lease is released with its token, nothing was sent."""
    fake = Boom("prepare")
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and "RUNNER_ERROR" in w1["reason"]
    assert w1["lease_released"] is True and w1["producer_started"] is False
    (rel,) = fake.of("release")
    assert json.loads(rel["stdin"]) == {"lease_token": TOKEN} and "--token-stdin" in rel["argv"]
    assert out["waves"]["w2"]["state"] == "DONE"
    assert not any(a["retired"] for a in out["accounts"].values())     # unsent + released: the account is fine


def test_provider_quota_out_retires_only_that_account_and_the_other_account_carries_on(tmp_path):
    """Producer exit 8 (Muse reported quota-out): the wave is FAILED, that account stops taking waves, the other
    account's lane keeps running and the runner does not stop."""
    fake = Fake()
    fake.producer_rc = lambda acct, wave: 8 if wave == "w1" else 0
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2"), wave("w3")]), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["producer_rc"] == 8
    assert out["accounts"][w1["account"]]["retired"]
    assert out["waves"]["w2"]["state"] == "DONE" and out["waves"]["w3"]["state"] == "DONE"
    assert {out["waves"][w]["account"] for w in ("w2", "w3")} == {a for a in ("A", "B") if a != w1["account"]}
    assert not out["stop_reason"]


PARK = "pinned account A is out of quota until 2026-11-25 00:00 (the provider reported quota-out) [retry in {n} s]"


def test_classify_quota_park_waits_with_the_remaining_seconds_and_retires_when_untimed():
    assert LR._classify_account_refusal(PARK.format(n=7200)) == ("PARK", 7200.0)
    untimed = "pinned account A is out of quota until 2026-11-25 00:00 (the provider reported quota-out)"
    assert LR._classify_account_refusal(untimed) == ("RETIRE", 0.0)        # an older broker: cannot be timed


def test_a_quota_parked_account_waits_out_the_park_and_takes_the_wave_afterwards(tmp_path):
    """The park outlasts max_account_waits (3) and max_wait_s (5): it is one long wait in chunks, then A is used again."""
    fake = Fake()
    n = {"A": 0}

    def acquire(a, w):
        n["A"] += 1
        if n["A"] <= 8:
            return {"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": PARK.format(n=(9 - n["A"]) * 5)}
        return {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
    fake.acquire = acquire
    sleeps: List[float] = []
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = run(plan, fake, sleeps)
    assert out["counts"]["DONE"] == 1 and not out["accounts"]["A"]["retired"]
    assert sleeps == [5.0] * 8                                              # chunks capped at max_wait_s
    assert {r["status"] for r in timing_rows(plan, "lane_wait")} == {"PARK"}


def test_a_park_longer_than_max_park_s_retires_the_account_and_the_other_account_carries_on(tmp_path):
    fake = Fake()
    fake.acquire = lambda a, w: ({"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": PARK.format(n=7200)} if a == "A" else
                                 {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], max_park_s=3600), fake)
    assert out["counts"]["DONE"] == 2 and "out of quota until" in out["accounts"]["A"]["retired"]
    assert not out["accounts"]["B"]["retired"]


def test_an_untimed_quota_refusal_retires_the_account_at_acquire(tmp_path):
    reason = "pinned account A is out of quota until 2026-11-25 00:00 (the provider reported quota-out)"
    fake = Fake()
    fake.acquire = lambda a, w: ({"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": reason} if a == "A" else
                                 {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["counts"]["DONE"] == 2 and out["accounts"]["A"]["retired"] and not out["accounts"]["B"]["retired"]


def test_exception_at_producer_keeps_custody_runs_intake_and_retires_the_account(tmp_path):
    """The batch may have been sent: no release, no resend; intake classifies the job, the account is retired and the
    report carries the lease key and job dir to reconcile by."""
    fake = Boom("producer")
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["custody_held"] is True and w1["producer_started"] is True
    assert w1["job_dir"] == "job-w1" and w1["lease_key"].endswith("-1") and "job-w1" in w1["reconcile_with"]
    assert fake.of("release") == []
    assert [c["argv"][c["argv"].index("--job") + 1] for c in fake.of("intake")].count("job-w1") == 1
    sent = [c["argv"][4] for c in fake.calls if c["sub"] == "producer" or c["mod"] == "muse_studio.pool_runner"]
    assert sorted(sent) == ["/jobs/job-w1", "/jobs/job-w2"]        # w1 tried once (it raised), never resent
    assert out["accounts"][w1["account"]]["retired"]
    assert out["waves"]["w2"]["state"] == "DONE" and out["waves"]["w2"]["account"] != w1["account"]
    assert TOKEN not in json.dumps(out)


def test_exception_during_acquire_retires_the_account_and_reports_the_lease_key(tmp_path):
    """Acquire may have succeeded without the runner seeing the token: no release possible, report and retire."""
    fake = Boom("acquire")
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["custody_held"] is True and w1["lease_key"] and "acquire outcome" in w1["reconcile_with"]
    assert fake.of("release") == [] and fake.of("prepare") and out["accounts"][w1["account"]]["retired"]
    assert out["waves"]["w2"]["state"] == "DONE"


def test_unsettled_broker_is_retried_through_intake_then_done(tmp_path):
    """post.broker_settled=false once, then true on the idempotent re-intake: DONE, and the producer ran once."""
    fake = Fake()
    fake.intake_extra = lambda wave_id, n: {"post": {"broker_settled": n >= 2}}
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert out["waves"]["w1"]["state"] == "DONE" and not out["accounts"]["A"]["retired"]
    assert len(fake.of("intake")) == 2 and len(fake.of("pool_runner")) == 1


def test_still_unsettled_broker_is_reported_as_a_hold_and_the_account_retired(tmp_path):
    """Never DONE on an unsettled lease; never resend the producer; the other account carries on."""
    fake = Fake()
    fake.intake_extra = lambda wave_id, n: ({"post": {"broker_settled": False, "broker_settle_failures": ["K1: busy"]}}
                                            if wave_id == "w1" else {})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], intake_retries=2), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and "BROKER_UNSETTLED" in w1["reason"] and w1["broker_hold"] == ["K1: busy"]
    assert "lane intake --job job-w1" in w1["reconcile_with"] and w1["lease_key"] and w1["job_dir"] == "job-w1"
    assert len([c for c in fake.of("intake") if c["argv"][c["argv"].index("--job") + 1] == "job-w1"]) == 3
    assert len(fake.of("pool_runner")) == 2                       # one producer per wave, w1 never resent
    assert out["accounts"][w1["account"]]["retired"]
    assert out["waves"]["w2"]["state"] == "DONE" and out["waves"]["w2"]["account"] != w1["account"]


LOCKED = {"ok": False, "code": "ERROR", "reason": "database is locked"}   # an intake error carries no ``post``


def test_hold_survives_a_retry_that_errors_without_post(tmp_path):
    """First intake: broker_settled=false. Every retry: ERROR (SQLite locked), no post. The hold must stand:
    FAILED BROKER_UNSETTLED, the account retired, custody reported, nothing resent."""
    fake = Fake()
    fake.intake_override = lambda wave_id, n: ({"ok": True, "code": "OK", "state": "SETTLED",
                                                "post": {"broker_settled": False}} if n == 1 else dict(LOCKED))
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",), intake_retries=2), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and "BROKER_UNSETTLED" in w1["reason"]
    assert "broker_settled=false" in w1["broker_hold"] and "lane intake --job job-w1" in w1["reconcile_with"]
    assert out["accounts"]["A"]["retired"] and len(fake.of("intake")) == 3 and len(fake.of("pool_runner")) == 1


def test_error_retry_then_positive_settlement_is_done(tmp_path):
    """An ERROR retry is not a settlement, but a later positive one clears the hold."""
    fake = Fake()

    def over(wave_id, n):
        if n == 1:
            return {"ok": True, "code": "OK", "state": "SETTLED", "post": {"broker_settled": False}}
        if n == 2:
            return dict(LOCKED)
        return None
    fake.intake_override = over
    fake.intake_extra = lambda wave_id, n: {"post": {"broker_settled": True}}
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",), intake_retries=2), fake)
    assert out["waves"]["w1"]["state"] == "DONE" and not out["accounts"]["A"]["retired"]


def test_async_unsettled_reconcile_retries_with_plain_intake_not_the_reconcile_flag(tmp_path, submitted):
    """After the first reconcile registered the job, --reconcile-late-result is RECONCILE_NOT_APPLICABLE; the settlement
    retry must be a plain `lane intake --job <jd>` and it settles."""
    fake = AsyncFake()
    fake.intake_extra = lambda wave_id, n: {"post": {"broker_settled": n >= 2}}   # reconcile (n=0) unsettled
    out = run(aplan(tmp_path, [wave("w1")], accounts=("A",), intake_retries=2), fake)
    assert out["waves"]["w1"]["state"] == "DONE" and not out["accounts"]["A"]["retired"]
    assert len(fake.of("reconcile")) == 1
    retries = [c["argv"] for c in fake.calls if c["sub"] == "intake" and "--reconcile-late-result" not in c["argv"]
               and "--lane-exit-code" not in c["argv"]]
    assert retries and all(a[-2:] == ["--job", "job-w1"] for a in retries)


def test_async_collect_is_not_done_while_the_reconcile_is_unsettled(tmp_path, submitted):
    fake = AsyncFake()
    fake.intake_extra = lambda wave_id, n: {"post": {"broker_settled": False}}
    out = run(aplan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and "BROKER_UNSETTLED" in w1["reason"] and out["accounts"]["A"]["retired"]


# ---- V5: automatic resend of failed keyframes ---------------------------------------------------------------------
KF_TEXT = "Correction: Each person appears exactly once in the frame: no twins, doubles or mirror copies of anyone."


def kf_attention(wave_id: str, resend=("KF_S07",), extra_alarms=(), **over: Any) -> Dict[str, Any]:
    alarms = [{"code": "KF_CHECK_FAIL", "detail": "resend " + ", ".join(resend)}, *extra_alarms]
    out = {"ok": True, "code": "ATTENTION", "state": "SETTLED", "qc_state": "DONE", "ui_state": "DONE",
           "children": [{"slot_id": "s1", "state": "RESULT"}], "alarms": alarms, "attention": True,
           "kf_check": {"status": "RUN", "resend": list(resend), "corrections": {i: KF_TEXT for i in resend[:1]}}}
    out.update(over)
    return out


def kf_waves(**kw: Any):
    return [wave("k1", "stills", spec_args=["--take-index", "3", "--quality", "max"], **kw),
            wave("v1", after=["k1"])]


def states_of(out):
    return {k: v["state"] for k, v in out["waves"].items()}


def spec_argv(fake, wave_id):
    return [c["argv"] for c in fake.calls if c["mod"] == "muse_studio.cli" and wave_id in c["argv"]]


def test_kf_only_attention_is_done_and_queues_a_corrected_resend_before_the_video(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w) if w == "k1" else None
    plan = make_plan(tmp_path, kf_waves())
    out = run(plan, fake)
    assert states_of(out) == {"k1": "DONE", "k1_r1": "DONE", "v1": "DONE"} and list(out["waves"]) == ["k1", "k1_r1", "v1"]
    assert out["waves"]["k1"]["kf_resend"] == {"wave_id": "k1_r1", "ids": ["KF_S07"]}
    assert out["waves"]["k1"]["kf_attention_only"] is True
    (argv,) = spec_argv(fake, "k1_r1")
    assert argv[argv.index("--ids") + 1] == "KF_S07" and "--quality" in argv
    assert argv.count("--take-index") == 1 and argv[argv.index("--take-index") + 1] == "4"
    corr = Path(argv[argv.index("--corrections") + 1])
    assert corr.parent == Path(plan["logs_dir"]) and json.loads(corr.read_text("utf-8")) == {"KF_S07": KF_TEXT}
    assert "--corrections" not in spec_argv(fake, "k1")[0]
    kinds = [(c["argv"][c["argv"].index("--job-kind") + 1]) for c in fake.of("acquire")]
    assert kinds == ["stills", "stills", "video"]
    rows = [json.loads(x) for x in (Path(plan["muse_film"]) / "timings.jsonl").read_text("utf-8").splitlines()]
    (row,) = [r for r in rows if r["stage"] == "lane_kf_resend"]
    assert (row["status"], row["wave_id"], row["kind"], row["n"], row["shots"]) == ("QUEUED", "k1", "stills", 1, "KF_S07")
    assert out["waves"]["k1_r1"]["resend_of"] == "k1" and out["waves"]["k1_r1"]["resend_round"] == 1


def test_a_corrections_file_is_cut_to_the_ids_of_the_spec_that_is_run(tmp_path):
    """A pruned wave or an outage resend of some shots: ``spec`` refuses a correction for an unlisted id."""
    runner = LR.LaneRunner.__new__(LR.LaneRunner)
    src = tmp_path / "take_corrections_v1.json"
    src.write_text(json.dumps({"s1": "No zoom.", "s2": "Keep the light."}), encoding="utf-8")
    args = ["--take-index", "3", "--corrections", str(src)]
    out = tmp_path / "v1-p.corrections.json"
    assert runner._spec_args_for_ids(args, ["s1", "s2", "s3"], out) == args and not out.exists()
    cut = runner._spec_args_for_ids(args, ["s2", "s3"], out)
    assert cut[cut.index("--corrections") + 1] == str(out) and cut[cut.index("--take-index") + 1] == "3"
    assert json.loads(out.read_text(encoding="utf-8")) == {"s2": "Keep the light."}
    assert "--corrections" not in runner._spec_args_for_ids(args, ["s3"], tmp_path / "none.json")
    assert runner._spec_args_for_ids(["--take-index", "3"], ["s1"], out) == ["--take-index", "3"]
    src.write_text("{nope", encoding="utf-8")
    assert runner._spec_args_for_ids(args, ["s1"], out) == args    # unreadable: spec refuses it, never dropped


def test_second_failure_is_unresolved_and_the_video_still_runs(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w) if w.startswith("k1") else None
    plan = make_plan(tmp_path, kf_waves())
    out = run(plan, fake)
    assert states_of(out) == {"k1": "DONE", "k1_r1": "DONE", "v1": "DONE"} and "k1_r2" not in out["waves"]
    assert out["waves"]["k1_r1"]["kf_unresolved"] == ["KF_S07"] and "kf_resend" not in out["waves"]["k1_r1"]
    rows = [json.loads(x) for x in (Path(plan["muse_film"]) / "timings.jsonl").read_text("utf-8").splitlines()]
    assert [r["status"] for r in rows if r["stage"] == "lane_kf_resend"] == ["QUEUED", "UNRESOLVED"]


def test_resend_rounds_follow_kf_resend_max(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w) if w.startswith("k1") else None
    out = run(make_plan(tmp_path, kf_waves(), kf_resend_max=2), fake)
    assert states_of(out) == {"k1": "DONE", "k1_r1": "DONE", "k1_r2": "DONE", "v1": "DONE"}
    (argv,) = spec_argv(fake, "k1_r2")
    assert argv[argv.index("--take-index") + 1] == "5"
    assert out["waves"]["k1_r2"]["kf_unresolved"] == ["KF_S07"]


def test_another_alarm_next_to_the_kf_alarm_stays_failed_without_resend(tmp_path):
    fake = Fake()
    other = {"code": "TAKE_REJECTED", "detail": "x"}
    fake.intake_override = lambda w, n: kf_attention(w, extra_alarms=[other]) if w == "k1" else None
    out = run(make_plan(tmp_path, kf_waves()), fake)
    assert states_of(out) == {"k1": "FAILED", "v1": "SKIPPED"}


@pytest.mark.parametrize("over", [{"state": "AMBIGUOUS"}, {"qc_state": "PENDING"}, {"ui_state": "FAILED"},
                                  {"children": [{"slot_id": "s1", "state": "AMBIGUOUS"}]}, {"code": "ERROR"}])
def test_open_custody_or_steps_are_not_kf_only(tmp_path, over):
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w, **over) if w == "k1" else None
    out = run(make_plan(tmp_path, kf_waves()), fake)
    assert states_of(out) == {"k1": "FAILED", "v1": "SKIPPED"}


def test_kf_resend_max_zero_keeps_the_old_behaviour(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w) if w == "k1" else None
    out = run(make_plan(tmp_path, kf_waves(), kf_resend_max=0), fake)
    assert states_of(out) == {"k1": "FAILED", "v1": "SKIPPED"}


def test_a_failed_producer_exit_is_not_rescued_and_video_waves_are_never_resent(tmp_path):
    fake = Fake()
    fake.producer_rc = lambda a, w: 1 if w == "k1" else 0
    fake.intake_override = lambda w, n: kf_attention(w)
    out = run(make_plan(tmp_path, kf_waves()), fake)
    assert states_of(out) == {"k1": "FAILED", "v1": "SKIPPED"}
    fake2 = Fake()
    fake2.intake_override = lambda w, n: kf_attention(w) if w == "v1" else None
    (tmp_path / "b").mkdir()
    out2 = run(make_plan(tmp_path / "b", kf_waves()), fake2)
    assert states_of(out2) == {"k1": "DONE", "v1": "FAILED"}


def test_resend_id_is_unique_and_within_the_wave_id_limit(tmp_path):
    long_id = "k" * 40
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w) if w == long_id else None
    out = run(make_plan(tmp_path, [wave(long_id, "stills"), wave("k" * 38 + "_r", "stills")]), fake)
    new = [k for k in out["waves"] if k not in (long_id, "k" * 38 + "_r")]
    assert len(new) == 1 and len(new[0]) <= 40 and new[0].endswith("_r1") and out["waves"][new[0]]["state"] == "DONE"


def test_bad_kf_resend_max_is_rejected(tmp_path):
    for bad in (-1, "x", True, 1.5):
        with pytest.raises(LR.PlanError):
            make_plan(tmp_path, [wave("a")], kf_resend_max=bad)


def test_run_plan_counts_resend_waves_as_done(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: kf_attention(w) if w == "k1" else None
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"),
                                     "muse_tag": "t", "python": "py", "logs_dir": str(tmp_path / "logs"),
                                     "accounts": ["A"], "waves": kf_waves(), "backoff_s": 1}), encoding="utf-8")
    (tmp_path / "muse").mkdir()
    out, code = LR.run_plan(plan_path, runner=fake)
    assert code == 0 and out["ok"] and out["counts"]["DONE"] == 3


# ---- L63: a stale or never-probed broker probe is re-probed by the runner, not left to refuse every wave ------------
STALE = "pinned account {a}: {a}: probe is 21700 s old (max 21600 s); re-probe requested"
NEVER = "pinned account {a}: {a}: never probed (max 21600 s); re-probe requested"
BELOW = ("pinned account {a}: {a}: weekly quota 3% is below the reserve 10% and no bonus tokens left; "
         "re-probe requested")
OK_LEASE = {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}


def refuse(text: str, a: str) -> Dict[str, Any]:
    return {"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": text.format(a=a)}


def reprobe_fake(stale: str = STALE) -> Fake:
    """Acquire refuses an account as stale until the fake broker holds a probe for it."""
    fake = Fake()
    fake.rows = {a: {"account_id": a, "status": "READY", "weekly_remaining_pct": 80.0, "bonus_remaining_pct": 100.0,
                     "probed_at": "2026-11-24T00:00:00"} for a in ("A", "B")}
    fake.acquire = lambda a, w: OK_LEASE if a in fake.probes else refuse(stale, a)
    return fake


def seq(fake: Fake) -> List[str]:
    out = []
    for c in fake.calls:
        if "accounts-verify" in c["argv"]:
            out.append("verify")
        elif c["mod"] == "muse_studio.lane":
            out.append("accounts")
        elif c["sub"] in ("probe", "acquire"):
            out.append(c["sub"])
    return out


def timing_rows(plan, stage: str) -> List[Dict[str, Any]]:
    path = Path(plan["muse_film"]) / "timings.jsonl"
    if not path.exists():
        return []
    return [r for r in (json.loads(x) for x in path.read_text("utf-8").splitlines()) if r["stage"] == stage]


def test_classify_stale_and_never_probed_reprobe_but_below_reserve_retires():
    assert LR._classify_account_refusal(STALE.format(a="A"))[0] == "REPROBE"
    assert LR._classify_account_refusal(NEVER.format(a="A"))[0] == "REPROBE"
    assert LR._classify_account_refusal(BELOW.format(a="A"))[0] == "RETIRE"   # a quota signal, never re-probed


@pytest.mark.parametrize("text", [STALE, NEVER])
def test_stale_probe_is_reprobed_and_the_wave_runs_on_the_same_account(tmp_path, text):
    fake = reprobe_fake(text)
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = run(plan, fake)
    assert out["counts"]["DONE"] == 1 and out["waves"]["w1"]["account"] == "A" and not out["accounts"]["A"]["retired"]
    assert seq(fake) == ["acquire", "verify", "accounts", "probe", "acquire"]
    probe = [c for c in fake.calls if c["sub"] == "probe"][0]["argv"]
    assert probe[-4:] == ["--weekly-remaining-pct", "80", "--bonus-remaining-pct", "100"]
    (row,) = timing_rows(plan, "lane_reprobe")
    assert row["status"] == "OK" and row["account"] == "A" and row["wave_id"] == "w1"
    assert "re-probe requested" in row["reason"] and row["weekly_remaining_pct"] == 80.0 and row["verify_rc"] == 0


def test_below_reserve_refusal_retires_without_a_reprobe(tmp_path):
    fake = reprobe_fake(BELOW)
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A", "B")), fake)
    assert out["accounts"]["A"]["retired"] and out["accounts"]["B"]["retired"]
    assert seq(fake) == ["acquire", "acquire"] and fake.probes == []     # no verify, no probe
    assert out["waves"]["w1"]["state"] == "NOT_RUN"


def test_reprobe_quota_out_records_the_probe_and_retires_the_account(tmp_path):
    fake = reprobe_fake()
    fake.rows["A"].update(status="COOLDOWN", weekly_remaining_pct=0.0, bonus_remaining_pct=0.0)
    fake.verify_rc = 1      # accounts-verify exits 1 when no account is READY: the status decides, not the exit code
    fake.acquire = lambda a, w: OK_LEASE if a == "B" else refuse(STALE, a)
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A", "B"))
    out = run(plan, fake)
    assert "out of quota on re-probe" in out["accounts"]["A"]["retired"]
    assert out["counts"]["DONE"] == 1 and out["waves"]["w1"]["account"] == "B"
    assert fake.probes == ["A"]    # the quota-out probe is recorded so the broker refuses A for every runner
    (row,) = timing_rows(plan, "lane_reprobe")
    assert row["status"] == "QUOTA_OUT" and row["account_status"] == "COOLDOWN"


@pytest.mark.parametrize("break_it", ["probe_rc", "no_weekly", "no_row", "verify_rc"])
def test_failed_reprobe_retires_the_account_and_the_wave_goes_elsewhere(tmp_path, break_it):
    fake = reprobe_fake()
    fake.acquire = lambda a, w: OK_LEASE if a == "B" else refuse(STALE, a)   # only A's probe is stale
    if break_it == "probe_rc":
        fake.probe_rc = 1
    elif break_it == "no_weekly":
        fake.rows["A"]["weekly_remaining_pct"] = None
    elif break_it == "no_row":
        del fake.rows["A"]
    else:
        fake.verify_rc = 2
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A", "B"))
    out = run(plan, fake)
    assert out["accounts"]["A"]["retired"] and out["counts"]["DONE"] == 1 and out["waves"]["w1"]["account"] == "B"
    (row,) = timing_rows(plan, "lane_reprobe")
    assert row["status"] == "FAILED"


def test_reprobe_login_block_stops_everything_and_probes_nothing(tmp_path):
    fake = reprobe_fake()
    fake.verify_rc = LR.EXIT_HALTED
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A", "B"))
    out = run(plan, fake)
    assert "PRODUCTION_HALT" in out["stop_reason"] and fake.probes == []
    assert out["counts"]["DONE"] == 0 and out["counts"]["NOT_RUN"] == 2
    assert all(r["status"] == "HALTED" for r in timing_rows(plan, "lane_reprobe"))


def test_a_probe_the_broker_keeps_calling_stale_retires_the_account_after_max_reprobes(tmp_path):
    fake = reprobe_fake()
    fake.acquire = lambda a, w: refuse(STALE, a)   # never clears
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), max_reprobes=2)
    out = run(plan, fake)
    assert fake.probes == ["A", "A"] and "still refused as stale after 2 re-probes" in out["accounts"]["A"]["retired"]
    assert out["waves"]["w1"]["state"] == "NOT_RUN"


def test_idle_account_is_reprobed_before_the_age_limit(tmp_path):
    fake = reprobe_fake()
    now = [1000.0]
    fake.producer_rc = lambda a, w: now.__setitem__(0, now[0] + 200.0) or 0   # each wave takes 200 s of fake clock
    plan = make_plan(tmp_path, [wave("w1"), wave("w2"), wave("w3")], accounts=("A",), reprobe_after_s=300)
    out = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, clock=lambda: now[0]).run()
    assert out["counts"]["DONE"] == 3
    # w1: the broker calls A stale -> reactive probe at t=1000; w2 starts 200 s later (no probe); w3 starts 400 s after
    # the probe (>= 300) -> a proactive probe before its acquire
    assert seq(fake) == ["acquire", "verify", "accounts", "probe", "acquire", "acquire",
                         "verify", "accounts", "probe", "acquire"]
    reasons = [r["reason"] for r in timing_rows(plan, "lane_reprobe")]
    assert len(reasons) == 2 and "re-probe requested" in reasons[0] and reasons[1].startswith("idle 400 s")


@pytest.mark.parametrize("extra", [{"reprobe_after_s": 0}, {}])
def test_proactive_reprobe_is_off_when_disabled_or_the_probe_age_is_unknown(tmp_path, extra):
    fake = Fake()          # the broker admits at once: this runner never probed, so it has nothing to age
    now = [1000.0]
    fake.producer_rc = lambda a, w: now.__setitem__(0, now[0] + 99999.0) or 0
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",), **extra)
    out = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, clock=lambda: now[0]).run()
    assert out["counts"]["DONE"] == 2 and seq(fake) == ["acquire", "acquire"]
    assert timing_rows(plan, "lane_reprobe") == []


def test_proactive_reprobe_failure_requeues_the_wave_and_retires_the_account(tmp_path):
    fake = reprobe_fake()
    now = [1000.0]
    fake.producer_rc = lambda a, w: now.__setitem__(0, now[0] + 400.0) or 0
    n = {"probe": 0}

    def flaky(argv, cwd, env, stdin_text, err_path):
        if list(argv)[3:5] == ["broker", "probe"]:
            n["probe"] += 1
            fake.probe_rc = 0 if n["probe"] == 1 else 1   # the reactive probe works, the proactive one fails
        return fake(argv, cwd, env, stdin_text, err_path)
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",), reprobe_after_s=300)
    out = LR.LaneRunner(plan, runner=flaky, sleep=lambda s: None, base_env={}, clock=lambda: now[0]).run()
    assert out["waves"]["w1"]["state"] == "DONE" and out["waves"]["w2"]["state"] == "NOT_RUN"   # nobody left for w2
    assert out["accounts"]["A"]["retired"]
    assert [r["status"] for r in timing_rows(plan, "lane_reprobe")] == ["OK", "FAILED"]


# ---- Muse video outage canary: 1-shot canary waves while the service is down, automatic resend of outage shots --------
OUTAGE = "media.generate_video upstream unavailable/overloaded (HTTP 502/503, retry exhausted); no MP4 was produced"


class OutageFake(Fake):
    """Producer writes failed-shot receipts below the (real, tmp) job dir; intake reports REGISTERED / FAILED children.
    ``down(wave, slot)`` is the failure text of that shot ("" = a video was produced); it must depend on its args only."""

    def __init__(self, root: Path, down: Callable[[str, str], str]) -> None:
        super().__init__()
        self.jobs_root = (root / "jobs").as_posix()
        self.down = down
        self.ids: Dict[str, List[str]] = {}
        self.producer_rc = self._produce
        self.intake_override = self._intake

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "muse_studio.cli" and a[3] == "lane-design":
            self.ids[self._opt(a, "--wave-id")] = self._opt(a, "--ids").split(",")
        return super().__call__(argv, cwd, env, stdin_text, err_path)

    def _produce(self, acct: str, wave: str) -> int:
        d = Path(self.jobs_root) / f"job-{wave}" / "intake" / "BATCHES_V2" / "b" / "verified_clips"
        for s in self.ids[wave]:
            if self.down(wave, s):
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{s}_receipt.json").write_text(json.dumps(
                    {"batch_id": "b", "slot_id": s, "shot_id": s, "status": "failed", "reason": self.down(wave, s)}),
                    encoding="utf-8")
        return 0

    def _intake(self, wave: str, n: int) -> Dict[str, Any]:
        kids = [{"slot_id": s, "state": "FAILED" if self.down(wave, s) else "REGISTERED"} for s in self.ids[wave]]
        bad = any(k["state"] != "REGISTERED" for k in kids)
        return {"ok": True, "code": "ATTENTION" if bad else "OK", "state": "SETTLED", "children": kids}


def vwave(wid: str, n: int = 4, **kw: Any) -> Dict[str, Any]:
    return {"wave_id": wid, "kind": "video", "ids": [f"s{i}" for i in range(1, n + 1)],
            "spec_args": ["--take-index", "3"], **kw}


def spec_ids(fake: Fake) -> List[Any]:
    return [(Fake._opt(c["argv"], "--wave-id"), Fake._opt(c["argv"], "--ids")) for c in fake.calls
            if c["mod"] == "muse_studio.cli" and c["argv"][3] == "lane-design"]


def statuses(plan, stage: str) -> List[str]:
    return [r["status"] for r in timing_rows(plan, stage)]


def test_full_wave_outage_enters_outage_then_a_one_shot_canary_resumes_full_waves_and_resends(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    plan = make_plan(tmp_path, [vwave("v1"), vwave("v2", 2)], accounts=("A",))
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1_c1": "DONE", "v1_o1": "DONE", "v2": "DONE"}
    # the resend wave is split: a 1-shot canary first, the rest of the video only after the canary produced a video
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4"), ("v1_o1_c1", "s1"), ("v1_o1", "s2,s3,s4"), ("v2", "s1,s2")]
    assert out["waves"]["v1"]["outage_resend"] == {"wave_id": "v1_o1", "ids": ["s1", "s2", "s3", "s4"]}
    (argv,) = spec_argv(fake, "v1_o1_c1")
    assert argv.count("--take-index") == 1 and argv[argv.index("--take-index") + 1] == "4" and "--corrections" not in argv
    assert out["waves"]["v1_o1_c1"]["canary_of"] == "v1_o1"
    assert statuses(plan, "lane_outage") == ["ENTER", "EXIT"] and statuses(plan, "lane_canary") == ["SENT", "OK"]
    assert statuses(plan, "lane_outage_resend") == ["QUEUED"]
    assert out["outage"] == {"active": False, "canary_inflight": "", "canary_fails": 0}


def test_an_outage_resend_keeps_the_take_corrections(tmp_path):
    corr = tmp_path / "take_corrections_v1.json"
    corr.write_text(json.dumps({"s1": "No zoom.", "s2": "Keep the light."}), encoding="utf-8")
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    first = vwave("v1")
    first["spec_args"] = [*first["spec_args"], "--corrections", str(corr)]
    out = run(make_plan(tmp_path, [first], accounts=("A",)), fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1_c1": "DONE", "v1_o1": "DONE"}

    def sent(wave_id: str) -> Any:
        (argv,) = spec_argv(fake, wave_id)
        if "--corrections" not in argv:
            return None
        return json.loads(Path(argv[argv.index("--corrections") + 1]).read_text(encoding="utf-8"))

    assert sent("v1_o1_c1") == {"s1": "No zoom."}                       # the canary: only its shot
    assert sent("v1_o1") == {"s2": "Keep the light."}                   # the rest keeps its own


def test_canaries_that_keep_failing_give_up_the_video_but_not_the_stills(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: "" if w == "k1" else OUTAGE)
    plan = make_plan(tmp_path, [vwave("v1"), wave("k1", "stills"), vwave("v2", 2)], accounts=("A",), canary_max_fail=2)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1_c1": "FAILED", "v1_o2": "FAILED", "v1_o1": "NOT_RUN", "k1": "DONE", "v2": "NOT_RUN"}
    assert out["waves"]["v2"]["reason"] == "MUSE_VIDEO_OUTAGE: 2 canaries failed"
    assert [w for w, _ in spec_ids(fake)] == ["v1", "v1_o1_c1", "v1_o2", "k1"]   # full waves never went out again
    assert statuses(plan, "lane_outage") == ["ENTER", "GAVE_UP"]
    assert statuses(plan, "lane_canary") == ["SENT", "FAIL", "SENT", "FAIL"]
    assert out["outage"] == {"active": True, "canary_inflight": "", "canary_fails": 2}


def test_partial_success_is_no_outage_and_only_the_outage_shots_are_resent(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" and s in ("s3", "s4") else "")
    plan = make_plan(tmp_path, [vwave("v1")], accounts=("A",))
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1": "DONE"}
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4"), ("v1_o1", "s3,s4")]
    assert out["waves"]["v1"]["outage_resend"] == {"wave_id": "v1_o1", "ids": ["s3", "s4"]}
    assert timing_rows(plan, "lane_outage") == [] and timing_rows(plan, "lane_canary") == []
    assert out["outage"]["active"] is False


@pytest.mark.parametrize("text", ["daily quota exceeded (HTTP 429)", "upstream unavailable: rate limit reached",
                                  "overloaded; blocked by content policy"])
def test_quota_or_policy_failure_is_not_an_outage_and_not_resent(tmp_path, text):
    fake = OutageFake(tmp_path, lambda w, s: text)
    plan = make_plan(tmp_path, [vwave("v1")], accounts=("A",))
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED"}
    assert "outage_resend" not in out["waves"]["v1"] and "outage_unresolved" not in out["waves"]["v1"]
    assert timing_rows(plan, "lane_outage") == [] and out["outage"]["active"] is False


def test_outage_canary_off_sends_full_waves_but_still_resends(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    plan = make_plan(tmp_path, [vwave("v1"), vwave("v2", 2)], accounts=("A",), outage_canary=False)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1": "DONE", "v2": "DONE"}
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4"), ("v1_o1", "s1,s2,s3,s4"), ("v2", "s1,s2")]
    assert timing_rows(plan, "lane_canary") == []


@pytest.mark.parametrize("cap", [0, 1])
def test_outage_resend_max_caps_the_resend_rounds(tmp_path, cap):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE)
    plan = make_plan(tmp_path, [vwave("v1", 2)], accounts=("A",), outage_canary=False, outage_resend_max=cap)
    out = run(plan, fake)
    last = "v1" if cap == 0 else "v1_o1"
    assert list(out["waves"]) == (["v1"] if cap == 0 else ["v1", "v1_o1"])
    assert out["waves"][last]["outage_unresolved"] == ["s1", "s2"] and "outage_resend" not in out["waves"][last]
    assert statuses(plan, "lane_outage_resend") == (["UNRESOLVED"] if cap == 0 else ["QUEUED", "UNRESOLVED"])


def test_d14_resends_at_most_twice_with_a_growing_backoff_and_a_fresh_child_each_time(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE)
    plan = make_plan(tmp_path, [vwave("v1", 2)], accounts=("A",), outage_canary=False)
    assert plan["outage_resend_max"] == 2 and plan["outage_resend_backoff_s"] == 120.0
    sleeps: List[float] = []
    out = run(plan, fake, sleeps)
    assert list(out["waves"]) == ["v1", "v1_o1", "v1_o2"]   # the original + 2 resends, never a third
    assert out["waves"]["v1_o2"]["outage_unresolved"] == ["s1", "s2"]
    assert [x for x in sleeps if x >= 100] == [120.0, 240.0]
    assert [r["wait_s"] for r in timing_rows(plan, "lane_outage_backoff")] == [120.0, 240.0]
    takes = [spec_argv(fake, w)[0] for w in ("v1", "v1_o1", "v1_o2")]
    assert [a[a.index("--take-index") + 1] for a in takes] == ["3", "4", "5"]   # a new take => a new child key


@pytest.mark.parametrize("block", ["captcha required before generating", "account verification required (HTTP 503)",
                                   "daily quota exceeded"])
def test_d14_never_resends_when_a_receipt_carries_a_quota_captcha_or_verification_block(tmp_path, block):
    # s1/s2 failed with an outage text, s3 with a block text: the account is blocked, so nothing is resent
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if s in ("s1", "s2") else block)
    plan = make_plan(tmp_path, [vwave("v1", 3)], accounts=("A",), outage_canary=False)
    out = run(plan, fake)
    assert list(out["waves"]) == ["v1"] and out["waves"]["v1"]["outage_resend_blocked"]
    assert statuses(plan, "lane_outage_resend") == ["BLOCKED"] and timing_rows(plan, "lane_outage_backoff") == []


def test_d14_the_canary_of_a_resend_waits_out_the_backoff_not_the_rest(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    plan = make_plan(tmp_path, [vwave("v1")], accounts=("A",))
    out = run(plan, fake)
    assert states_of(out)["v1_o1_c1"] == "DONE" and states_of(out)["v1_o1"] == "DONE"
    rows = timing_rows(plan, "lane_outage_backoff")
    assert [(r["wave_id"], r["wait_s"]) for r in rows] == [("v1_o1_c1", 120.0)]


def test_d14_a_stop_during_the_backoff_sends_nothing(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE)
    plan = make_plan(tmp_path, [vwave("v1", 2)], accounts=("A",), outage_canary=False)
    holder: Dict[str, Any] = {}

    def sleeper(secs: float) -> None:
        if secs >= 100:
            holder["r"].stop_event.set()

    holder["r"] = LR.LaneRunner(plan, runner=fake, sleep=sleeper, base_env={})
    holder["r"].run()
    assert [w for w, _ in spec_ids(fake)] == ["v1"]   # the resend never reached spec / acquire
    assert not fake.of("acquire") or len(fake.of("acquire")) == 1


def test_d14_never_resends_after_a_muse_quota_out(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE)
    plan = make_plan(tmp_path, [vwave("v1", 2)], accounts=("A",), outage_canary=False)
    produce = fake.producer_rc
    fake.producer_rc = lambda acct, wave: (produce(acct, wave), LR.EXIT_QUOTA_OUT)[1]
    out = run(plan, fake)
    assert list(out["waves"]) == ["v1"] and out["waves"]["v1"]["outage_resend_blocked"] == "QUOTA_OUT"
    assert statuses(plan, "lane_outage_resend") == ["BLOCKED"]


def test_canary_refused_at_acquire_is_requeued_and_the_run_still_finishes(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    tries: List[str] = []

    def acquire(a: str, w: str) -> Dict[str, Any]:
        if w == "v1_o1_c1" and not tries:
            tries.append(w)
            return {"ok": False, "code": "LEASE_EXISTS", "reason": "held"}
        return OK_LEASE
    fake.acquire = acquire
    plan = make_plan(tmp_path, [vwave("v1"), vwave("v2", 2)], accounts=("A",))
    r = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={})
    out = r.run()
    assert states_of(out) == {"v1": "FAILED", "v1_o1_c1": "DONE", "v1_o1": "DONE", "v2": "DONE"}
    assert r.canary_inflight == "" and statuses(plan, "lane_canary") == ["SENT", "SENT", "OK"]


def test_canary_gate_holds_back_video_but_not_stills_and_a_requeue_clears_it(tmp_path):
    plan = make_plan(tmp_path, [vwave("v1", 2), vwave("v2", 1), wave("k1", "stills")], accounts=("A", "B"))
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={})
    assert r._next("A").wave_id == "v1" and r.canary_inflight == ""   # no outage: plain waves
    r._requeue(r.waves["v1"])
    r.outage = True
    c = r._next("A")
    assert (c.wave_id, c.ids, r.waves["v1"].ids, r.canary_inflight) == ("v1_c1", ["s1"], ["s2"], "v1_c1")
    assert r.order[:2] == ["v1_c1", "v1"] and c.pre is None and r.waves["v1"].state == "PENDING"
    assert r._next("B").wave_id == "k1"   # stills go while the canary is out
    got: List[LR.Wave] = []
    t = threading.Thread(target=lambda: got.append(r._next("B")), daemon=True)
    t.start()
    t.join(0.3)
    assert t.is_alive() and not got       # the video waves wait for the canary
    r._finish(c, "FAILED")                # unclassified end of the canary (e.g. a spec failure): the queue moves on
    t.join(3)
    assert got and got[0].wave_id == "v1" and r.canary_inflight == "v1"
    r._requeue(got[0])
    assert r.canary_inflight == ""


def test_outage_ids_reads_failed_receipts_and_never_raises(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b" / "c"
    a.mkdir()
    b.mkdir(parents=True)

    def put(p: Path, doc: Any) -> None:
        p.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")

    put(a / "S01_receipt.json", {"slot_id": "S01", "shot_id": "S01", "status": "failed", "reason": OUTAGE})
    put(a / "S02_receipt.json", {"slot_id": "S02", "status": "failed", "error": "media_subagent upstream service "
                                 "overloaded (HTTP 503)", "error_kind": "service_overloaded"})
    put(a / "S03_receipt.json", {"slot_id": "S03", "status": "failed", "reason": "weekly quota used up; overloaded"})
    put(a / "S04_receipt.json", {"slot_id": "S04", "status": "failed", "reason": "overloaded; blocked by policy"})
    put(a / "bad_receipt.json", "{not json")
    put(a / "batch_receipt.json", {"shots": [{"slot_id": "S05", "status": "ok"}], "failed_shots": [
        {"slot_id": "S01", "status": "failed", "reason": OUTAGE},
        {"shot_id": "S06", "status": "failed", "reason": "generation did not complete"},
        {"slot_id": "S07", "status": "failed", "reason": "HTTP 429 overloaded"},
        "junk", {"status": "failed", "reason": "overloaded"}]})
    put(a / "list_receipt.json", [1, 2])
    put(a / "ok_receipt.json", {"slot_id": "S08", "status": "ok", "reason": "overloaded"})
    put(b / "S14_receipt.json", {"slot_id": "S14", "status": "failed", "error": "x", "upstream_kind": "upstream_failure",
                                 "upstream_status": "503"})
    assert sorted(LR.LaneRunner._outage_ids(str(tmp_path))) == ["S01", "S02", "S06", "S14"]   # order = path order
    assert LR.LaneRunner._outage_ids(str(tmp_path / "missing")) == []


def test_bad_outage_plan_keys_are_rejected_and_defaults_apply(tmp_path):
    plan = make_plan(tmp_path, [wave("a")])
    assert (plan["outage_canary"], plan["outage_resend_max"], plan["canary_max_fail"]) == (True, 2, 10)
    for key, bad in (("outage_resend_max", -1), ("outage_resend_max", True), ("outage_resend_max", 1.5),
                     ("canary_max_fail", 0), ("canary_max_fail", "x"), ("canary_max_fail", False)):
        with pytest.raises(LR.PlanError):
            make_plan(tmp_path, [wave("a")], **{key: bad})


# ---- WS-C: D14 resend only what intake proved unsent ------------------------------------------------------------------
def held_children(fake: OutageFake, state: str, only: Optional[List[str]] = None):
    """Intake of wave v1: s1/s2 REGISTERED, the outage shots s3/s4 in ``state`` (or without a child row when
    ``only`` lists the child rows to keep)."""
    base = fake._intake

    def over(wave_id: str, n: int) -> Optional[Dict[str, Any]]:
        if wave_id != "v1":
            return base(wave_id, n)
        kids = [{"slot_id": s, "state": "REGISTERED" if s in ("s1", "s2") else state} for s in fake.ids[wave_id]]
        if only is not None:
            kids = [k for k in kids if k["slot_id"] in only]
        return {"ok": True, "code": "ATTENTION", "state": "SETTLED", "children": kids}
    fake.intake_override = over


@pytest.mark.parametrize("state", ["FAILED", "FAILED_TERMINAL", "NOT_SENT"])
def test_d14_children_proven_unsent_are_resent_with_a_new_take_key(tmp_path, state):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" and s in ("s3", "s4") else "")
    held_children(fake, state)
    plan = make_plan(tmp_path, [vwave("v1")], accounts=("A",))
    out = run(plan, fake)
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4"), ("v1_o1", "s3,s4")]
    (argv,) = spec_argv(fake, "v1_o1")
    assert argv[argv.index("--take-index") + 1] == "4" and "outage_held" not in out["waves"]["v1"]
    leases = [Fake._opt(c["argv"], "--lease-key") for c in fake.of("acquire")]
    assert len(set(leases)) == 2                       # a new child key (lease) per attempt


@pytest.mark.parametrize("state,only", [("AMBIGUOUS", None), ("PENDING", None), ("RESULT", None), ("FAILED", ["s1", "s2"])])
def test_d14_a_child_that_may_have_been_sent_is_held_never_resent(tmp_path, state, only):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" and s in ("s3", "s4") else "")
    held_children(fake, state, only)
    plan = make_plan(tmp_path, [vwave("v1")], accounts=("A",))
    out = run(plan, fake)
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4")]                 # nothing resent
    assert len(fake.of("pool_runner")) == 1
    assert out["waves"]["v1"]["outage_held"] == ["s3", "s4"] and "outage_resend" not in out["waves"]["v1"]
    assert statuses(plan, "lane_outage_resend") == ["HELD"]


def test_d14_a_registered_child_is_never_resent_even_with_a_failed_receipt(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" and s in ("s3", "s4") else "")
    held_children(fake, "REGISTERED")
    out = run(make_plan(tmp_path, [vwave("v1")], accounts=("A",)), fake)
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4")] and "outage_held" not in out["waves"]["v1"]


def test_d14_a_mixed_wave_resends_only_the_proven_unsent_shot(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" and s in ("s3", "s4") else "")
    base = fake._intake

    def over(wave_id: str, n: int) -> Optional[Dict[str, Any]]:
        if wave_id != "v1":
            return base(wave_id, n)
        st = {"s1": "REGISTERED", "s2": "REGISTERED", "s3": "FAILED_TERMINAL", "s4": "AMBIGUOUS"}
        return {"ok": True, "code": "ATTENTION", "state": "SETTLED",
                "children": [{"slot_id": s, "state": st[s]} for s in fake.ids[wave_id]]}
    fake.intake_override = over
    plan = make_plan(tmp_path, [vwave("v1")], accounts=("A", "B"))
    out = run(plan, fake)
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4"), ("v1_o1", "s3")]
    assert out["waves"]["v1"]["outage_held"] == ["s4"]
    # the AMBIGUOUS s4 may have been sent: its account is held and its custody entry survives (review D13)
    assert out["accounts"]["A"]["retired_kind"] == "CUSTODY_HELD" and "v1" in [e["wave_id"] for e in journal_of(Path(plan["logs_dir"]))]


# ---- WS-C: D20 the retired flag says why ------------------------------------------------------------------------------
@pytest.mark.parametrize("why,kind", [
    ("Muse reported quota-out on A (parked with a backoff by intake, retried after it)", "QUOTA_OUT"),
    ("A is out of quota on re-probe (status COOLDOWN, weekly 0.0%, bonus 0.0%)", "QUOTA_OUT"),
    ("pinned account A is out of quota until 2026-11-25 00:00 (the provider reported quota-out)", "QUOTA_OUT"),
    ("pinned account A is at its daily video cap (12/12); needs 6", "QUOTA_OUT"),
    ("pinned account A weekly quota 3.0% is below the reserve; re-probe requested", "QUOTA_OUT"),
    ("broker settlement of job-w1 not verified (L-run-w1-video-A-1)", "CUSTODY_HELD"),
    ("custody held after a runner error (L-run-w1-video-A-1)", "CUSTODY_HELD"),
    ("lease L-x not released after a runner error", "CUSTODY_HELD"),
    ("acquire outcome unknown (L-x)", "CUSTODY_HELD"),
    ("uncollected batch job-w1 (lease held)", "CUSTODY_HELD"),
    ("collect FAILED for job-w1", "CUSTODY_HELD"),
    ("reconcile refused for job-w1 (lease held)", "CUSTODY_HELD"),
    ("startup custody: job-w1 not settled (L-x)", "CUSTODY_HELD"),
    ("pinned account A is QUARANTINED_PENDING_RECONCILE (lease L-x)", "QUARANTINED"),
    ("re-probe of A read no weekly quota (status READY)", "REPROBE_FAILED"),
    ("re-probe login of A failed (exit 2)", "REPROBE_FAILED"),
    ("broker probe of A failed (exit 1)", "REPROBE_FAILED"),
    ("still refused as stale after 3 re-probes: probe is stale", "REPROBE_FAILED"),
    ("waited 4 times without a lease", "WAITS"),
    ("pinned account A is DISABLED (admin)", "ACCOUNT_STATE"),
    ("account Z is not registered", "ACCOUNT_STATE"),
    ("something nobody planned for", "OTHER"),
])
def test_d20_retire_kind_separates_quota_out_from_custody_and_the_rest(why, kind):
    assert LR.retire_kind(why) == kind and kind in LR.RETIRE_KINDS


def test_d20_summary_marks_only_a_real_quota_out_as_quota_out(tmp_path):
    fake = Fake()
    fake.producer_rc = lambda acct, wave: 8 if wave == "w1" else 0
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    hit = out["accounts"][out["waves"]["w1"]["account"]]
    assert hit["retired_kind"] == "QUOTA_OUT" and hit["quota_out"] is True
    other = out["accounts"][out["waves"]["w2"]["account"]]
    assert other["retired"] == "" and other["quota_out"] is False and other["retired_kind"] == ""


def test_d20_a_held_lease_retires_the_account_but_is_not_a_quota_out(tmp_path):
    fake = Fake()
    fake.intake_extra = lambda wave_id, n: ({"post": {"broker_settled": False, "broker_settle_failures": ["K1: busy"]}}
                                            if wave_id == "w1" else {})
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], intake_retries=1), fake)
    held = out["accounts"][out["waves"]["w1"]["account"]]
    assert held["retired"] and held["retired_kind"] == "CUSTODY_HELD" and held["quota_out"] is False
    assert out["waves"]["w2"]["state"] == "DONE"


def test_d20_a_runner_error_with_custody_is_custody_held(tmp_path):
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), Boom("producer"))
    acct = out["waves"]["w1"]["account"]
    assert out["accounts"][acct]["retired_kind"] == "CUSTODY_HELD" and out["accounts"][acct]["quota_out"] is False


def test_d20_untimed_quota_refusal_and_quarantine_are_told_apart(tmp_path):
    reason = "pinned account A is out of quota until 2026-11-25 00:00 (the provider reported quota-out)"
    fake = Fake()
    fake.acquire = lambda a, w: ({"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": reason} if a == "A" else
                                 {"ok": False, "code": "NO_ACCOUNT_LEASE",
                                  "reason": "pinned account B is QUARANTINED_PENDING_RECONCILE (lease L-x)"})
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert out["accounts"]["A"]["retired_kind"] == "QUOTA_OUT" and out["accounts"]["A"]["quota_out"] is True
    assert out["accounts"]["B"]["retired_kind"] == "QUARANTINED" and out["accounts"]["B"]["quota_out"] is False


# ---- WS-C: D21 disk headroom ------------------------------------------------------------------------------------------
GB = 1024 ** 3


def disk_run(tmp_path, free_gb, waves=None, probe_calls=None, **extra):
    fake = Fake()

    def probe(path):
        if probe_calls is not None:
            probe_calls.append(str(path))
        return int(free_gb * GB)
    plan = make_plan(tmp_path, waves or [wave("w1"), wave("w2")], **extra)
    out = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, disk_probe=probe).run()
    return plan, fake, out


def test_d21_a_wave_below_the_floor_is_refused_before_any_lease_or_send(tmp_path):
    plan, fake, out = disk_run(tmp_path, 1.5)
    assert fake.calls == []                                            # no spec, no acquire, no prepare, no producer
    assert out["stop_reason"].startswith("LOW_DISK") and "1.5 GB free" in out["stop_reason"] \
        and "5 GB floor" in out["stop_reason"] and "No lease was taken" in out["stop_reason"]
    assert out["counts"]["NOT_RUN"] == 2 and out["counts"]["DONE"] == 0 and out["counts"]["FAILED"] == 0
    assert all(w["attempts"] == 0 for w in out["waves"].values())      # the refusal does not burn an attempt
    assert out["disk"]["status"] == "REFUSED" and out["disk"]["floor_gb"] == 5.0 and out["disk"]["free_gb"] == 1.5
    rows = timing_rows(plan, "lane_disk")                              # one row per refused attempt (workers race)
    assert rows and all(r["status"] == "REFUSED" and r["free_gb"] == 1.5 and r["floor_gb"] == 5.0 for r in rows)


def test_d21_the_plan_floor_wins_over_the_env_and_the_default(tmp_path):
    _, fake, out = disk_run(tmp_path, 6, min_free_gb=8)
    assert fake.calls == [] and "8 GB floor" in out["stop_reason"]
    for base in ({}, {"AFP_MIN_FREE_GB": "2"}):
        plan = make_plan(tmp_path, [wave("w1")], env={"AFP_MIN_FREE_GB": "9"})
        out = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env=base,
                            disk_probe=lambda p: 7 * GB).run()
        assert "9 GB floor" in out["stop_reason"]          # the plan env is applied last, over the runner env


def test_d21_enough_room_runs_every_wave_with_no_alarm(tmp_path):
    plan, fake, out = disk_run(tmp_path, 40)
    assert out["counts"]["DONE"] == 2 and not out["stop_reason"]
    assert out["disk"]["status"] == "OK" and timing_rows(plan, "lane_disk") == []


def test_d21_headroom_under_twice_the_floor_warns_and_still_runs(tmp_path):
    plan, fake, out = disk_run(tmp_path, 7)
    assert out["counts"]["DONE"] == 2 and not out["stop_reason"]
    assert out["disk"]["status"] == "WARN" and out["disk"]["warn_gb"] == 10.0
    rows = timing_rows(plan, "lane_disk")
    assert rows and {r["status"] for r in rows} == {"WARN"}
    (tmp_path / "w").mkdir()
    plan2, _, out2 = disk_run(tmp_path / "w", 7, disk_warn_gb=6)       # a lower warn level silences it
    assert out2["disk"]["status"] == "OK" and timing_rows(plan2, "lane_disk") == []


def test_d21_floor_zero_disables_the_gate(tmp_path):
    calls: List[str] = []
    _, fake, out = disk_run(tmp_path, 0.0, min_free_gb=0, probe_calls=calls)
    assert out["counts"]["DONE"] == 2 and calls == [] and out["disk"] == {}


def test_d21_the_tightest_drive_decides_and_an_unreadable_one_is_named(tmp_path):
    seen: Dict[str, int] = {}

    def probe(path):
        name = Path(path).name
        seen[name] = seen.get(name, 0) + 1
        if name == "film":
            return 50 * GB
        if name == "muse":
            return 2 * GB
        raise OSError("gone")
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={}, disk_probe=probe).run()
    assert out["stop_reason"].startswith("LOW_DISK") and str(tmp_path / "logs") in out["stop_reason"]   # unreadable
    assert {"film", "muse", "logs"} <= set(seen)


def test_d21_one_unreadable_root_fails_closed_even_when_the_others_have_room(tmp_path):
    def probe(path):
        if Path(path).name == "muse":
            raise OSError("not mounted")
        return 50 * GB
    fake = Fake()
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, disk_probe=probe).run()
    assert out["stop_reason"].startswith("LOW_DISK") and str(tmp_path / "muse") in out["stop_reason"]
    assert fake.of("acquire") == [] and out["counts"].get("DONE", 0) == 0


def test_d21_a_gated_wave_runs_after_space_is_freed(tmp_path):
    """The gate re-checks every attempt: a wave refused while the drive is full is not lost, a rerun takes it."""
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={}, disk_probe=lambda p: GB).run()
    assert out["counts"]["NOT_RUN"] == 1
    out = LR.LaneRunner(make_plan(tmp_path, [wave("w1")], accounts=("A",)), runner=Fake(), sleep=lambda s: None,
                        base_env={}, disk_probe=lambda p: 60 * GB).run()
    assert out["counts"]["DONE"] == 1


def test_d21_run_plan_reports_low_disk_with_its_own_code(tmp_path):
    fake = Fake()
    raw = {"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"), "muse_tag": "t", "python": "py",
           "logs_dir": str(tmp_path / "logs"), "accounts": ["A"], "waves": [wave("w1")], "min_free_gb": 1e9}
    (tmp_path / "muse").mkdir()
    (tmp_path / "plan.json").write_text(json.dumps(raw), encoding="utf-8")
    doc, rc = LR.run_plan(tmp_path / "plan.json", runner=fake)
    assert doc["code"] == "LOW_DISK" and doc["ok"] is False and rc == 1 and fake.calls == []
    for bad in (-1, True, "x"):
        raw["min_free_gb"] = bad
        (tmp_path / "plan.json").write_text(json.dumps(raw), encoding="utf-8")
        assert LR.run_plan(tmp_path / "plan.json", runner=fake)[1] == 2


def test_a_runner_state_that_cannot_be_written_is_a_loud_code_not_a_clean_run(tmp_path):
    """Disk full / permission on runner_state.json: the file on disk is stale, so the run is never OK and says why."""
    raw = {"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"), "muse_tag": "t", "python": "py",
           "logs_dir": str(tmp_path / "logs"), "accounts": ["A"], "waves": [wave("w1")]}
    (tmp_path / "muse").mkdir()
    (tmp_path / "plan.json").write_text(json.dumps(raw), encoding="utf-8")
    real_replace = os.replace

    def full(src, dst):
        if Path(dst).name == "runner_state.json":
            raise OSError(28, "No space left on device")
        return real_replace(src, dst)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(LR.os, "replace", full)
        doc, rc = LR.run_plan(tmp_path / "plan.json", runner=Fake())
    assert doc["waves"]["w1"]["state"] == "DONE"          # the work itself is what it is ...
    assert doc["code"] == "STATE_UNWRITABLE" and doc["ok"] is False and rc == 1   # ... but the run is not a clean OK
    assert "No space left" in doc["state_write_error"]
    assert not (tmp_path / "logs" / "runner_state.json").exists()
    doc, rc = LR.run_plan(tmp_path / "plan.json", runner=Fake())     # healthy disk: unchanged behaviour
    assert doc["code"] == "OK" and rc == 0 and "state_write_error" not in doc


# ---- WS-C: D13 resume after a crash -----------------------------------------------------------------------------------
import os   # noqa: E402
import sys   # noqa: E402
import film_pipeline.agentic.lane_runner as lane_mod   # noqa: E402

DEAD_PID, LIVE_PID = 3_999_001, 3_999_002


_REAL_PID_ALIVE = lane_mod._pid_alive   # the autouse fixture below fakes it; d13_b tests the real one


@pytest.fixture(autouse=True)
def _only_live_pid_is_alive(monkeypatch):
    monkeypatch.setattr(lane_mod, "_pid_alive", lambda pid: pid == LIVE_PID)


def seed_journal(logs: Path, *entries: Dict[str, Any], pid: int = DEAD_PID) -> Path:
    logs.mkdir(parents=True, exist_ok=True)
    path = LR.custody_file(logs, pid)
    path.write_text(json.dumps({"schema": 2, "owner_pid": pid, "entries": list(entries)}), encoding="utf-8")
    return path


def entry(wid: str = "w9", acct: str = "A", **kw: Any) -> Dict[str, Any]:
    base = {"lease_key": f"L-run-{wid}-video-{acct}-1", "account": acct, "wave_id": wid, "kind": "video",
            "jd": f"job-{wid}", "jd_path": f"/jobs/job-{wid}", "producer": True, "rc": 0}
    return {**base, **kw}


def journal_files(logs: Path) -> List[Path]:
    return sorted(logs.glob(LR.CUSTODY_GLOB))


def journal_of(logs: Path) -> List[Dict[str, Any]]:
    """Every entry owed on disk, whichever process's file holds it."""
    return [e for f in journal_files(logs) for e in json.loads(f.read_text(encoding="utf-8"))["entries"]]


def intake_jobs(fake: Fake) -> List[str]:
    return [Fake._opt(c["argv"], "--job") for c in fake.of("intake")]


def test_d13_a_prepared_job_left_by_a_crash_is_settled_by_intake_before_any_new_wave(tmp_path):
    logs = tmp_path / "logs"
    old = seed_journal(logs, entry("w9", "A", rc=8))
    fake = Fake()
    plan = make_plan(tmp_path, [wave("w1")])
    out = run(plan, fake)
    first = fake.calls[0]
    assert (first["sub"], Fake._opt(first["argv"], "--job"), Fake._opt(first["argv"], "--lane-exit-code")) == \
        ("intake", "job-w9", "8")                                       # first command of the run, with the recorded rc
    sent = [c["argv"][4] for c in fake.calls if c["mod"] == "muse_studio.pool_runner"]
    assert sent == ["/jobs/job-w1"]                                    # nothing resent for the crashed job
    assert fake.of("release") == [] and fake.of("acquire") and out["waves"]["w1"]["state"] == "DONE"
    assert out["resumed"]["intake"][0]["job"] == "job-w9" and out["resumed"]["intake"][0]["settled"] is True
    assert out["resumed"]["held"] == [] and journal_files(logs) == [] and not old.exists()
    assert not any(a["retired"] for a in out["accounts"].values())


def test_d13_an_unsettled_resume_keeps_the_entry_and_idles_that_account_as_custody_held(tmp_path):
    logs = tmp_path / "logs"
    old = seed_journal(logs, entry("w9", "A"))
    fake = Fake()
    fake.intake_override = lambda w, n: ({"ok": True, "code": "OK", "state": "SETTLED",
                                          "post": {"broker_settled": False, "broker_settle_failures": ["K1: busy"]}}
                                         if w == "w9" else None)
    out = run(make_plan(tmp_path, [wave("w1")], intake_retries=1), fake)
    a = out["accounts"]["A"]
    assert a["retired_kind"] == "CUSTODY_HELD" and a["quota_out"] is False and not out["accounts"]["B"]["retired"]
    assert out["waves"]["w1"]["state"] == "DONE" and out["waves"]["w1"]["account"] == "B"
    (held,) = out["resumed"]["held"]
    assert held["job"] == "job-w9" and "lane intake --job job-w9" in held["reconcile_with"]
    assert [e["jd"] for e in journal_of(logs)] == ["job-w9"]           # still owed, now in this run's own file
    assert not old.exists() and journal_files(logs) == [LR.custody_file(logs, os.getpid())]
    assert intake_jobs(fake).count("job-w9") == 2                       # the intake + one settlement retry


def test_d13_an_entry_without_a_job_dir_is_reported_never_guessed(tmp_path):
    logs = tmp_path / "logs"
    seed_journal(logs, entry("w9", "A", jd="", jd_path="", producer=False))
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert "job-w9" not in intake_jobs(fake) and fake.of("release") == []
    (held,) = out["resumed"]["held"]
    assert "inspect broker lease" in held["reconcile_with"] and out["accounts"]["A"]["retired_kind"] == "CUSTODY_HELD"
    assert [e["lease_key"] for e in journal_of(logs)] == ["L-run-w9-video-A-1"]
    assert out["waves"]["w1"]["account"] == "B" and out["waves"]["w1"]["state"] == "DONE"


@pytest.mark.parametrize("answer", [
    {"ok": False, "code": "ERROR", "reason": "database is locked"},
    {"ok": False, "code": "FILM_BUSY", "reason": "film lock held"},
    {"ok": False, "code": "LEDGER_LOCK_BUSY"},
    {"ok": False, "code": "RECONCILE_REFUSED"},
    {"code": "OK"},                                                   # no ``ok`` at all
    {"ok": True},                                                     # no code
    {},
    # review D13: an ATTENTION intake that still leaves a sent-or-unknown child is NOT a proof of settlement
    {"ok": True, "code": "ATTENTION", "state": "AMBIGUOUS", "children": [{"slot_id": "S1", "state": "AMBIGUOUS"}]},
    {"ok": True, "code": "ATTENTION", "state": "ADMITTED", "children": []},
    {"ok": True, "code": "ATTENTION", "state": "REGISTERED",
     "children": [{"slot_id": "S1", "state": "REGISTERED"}, {"slot_id": "S2", "state": "AMBIGUOUS"}]},
    {"ok": True, "code": "OK", "state": "REGISTERED", "children": [{"slot_id": "S1", "state": "PENDING"}]},
])
def test_d13_an_intake_that_proves_nothing_does_not_drop_the_entry(tmp_path, answer):
    logs = tmp_path / "logs"
    seed_journal(logs, entry("w9", "A"))
    fake = Fake()
    fake.intake_override = lambda w, n: dict(answer) if w == "w9" else None
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert out["resumed"]["intake"][0]["settled"] is False and len(journal_of(logs)) == 1
    assert out["accounts"]["A"]["retired_kind"] == "CUSTODY_HELD"


def test_d13_a_crashed_run_is_resumed_by_the_next_run_and_the_token_is_never_journalled(tmp_path):
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    logs = Path(plan["logs_dir"])
    first = run(plan, Boom("producer"))
    assert first["waves"]["w1"]["custody_held"] is True
    (e,) = journal_of(logs)                                             # custody held: the entry survives the run
    assert e["jd"] == "job-w1" and e["producer"] is True and e["account"] == "A" and e["pid"]
    (path,) = journal_files(logs)
    assert TOKEN not in path.read_text(encoding="utf-8")
    fake = Fake()
    second = run(make_plan(tmp_path, [wave("w2")], accounts=("A",)), fake)
    assert fake.calls[0]["sub"] == "intake" and Fake._opt(fake.calls[0]["argv"], "--job") == "job-w1"
    assert journal_of(logs) == [] and second["waves"]["w2"]["state"] == "DONE"
    assert not second["accounts"]["A"]["retired"]


def test_d13_a_clean_run_leaves_no_journal_file(tmp_path):
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")])
    out = run(plan, Fake())
    assert out["counts"]["DONE"] == 2 and journal_files(Path(plan["logs_dir"])) == []


def test_d13_a_live_foreign_runner_keeps_its_entries_on_disk_and_is_left_alone(tmp_path):
    logs = tmp_path / "logs"
    theirs = seed_journal(logs, entry("w9", "A"), pid=LIVE_PID)
    before = theirs.read_text(encoding="utf-8")
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert "job-w9" not in intake_jobs(fake)                            # not ours to intake or drop
    assert theirs.read_text(encoding="utf-8") == before                 # byte for byte
    (held,) = out["resumed"]["held"]
    assert held["why"].endswith("is still running") and not out["accounts"]["A"]["retired"]


def test_d13_an_unreadable_journal_stops_the_run_and_is_never_overwritten(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    bad = LR.custody_file(logs, DEAD_PID)
    bad.write_text("{broken", encoding="utf-8")
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["stop_reason"].startswith("CUSTODY_JOURNAL_UNREADABLE") and bad.name in out["stop_reason"]
    assert fake.calls == [] and out["counts"]["DONE"] == 0
    assert bad.read_text(encoding="utf-8") == "{broken" and journal_files(logs) == [bad]
    (held,) = out["resumed"]["held"]
    assert "unreadable" in held["why"]
    for text in (json.dumps({"entries": "x", "owner_pid": 1}), json.dumps({"entries": [1], "owner_pid": 1}),
                 json.dumps({"entries": [], "owner_pid": "1"})):       # parsable but not a journal we wrote
        bad.write_text(text, encoding="utf-8")
        fake = Fake()
        assert run(make_plan(tmp_path, [wave("w1")]), fake)["stop_reason"].startswith("CUSTODY_JOURNAL_UNREADABLE")
        assert fake.calls == []


def test_d13_every_old_entry_moves_into_this_runs_journal_before_the_old_file_goes(tmp_path):
    logs = tmp_path / "logs"
    older = seed_journal(logs, entry("w8", "A"), entry("w9", "B"), pid=DEAD_PID)
    other = seed_journal(logs, entry("w7", "A", **{"lease_key": "L-run-w7-video-A-2"}), pid=DEAD_PID + 5)
    fake = Fake()
    fake.intake_override = lambda w, n: dict(LOCKED) if w in ("w8", "w9", "w7") else None
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert sorted(e["wave_id"] for e in journal_of(logs)) == ["w7", "w8", "w9"]      # nothing lost on the way
    assert not older.exists() and not other.exists() and len(journal_files(logs)) == 1
    assert out["waves"]["w1"]["state"] == "NOT_RUN"                    # both accounts hold custody: nothing may start


def test_d13_two_runners_on_one_logs_dir_do_not_overwrite_each_other(tmp_path):
    logs = tmp_path / "logs"
    a = LR.LaneRunner(make_plan(tmp_path, [wave("w1")]), runner=Fake(), sleep=lambda s: None, base_env={})
    b = LR.LaneRunner(make_plan(tmp_path, [wave("w2")]), runner=Fake(), sleep=lambda s: None, base_env={})
    b._journal_path = lambda: LR.custody_file(logs, LIVE_PID)           # another process: its own file
    assert a._journal_put("L-first", account="A", jd="job-1") and b._journal_put("L-second", account="B", jd="job-2")
    assert sorted(e["lease_key"] for e in journal_of(logs)) == ["L-first", "L-second"]
    assert b._journal_drop("L-second") and [e["lease_key"] for e in journal_of(logs)] == ["L-first"]


def test_d13_a_journal_that_cannot_be_written_takes_no_lease_and_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(LR.LaneRunner, "_journal_write", lambda self: False)
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")]), fake)
    assert out["stop_reason"].startswith("CUSTODY_JOURNAL_UNWRITABLE")
    assert fake.of("acquire") == [] and fake.of("pool_runner") == []
    assert out["counts"]["DONE"] == 0 and all(w["attempts"] == 0 for w in out["waves"].values())


def test_d13_an_acquire_with_no_answer_keeps_the_entry_and_holds_the_account(tmp_path):
    logs = tmp_path / "logs"
    fake = Fake()
    fake.acquire = lambda a, w: {} if a == "A" else {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    a = out["accounts"]["A"]
    assert a["retired_kind"] == "CUSTODY_HELD" and a["quota_out"] is False and "acquire outcome unknown" in a["retired"]
    assert out["waves"]["w1"]["account"] == "B" and out["waves"]["w1"]["state"] == "DONE"
    (left,) = journal_of(logs)
    assert left["account"] == "A" and left["jd"] == "" and left["lease_key"].endswith("-A-1")
    assert [Fake._opt(c["argv"], "--account") for c in fake.of("acquire")].count("A") == 1   # not tried again


def test_d13_a_refused_acquire_drops_its_entry(tmp_path):
    logs = tmp_path / "logs"
    fake = Fake()
    fake.acquire = lambda a, w: {"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": "pinned account A is busy (lease X ACTIVE)"} \
        if a == "A" else {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert out["counts"]["DONE"] == 1 and journal_of(logs) == []


def test_d13_an_attempt_whose_intake_proved_nothing_keeps_its_entry_and_holds_the_account(tmp_path):
    logs = tmp_path / "logs"
    fake = Fake()
    fake.intake_override = lambda w, n: dict(LOCKED) if w == "w1" else None
    out = run(make_plan(tmp_path, [wave("w1")], intake_retries=0), fake)
    (left,) = journal_of(logs)
    assert left["jd"] == "job-w1" and left["producer"] is True
    held = [a for a in out["accounts"].values() if a["retired"]]
    assert len(held) == 1 and held[0]["retired_kind"] == "CUSTODY_HELD" and held[0]["quota_out"] is False


def test_d13_a_wave_settled_from_the_journal_needs_the_same_fingerprint_and_exactly_the_waves_children(tmp_path):
    waves = [wave("w1")]
    failing = Fake()
    failing.producer_rc = lambda a, w: 1
    prior = run(make_plan(tmp_path, waves, accounts=("A",)), failing)  # w1 FAILED, its fingerprint on record
    assert set(prior["fingerprints"]) == {"w1"} and prior["waves"]["w1"]["state"] == "FAILED"
    state_file = tmp_path / "logs" / "runner_state.json"
    recorded = state_file.read_text(encoding="utf-8")
    for stale in journal_files(tmp_path / "logs"):
        stale.unlink()

    def resume(children, seed=True):
        state_file.write_text(recorded, encoding="utf-8")               # every scenario starts from the same record
        if seed:
            seed_journal(tmp_path / "logs", entry("w1", "A"))
        fake = Fake()
        fake.intake_override = lambda w, n: {"ok": True, "code": "OK", "state": "SETTLED", "children": children}
        return run(make_plan(tmp_path, waves, accounts=("A",), resume=True), fake), fake

    reg = lambda *ids: [{"slot_id": i, "state": "REGISTERED"} for i in ids]   # noqa: E731
    out, fake = resume(reg("s1", "s2"))
    assert out["resumed"]["waves_skipped"] == ["w1"] and out["waves"]["w1"]["resumed"] is True
    assert fake.of("pool_runner") == [] and out["counts"]["DONE"] == 1
    out, fake = resume(reg("s1"))                                       # a wave of two shots, one child: not credited
    assert "w1" not in out["resumed"]["waves_skipped"] and fake.of("pool_runner")
    out, fake = resume(reg("s1", "s9"))                                 # right count, wrong shots
    assert "w1" not in out["resumed"]["waves_skipped"] and fake.of("pool_runner")
    out, fake = resume([{"slot_id": "s1", "state": "REGISTERED"}, {"slot_id": "s2", "state": "RESULT"}])
    assert "w1" not in out["resumed"]["waves_skipped"]                  # one child not REGISTERED
    recorded = "{}"                                                     # no record of the earlier run
    out, fake = resume(reg("s1", "s2"))
    assert "w1" not in out["resumed"]["waves_skipped"] and fake.of("pool_runner")


def test_d13_resume_flag_skips_the_waves_the_previous_run_finished(tmp_path):
    waves = [wave("w1"), wave("w2"), wave("w3")]
    plan = make_plan(tmp_path, waves, accounts=("A",))
    fake1 = Fake()
    fake1.producer_rc = lambda a, w: 1 if w == "w3" else 0
    first = run(plan, fake1)
    assert [first["waves"][w]["state"] for w in ("w1", "w2", "w3")] == ["DONE", "DONE", "FAILED"]
    assert set(first["fingerprints"]) == {"w1", "w2", "w3"}
    fake2 = Fake()
    out = run(make_plan(tmp_path, waves, accounts=("A",), resume=True), fake2)
    assert [(Fake._opt(c["argv"], "--wave-id")) for c in fake2.calls if c["mod"] == "muse_studio.cli"] == ["w3"]
    assert out["waves"]["w1"]["resumed"] is True and out["waves"]["w2"]["resumed"] is True
    assert out["counts"]["DONE"] == 3 and out["resumed"]["waves_skipped"] == ["w1", "w2"]


def test_d13_resume_flag_does_not_skip_a_wave_whose_plan_changed_and_is_off_by_default(tmp_path):
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",))
    run(plan, Fake())
    changed = [wave("w1"), {**wave("w2"), "ids": ["s9"]}]
    fake = Fake()
    out = run(make_plan(tmp_path, changed, accounts=("A",), resume=True), fake)
    specs = [Fake._opt(c["argv"], "--wave-id") for c in fake.calls if c["mod"] == "muse_studio.cli"]
    assert specs == ["w2"] and out["waves"]["w1"].get("resumed") is True
    fake3 = Fake()
    run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",)), fake3)
    assert [Fake._opt(c["argv"], "--wave-id") for c in fake3.calls if c["mod"] == "muse_studio.cli"] == ["w1", "w2"]


def test_d13_a_wave_called_quota_out_does_not_turn_a_custody_hold_into_a_quota_out():
    assert LR.retire_kind("custody held after a runner error (L-run-quota-out-video-A-1)") == "CUSTODY_HELD"
    assert LR.retire_kind("acquire outcome unknown (L-run-weekly quota-1)") == "CUSTODY_HELD"
    assert LR.retire_kind("intake did not prove job-x settled, custody held (L-run-w1-video-A-1)") == "CUSTODY_HELD"


def test_d13_a_windows_pid_that_cannot_be_queried_counts_as_alive_not_dead():
    src = Path(lane_mod.__file__).read_text(encoding="utf-8")
    assert "_open_error_alive(ctypes.get_last_error())" in src and "use_last_error=True" in src
    # fail closed: only "no such pid" (87) is dead; access denied (5), resource errors (1450) and the rest are alive
    assert lane_mod._open_error_alive(87) is False
    for err in (5, 1450, 6, 0, 1):
        assert lane_mod._open_error_alive(err) is True, err


def test_d13_b_pid_alive_on_real_processes():
    import subprocess
    import sys
    alive = _REAL_PID_ALIVE
    assert alive(os.getpid()) is True
    assert alive(0) is False and alive(-4) is False
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert alive(p.pid) is False          # exited (handle still open on Windows: exit code != 259)
    if os.name == "nt":
        assert alive(0x7FFFFFF0) is False  # no such pid -> OpenProcess error 87 -> dead


def test_d21_unreadable_free_space_everywhere_refuses_before_any_lease(tmp_path):
    def probe(path):
        raise OSError("gone")
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    fake = Fake()
    out = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, disk_probe=probe).run()
    assert fake.calls == [] and out["stop_reason"].startswith("LOW_DISK: cannot read the free space")
    assert out["counts"]["NOT_RUN"] == 1 and out["waves"]["w1"]["attempts"] == 0
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), min_free_gb=0)     # floor 0 still turns the gate off
    assert LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={}, disk_probe=probe).run()["counts"]["DONE"] == 1


def test_d21_a_relative_root_is_probed_where_the_subprocesses_run(tmp_path):
    seen: List[str] = []
    cwd = tmp_path / "runtime"
    cwd.mkdir()
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), film_root="filmrel", cwd=str(cwd))
    LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={},
                  disk_probe=lambda p: seen.append(str(p)) or 50 * GB).run()
    assert str(cwd / "filmrel") in seen and all(Path(s).is_absolute() for s in seen)


# ---- WS-C round 2: M1 producer pid, M2 shared block markers, M3 halt blocks resends, next free take index -----------------
LIMIT_24H = "account video limit for the last 24 hours reached"


def test_m2_every_muse_quota_and_captcha_marker_is_a_resend_block(tmp_path):
    from muse_studio.core.headless_muse_client import HeadlessMuseClient as H
    for marker in (*H.QUOTA_MARKERS, *H.CAPTCHA_MARKERS):
        d = tmp_path / marker.replace(" ", "_").replace("/", "_")
        d.mkdir()
        (d / "s1_receipt.json").write_text(json.dumps({"slot_id": "s1", "status": "failed",
                                                       "reason": f"upstream unavailable; {marker}"}), encoding="utf-8")
        assert LR.LaneRunner._block_text(str(d)), marker


def test_m2_a_mixed_503_and_24h_limit_batch_is_never_resent(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if s in ("s1", "s2") else LIMIT_24H)
    plan = make_plan(tmp_path, [vwave("v1", 3)], accounts=("A",), outage_canary=False)
    out = run(plan, fake)
    assert list(out["waves"]) == ["v1"] and out["waves"]["v1"]["outage_resend_blocked"]
    assert statuses(plan, "lane_outage_resend") == ["BLOCKED"]


@pytest.mark.parametrize("how", ["exit_halted", "stop_code"])
def test_m3_a_halt_blocks_the_outage_resend(tmp_path, how):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE)
    if how == "exit_halted":
        produce = fake.producer_rc
        fake.producer_rc = lambda acct, wave: (produce(acct, wave), LR.EXIT_HALTED)[1]
    else:
        base = fake.intake_override
        fake.intake_override = lambda wave, n: {**base(wave, n), "code": "PRODUCTION_HALT"}
    plan = make_plan(tmp_path, [vwave("v1", 2)], accounts=("A",), outage_canary=False)
    out = run(plan, fake)
    assert list(out["waves"]) == ["v1"] and "outage_resend" not in out["waves"]["v1"]
    assert out["waves"]["v1"]["outage_resend_blocked"] in ("HALTED", "STOP_PRODUCTION_HALT")
    assert statuses(plan, "lane_outage_resend") == ["BLOCKED"] and timing_rows(plan, "lane_outage_backoff") == []


def test_d14_a_resend_takes_the_next_free_take_index_not_a_siblings(tmp_path):
    # D25: v2 is a parallel take (4) of the same shots as v1 (3); v1's resend on +1 would collide with it (TAKE_REUSED)
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    plan = make_plan(tmp_path, [vwave("v1", 2), vwave("v2", 2, spec_args=["--take-index", "4"])], accounts=("A",),
                     outage_canary=False)
    out = run(plan, fake)
    assert out["waves"]["v1"]["outage_resend"]["wave_id"] == "v1_o1"
    (a,) = spec_argv(fake, "v1_o1")
    assert a[a.index("--take-index") + 1] == "5"
    (b,) = spec_argv(fake, "v2")
    assert b[b.index("--take-index") + 1] == "4"


def test_d14_a_resend_ignores_a_sibling_take_of_other_shots(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: OUTAGE if w == "v1" else "")
    other = {"wave_id": "v2", "kind": "video", "ids": ["z1"], "spec_args": ["--take-index", "4"]}
    plan = make_plan(tmp_path, [vwave("v1", 2), other], accounts=("A",), outage_canary=False)
    run(plan, fake)
    (a,) = spec_argv(fake, "v1_o1")
    assert a[a.index("--take-index") + 1] == "4"


def test_d14_two_siblings_resending_at_once_never_pick_the_same_take_index(tmp_path):
    # review finding: a resend wave is added only after the gate returns, so two D25 siblings (takes 1 and 2) that both
    # hit an outage used to read the same sibling set and both choose 3 -> TAKE_REUSED on one of them
    plan = make_plan(tmp_path, [vwave("a", 2, spec_args=["--take-index", "1"]),
                                vwave("b", 2, spec_args=["--take-index", "2"])], accounts=("A",), outage_canary=False)
    r = LR.LaneRunner(plan, runner=Fake(), sleep=lambda s: None, base_env={})
    a, b = r.waves["a"], r.waves["b"]
    ids = list(a.ids)
    ta, tb = r._free_take_index(a, ids), r._free_take_index(b, ids)
    assert ta == 3 and tb == 4 and ta != tb
    assert r._free_take_index(a, ids) == 5          # asked again: the earlier picks stay reserved


def test_m2_a_credits_refunded_outage_text_is_still_an_outage(tmp_path):
    # review finding: a bare "credit" marker turned "credits refunded" outage text into a block and a non-outage
    fake = OutageFake(tmp_path, lambda w, s: "HTTP 503 upstream unavailable, credits refunded" if w == "v1" else "")
    plan = make_plan(tmp_path, [vwave("v1", 2)], accounts=("A",), outage_canary=False)
    out = run(plan, fake)
    assert out["waves"]["v1"].get("outage_resend", {}).get("wave_id") == "v1_o1", out["waves"]["v1"]


class PidFake(Fake):
    """A runner that reports the producer's process pid through ``on_start`` like ``default_runner`` does."""

    def __init__(self, logs: Path, pid: int = 4242) -> None:
        super().__init__()
        self.logs, self.pid = logs, pid
        self.seen: List[Any] = []

    def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
        if argv[2] == "muse_studio.pool_runner" and on_start is not None:
            on_start(self.pid)
            self.seen.append([dict(e) for e in journal_of(self.logs)])
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_m1_the_producer_pid_is_journalled_while_it_runs_and_cleared_after(tmp_path):
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    logs = Path(plan["logs_dir"])
    fake = PidFake(logs)
    out = run(plan, fake)
    assert out["waves"]["w1"]["state"] == "DONE" and journal_of(logs) == []
    ((e,),) = fake.seen
    assert e["producer"] is True and e["producer_pid"] == 4242 and e["pid"] == os.getpid()
    assert TOKEN not in json.dumps(e)


def test_m1_a_crash_after_the_producer_started_leaves_its_pid_in_the_journal(tmp_path):
    class Crash(PidFake):
        def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
            rc = super().__call__(argv, cwd, env, stdin_text, err_path, on_start)
            if argv[2] == "muse_studio.pool_runner":
                raise RuntimeError("runner died")
            return rc

    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",))
    logs = Path(plan["logs_dir"])
    run(plan, Crash(logs))
    (e,) = journal_of(logs)
    assert e["producer_pid"] == 4242 and e["jd"] == "job-w1"


def test_m1_a_live_producer_holds_custody_and_no_intake_runs_while_it_lives(tmp_path):
    logs = tmp_path / "logs"
    seed_journal(logs, entry("w9", "A", producer_pid=LIVE_PID))   # the runner (DEAD_PID) died, its producer did not
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert "job-w9" not in intake_jobs(fake) and fake.of("release") == []
    (held,) = out["resumed"]["held"]
    assert held["job"] == "job-w9" and f"producer pid {LIVE_PID} is still running" == held["why"]
    assert out["resumed"]["intake"] == [] and out["accounts"]["A"]["retired_kind"] == "CUSTODY_HELD"
    assert [e["jd"] for e in journal_of(logs)] == ["job-w9"]        # still owed, now in this run's own journal
    assert out["waves"]["w1"]["state"] == "DONE" and out["waves"]["w1"]["account"] == "B"


def test_m1_a_dead_or_unrecorded_producer_is_settled_by_intake_as_before(tmp_path):
    logs = tmp_path / "logs"
    seed_journal(logs, entry("w8", "A", producer_pid=DEAD_PID), entry("w9", "B", producer_pid=0))
    fake = Fake()
    out = run(make_plan(tmp_path, [wave("w1")]), fake)
    assert [j for j in intake_jobs(fake) if j != "job-w1"][:2] == ["job-w8", "job-w9"]
    assert out["resumed"]["held"] == []
    assert journal_of(logs) == []


def test_m1_default_runner_reports_the_pid_of_the_process_it_started():
    import sys
    seen: List[int] = []
    rc, out = LR.default_runner([sys.executable, "-c", "import sys; print(sys.stdin.read())"], None, dict(os.environ),
                                "hi", None, on_start=seen.append)
    assert rc == 0 and out.strip() == "hi" and len(seen) == 1 and seen[0] > 0
    assert LR.default_runner([sys.executable, "-c", "pass"], None, dict(os.environ), None, None) == (0, "")


# ---- T4: control overhead (busy backoff, collect polls, qc drain) -----------------------------------------------------
BUSY = {"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": "pinned account A is busy (lease K1 ACTIVE)"}
COOL = {"ok": False, "code": "NO_ACCOUNT_LEASE", "reason": "pinned account A cools down for 30 s"}
GRANT = {"ok": True, "code": "OK", "lease": {"lease_token": TOKEN}}


def _scripted_acquire(fake, script):
    seen = {"n": 0}

    def acq(a, w):
        seen["n"] += 1
        return script[seen["n"] - 1] if seen["n"] <= len(script) else GRANT
    fake.acquire = acq


def test_busy_backoff_starts_short_doubles_and_caps_at_backoff_s(tmp_path):
    fake = Fake()
    _scripted_acquire(fake, [BUSY] * 5)
    sleeps: List[float] = []
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), backoff_s=60, max_wait_s=600, max_account_waits=10)
    assert plan["busy_backoff_first_s"] == 12.0
    out = run(plan, fake, sleeps)
    assert out["counts"]["DONE"] == 1
    assert sleeps == [13.0, 25.0, 49.0, 61.0, 61.0]          # 12, 24, 48, then capped at backoff_s (+1 s each)


def test_busy_backoff_resets_after_a_non_busy_wait_and_cooldown_is_not_shortened(tmp_path):
    fake = Fake()
    _scripted_acquire(fake, [BUSY, BUSY, COOL, BUSY])
    sleeps: List[float] = []
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",), backoff_s=60, max_wait_s=600, max_account_waits=10),
              fake, sleeps)
    assert out["counts"]["DONE"] == 1
    assert sleeps == [13.0, 25.0, 31.0, 13.0]                # the broker's 30 s cooldown is waited in full


def test_busy_backoff_never_exceeds_backoff_s(tmp_path):
    fake = Fake()
    _scripted_acquire(fake, [BUSY] * 3)
    sleeps: List[float] = []
    run(make_plan(tmp_path, [wave("w1")], accounts=("A",), backoff_s=20, max_wait_s=600, max_account_waits=10),
        fake, sleeps)
    assert sleeps == [13.0, 21.0, 21.0]


def test_wait_limit_counts_consecutive_refusals_between_grants(tmp_path):
    fake = Fake()
    _scripted_acquire(fake, [COOL, GRANT, BUSY, GRANT, COOL, BUSY])
    sleeps = []
    plan = make_plan(tmp_path, [wave(f"w{i}") for i in range(3)], accounts=("A",),
                     max_account_waits=1, backoff_s=60, max_wait_s=120)
    out = run(plan, fake, sleeps)
    assert sleeps == [31.0, 13.0, 31.0]
    assert out["counts"]["DONE"] == len(fake.of("pool_runner")) == 2
    assert out["waves"]["w2"]["state"] == "NOT_RUN"
    assert "without a lease" in out["accounts"]["A"]["retired"]


def test_failed_wave_without_lease_does_not_reset_wait_limit(tmp_path):
    fake = Fake()
    _scripted_acquire(fake, [COOL, {"code": "BATCH_INVALID"}, COOL])
    plan = make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",), max_account_waits=1,
                     max_wave_attempts=1)
    out = run(plan, fake)
    assert out["counts"]["FAILED"] == out["counts"]["NOT_RUN"] == 1
    assert not fake.of("pool_runner")


def test_ten_workers_overlap_once_per_account_and_persist_all_waves(tmp_path):
    accounts = tuple(f"A{i}" for i in range(10))
    plan = make_plan(tmp_path, [wave(f"w{i}", ids=[f"s{i}"]) for i in range(24)], accounts=accounts)
    fake = Fake()
    barrier = threading.Barrier(len(accounts), timeout=10)
    first, sent = set(), []

    def produce(acct, wid):
        with fake.lock:
            wait = acct not in first
            first.add(acct)
            sent.append(wid)
        if wait:
            barrier.wait()
        return 0

    fake.producer_rc = produce
    runner = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={})
    save = runner._save_state
    results = []

    def record_save():
        results.append(ok := save())
        return ok

    runner._save_state = record_save
    out = runner.run()
    assert first == set(accounts) and not barrier.broken
    assert len(results) >= 24 and all(results)
    assert len(sent) == len(set(sent)) == out["counts"]["DONE"] == 24
    saved = json.loads((Path(plan["logs_dir"]) / "runner_state.json").read_text(encoding="utf-8"))
    assert saved["waves"] == json.loads(json.dumps(out["waves"])) and not saved.get("state_write_error")


def test_collect_polls_early_then_settle_at_the_interval(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 3 if n < 6 else 0           # five NO_RESULT polls, then the zip
    sleeps: List[float] = []
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), async_collect=True, submit_wait_s=30,
                     collect_deadline_s=3600)
    assert plan["collect_interval_s"] == 180.0 and plan["collect_early_s"] == [30.0, 60.0]
    out = run(plan, fake, sleeps)
    assert out["counts"]["DONE"] == 1 and out["waves"]["w1"]["collect_polls"] == 6
    assert sleeps == [1.0, 30.0, 60.0, 180.0, 180.0, 180.0]


def test_collect_early_polls_are_capped_by_a_shorter_interval(tmp_path, submitted):
    fake = AsyncFake()
    fake.recover = lambda wave, n: 3 if n < 4 else 0
    sleeps: List[float] = []
    run(aplan(tmp_path, [wave("w1")], accounts=("A",)), fake, sleeps)       # collect_interval_s=10
    assert sleeps == [1.0, 10.0, 10.0, 10.0]


def test_qc_deferred_by_intake_is_drained_once_the_lanes_are_done(tmp_path):
    fake = Fake()
    fake.intake_extra = lambda wave, n: {"post": {"broker_settled": True, "qc": "DEFERRED" if n == 1 else "DONE"}}
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert out["counts"]["DONE"] == 1 and out["qc_deferred"] == []
    intakes = fake.of("intake")
    assert len(intakes) == 2 and intakes[1]["argv"][-2:] == ["--job", "job-w1"]   # the drain: a plain idempotent intake
    assert "--reconcile-late-result" not in intakes[1]["argv"]
    assert len(fake.of("acquire")) == 1                                    # the drain sends and acquires nothing


def test_a_qc_that_stays_deferred_is_reported_after_bounded_drain_rounds(tmp_path):
    fake = Fake()
    fake.intake_extra = lambda wave, n: {"post": {"broker_settled": True, "qc": "DEFERRED"}}
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert out["counts"]["DONE"] == 1 and out["qc_deferred"] == ["job-w1"]
    assert len(fake.of("intake")) == 1 + 3                                 # the wave's intake + 3 drain rounds


def test_drain_stops_a_round_at_the_first_still_deferred_job(tmp_path):
    """Two deferred jobs, the lock never frees: each round waits the lock out once (one job), not once per job."""
    fake = Fake()
    fake.intake_extra = lambda wave, n: {"post": {"broker_settled": True, "qc": "DEFERRED"}}
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",)), fake)
    assert out["counts"]["DONE"] == 2 and sorted(out["qc_deferred"]) == ["job-w1", "job-w2"]
    assert len(fake.of("intake")) == 2 + 3                                 # 2 wave intakes + 1 job x 3 rounds


# ---- T4 Codex review: a qc that is still owed is never a plain OK; a resumed run drains it; the drain keys on qc ------
def _intake(qc: str, ui: str = "DONE", code: str = "OK") -> Dict[str, Any]:
    return {"ok": True, "code": code, "state": "SETTLED", "qc_state": qc if qc != "DEFERRED" else "PENDING",
            "ui_state": ui, "children": [{"slot_id": "s1", "state": "RESULT"}], "post": {"qc": qc, "ui": ui}}


def test_a_qc_still_deferred_after_the_drain_is_not_an_ok_run(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: _intake("DEFERRED")
    plan_path = tmp_path / "plan.json"
    (tmp_path / "muse").mkdir()
    plan_path.write_text(json.dumps({"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"),
                                     "muse_tag": "t", "python": "py", "logs_dir": str(tmp_path / "logs"),
                                     "accounts": ["A"], "waves": [wave("w1")], "backoff_s": 1}), encoding="utf-8")
    out, code = LR.run_plan(plan_path, runner=fake)
    assert out["counts"]["DONE"] == 1                       # the wave itself settled
    assert out["ok"] is False and out["code"] == "QC_DEFERRED" and code == 1
    assert out["qc_deferred"] == ["job-w1"]                 # the owed job is listed


def test_a_qc_drained_in_time_is_still_an_ok_run(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: _intake("DEFERRED" if n == 1 else "DONE")
    plan_path = tmp_path / "plan.json"
    (tmp_path / "muse").mkdir()
    plan_path.write_text(json.dumps({"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"),
                                     "muse_tag": "t", "python": "py", "logs_dir": str(tmp_path / "logs"),
                                     "accounts": ["A"], "waves": [wave("w1")], "backoff_s": 1}), encoding="utf-8")
    out, code = LR.run_plan(plan_path, runner=fake)
    assert code == 0 and out["ok"] and out["code"] == "OK" and out["qc_deferred"] == []


def test_a_deferred_qc_survives_a_crash_and_is_drained_by_the_resumed_run(tmp_path):
    fake = Fake()
    fake.intake_override = lambda w, n: _intake("DEFERRED")
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A",), resume=True)
    first = run(plan, fake)
    assert first["qc_deferred"] == ["job-w1"]
    state = json.loads((tmp_path / "logs" / "runner_state.json").read_text("utf-8"))
    assert state["qc_deferred"] == ["job-w1"]               # persisted: the next run can see it
    # the next run: the lock is free; it does not re-run the wave, it drains the owed qc
    fake2 = Fake()
    fake2.intake_override = lambda w, n: _intake("DONE")
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",), resume=True), fake2)
    assert out["qc_deferred"] == [] and out["resumed"]["qc_deferred_restored"] == ["job-w1"]
    drains = [c for c in fake2.of("intake") if c["argv"][-2:] == ["--job", "job-w1"]]
    assert drains, "the restored job was drained"


def test_resume_restores_a_deferred_qc_even_without_the_resume_flag(tmp_path):
    """The queue is a pointer to owed work, not a wave credit: a crash must not lose it whatever the plan says."""
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "runner_state.json").write_text(json.dumps({"qc_deferred": ["job-A"]}), encoding="utf-8")
    fake = Fake()
    fake.intake_override = lambda w, n: _intake("DONE")
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert out["qc_deferred"] == [] and any(c["argv"][-2:] == ["--job", "job-A"] for c in fake.of("intake"))


def test_drain_drops_a_job_whose_qc_is_done_even_when_the_ui_failed_and_reaches_the_next_job(tmp_path):
    fake = Fake()

    def over(w, n):
        if n == 1:
            return _intake("DEFERRED")
        return _intake("DONE", ui="FAILED", code="ATTENTION") if w == "w1" else _intake("DONE")
    fake.intake_override = over
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",)), fake)
    calls = [fake._opt(c["argv"], "--job") for c in fake.of("intake")]
    assert calls.count("job-w1") == 2 and calls.count("job-w2") == 2   # wave intake + ONE drain each: no 3x on w1
    assert out["qc_deferred"] == []                                      # qc is recorded for both
    assert list(out["qc_drain_issues"]) == ["job-w1"] and "UI" in out["qc_drain_issues"]["job-w1"]   # UI apart


def test_a_ui_failure_from_the_drain_is_an_obligation_a_resumed_run_re_runs(tmp_path):
    def plan_file():
        (tmp_path / "muse").mkdir(exist_ok=True)
        p = tmp_path / "plan.json"
        p.write_text(json.dumps({"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"),
                                 "muse_tag": "t", "python": "py", "logs_dir": str(tmp_path / "logs"), "resume": True,
                                 "accounts": ["A"], "waves": [wave("w1")], "backoff_s": 1}), encoding="utf-8")
        return p
    fake = Fake()
    fake.intake_override = lambda w, n: _intake("DEFERRED") if n == 1 else _intake("DONE", ui="FAILED", code="ATTENTION")
    out, code = LR.run_plan(plan_file(), runner=fake)
    assert code == 1 and out["code"] == "MUSE_STEP_FAILED" and list(out["qc_drain_issues"]) == ["job-w1"]
    # resume the same plan with the UI still failing: the failure is carried over, never silently dropped
    fake4 = Fake()
    fake4.intake_override = lambda w, n: _intake("DONE", ui="FAILED", code="ATTENTION")
    out4, code4 = LR.run_plan(plan_file(), runner=fake4)
    assert code4 == 1 and "job-w1" in out4["qc_drain_issues"]
    assert any(fake4._opt(c["argv"], "--job") == "job-w1" for c in fake4.of("intake"))   # the UI step was re-run
    assert out4["resumed"]["qc_deferred_restored"] == ["job-w1"]                          # ... from the persisted state
    # resume once more with a healthy UI: the intake proves it done and the run is OK
    fake2 = Fake()
    fake2.intake_override = lambda w, n: _intake("DONE")
    out2, code2 = LR.run_plan(plan_file(), runner=fake2)
    assert any(fake2._opt(c["argv"], "--job") == "job-w1" for c in fake2.of("intake"))
    assert code2 == 0 and out2["code"] == "OK" and out2["qc_drain_issues"] == {}


@pytest.mark.parametrize("ui", ["RUNNING", "BUSY", "PENDING", "FAILED"])
def test_a_ui_step_that_is_not_done_stays_outstanding_and_later_jobs_still_run(tmp_path, ui):
    fake = Fake()

    def over(w, n):
        if n == 1:
            return _intake("DEFERRED")
        return _intake("DONE", ui=ui, code="ATTENTION") if w == "w1" else _intake("DONE")
    fake.intake_override = over
    out = run(make_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",)), fake)
    calls = [fake._opt(c["argv"], "--job") for c in fake.of("intake")]
    assert calls.count("job-w1") == 2 and calls.count("job-w2") == 2     # no retry loop on w1, w2 still reached
    assert list(out["qc_drain_issues"]) == ["job-w1"] and out["qc_deferred"] == []


def test_a_drain_intake_that_exits_non_zero_is_not_done_even_with_a_done_ui(tmp_path):
    class Rc1Drain(Fake):
        def __call__(self, argv, cwd, env, stdin_text, err_path):
            rc, out = super().__call__(argv, cwd, env, stdin_text, err_path)
            drain = "intake" in argv and "--job" in argv and "--lane-exit-code" not in argv
            return (1, out) if drain else (rc, out)
    fake = Rc1Drain()
    fake.intake_override = lambda w, n: _intake("DEFERRED") if n == 1 else _intake("DONE", code="ATTENTION")
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert "job-w1" in out["qc_drain_issues"] and out["qc_deferred"] == []


def make_speed_plan(tmp, waves, **kw):
    return make_plan(tmp, waves, world_rules={"speed_t_v1": True}, **kw)


def speed_runner(*args, **kw):
    return LR.default_runner(*args, speed_t_v1=True, **kw)


# ---- speed-t: producer_timeout_s (hung producer) and qc_full_audit (end-of-run audit), both off by default -----------
def test_speed_t_default_runner_kills_a_command_that_outlives_timeout_s(tmp_path):
    import sys
    import time
    err = tmp_path / "hang.err"
    t0 = time.time()
    rc, out = speed_runner([sys.executable, "-c", "import time; time.sleep(60)"], None, {"SystemRoot": os.environ.get("SystemRoot", "")}, None,
                                err, timeout_s=1)
    assert rc == LR.EXIT_PRODUCER_TIMEOUT and out == "" and time.time() - t0 < 30
    assert "producer_timeout_s" in err.read_text(encoding="utf-8")
    # a command that finishes in time is untouched
    assert speed_runner([sys.executable, "-c", "print('x')"], None, {"SystemRoot": os.environ.get("SystemRoot", "")}, None, None,
                             timeout_s=30) == (0, "x\n" if os.linesep == "\n" else "x\r\n")


def test_speed_t_new_plan_keys_default_off_and_are_validated(tmp_path):
    p = make_speed_plan(tmp_path, [wave("w1")])
    assert p["producer_timeout_s"] == 0.0 and p["qc_full_audit"] is True
    assert make_speed_plan(tmp_path, [wave("w1")], producer_timeout_s=900)["producer_timeout_s"] == 900.0
    for bad in ({"producer_timeout_s": -1}, {"producer_timeout_s": True}, {"producer_timeout_s": "9"},
                {"qc_full_audit": "no"}):
        with pytest.raises(LR.PlanError):
            make_speed_plan(tmp_path, [wave("w1")], **bad)


class _TimeoutAwareFake(Fake):
    """Fake that accepts ``timeout_s`` like ``default_runner`` and records what each command got."""

    def __init__(self) -> None:
        super().__init__()
        self.timeouts: List[Any] = []

    def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None, timeout_s=None):
        self.timeouts.append((list(argv)[2], timeout_s))
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_speed_t_producer_timeout_is_passed_to_the_producer_only_when_set(tmp_path):
    fake = _TimeoutAwareFake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert fake.timeouts and all(t is None for _, t in fake.timeouts)            # flag off: nobody gets a timeout
    fake = _TimeoutAwareFake()
    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900), fake)
    assert [(m, t) for m, t in fake.timeouts if t is not None] == [("muse_studio.pool_runner", 900.0)]
    # a runner without a timeout_s parameter (the plain Fake) still works with the flag on: no kwarg is passed
    fake = Fake()
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900), fake)
    assert out["counts"]["DONE"] == 1


def test_speed_t_timed_out_producer_goes_through_intake_with_its_exit_code(tmp_path):
    fake = Fake()
    fake.producer_rc = lambda acct, wave: LR.EXIT_PRODUCER_TIMEOUT
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), max_wave_attempts=1, producer_timeout_s=900), fake)
    intake = fake.of("intake")
    assert intake and fake._opt(intake[0]["argv"], "--lane-exit-code") == str(LR.EXIT_PRODUCER_TIMEOUT)
    assert out["counts"]["DONE"] == 0   # a timed-out producer is a failed attempt, never a silent success


def _qc_audit_calls(fake):
    return [c for c in fake.calls if c["mod"] == "muse_studio.cli" and c["argv"][3] == "qc-audit"]


def test_speed_t_qc_full_audit_flag_skips_only_the_end_of_run_audit(tmp_path):
    fake = Fake()
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), qc_scope="wave"), fake)
    assert len(_qc_audit_calls(fake)) == 1 and out["qc_full"]["status"] == "OK"        # default: today's audit
    fake = Fake()
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), qc_scope="wave", qc_full_audit=False), fake)
    assert _qc_audit_calls(fake) == [] and out["qc_full"] == {"status": LR.SKIPPED_PLAN}
    assert out["counts"]["DONE"] == 1


def test_speed_t_run_plan_does_not_call_a_plan_skipped_full_audit_owed(tmp_path):
    raw = {"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"), "muse_tag": "tag", "python": "py",
           "logs_dir": str(tmp_path / "logs"), "accounts": ["A"], "waves": [wave("w1")], "qc_scope": "wave",
           "world_rules": {"speed_t_v1": True}, "qc_full_audit": False, "backoff_s": 1, "max_wait_s": 5}
    (tmp_path / "plan.json").write_text(json.dumps(raw), encoding="utf-8")
    out, code = LR.run_plan(tmp_path / "plan.json", runner=Fake())
    assert (code, out["code"], out["ok"]) == (0, "OK", True)


# ---- D27: a child that could not even start (0xC0000142) is transient, never a SPEC_FAILED --------------------------
def test_d27_is_spawn_failure_classifies_init_codes_signed_or_not():
    assert LR.is_spawn_failure(0xC0000142) and LR.is_spawn_failure(3221225794)
    assert LR.is_spawn_failure(0xC0000142 - 2 ** 32) and LR.is_spawn_failure(LR.EXIT_SPAWN_FAILED)
    assert not LR.is_spawn_failure(0xC0000017) and not LR.is_spawn_failure(0xC000012D)
    assert not any(LR.is_spawn_failure(rc) for rc in (0, 1, 2, 3, 4, 8, 124, 0xC0000005))


@pytest.mark.skipif(os.name != "nt", reason="exit code 0xC0000142 only survives as such on Windows")
def test_d27_default_runner_respawns_a_command_that_died_in_loader_init(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(LR, "SPAWN_BACKOFF_S", 0.01)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0.0)
    marker = tmp_path / "ran_once"
    code = ("import os, sys\nm = sys.argv[1]\nif not os.path.exists(m):\n    open(m, 'w').close()\n"
            "    import ctypes\n    ctypes.windll.kernel32.ExitProcess(0xC0000142)\nprint('ok')")
    rc, out = speed_runner([sys.executable, "-c", code, str(marker)], None, {"SystemRoot": os.environ.get("SystemRoot", "")}, None, None)
    assert rc == 0 and out.strip() == "ok"


@pytest.mark.skipif(os.name != "nt", reason="exit code 0xC0000142 only survives as such on Windows")
def test_d27_default_runner_gives_up_after_its_retries_and_reports_the_init_code(monkeypatch):
    import sys
    monkeypatch.setattr(LR, "SPAWN_BACKOFF_S", 0.01)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0.0)
    monkeypatch.setattr(LR, "SPAWN_RETRIES", 2)
    rc, _ = speed_runner([sys.executable, "-c", "import ctypes; ctypes.windll.kernel32.ExitProcess(0xC0000142)"], None, {"SystemRoot": os.environ.get("SystemRoot", "")},
                              None, None)
    assert rc == 0xC0000142


def test_d27_default_runner_popen_oserror_is_retried_then_reported_as_spawn_failure(monkeypatch):
    calls: List[int] = []

    def boom(*a, **k):
        calls.append(1)
        raise OSError(1455, "paging file too small")

    monkeypatch.setattr(LR.subprocess, "Popen", boom)
    monkeypatch.setattr(LR, "SPAWN_BACKOFF_S", 0.0)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0.0)
    assert speed_runner(["x"], None, {}, None, None) == (LR.EXIT_SPAWN_FAILED, "")
    assert len(calls) == LR.SPAWN_RETRIES + 1


class _SpecSpawnFake(Fake):
    """Fake whose first ``n_fail`` spec processes die with 0xC0000142 before running anything."""

    def __init__(self, n_fail: int) -> None:
        super().__init__()
        self.n_fail = n_fail

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "muse_studio.cli" and a[3] == "lane-design":
            with self.lock:
                self.calls.append({"mod": a[2], "verb": "", "sub": "spec", "argv": a, "stdin": stdin_text,
                                   "env": dict(env)})
                if self.n_fail > 0:
                    self.n_fail -= 1
                    return 0xC0000142, ""
            return 0, json.dumps({"ok": True, "broker_children": ["K1", "K2"], "code": "OK"})
        return super().__call__(argv, cwd, env, stdin_text, err_path)


def test_d27_spec_spawn_failure_requeues_without_spending_an_attempt(tmp_path):
    fake = _SpecSpawnFake(n_fail=3)
    sleeps: List[float] = []
    out = run(make_speed_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",), max_account_waits=10,
                        max_wave_attempts=1), fake, sleeps)
    assert out["counts"]["DONE"] == 2 and out["counts"]["FAILED"] == 0
    assert not any("SPEC_FAILED" in str(w.get("reason", "")) for w in out["waves"].values())
    assert sleeps                      # the worker backed off instead of hammering the spawn
    assert fake.n_fail == 0


def test_d27_spec_that_never_starts_leaves_the_wave_not_run_not_spec_failed(tmp_path):
    fake = _SpecSpawnFake(n_fail=10 ** 6)
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), max_account_waits=3), fake)
    st = out["waves"]["w1"]
    assert st["state"] == "NOT_RUN" and "SPEC_FAILED" not in str(st)
    assert fake.of("acquire") == [] and fake.of("pool_runner") == []     # nothing was leased or sent


def test_d27_a_real_spec_refusal_is_still_spec_failed(tmp_path):
    fake = Fake()
    fake.spec_ok = False
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert out["waves"]["w1"]["state"] == "FAILED" and "SPEC_FAILED" in str(out["waves"]["w1"])


def test_speed_t_unkillable_producer_is_not_reported_as_stopped(monkeypatch):
    import subprocess as sp

    class Stuck:
        pid = 4242
        returncode = None

        def communicate(self, *a, **k):
            raise sp.TimeoutExpired("x", 1)

        def kill(self):
            pass

        def poll(self):
            return None

    monkeypatch.setattr(LR.subprocess, "Popen", lambda *a, **k: Stuck())
    monkeypatch.setattr(LR, "_WindowsProducerJob", lambda: None)
    monkeypatch.setattr(LR, "_kill_tree", lambda pid: None)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0.0)
    with pytest.raises(RuntimeError, match="did not die"):
        speed_runner(["x"], None, {}, None, None, timeout_s=1)


def test_speed_t_kwargs_runner_gets_the_producer_timeout(tmp_path):
    seen: List[Any] = []
    inner = Fake()

    def wrapped(argv, cwd, env, stdin_text, err_path, **kw):
        seen.append((list(argv)[2], kw.get("timeout_s")))
        return inner(argv, cwd, env, stdin_text, err_path)

    run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900), wrapped)
    assert [(m, t) for m, t in seen if t is not None] == [("muse_studio.pool_runner", 900.0)]


def test_speed_t_unenforceable_timeout_is_reported(tmp_path):
    fake = Fake()   # positional runner: cannot take timeout_s
    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=900)
    run(plan, fake)
    rows = [json.loads(x) for x in (Path(plan["muse_film"]) / "timings.jsonl").read_text("utf-8").splitlines()]
    assert [r["status"] for r in rows if r["stage"] == "lane_producer_timeout_unenforced"] == ["WARN"]


class StuckProducer(PidFake):
    """The w1 producer reports its pid, then the runner raises (the kill did not end it) while the pid may still live."""

    def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
        out = super().__call__(argv, cwd, env, stdin_text, err_path, on_start)
        if argv[2] == "muse_studio.pool_runner" and argv[4].endswith("job-w1"):
            raise RuntimeError("producer pid did not die after producer_timeout_s kill; custody held")
        return out


def _producers_of(fake, wid: str) -> List[Any]:
    return [c for c in fake.calls if c["argv"][2] == "muse_studio.pool_runner" and c["argv"][4].endswith(f"job-{wid}")]


def test_speed_t_error_path_holds_custody_while_the_producer_lives(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1"), wave("w2", ids=["s9"])])
    logs = Path(plan["logs_dir"])
    fake, sleeps = StuckProducer(logs, LIVE_PID), []
    out = run(plan, fake, sleeps)
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["custody_held"] is True and w1["intake_code"] is None
    assert f"producer pid {LIVE_PID} may still be running" in w1["reconcile_with"]
    assert "job-w1" not in intake_jobs(fake) and fake.of("release") == []
    assert len(_producers_of(fake, "w1")) == 1                            # never resent
    assert sum(sleeps) >= LR.PRODUCER_EXIT_WAIT_S                         # waited before giving up
    assert out["accounts"][w1["account"]]["retired_kind"] == "CUSTODY_HELD"
    assert out["waves"]["w2"]["state"] == "DONE"
    (e,) = journal_of(logs)                                               # still owed: the next run's recovery decides
    assert e["jd"] == "job-w1" and e["producer_pid"] == LIVE_PID


def test_speed_t_error_path_intakes_only_after_the_producer_exited(tmp_path, monkeypatch):
    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",))
    fake, order = StuckProducer(Path(plan["logs_dir"]), LIVE_PID), []
    alive = iter([True, True, True])

    def pid_alive(pid):
        up = next(alive, False)
        order.append(("alive", up, "job-w1" in intake_jobs(fake)))
        return up

    monkeypatch.setattr(lane_mod, "_pid_alive", pid_alive)
    out = run(plan, fake)
    assert order == [("alive", True, False)] * 3 + [("alive", False, False)]
    assert intake_jobs(fake).count("job-w1") == 1 and fake.of("release") == []
    assert len(_producers_of(fake, "w1")) == 1
    assert out["waves"]["w1"]["custody_held"] is True


def test_speed_t_held_producer_is_visible_to_the_autopilot_as_broker_hold(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = run(plan, StuckProducer(Path(plan["logs_dir"]), LIVE_PID))
    hold = out["waves"]["w1"]["broker_hold"]      # lane_autopilot._detect_held keys on this, not on custody_held
    assert hold and "may still be running" in hold[0]


def test_speed_t_unconfirmed_tree_kill_holds_custody_even_when_the_root_is_dead(tmp_path):
    class TreeSurvives(PidFake):
        def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
            out = super().__call__(argv, cwd, env, stdin_text, err_path, on_start)
            if argv[2] == "muse_studio.pool_runner" and argv[4].endswith("job-w1"):
                raise LR.ProducerNotStopped("killed, taskkill failed")
            return out

    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",))
    logs = Path(plan["logs_dir"])
    fake = TreeSurvives(logs, DEAD_PID)            # the journalled root pid is dead
    out = run(plan, fake)
    w1 = out["waves"]["w1"]
    assert w1["custody_held"] is True and w1["broker_hold"] and "job-w1" not in intake_jobs(fake)
    assert fake.of("release") == [] and len(_producers_of(fake, "w1")) == 1
    assert [e["jd"] for e in journal_of(logs)] == ["job-w1"]


def test_speed_t_default_runner_raises_when_the_tree_kill_is_not_confirmed(monkeypatch):
    monkeypatch.setattr(LR, "_WindowsProducerJob", lambda: None)
    monkeypatch.setattr(LR, "_kill_tree", lambda pid: False)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0.0)
    with pytest.raises(LR.ProducerNotStopped, match="process tree"):
        speed_runner([sys.executable, "-c", "import time; time.sleep(60)"], None, {"SystemRoot": os.environ.get("SystemRoot", "")}, None, None,
                          timeout_s=1)


def test_speed_t_default_runner_pipe_error_never_reads_as_a_stopped_producer(monkeypatch):
    """Codex r4 H3: communicate() failing for a reason other than the timeout must hold custody, not go to intake."""
    def broken(self, *a, **k): raise OSError("pipe")
    monkeypatch.setattr(LR.subprocess.Popen, "communicate", broken)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0.0)
    argv = [sys.executable, "-c", "import time; time.sleep(2)"]
    with pytest.raises(LR.ProducerNotStopped, match="OSError"):
        speed_runner(argv, None, {"SystemRoot": os.environ.get("SystemRoot", "")}, None, None, on_start=lambda pid: None)
    # Codex r5 M: any other command keeps its own error (no custody hold for a failed intake / acquire)
    with pytest.raises(OSError, match="pipe"):
        speed_runner(argv, None, {"SystemRoot": os.environ.get("SystemRoot", "")}, None, None)


def test_speed_t_kill_tree_confirms_only_on_taskkill_success(monkeypatch):
    class R:
        def __init__(self, rc): self.returncode = rc
    monkeypatch.setattr(LR.os, "name", "nt")
    monkeypatch.setattr(LR.subprocess, "run", lambda *a, **k: R(0))
    assert LR._kill_tree(1) is True
    for rc in (255, 128, 1):        # 255 also happens when the launcher exits as its child dies: fail closed
        monkeypatch.setattr(LR.subprocess, "run", lambda *a, rc=rc, **k: R(rc))
        assert LR._kill_tree(1) is False

    def boom(*a, **k): raise OSError("x")
    monkeypatch.setattr(LR.subprocess, "run", boom)
    assert LR._kill_tree(1) is False


def test_speed_t_unconfirmed_kill_survives_a_restart_and_blocks_intake(tmp_path):
    class TreeSurvives(PidFake):
        def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
            out = super().__call__(argv, cwd, env, stdin_text, err_path, on_start)
            if argv[2] == "muse_studio.pool_runner" and argv[4].endswith("job-w1"):
                raise LR.ProducerNotStopped("killed, taskkill failed")
            return out

    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",))
    logs = Path(plan["logs_dir"])
    run(plan, TreeSurvives(logs, DEAD_PID))
    (e,) = journal_of(logs)
    assert e["tree_unconfirmed"] is True
    # next run: the journal is replayed by a new runner (the previous runner's pid is dead): no intake, still held
    prev = LR.custody_file(logs, os.getpid())
    seed_journal(logs, e)                                   # the entry as the dead runner left it
    prev.unlink(missing_ok=True)
    fake = Fake()
    out = run(make_speed_plan(tmp_path, [wave("w2")], accounts=("A", "B")), fake)
    assert "job-w1" not in intake_jobs(fake) and fake.of("release") == []
    (held,) = out["resumed"]["held"]
    assert held["job"] == "job-w1" and "not confirmed" in held["why"]
    assert out["accounts"]["A"]["retired_kind"] == "CUSTODY_HELD"
    # Codex r5 H: the same plan restarted: account B is free but must not send the held wave's shots again
    seed_journal(logs, e)
    fake = Fake()
    out = run(make_speed_plan(tmp_path, [wave("w1")], accounts=("A", "B")), fake)
    assert fake.of("acquire") == [] and intake_jobs(fake) == []
    assert [c for c in fake.calls if c["mod"] == "muse_studio.pool_runner"] == []
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["custody_held"] is True and w1["broker_hold"] and w1["job_dir"] == "job-w1"
    # ... and with resume on, the state saved while blocking it keeps the waves the previous run finished
    for p in logs.glob(LR.CUSTODY_GLOB):
        p.unlink()
    w0 = wave("w0", ids=["s7"])
    assert run(make_speed_plan(tmp_path, [w0], accounts=("B",), resume=True), Fake())["waves"]["w0"]["state"] == "DONE"
    seed_journal(logs, e)
    saved: List[str] = []
    real_save = LR.LaneRunner._save_state

    def spy(self):
        saved.append(self.waves["w0"].state)
        real_save(self)

    fake = Fake()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(LR.LaneRunner, "_save_state", spy)
        out = run(make_speed_plan(tmp_path, [w0, wave("w1")], accounts=("A", "B"), resume=True), fake)
    assert saved and set(saved) == {"DONE"} and fake.of("acquire") == []
    assert out["waves"]["w1"]["custody_held"] is True


@pytest.mark.parametrize("unconfirmed", [False, True])
def test_speed_t_restart_with_a_live_producer_never_resends_its_wave(tmp_path, unconfirmed):
    plan = make_speed_plan(tmp_path, [wave("w1"), wave("w2", ids=["s9"])], accounts=("A", "B"))
    seed_journal(Path(plan["logs_dir"]), entry("w1", producer_pid=LIVE_PID, ids=["s1", "s2"],
                                               **({"tree_unconfirmed": True} if unconfirmed else {})))
    fake = Fake()
    out = run(plan, fake)
    assert len(fake.of("acquire")) == 1 and out["waves"]["w2"]["state"] == "DONE"   # only the unrelated wave
    w1 = out["waves"]["w1"]
    assert w1["state"] == "FAILED" and w1["custody_held"] is True and w1["job_dir"] == "job-w1"
    assert "still running" in w1["broker_hold"][0] and "job-w1" not in intake_jobs(fake)


@pytest.mark.parametrize("accounts", [("A",), ("A", "B")])
def test_speed_t_every_wave_of_a_held_producer_keeps_its_held_row(tmp_path, accounts):
    """Codex r6 H: neither the retired account's sweep nor a held dependency may leave a held shot NOT_RUN/SKIPPED."""
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1"]), wave("w2", ids=["s2"], after=["w1"])], accounts=accounts)
    seed_journal(Path(plan["logs_dir"]), entry("w1", producer_pid=LIVE_PID, ids=["s1", "s2"]))
    fake = Fake()
    out = run(plan, fake)
    assert fake.of("acquire") == []
    for wid in ("w1", "w2"):
        row = out["waves"][wid]
        assert row["state"] == "FAILED" and row["custody_held"] is True and row["job_dir"] == "job-w1"
        assert row["broker_hold"] and row["reason"].startswith("CUSTODY_HELD")


def test_speed_t_a_shot_the_spec_dropped_is_not_held_with_the_live_producer(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1"), wave("w3", ids=["s2"])], accounts=("A", "B"))
    seed_journal(Path(plan["logs_dir"]), entry("w1", producer_pid=LIVE_PID, ids=["s1", "s2"], spec_dropped=["s2"],
                                               spec_dropped_reason="SPEC_FAILED: s2"))
    out = run(plan, Fake())
    w1 = out["waves"]["w1"]
    assert w1["custody_held"] is True and w1["spec_dropped"] == ["s2"] and w1["spec_dropped_reason"] == "SPEC_FAILED: s2"
    assert out["waves"]["w3"]["state"] == "DONE"


def test_speed_t_held_row_names_a_job_even_when_prepare_gave_no_job_id(tmp_path):
    class NoJobId(Fake):
        def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
            rc, out = super().__call__(argv, cwd, env, stdin_text, err_path)
            if list(argv)[3:5] == ["lane", "prepare"]:
                doc = json.loads(out)
                doc.pop("job_dir", None)
                out = json.dumps(doc)
            if argv[2] == "muse_studio.pool_runner":
                raise LR.ProducerNotStopped("killed, taskkill failed")
            return rc, out

    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",))
    out = run(plan, NoJobId())
    w1 = out["waves"]["w1"]
    assert w1["custody_held"] is True and w1["broker_hold"] and w1["job_dir"]


def test_speed_t_unpersistable_tree_unconfirmed_flag_stops_the_run(tmp_path, monkeypatch):
    class TreeSurvives(PidFake):
        def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
            out = super().__call__(argv, cwd, env, stdin_text, err_path, on_start)
            if argv[2] == "muse_studio.pool_runner" and argv[4].endswith("job-w1"):
                monkeypatch.setattr(LR.LaneRunner, "_journal_write", lambda self: False)   # the flag cannot be written
                raise LR.ProducerNotStopped("killed, taskkill failed")
            return out

    real_write = LR.LaneRunner._journal_write
    plan = make_speed_plan(tmp_path, [wave("w1"), wave("w2")], accounts=("A",))
    logs = Path(plan["logs_dir"])
    out = run(plan, TreeSurvives(logs, DEAD_PID))
    assert out["stop_reason"].startswith("CUSTODY_JOURNAL_UNWRITABLE") and out["waves"]["w1"]["custody_held"] is True
    assert out["waves"]["w2"]["state"] != "DONE"            # no further sends after the flag was lost
    # Uncertainty is persisted before sending; the fallback also protects older journals without that field.
    assert all(e.get("tree_unconfirmed") for e in journal_of(logs))  # uncertainty was durable BEFORE the send
    assert list(logs.glob("tree_unconfirmed-*.flag"))
    for path in journal_files(logs):
        doc = json.loads(path.read_text("utf-8"))
        for e in doc["entries"]:
            e.pop("tree_unconfirmed", None)
        path.write_text(json.dumps(doc), "utf-8")
    monkeypatch.setattr(LR.LaneRunner, "_journal_write", real_write)
    fake = Fake()
    out = run(make_speed_plan(tmp_path, [wave("w3")], accounts=("A", "B")), fake)
    assert "job-w1" not in intake_jobs(fake) and fake.of("release") == []
    (held,) = out["resumed"]["held"]
    assert held["job"] == "job-w1" and "not confirmed" in held["why"]


def test_speed_t_live_producer_without_a_job_id_is_still_a_named_broker_hold(tmp_path):
    class NoJob(StuckProducer):
        def __call__(self, argv, cwd, env, stdin_text, err_path, on_start=None):
            if list(argv)[3:5] == ["lane", "prepare"]:
                rc, out = Fake.__call__(self, argv, cwd, env, stdin_text, err_path)
                doc = json.loads(out)
                doc.pop("job_dir", None)
                return rc, json.dumps(doc)
            return super().__call__(argv, cwd, env, stdin_text, err_path, on_start)

    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",))
    fake = NoJob(Path(plan["logs_dir"]), LIVE_PID)
    out = run(plan, fake)
    w1 = out["waves"]["w1"]
    assert w1["custody_held"] is True and w1["broker_hold"] and w1["job_dir"]
    assert intake_jobs(fake) == [] and fake.of("release") == []   # the live producer was waited for, never intaken


@pytest.mark.parametrize("rules", [None, {"speed_t_v1": False}])
def test_speed_t_flag_off_plan_summary_and_timings_are_byte_identical_to_main(tmp_path, monkeypatch, rules):
    import dataclasses
    import subprocess
    import types
    source = subprocess.check_output(["git", "show", "main:src/film_pipeline/agentic/lane_runner.py"], text=True,
                                     encoding="utf-8")
    legacy = types.ModuleType("_speed_t_main_reference")
    monkeypatch.setitem(sys.modules, legacy.__name__, legacy)
    exec(compile(source, "main:lane_runner.py", "exec"), legacy.__dict__)
    monkeypatch.setattr(legacy, "_pid_alive", lambda pid: pid == LIVE_PID)
    raw = {"film_root": str(tmp_path / "film"), "muse_film": str(tmp_path / "muse"), "muse_tag": "tag",
           "python": "py", "logs_dir": str(tmp_path / "logs"), "accounts": ["A"], "waves": [wave("w1")],
           "qc_scope": "wave", "producer_timeout_s": 1, "qc_full_audit": False}
    if rules is not None:
        raw["world_rules"] = rules
    Path(raw["muse_film"]).mkdir()
    encode = lambda obj: json.dumps(obj, sort_keys=True, default=lambda v: dataclasses.asdict(v)
                                   if dataclasses.is_dataclass(v) else sorted(v)).encode()
    assert encode(LR.load_plan(raw)) == encode(legacy.load_plan(raw))
    receipts = []
    for module in (legacy, LR):
        fake = Fake()
        out = module.LaneRunner(module.load_plan(raw), runner=fake, sleep=lambda s: None,
                                clock=lambda: 1_800_000_000.0, base_env={}, disk_probe=lambda p: 100 * 1024**3).run()
        timings = Path(raw["muse_film"]) / LR.TIMINGS_NAME
        receipts.append((encode(out), timings.read_bytes(), encode(fake.calls)))
        timings.unlink()
    assert receipts[0] == receipts[1]


def test_speed_t_flag_off_default_runner_preserves_legacy_call_and_spawn_error(monkeypatch):
    class Child:
        pid, returncode = 42, 7

        def communicate(self, data):
            assert data == b"input"
            return b"output\xff", None

    monkeypatch.setattr(LR.subprocess, "Popen", lambda *a, **k: Child())
    monkeypatch.setattr(LR.time, "sleep", lambda s: pytest.fail("flag-off spawn must not sleep"))
    seen = []
    assert LR.default_runner(["x"], None, {}, "input", None, on_start=seen.append) == (7, "output\ufffd")
    assert seen == [42]

    def fail(*a, **kw):
        raise OSError("cannot spawn")

    monkeypatch.setattr(LR.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="cannot spawn"):
        LR.default_runner(["x"], None, {}, None, None)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_speed_t_timeout_must_be_finite(tmp_path, bad):
    with pytest.raises(LR.PlanError, match="finite"):
        make_speed_plan(tmp_path, [wave("w1")], producer_timeout_s=bad)


@pytest.mark.parametrize("rc", [0xC0000142, 0xC0000017, 0xC000012D])
def test_speed_t_never_respawns_a_started_producer_even_without_stdout(monkeypatch, rc):
    calls = []

    class Child:
        pid, returncode = 42, rc

        def communicate(self, *a, **kw):
            return b"", None

    def spawn(*a, **kw):
        calls.append(1)
        return Child()

    monkeypatch.setattr(LR.subprocess, "Popen", spawn)
    monkeypatch.setattr(LR, "SPAWN_GAP_S", 0)
    assert speed_runner(["x"], None, {}, None, None, on_start=lambda pid: None) == (rc, "")
    assert len(calls) == 1


def test_speed_t_legacy_journal_blocks_other_takes_and_fed_waves(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1"]), wave("w2", ids=["s1"])])
    seed_journal(Path(plan["logs_dir"]), entry("w1", producer_pid=LIVE_PID))  # old journal has no ids
    fake = Fake()

    def feed(w, state, detail):
        return ([LR.Wave("dynamic", "video", ["s1"])] if w.wave_id == "w1" else []), ""

    out = LR.LaneRunner(plan, runner=fake, sleep=lambda s: None, base_env={}, feed=feed).run()
    assert fake.of("acquire") == [] and fake.of("pool_runner") == []
    assert all(out["waves"][wid]["custody_held"] for wid in ("w1", "w2", "dynamic"))


@pytest.mark.parametrize("kind", ["video", "stills"])
def test_speed_t_multiple_held_jobs_keep_exact_shots_for_real_autopilot_reader(tmp_path, kind):
    from film_pipeline.agentic import lane_autopilot as AP
    plan = make_speed_plan(tmp_path, [wave("w1", kind, ids=["s1", "s2", "s3"])])
    entries = [entry("w1", kind=kind, lease_key="first", jd="j-first", ids=["s1"], producer_pid=LIVE_PID),
               entry("w1", kind=kind, lease_key="second", jd="j-second", ids=["s2"], producer_pid=LIVE_PID)]
    seed_journal(Path(plan["logs_dir"]), *entries)
    fake = Fake()
    row = run(plan, fake)["waves"]["w1"]
    assert fake.of("acquire") == [] and row["custody_unsent"] == ["s3"]
    ctx = object.__new__(AP.Ctx)
    ctx.st, ctx.cfg, ctx.clock = {"held": {}}, {"reconcile_settle_s": 10}, lambda: 100
    assert ctx._detect_held("w1", row, {"ids": ["s1", "s2", "s3"], "kind": kind}) == {"s1", "s2"}
    assert set(ctx.st["held"]) == {"j-first|s1", "j-second|s2"}


@pytest.mark.parametrize("kind", ["video", "stills"])
def test_speed_t_restart_rows_through_autopilot_never_resend_held_shots(tmp_path, monkeypatch, kind):
    from test_s1_autopilot import World
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    world = World(tmp_path, stills=("s1", "s2", "s3") if kind == "stills" else (),
                  video=("s1", "s2", "s3") if kind == "video" else (), needs={}, streaming=False)
    world.custody = lambda jd, info: (False, "still held")
    original_round = world.run_round
    started = []

    def round_runner(path):
        raw = json.loads(Path(path).read_text("utf-8"))
        if started:
            return original_round(path)
        started.append(True)
        assert len(raw["waves"]) == 1 and set(raw["waves"][0]["ids"]) == {"s1", "s2", "s3"}
        raw["world_rules"] = {"speed_t_v1": True}
        raw["accounts"] = ["A", "B"]
        wid = raw["waves"][0]["wave_id"]
        seed_journal(Path(raw["logs_dir"]),
                     entry(wid, kind=kind, lease_key="first", jd="j-first", ids=["s1"], producer_pid=LIVE_PID),
                     entry(wid, kind=kind, lease_key="second", jd="j-second", ids=["s2"], producer_pid=LIVE_PID))
        fake = Fake()
        out = run(LR.load_plan(raw), fake)
        assert fake.of("pool_runner") == []
        return out, 1

    out, code = world.go(run_round=round_runner)
    assert code == 1 and out["code"] == "STOP_HELD"
    assert set(world.state()["held"]) == {"j-first|s1", "j-second|s2"}
    assert all(set(x["wave"]["ids"]) <= {"s3"} for x in world.sent)
    assert out["items"][kind]["s3"] == "PASS"   # an unsent wave mate is refunded, not stuck under either job


@pytest.mark.parametrize("live_owner", [False, True])
def test_speed_t_unsettled_intake_or_live_runner_blocks_same_shot(tmp_path, live_owner):
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1"]), wave("w2", ids=["s9"])], intake_retries=0)
    old = seed_journal(Path(plan["logs_dir"]), entry("old", ids=["s1"]),
                       pid=LIVE_PID if live_owner else DEAD_PID)
    fake = Fake()
    fake.intake_override = lambda w, n: {"ok": True, "code": "ATTENTION", "state": "AMBIGUOUS"} if w == "old" else None
    out = run(plan, fake)
    assert out["waves"]["w1"]["custody_held"] is True and out["waves"]["w2"]["state"] == "DONE"
    assert len(fake.of("acquire")) == 1
    if live_owner:
        assert old.exists() and "job-old" not in intake_jobs(fake)


def _legacy_request(tmp_path: Path, e: Dict[str, Any], ids: List[str]) -> Dict[str, Any]:
    jd = tmp_path / "jobs" / e["jd"]
    jd.mkdir(parents=True, exist_ok=True)
    (jd / "batch_request.json").write_text(json.dumps({"lease": {"lease_key": e["lease_key"]},
                                                       "slots": [{"slot_id": i, "shot_id": i} for i in ids]}),
                                           encoding="utf-8")
    return {**e, "jd_path": str(jd)}


@pytest.mark.parametrize("request_on_disk", [True, False])
def test_speed_t_legacy_entry_holds_the_shots_its_job_sent_not_the_replanned_wave(tmp_path, request_on_disk):
    """Codex finish H1: old w1 sent s1 (journal without ids); the restart re-plans w1=[s2], w2=[s1]. The hold follows the
    job's own batch request (s1 -> w2 held, w1 runs); without a readable request it fails closed (both held)."""
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s2"]), wave("w2", ids=["s1"])], accounts=("A", "B"))
    e = entry("w1", producer_pid=LIVE_PID)
    assert "ids" not in e
    if request_on_disk:
        e = _legacy_request(tmp_path, e, ["s1"])
    seed_journal(Path(plan["logs_dir"]), e)
    fake = Fake()
    out = run(plan, fake)
    w2 = out["waves"]["w2"]
    assert w2["state"] == "FAILED" and w2["custody_held"] is True
    assert w2["custody_jobs"][0]["ids"] == ["s1"] and w2["custody_unsent"] == []
    sent = [c["argv"] for c in fake.of("acquire")]
    if request_on_disk:
        assert out["waves"]["w1"]["state"] == "DONE" and len(sent) == 1 and "-w1-" in Fake._opt(sent[0], "--lease-key")
    else:
        assert sent == [] and out["waves"]["w1"]["custody_held"] is True


def test_speed_t_legacy_request_of_another_lease_is_not_trusted(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s2"]), wave("w2", ids=["s1"])], accounts=("A", "B"))
    e = entry("w1", producer_pid=LIVE_PID)
    e = {**_legacy_request(tmp_path, {**e, "lease_key": "other-lease"}, ["s2"]), "lease_key": e["lease_key"]}
    seed_journal(Path(plan["logs_dir"]), e)
    fake = Fake()
    out = run(plan, fake)
    assert fake.of("acquire") == [] and all(out["waves"][w]["custody_held"] for w in ("w1", "w2"))


@pytest.mark.parametrize("kind", ["stills", "video"])
def test_speed_t_settled_wave_mate_of_a_held_job_is_not_refunded_or_resent(tmp_path, monkeypatch, kind):
    """Codex finish H2: grouped [s1, s2]; a live producer holds s1, a job the start-up intake settled REGISTERED sent s2.
    s2 is not custody_unsent (no refund, no re-pick): the autopilot holds it under its settled job and decides from it."""
    plan = make_speed_plan(tmp_path, [wave("w1", kind, ids=["s1", "s2"])], accounts=("A", "B"), intake_retries=0)
    seed_journal(Path(plan["logs_dir"]),
                 entry("w1", kind=kind, lease_key="L-live", jd="job-live", ids=["s1"], producer_pid=LIVE_PID),
                 entry("w1", kind=kind, lease_key="L-reg", jd="job-reg", ids=["s2"]))
    fake = Fake()
    fake.intake_override = lambda w, n: ({"ok": True, "code": "OK", "state": "SETTLED",
                                          "children": [{"slot_id": "s2", "state": "REGISTERED"}]}
                                         if w == "reg" else None)
    row = run(plan, fake)["waves"]["w1"]
    assert fake.of("acquire") == [] and intake_jobs(fake) == ["job-reg"]
    assert row["state"] == "FAILED" and row["custody_unsent"] == [] and row["job_dir"] == "job-live"
    assert [(j["job_dir"], j["ids"], j.get("settled", False)) for j in row["custody_jobs"]] == \
        [("job-live", ["s1"], False), ("job-reg", ["s2"], True)]
    # through the real autopilot reader: neither shot is refunded or queued again
    from test_s1_autopilot import World
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    world = World(tmp_path / "ap", stills=("s1", "s2") if kind == "stills" else (),
                  video=("s1", "s2") if kind == "video" else (), needs={}, streaming=False)
    world.custody = lambda jd, info: (False, "still held")
    started: List[bool] = []

    def round_runner(path):
        raw = json.loads(Path(path).read_text("utf-8"))
        if started:
            return world.run_round(path)
        started.append(True)
        assert len(raw["waves"]) == 1 and set(raw["waves"][0]["ids"]) == {"s1", "s2"}
        raw["world_rules"], raw["accounts"], raw["intake_retries"] = {"speed_t_v1": True}, ["A", "B"], 0
        wid = raw["waves"][0]["wave_id"]
        seed_journal(Path(raw["logs_dir"]),
                     entry(wid, kind=kind, lease_key="L-live", jd="job-live", ids=["s1"], producer_pid=LIVE_PID),
                     entry(wid, kind=kind, lease_key="L-reg", jd="job-reg", ids=["s2"]))
        f2 = Fake()
        f2.intake_override = fake.intake_override
        out = run(LR.load_plan(raw), f2)
        assert f2.of("pool_runner") == []
        return out, 1

    out, code = world.go(run_round=round_runner)
    assert out["code"] == "STOP_HELD" and world.sent == []
    assert set(world.state()["held"]) == {"job-live|s1", "job-reg|s2"}
    assert world.state()[kind]["s2"]["attempts"] == 1   # the send of s2 was not refunded


def _live_and_reg(kind: str = "video") -> List[Dict[str, Any]]:
    return [entry("w1", kind=kind, lease_key="L-live", jd="job-live", ids=["s1"], producer_pid=LIVE_PID),
            entry("w1", kind=kind, lease_key="L-reg", jd="job-reg", ids=["s2"])]


def _reg_intake(w, n):
    return ({"ok": True, "code": "OK", "state": "SETTLED", "children": [{"slot_id": "s2", "state": "REGISTERED"}]}
            if w == "reg" else None)


def test_speed_t_settled_fact_survives_a_second_restart(tmp_path):
    """Recovery r1 H1: the first restart settles job-reg (its journal entry is dropped) beside the held job-live; a second
    restart before the autopilot read that row still lists s2 under job-reg, never as unsent (no refund)."""
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1", "s2"])], accounts=("A", "B"), intake_retries=0)
    seed_journal(Path(plan["logs_dir"]), *_live_and_reg())
    fake = Fake()
    fake.intake_override = _reg_intake
    first = run(plan, fake)
    assert [(f["job_dir"], f["ids"], f["while"]) for f in first["custody_settled"]] == [("job-reg", ["s2"], ["L-live"])]
    fake2 = Fake()
    fake2.intake_override = _reg_intake
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1", "s2"])], accounts=("A", "B"), intake_retries=0)   # restart
    row = run(plan, fake2)["waves"]["w1"]
    assert intake_jobs(fake2) == [] and fake2.of("acquire") == []
    assert row["state"] == "FAILED" and row["custody_unsent"] == []
    assert [(j["job_dir"], j["ids"], j.get("settled", False)) for j in row["custody_jobs"]] == \
        [("job-live", ["s1"], False), ("job-reg", ["s2"], True)]


def test_speed_t_settled_fact_survives_a_state_save_during_start_up_intake(tmp_path):
    """Recovery r2 H2: on the second restart another job's intake queues its qc-audit (post.qc DEFERRED), which saves the
    state before the previous facts are restored; the save keeps them, so s2 stays under job-reg (no refund)."""
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1", "s2"])], accounts=("A", "B"), intake_retries=0)
    seed_journal(Path(plan["logs_dir"]), *_live_and_reg())
    fake = Fake()
    fake.intake_override = _reg_intake
    run(plan, fake)
    seed_journal(Path(plan["logs_dir"]), entry("x", lease_key="L-a-other", jd="job-other", ids=["s9"]))
    fake2 = Fake()
    fake2.intake_override = lambda w, n: ({"ok": True, "code": "OK", "state": "SETTLED",
                                           "children": [{"slot_id": "s9", "state": "REGISTERED"}],
                                           "post": {"qc": "DEFERRED", "broker_settled": True}}
                                          if w == "other" else None)
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1", "s2"])], accounts=("A", "B"), intake_retries=0)   # restart
    row = run(plan, fake2)["waves"]["w1"]
    assert "job-other" in intake_jobs(fake2) and fake2.of("acquire") == []
    assert row["custody_unsent"] == []
    assert [(j["job_dir"], j["ids"], j.get("settled", False)) for j in row["custody_jobs"]] == \
        [("job-live", ["s1"], False), ("job-reg", ["s2"], True)]


def test_speed_t_settled_fact_outlives_its_held_sibling(tmp_path):
    """WP G5 (r2-H1): a fact is kept for the whole round, also once no held job stands beside it (an older,
    ``while``-scoped fact included: fail closed)."""
    lr = LR.LaneRunner.__new__(LR.LaneRunner)
    lr._custody_jobs = []   # no held job any more: the saved fact is still taken back
    lr._restore_settled_facts([{"job_dir": "job-reg", "lease_key": "L-reg", "ids": ["s2"], "while": ["L-live"]}])
    assert [(j["job_dir"], j["ids"], j["settled"]) for j in lr._custody_jobs] == [("job-reg", {"s2"}, True)]


@pytest.mark.parametrize("credit", ["fingerprint", "journal"])
def test_speed_t_resumed_done_wave_is_held_while_a_producer_may_send_its_shot(tmp_path, credit):
    """Recovery r1 H2 (+H3): w1=[s1] is credited DONE at start-up (previous run's fingerprint, or a settled REGISTERED
    journal job) while a live producer of an older job also holds s1. w1 is held, not DONE: s1 is listed under the live
    job AND the job that finished w1, so nothing picks it again and the autopilot decides from both takes."""
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1"])], accounts=("A", "B"), resume=True, intake_retries=0)
    first = run(plan, Fake())["waves"]["w1"]
    assert first["state"] == "DONE"
    ents = [entry("old", lease_key="L-old", jd="job-old", ids=["s1"], producer_pid=LIVE_PID)]
    fake = Fake()
    done_jd = first["job_dir"]
    if credit == "journal":
        ents.append(entry("w1", lease_key="L-reg", jd="job-reg", ids=["s1"]))
        fake.intake_override = lambda w, n: ({"ok": True, "code": "OK", "state": "SETTLED",
                                              "children": [{"slot_id": "s1", "state": "REGISTERED"}]}
                                             if w == "reg" else None)
        done_jd = "job-reg"
        # w1 was in flight when the runner died (its row is not DONE): only the journal job can credit it
        sp = Path(plan["logs_dir"]) / "runner_state.json"
        doc = json.loads(sp.read_text(encoding="utf-8"))
        doc["waves"]["w1"] = {"state": "RUNNING", "account": "A", "attempts": 1}
        sp.write_text(json.dumps(doc), encoding="utf-8")
    seed_journal(Path(plan["logs_dir"]), *ents)
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1"])], accounts=("A", "B"), resume=True, intake_retries=0)
    row = run(plan, fake)["waves"]["w1"]
    assert fake.of("acquire") == []
    assert row["state"] == "FAILED" and row["custody_held"] is True and row["custody_unsent"] == []
    assert [(j["job_dir"], j["ids"], j.get("settled", False)) for j in row["custody_jobs"]] == \
        [("job-old", ["s1"], False), (done_jd, ["s1"], True)]


@pytest.mark.parametrize("reg_state,decided", [("REGISTERED", ("status", "video", "V1", "FLAGGED",
                                                                "RECONCILED_NO_VERDICT")),
                                               ("NOT_SENT", ("retry", "video", "V1", "RECONCILED_NOT_REGISTERED"))])
@pytest.mark.parametrize("order", [("J-reg", "J-live"), ("J-live", "J-reg")])
def test_autopilot_last_cleared_job_of_a_shot_decides_from_every_job(tmp_path, order, reg_state, decided):
    """Recovery r1 H3: two jobs held V1; one came back NOT_SENT, the other REGISTERED. Whichever clears last, the shot is
    known NOT registered only when no job of it registered a take; else it is flagged, never resent."""
    from film_pipeline.agentic import lane_autopilot as AP
    cx = AP.Ctx.__new__(AP.Ctx)
    cx.st, cx.cfg = {"held": {}}, {"reconcile_settle_s": 10}
    cx.st.update(video={"V1": {"status": "PENDING", "pending": []}}, stills={})
    cx.muse = tmp_path
    for jd in order:
        cx._hold(jd, "V1", "w1", "video", 0.0)
    states = {"J-live": [("V1", "NOT_SENT")], "J-reg": [("V1", reg_state)]}
    calls: List[Tuple[Any, ...]] = []
    cx._children_states = lambda jd: states[jd]
    cx._retry_or_cap = lambda *a: calls.append(("retry",) + a)
    cx.set_status = lambda *a: calls.append(("status",) + a)
    for jd in order:
        h = cx.st["held"].pop(f"{jd}|V1")
        cx._consume_reconciled(jd, {**h, "sid": "V1"})
    assert calls == [decided] and "reconciled_jobs" not in cx.video["V1"]


def test_speed_t_restore_done_precedes_all_accounts_retired_sweep(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1", ids=["s1"])], accounts=("A",), resume=True)
    assert run(plan, Fake())["waves"]["w1"]["state"] == "DONE"
    seed_journal(Path(plan["logs_dir"]), entry("old", ids=["s9"], producer_pid=LIVE_PID))
    fake = Fake()
    assert run(make_speed_plan(tmp_path, [wave("w1", ids=["s1"])], accounts=("A",), resume=True), fake)["waves"]["w1"]["state"] == "DONE"
    assert fake.of("acquire") == []


@pytest.mark.skipif(os.name != "nt", reason="Windows job object")
def test_speed_t_timeout_stops_orphaned_grandchild(tmp_path):
    import time
    marker = tmp_path / "escaped.txt"
    child_code = "import pathlib,time;time.sleep(3);pathlib.Path(%r).write_text('escaped')" % str(marker)
    parent_code = "import subprocess,sys;subprocess.Popen([sys.executable,'-c',%r])" % child_code
    root_code = "import subprocess,sys,time;subprocess.run([sys.executable,'-c',%r]);time.sleep(60)" % parent_code
    rc, _ = speed_runner([sys.executable, "-c", root_code], None, {"SystemRoot": os.environ.get("SystemRoot", "")},
                         None, None, timeout_s=1)
    assert rc == LR.EXIT_PRODUCER_TIMEOUT
    time.sleep(3)
    assert not marker.exists()   # the grandchild's parent exited before the timeout


def test_speed_t_step_enforces_timeout_with_the_real_default_runner(tmp_path):
    plan = make_speed_plan(tmp_path, [wave("w1")], accounts=("A",), producer_timeout_s=1)
    runner = LR.LaneRunner(plan, base_env={"SystemRoot": os.environ.get("SystemRoot", "")})
    runner.logs.mkdir(parents=True)
    pids = []
    rc, _ = runner._step("producer", [sys.executable, "-c", "import time;time.sleep(60)"], "test",
                         runner.waves["w1"], "A", on_start=pids.append)
    assert rc == LR.EXIT_PRODUCER_TIMEOUT and len(pids) == 1


@pytest.mark.parametrize("killed", [False, True])
def test_speed_t_restart_intakes_a_producer_that_finished_after_its_runner_died(tmp_path, killed):
    """Codex r2 R3: the journal a dead runner leaves while its producer runs carries tree_unconfirmed."""
    jd = tmp_path / "film" / "jobs" / "job-w1"
    jd.mkdir(parents=True)
    (jd / "lane_result.json").write_text(json.dumps({"batch_id": "job-w1"}), encoding="utf-8")
    plan = make_speed_plan(tmp_path, [wave("w2", ids=["s9"])], accounts=("A", "B"))
    seed_journal(Path(plan["logs_dir"]), entry("w1", producer_pid=DEAD_PID, tree_unconfirmed=True, producer=True,
                                               jd_path=str(jd), **({"kill_unconfirmed": True} if killed else {})))
    fake = Fake()
    out = run(plan, fake)
    assert ("job-w1" in intake_jobs(fake)) is (not killed)
    assert bool(out["resumed"]["held"]) is killed
