"""Multi-account lane runner (throughput work): work stealing, acquire-before-prepare, requeue instead of drop,
halt, dependencies. Everything runs on a fake command runner: no broker, no browser, no provider, no ~/.afp."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from film_pipeline.agentic import lane_runner as LR

TOKEN = "TOK-SECRET-123"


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


def test_canaries_that_keep_failing_give_up_the_video_but_not_the_stills(tmp_path):
    fake = OutageFake(tmp_path, lambda w, s: "" if w == "k1" else OUTAGE)
    plan = make_plan(tmp_path, [vwave("v1"), wave("k1", "stills"), vwave("v2", 2)], accounts=("A",), canary_max_fail=2)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1_c1": "FAILED", "v1_o2": "FAILED", "v1_o3": "NOT_RUN",
                              "v1_o1": "NOT_RUN", "k1": "DONE", "v2": "NOT_RUN"}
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
    assert (plan["outage_canary"], plan["outage_resend_max"], plan["canary_max_fail"]) == (True, 3, 10)
    for key, bad in (("outage_resend_max", -1), ("outage_resend_max", True), ("outage_resend_max", 1.5),
                     ("canary_max_fail", 0), ("canary_max_fail", "x"), ("canary_max_fail", False)):
        with pytest.raises(LR.PlanError):
            make_plan(tmp_path, [wave("a")], **{key: bad})
