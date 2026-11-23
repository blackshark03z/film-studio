"""Multi-account lane runner (throughput work): work stealing, acquire-before-prepare, requeue instead of drop,
halt, dependencies. Everything runs on a fake command runner: no broker, no browser, no provider, no ~/.afp."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List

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
            return 0, json.dumps({"ok": True, "job_dir": f"job-{wid}", "job_dir_path": f"/jobs/job-{wid}",
                                  "batch_request": f"/jobs/job-{wid}/br.json"})
        if mod == "muse_studio.pool_runner":
            acct = self._opt(a, "--account")
            wave = a[4].rsplit("job-", 1)[1]
            return self.producer_rc(acct, wave), ""
        if (verb, sub) == ("lane", "intake"):
            return 0, json.dumps({"ok": True, "code": self.intake_code, "state": "SETTLED",
                                  "children": [{"slot_id": "s1", "state": "RESULT"}]})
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
