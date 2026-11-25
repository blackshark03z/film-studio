"""THROUGHPUT_WP1 item 2 (qc_async): the account's intake defers qc-audit / UI projection, the runner finishes them on
one QC thread. Fake runners only: no broker, no browser, no provider."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest

from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic import lane_runner as LR
from s2_lite_support import make_world
from test_lane_runner import Fake, OutageFake, make_plan, run, spec_ids, states_of, statuses, vwave, wave
from test_s1_autopilot import World, _no_real_probe_db  # noqa: F401  (autouse fixture re-exported)
from test_s2_lite_intake import FakeMuse, intake

QC_DONE = {"ok": True, "code": "OK", "state": "REGISTERED", "qc_state": "DONE", "ui_state": "DONE",
           "post": {"qc": "DONE", "ui": "DONE"}}
DEFERRED = {"qc": "DEFERRED", "qc_deferred_by": LR.RUNNER_ASYNC}


def _job(argv: List[str]) -> str:
    return Fake._opt(argv, "--job").split("job-")[1]


class QcMixin:
    """The custody intake (``--lane-exit-code``) answers as the base fake, plus ``post.qc = DEFERRED`` when the runner
    passed ``--defer-muse-steps``; the plain QC intake (no ``--lane-exit-code``) answers ``qc_answer(wave, n)``."""

    def _qc_init(self) -> None:
        self.qc_answer = lambda wave, n: dict(QC_DONE)
        self.qc_gate: Dict[str, threading.Event] = {}     # wave -> event the QC intake of that wave waits for
        self.qc_saw: Dict[str, bool] = {}
        self.order: List[str] = []

    def __call__(self, argv, cwd, env, stdin_text, err_path):
        a = list(argv)
        if a[2] == "film_pipeline.cli" and a[3:5] == ["lane", "intake"] and "--lane-exit-code" not in a:
            wid = _job(a)
            with self.lock:
                self.calls.append({"mod": a[2], "verb": "lane", "sub": "qc", "argv": a, "stdin": stdin_text,
                                   "env": dict(env)})
                n = sum(1 for c in self.calls if c["sub"] == "qc" and _job(c["argv"]) == wid)
            ev = self.qc_gate.get(wid)
            if ev is not None:
                self.qc_saw[wid] = ev.wait(5)
            with self.lock:
                self.order.append(f"qc:{wid}")
            return 0, json.dumps(self.qc_answer(wid, n))
        if a[2] == "muse_studio.pool_runner":
            wid = a[4].rsplit("job-", 1)[1]
            with self.lock:
                self.order.append(f"prod:{wid}")
        rc, out = super().__call__(argv, cwd, env, stdin_text, err_path)
        if a[2] == "film_pipeline.cli" and a[3:5] == ["lane", "intake"] and "--defer-muse-steps" in a:
            res = json.loads(out)
            res["post"] = {**(res.get("post") or {}), **DEFERRED}
            out = json.dumps(res)
        return rc, out


class QcFake(QcMixin, Fake):
    def __init__(self) -> None:
        Fake.__init__(self)
        self._qc_init()


class QcOutageFake(QcMixin, OutageFake):
    def __init__(self, root: Path, down) -> None:
        OutageFake.__init__(self, root, down)
        self._qc_init()


def custody_intakes(fake) -> List[List[str]]:
    return [c["argv"] for c in fake.of("intake")]


# ---- lane intake --defer-muse-steps -----------------------------------------------------------------------------------
def test_defer_muse_steps_skips_only_qc_and_ui_and_a_plain_intake_runs_them_later(tmp_path):
    w = make_world(tmp_path, n=2)
    w.clean_run()
    fake = FakeMuse(w)
    out = intake(w, muse_runner=fake, defer_muse_steps=True)
    assert fake.ops() == []
    assert (out["post"]["qc"], out["post"]["qc_deferred_by"]) == ("DEFERRED", LR.RUNNER_ASYNC)
    assert out["state"] == "REGISTERED" and out["attention"] is False
    row = w.store.find_job(w.job["job_key"])
    assert row["broker_settled"] == 1 and row["qc_state"] in LI.STEP_OPEN   # custody settled, the qc still owed
    again = intake(w, muse_runner=fake)
    assert fake.ops() == ["qc-audit", "ui-projection"]
    assert (again["qc_state"], again["ui_state"]) == ("DONE", "DONE")
    # once done, a deferring intake reports nothing deferred
    assert intake(w, muse_runner=fake, defer_muse_steps=True)["post"].get("qc") != "DEFERRED"


# ---- runner ---------------------------------------------------------------------------------------------------------
def test_qc_async_off_keeps_todays_intake_argv_and_no_qc_thread(tmp_path):
    fake = QcFake()
    out = run(make_plan(tmp_path, [wave("v1"), wave("k1", "stills")]), fake)
    assert states_of(out) == {"v1": "DONE", "k1": "DONE"}
    assert all("--defer-muse-steps" not in a for a in custody_intakes(fake))
    assert fake.of("qc") == [] and "qc_async" not in out["waves"]["v1"]


def test_video_wave_goes_qc_pending_and_the_account_takes_the_next_wave_meanwhile(tmp_path):
    fake = QcFake()
    fake.qc_gate["v1"] = threading.Event()
    prod = fake.producer_rc

    def producer(acct, wid):
        if wid == "v2":
            fake.qc_gate["v1"].set()   # v1's QC may only finish once v2 (same single account) is producing
        return prod(acct, wid)

    fake.producer_rc = producer
    plan = make_plan(tmp_path, [wave("v1"), wave("v2")], accounts=("A",), qc_async=True)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "DONE", "v2": "DONE"}
    assert fake.qc_saw["v1"] is True
    assert fake.order.index("prod:v2") < fake.order.index("qc:v1")
    assert all("--defer-muse-steps" in a for a in custody_intakes(fake))
    v1 = out["waves"]["v1"]
    assert v1["qc_async"] is True and v1["qc_intake_code"] == "OK" and v1["intake_code"] == "OK"
    assert Path(v1["custody_intake"]).is_file()
    assert sorted(_job(c["argv"]) for c in fake.of("qc")) == ["v1", "v2"]


def test_qc_never_proven_finishes_the_wave_qc_unverified_without_a_resend(tmp_path):
    fake = QcFake()
    fake.qc_answer = lambda wid, n: {"ok": False, "code": "ERROR", "error": "qc-audit crashed"}
    sleeps: List[float] = []
    plan = make_plan(tmp_path, [wave("v1")], accounts=("A",), qc_async=True, qc_async_retries=2)
    out = run(plan, fake, sleeps)
    v1 = out["waves"]["v1"]
    assert v1["state"] == "FAILED" and v1["qc_unverified"] is True and v1["reason"].startswith("QC_UNVERIFIED")
    assert set(out["waves"]) == {"v1"}   # no resend wave
    assert len([c for c in fake.of("qc") if _job(c["argv"]) == "v1"]) >= 3   # 1 + retries (end drain may re-run)
    assert len(fake.of("pool_runner")) == 1


def test_a_custody_attention_runs_the_qc_inline_on_the_account_path(tmp_path):
    fake = QcFake()
    fake.intake_extra = lambda wid, n: ({"code": "ATTENTION", "children": [{"slot_id": "s1", "state": "FAILED"}]}
                                        if wid == "v1" else {})
    plan = make_plan(tmp_path, [wave("v1"), wave("v2")], accounts=("A",), qc_async=True)
    out = run(plan, fake)
    v1 = out["waves"]["v1"]
    assert v1["state"] == "FAILED" and v1["qc_intake_code"] == "OK" and "qc_async" not in v1
    assert fake.order.index("qc:v1") < fake.order.index("prod:v2")   # inline: before the account's next wave
    assert out["waves"]["v2"]["state"] == "DONE"


def test_stills_finish_at_once_and_their_qc_runs_in_the_background(tmp_path):
    fake = QcFake()
    fake.qc_gate["k1"] = threading.Event()
    prod = fake.producer_rc

    def producer(acct, wid):
        if wid == "v2":
            fake.qc_gate["k1"].set()
        return prod(acct, wid)

    fake.producer_rc = producer
    plan = make_plan(tmp_path, [wave("k1", "stills"), wave("v2", after=["k1"])], accounts=("A",), qc_async=True)
    out = run(plan, fake)
    assert states_of(out) == {"k1": "DONE", "v2": "DONE"}
    assert fake.qc_saw["k1"] is True   # the dependent wave ran before the stills' QC finished
    assert "qc_async" not in out["waves"]["k1"]


def test_outage_verdict_of_a_qc_pending_canary_is_applied_once_before_the_next_wave(tmp_path):
    fake = QcOutageFake(tmp_path, lambda w, s: LR_OUTAGE if w == "v1" else "")
    plan = make_plan(tmp_path, [vwave("v1"), vwave("v2", 2)], accounts=("A",), qc_async=True)
    out = run(plan, fake)
    assert states_of(out) == {"v1": "FAILED", "v1_o1_c1": "DONE", "v1_o1": "DONE", "v2": "DONE"}
    assert spec_ids(fake) == [("v1", "s1,s2,s3,s4"), ("v1_o1_c1", "s1"), ("v1_o1", "s2,s3,s4"), ("v2", "s1,s2")]
    assert statuses(plan, "lane_outage") == ["ENTER", "EXIT"] and statuses(plan, "lane_canary") == ["SENT", "OK"]
    assert statuses(plan, "lane_outage_resend") == ["QUEUED"]
    assert out["outage"] == {"active": False, "canary_inflight": "", "canary_fails": 0}
    assert out["waves"]["v1_o1_c1"]["qc_async"] is True


def _prior_state(tmp_path: Path, plan: Dict[str, Any], wid: str, custody_path: str) -> None:
    logs = Path(plan["logs_dir"])
    logs.mkdir(parents=True, exist_ok=True)
    w = LR.LaneRunner(plan, runner=QcFake(), sleep=lambda s: None, base_env={}).waves[wid]
    doc = {"waves": {wid: {"state": "QC_PENDING", "job_dir": f"job-{wid}", "producer_rc": 0, "intake_code": "OK",
                           "custody_intake": custody_path, "qc_async": True}},
           "fingerprints": {wid: LR.wave_fingerprint(w)}}
    (logs / "runner_state.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("qc_async", [True, False])
def test_resume_requeues_a_qc_pending_wave_for_qc_and_never_resends_it(tmp_path, qc_async):
    plan = make_plan(tmp_path, [wave("v1")], accounts=("A",), qc_async=qc_async, resume=True)
    custody = tmp_path / "custody.json"
    custody.write_text(json.dumps({"ok": True, "code": "OK", "state": "SETTLED", "post": DEFERRED}), encoding="utf-8")
    _prior_state(tmp_path, plan, "v1", str(custody))
    fake = QcFake()
    out = run(plan, fake)
    assert out["waves"]["v1"]["state"] == "DONE" and out["waves"]["v1"]["qc_intake_code"] == "OK"
    assert fake.of("pool_runner") == [] and fake.of("acquire") == []
    assert [_job(c["argv"]) for c in fake.of("qc")][:1] == ["v1"]


def test_resume_without_the_custody_file_finishes_qc_unverified(tmp_path):
    plan = make_plan(tmp_path, [wave("v1")], accounts=("A",), qc_async=True, resume=True)
    _prior_state(tmp_path, plan, "v1", str(tmp_path / "gone.json"))
    fake = QcFake()
    out = run(plan, fake)
    v1 = out["waves"]["v1"]
    assert v1["state"] == "FAILED" and v1["qc_unverified"] is True and fake.of("pool_runner") == []


@pytest.mark.parametrize("unverified", [True, False])
def test_resume_keeps_a_qc_unverified_wave_finished_and_never_re_attempts_it(tmp_path, unverified):
    # Codex final review r3 H: a crash after a FAILED/qc_unverified wave was saved re-attempted it on resume; the
    # broker refused the reused take, the new row lost job_dir/children/qc_unverified and the shot was resent.
    plan = make_plan(tmp_path, [wave("v1")], accounts=("A",), resume=True)
    logs = Path(plan["logs_dir"])
    logs.mkdir(parents=True, exist_ok=True)
    w = LR.LaneRunner(plan, runner=QcFake(), sleep=lambda s: None, base_env={}).waves["v1"]
    row = {"state": "FAILED", "account": "A", "job_dir": "job-v1", "children": [["v1", "REGISTERED"]],
           "reason": "QC_UNVERIFIED: the deferred qc-audit / UI projection was not proven done"}
    if unverified:
        row["qc_unverified"] = True
    (logs / "runner_state.json").write_text(json.dumps({"waves": {"v1": row},
                                                         "fingerprints": {"v1": LR.wave_fingerprint(w)}}),
                                            encoding="utf-8")
    fake = QcFake()
    out = run(plan, fake)
    v1 = out["waves"]["v1"]
    if unverified:
        assert v1["state"] == "FAILED" and v1["qc_unverified"] is True and v1["job_dir"] == "job-v1"
        assert v1["children"] == [["v1", "REGISTERED"]] and v1["resumed"] is True
        assert fake.of("pool_runner") == [] and fake.of("acquire") == [] and out["resumed"]["waves_skipped"] == ["v1"]
    else:   # any other FAILED wave is still re-attempted as before
        assert fake.of("pool_runner") and "v1" not in out["resumed"]["waves_skipped"]


def test_kf_attention_only_accepts_the_runner_deferred_steps():
    base = {"ok": True, "code": "ATTENTION", "state": "REGISTERED", "alarms": [{"code": "KF_CHECK_FAIL"}],
            "qc_state": "PENDING", "ui_state": "PENDING", "children": [{"slot_id": "s1", "state": "REGISTERED"}]}
    assert LR.LaneRunner._kf_attention_only(base) is False
    assert LR.LaneRunner._kf_attention_only({**base, "post": DEFERRED}) is True
    assert LR.LaneRunner._kf_attention_only({**base, "post": {"qc": "DEFERRED"}}) is False   # not the runner's defer


@pytest.mark.parametrize("bad", [{"qc_async": "yes"}, {"qc_async_retries": -1}, {"qc_async_retries": True},
                                 {"qc_async_retries": 1.5}])
def test_bad_qc_async_keys_are_rejected(tmp_path, bad):
    with pytest.raises(LR.PlanError):
        make_plan(tmp_path, [wave("v1")], **bad)


def test_qc_async_defaults(tmp_path):
    p = make_plan(tmp_path, [wave("v1")])
    assert (p["qc_async"], p["qc_async_retries"]) == (False, 2)


# ---- autopilot -------------------------------------------------------------------------------------------------------
class UnverifiedWorld(World):
    def run_round(self, plan_path, feed=None):
        self.plans = getattr(self, "plans", []) + [json.loads(Path(plan_path).read_text(encoding="utf-8"))]
        return super().run_round(plan_path, feed)

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        row = super().exec_wave(wd, prefix)
        if wd["kind"] == "video":
            self.report["passed_clips"].pop("V1", None)   # the report was never refreshed for this wave
            (self.muse / "qc_audit_report.json").write_text(json.dumps(self.report), encoding="utf-8")
            row.update(qc_unverified=True)
        return row


def test_autopilot_plans_qc_async_and_flags_a_qc_unverified_shot_instead_of_resending(tmp_path):
    w = UnverifiedWorld(tmp_path, max_attempts_per_shot=3)
    w.go()
    st = w.state()
    assert all(p["qc_async"] is True for p in w.plans)
    assert (st["video"]["V1"]["status"], st["video"]["V1"]["reason"]) == ("FLAGGED", "QC_UNVERIFIED")
    assert sum(1 for x in w.sent if x["wave"]["kind"] == "video") == 1


LR_OUTAGE = "media.generate_video upstream unavailable/overloaded (HTTP 502/503, retry exhausted); no MP4 was produced"
