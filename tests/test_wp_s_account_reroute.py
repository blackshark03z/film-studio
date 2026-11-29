"""WP S (i): a batch the lane refused with ACCOUNT_NOT_ACTIVE must be proven NOT_SENT and sent again on a live account.

The lane engine returns that refusal before ``record_before_enter``, so there is no film-ledger attempt (and on a fresh
film no ledger file at all). Fixture shape: C:/Temp/muse_ma_probe job cced2977f376 (2026-11-29)."""
from __future__ import annotations

import contextlib
import json

import pytest

from film_pipeline.agentic import lane_intake as LI
from s2_lite_support import make_world
from test_s2_lite_intake import attempt_of, intake, states

CODE = "ACCOUNT_NOT_ACTIVE"
NOT_SENT = ("NOT_SENT", LI.LANE_NOT_SENT_SETTLED)


def refused_result(w, *, status="BLOCKED_NO_ACCOUNTS", reason=CODE, child_reason=CODE, **extra):
    """The lane_result.json the engine leaves for the refusal (no ``broker`` gate report: it never reached the gate)."""
    children = [w.lane_child(i, "NOT_SENT_PROVEN", reason=child_reason) for i in range(len(w.slots))]
    w.write_lane_result(children, status=status, reason=reason, simulate=False, halted=None, sends_by_shot={},
                        unconfirmed_submissions=[], **extra)


def finals(w):
    return [(w.child_row(i)["final"], w.child_row(i)["outcome"]) for i in range(len(w.slots))]


def held(w):
    return all(outcome != "NOT_SENT" for _final, outcome in finals(w))


@pytest.mark.parametrize("ledger", ["absent", "no_attempt"])
def test_refused_batch_without_a_film_ledger_attempt_is_settled_not_sent(tmp_path, ledger):
    w = make_world(tmp_path, n=2)
    if ledger == "no_attempt":
        w.write_ledger([])
    refused_result(w)
    out = intake(w, lane_exit_code=2)
    assert states(w) == {"shot_01": NOT_SENT, "shot_02": NOT_SENT}
    assert out["state"] == "NOT_SENT"
    assert finals(w) == [(1, "NOT_SENT"), (1, "NOT_SENT")]
    assert (w.muse / "film_send_ledger.json").exists() == (ledger == "no_attempt")   # intake never creates a ledger


@pytest.mark.parametrize("ledger", ["absent", "no_attempt"])
def test_a_child_already_closed_not_sent_by_the_broker_needs_no_attempt(tmp_path, ledger):
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    if ledger == "no_attempt":
        w.write_ledger([])
    refused_result(w)
    intake(w, lane_exit_code=2)
    assert states(w)["shot_01"] == ("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")


def _dispatch_receipt(w):
    (w.batch_dir() / LI._DISPATCH_RECEIPT_NAME).write_text("{}", encoding="utf-8")


def _job_ledger_pending(w):
    entry = {"batch_id": w.request["batch_id"], "slot_id": "shot_01", "status": "PENDING_SEND"}
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"entries": [entry]}), encoding="utf-8")


def _entered(w):
    assert w.check(0, 1)["go"]


def _clip(w):
    w.write_clip(0)


@pytest.mark.parametrize("trace", [_dispatch_receipt, _job_ledger_pending, _entered, _clip])
@pytest.mark.parametrize("ledger", ["absent", "no_attempt"])
def test_any_trace_of_a_send_keeps_the_refused_batch_held(tmp_path, trace, ledger):
    w = make_world(tmp_path, n=2)
    if ledger == "no_attempt":
        w.write_ledger([])
    trace(w)
    refused_result(w)
    out = intake(w, lane_exit_code=2)
    assert out["state"] == "AMBIGUOUS"
    assert held(w)


@pytest.mark.parametrize("over", [
    {"status": "FAILED"},                                     # another lane status
    {"reason": "RECORD_REFUSED_PENDING"},                     # another top-level code
    {"child_reason": "SUBMITTED_NO_RESULT"},                  # the child tells another story
])
def test_only_the_reviewed_refusal_shape_is_trusted_without_an_attempt(tmp_path, over):
    w = make_world(tmp_path, n=1)
    refused_result(w, **over)
    out = intake(w, lane_exit_code=2)
    assert out["state"] == "AMBIGUOUS" and held(w)


def test_a_simulated_or_send_counting_result_is_not_trusted(tmp_path):
    w = make_world(tmp_path, n=1)
    children = [w.lane_child(0, "NOT_SENT_PROVEN", reason=CODE)]
    w.write_lane_result(children, status="BLOCKED_NO_ACCOUNTS", reason=CODE, simulate=False,
                        sends_by_shot={"S1": 1})
    assert intake(w, lane_exit_code=2)["state"] == "AMBIGUOUS" and held(w)


def test_an_unreadable_ledger_still_holds_the_refused_batch(tmp_path):
    w = make_world(tmp_path, n=1)
    w.write_ledger(None, raw="{nope")
    refused_result(w)
    assert intake(w, lane_exit_code=2)["state"] == "AMBIGUOUS" and held(w)


def test_no_settle_flag_keeps_the_refused_batch_held_but_resolvable(tmp_path):
    w = make_world(tmp_path, n=1)
    refused_result(w)
    intake(w, lane_exit_code=2, settle_unsent=False)
    assert states(w)["shot_01"] == ("AMBIGUOUS", "LANE_NOT_SENT_NOT_SETTLED") and held(w)


def test_a_recorded_attempt_still_follows_the_normal_proof(tmp_path):
    w = make_world(tmp_path, n=1)
    w.write_ledger([w.attempt(0, "PENDING_SEND")])
    refused_result(w)
    intake(w, lane_exit_code=2)
    assert states(w)["shot_01"] == NOT_SENT
    a = attempt_of(w, 0)
    assert (a["status"], a["reason"], a["fenced"]) == ("RESOLVED", "NOT_SENT", True)


# -- Codex r1 H1-H3: the runner re-sends only on intake's own proof of the pre-record refusal, never on NOT_SENT alone --
SLOTS = ["shot_01", "shot_02"]


@pytest.mark.parametrize("committed", [False, True])   # the broker child still PREPARING, or already closed NOT_SENT
@pytest.mark.parametrize("ledger", ["absent", "no_attempt"])
def test_intake_marks_the_slots_it_proved_refused_before_the_record(tmp_path, committed, ledger):
    w = make_world(tmp_path, n=2)
    if committed:
        assert w.settle_not_sent(0)["ok"] and w.settle_not_sent(1)["ok"]
    if ledger == "no_attempt":
        w.write_ledger([])
    refused_result(w)
    assert sorted(intake(w, lane_exit_code=2).get("refused_unsent") or []) == SLOTS


def _extra_child(w):
    kids = [w.lane_child(i, "NOT_SENT_PROVEN", reason=CODE) for i in range(2)]
    extra = {**w.lane_child(0, "RESULT"), "slot_id": "shot_99"}
    w.write_lane_result(kids + [extra], status="BLOCKED_NO_ACCOUNTS", reason=CODE, simulate=False, halted=None,
                        sends_by_shot={}, unconfirmed_submissions=[])


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("shape", [
    lambda w: refused_result(w, broker={"enter_issued": True, "check_ok": False}),
    lambda w: refused_result(w, broker={"enter_issued": False, "check_ok": True}),
    lambda w: refused_result(w, broker="unreadable"),
    lambda w: (refused_result(w), _patch_lane(w, halted=True)),
    _extra_child,
], ids=["enter_issued", "check_passed", "gate_not_a_dict", "halted", "extra_child"])
def test_a_result_with_any_send_or_halt_evidence_gets_no_refusal_proof(tmp_path, shape, committed):
    w = make_world(tmp_path, n=2)
    if committed:
        assert w.settle_not_sent(0)["ok"] and w.settle_not_sent(1)["ok"]
    w.write_ledger([])
    shape(w)
    out = intake(w, lane_exit_code=2)
    assert not out.get("refused_unsent"), out
    if not committed:
        assert held(w), finals(w)


def _patch_lane(w, **over):
    path = w.job_dir / "lane_result.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**doc, **over}), encoding="utf-8")


def test_a_broker_closed_child_with_a_recorded_attempt_and_a_dispatch_receipt_gets_no_refusal_proof(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    w.write_ledger([w.attempt(0, "PENDING_SEND")])
    _dispatch_receipt(w)
    refused_result(w)
    assert not intake(w, lane_exit_code=2).get("refused_unsent")


@pytest.mark.parametrize("ledger", ["absent", "no_attempt"])
@pytest.mark.parametrize("committed", [False, True])
def test_an_attempt_that_appears_before_the_commit_cancels_the_refusal_proof(tmp_path, monkeypatch, ledger, committed):
    w = make_world(tmp_path, n=1)
    if committed:
        assert w.settle_not_sent(0)["ok"]
    if ledger == "no_attempt":
        w.write_ledger([])
    refused_result(w)
    real = LI.film_ledger_lock

    @contextlib.contextmanager
    def late_attempt(*a, **k):
        with real(*a, **k) as got:
            w.write_ledger([w.attempt(0, "PENDING_SEND")])
            yield got
    monkeypatch.setattr(LI, "film_ledger_lock", late_attempt)
    out = intake(w, lane_exit_code=2)
    assert not out.get("refused_unsent"), out
    # the JOB is held, so nothing re-sends it. The broker child may already be closed NOT_SENT: it settles before the locks.
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"] == ("AMBIGUOUS", "LEDGER_CHANGED_DURING_INTAKE")


# -- Codex r2 R1/R2: a batch that shows delivery or a dispatch is never a refusal proof, whatever the broker says ----------
def _result_zip(w):
    d = w.batch_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{w.request['batch_id']}_result.zip").write_bytes(b"PK" + bytes(18))


def _integrity_failed(w):
    d = w.batch_dir() / "integrity_failed"
    d.mkdir(parents=True, exist_ok=True)
    (d / "shot_01.mp4").write_bytes(b"x")


@pytest.mark.parametrize("trace", [_result_zip, _integrity_failed], ids=["result_zip", "integrity_failed"])
@pytest.mark.parametrize("committed", [False, True])   # the broker child still PREPARING, or already closed NOT_SENT
@pytest.mark.parametrize("ledger", ["absent", "no_attempt"])
def test_a_batch_that_shows_delivery_gets_no_refusal_proof_and_stays_held(tmp_path, trace, committed, ledger):
    w = make_world(tmp_path, n=1)
    if committed:
        assert w.settle_not_sent(0)["ok"]
    if ledger == "no_attempt":
        w.write_ledger([])
    trace(w)
    refused_result(w)
    out = intake(w, lane_exit_code=2)
    assert not out.get("refused_unsent"), out
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"][0] == "AMBIGUOUS", states(w)


def test_the_handoff_zip_is_input_not_a_result(tmp_path):
    w = make_world(tmp_path, n=1)
    w.write_ledger([])
    d = w.batch_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{w.request['batch_id']}_handoff.zip").write_bytes(b"PK" + bytes(18))
    refused_result(w)
    assert sorted(intake(w, lane_exit_code=2).get("refused_unsent") or []) == ["shot_01"]


@pytest.mark.parametrize("trace", [_dispatch_receipt, _job_ledger_pending], ids=["dispatch_receipt", "job_ledger"])
def test_a_broker_closed_child_with_a_send_trace_is_held_never_resendable(tmp_path, trace):
    """Broker NOT_SENT + film-ledger PENDING_SEND + a dispatch receipt: the engine got as far as a send. The child is held
    (the autopilot then keeps the shot held), not closed NOT_SENT with the film ledger RESOLVED."""
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    w.write_ledger([w.attempt(0, "PENDING_SEND")])
    trace(w)
    refused_result(w)
    out = intake(w, lane_exit_code=2)
    assert not out.get("refused_unsent"), out
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"] == ("AMBIGUOUS", "CONTRADICTION_NOT_SENT_WITH_EVIDENCE")
    assert attempt_of(w, 0)["status"] == "PENDING_SEND"


def test_a_broker_closed_child_with_a_pending_attempt_and_no_trace_still_resolves_not_sent(tmp_path):
    w = make_world(tmp_path, n=1)
    assert w.settle_not_sent(0)["ok"]
    w.write_ledger([w.attempt(0, "PENDING_SEND")])
    refused_result(w)
    intake(w, lane_exit_code=2)
    assert states(w)["shot_01"] == ("NOT_SENT", "BROKER_COMMITTED_NOT_SENT")
    assert attempt_of(w, 0)["status"] == "RESOLVED"


# ---- the runner: a proven-unsent ACCOUNT_NOT_ACTIVE batch goes to another live account ------------------------------
from pathlib import Path   # noqa: E402

from film_pipeline.agentic import lane_runner as LR   # noqa: E402
from test_lane_runner import Fake, make_plan, run, spec_argv, wave   # noqa: E402


class RefusingFake(Fake):
    """Account ``bad`` is NOT ACTIVE in Muse's registry: the producer refuses with BLOCKED_NO_ACCOUNTS (exit 2) and
    intake settles the children NOT_SENT; every other account delivers."""

    def __init__(self, tmp: Path, bad: str = "", proven: bool = True) -> None:
        super().__init__()
        self.bad, self.proven, self.marked = bad, proven, None
        self.jobs_root = (tmp / "jobs").as_posix()
        self.accts: dict = {}
        self.producer_rc = self._producer
        self.intake_override = self._intake

    def _producer(self, acct, wave_id):
        jd = Path(self.jobs_root) / f"job-{wave_id}"
        jd.mkdir(parents=True, exist_ok=True)
        self.accts[wave_id] = acct
        if not self.bad and wave_id == "w1":   # the account that wins the race for the first wave is the inactive one
            self.bad = acct
        if acct == self.bad:
            (jd / "lane_result.json").write_text(json.dumps(
                {"status": "BLOCKED_NO_ACCOUNTS", "reason": CODE, "simulate": False, "halted": None,
                 "sends_by_shot": {}, "unconfirmed_submissions": [],
                 "children": [{"slot_id": "s1", "custody": "NOT_SENT_PROVEN", "reason": CODE},
                              {"slot_id": "s2", "custody": "NOT_SENT_PROVEN", "reason": CODE}]}), encoding="utf-8")
            return 2
        return 0

    def _intake(self, wave_id, n):
        if self.accts.get(wave_id) != self.bad:
            return None
        state = "NOT_SENT" if self.proven else "AMBIGUOUS"
        out = {"ok": True, "code": "OK" if self.proven else "ATTENTION", "state": state,
               "children": [{"slot_id": s, "state": state, "reason": "LANE_NOT_SENT_PROVEN_SETTLED"}
                            for s in ("s1", "s2")]}
        marked = ("s1", "s2") if self.marked is None else self.marked
        if self.proven and marked:
            out["refused_unsent"] = list(marked)
        return out


def test_runner_reroutes_a_proven_unsent_refusal_to_a_live_account(tmp_path):
    fake = RefusingFake(tmp_path)
    out = run(make_plan(tmp_path, [wave("w1", spec_args=["--take-index", "1"])], accounts=("A", "B")), fake)
    waves = out["waves"]
    bad, good = fake.bad, ({"A", "B"} - {fake.bad}).pop()
    assert out["accounts"][bad]["retired"] and out["accounts"][bad]["retired_kind"] == "ACCOUNT_STATE"
    assert waves["w1"]["state"] == "FAILED" and waves["w1"]["lane_refused"] == CODE
    again = [w for w in waves if w != "w1"]
    assert len(again) == 1 and waves[again[0]]["state"] == "DONE" and waves[again[0]]["account"] == good
    assert not out["stop_reason"]
    # the resend uses a take index nobody used, for exactly the proven-unsent shots
    (argv,) = spec_argv(fake, again[0])
    assert argv[argv.index("--take-index") + 1] == "2"
    assert len(fake.of("pool_runner")) == 2


def test_runner_does_not_reroute_when_the_batch_is_not_proven_unsent(tmp_path):
    fake = RefusingFake(tmp_path, proven=False)
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A", "B")), fake)
    assert [w for w in out["waves"] if w != "w1"] == []          # no second send of a maybe-sent batch
    assert out["waves"]["w1"]["state"] == "FAILED"


@pytest.mark.parametrize("marked", [(), ("s1",), ("s1", "s2", "s3")])
def test_runner_does_not_reroute_not_sent_children_without_the_refusal_proof_for_each(tmp_path, marked):
    fake = RefusingFake(tmp_path)
    fake.marked = marked
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A", "B")), fake)
    assert [w for w in out["waves"] if w != "w1"] == []


def test_runner_reroute_stops_when_no_other_live_account_is_left(tmp_path):
    fake = RefusingFake(tmp_path)
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert [w for w in out["waves"] if w != "w1"] == []
    assert out["accounts"][fake.bad]["retired"]


def test_runner_reroute_respects_a_plan_that_turned_resends_off(tmp_path):
    fake = RefusingFake(tmp_path)
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A", "B"), outage_resend_max=0), fake)
    assert [w for w in out["waves"] if w != "w1"] == []
    assert out["accounts"][fake.bad]["retired_kind"] == "ACCOUNT_STATE"   # still routed around for later waves


def test_two_reroutes_of_one_wave_chain_never_share_a_wave_id(tmp_path):
    """Two waves of one resend chain refused at the same time pick their reroute ids before either wave is added."""
    plan = make_plan(tmp_path, [wave("w1")], accounts=("A", "B", "C"))
    runner = LR.LaneRunner(plan, runner=RefusingFake(tmp_path), base_env={})
    siblings = [LR.Wave(wid, "video", [sid], ["--take-index", "1"], resend_of="w1", resend_round=1)
                for wid, sid in (("w1_o1", "s1"), ("w1_o1-1", "s2"))]
    picked = [runner._reroute_wave(s, "A", {"children": [{"slot_id": s.ids[0]}]})[0] for s in siblings]
    assert picked[0].wave_id != picked[1].wave_id


# ---- the autopilot: a refused batch is not a send, not an outage, and its account is not planned again --------------
from test_s1_autopilot import World, _no_real_probe_db   # noqa: E402,F401  (autouse fixture re-exported)


class RefusedWorld(World):
    """The first ``refuse`` video waves come back as the lane's ACCOUNT_NOT_ACTIVE refusal (job dir, children NOT_SENT)."""

    def __init__(self, tmp, refuse=1, **kw):
        super().__init__(tmp, **kw)
        self.refuse, self.plans = refuse, []

    def exec_wave(self, wd, prefix="j-"):
        if wd["kind"] == "video" and self.refuse > 0:
            self.refuse -= 1
            self.sent.append({"wave": wd})
            return {"state": "FAILED", "account": "A", "job_dir": f"{prefix}{wd['wave_id']}", "reason": CODE,
                    "lane_refused": CODE,
                    "children": [(i, "NOT_SENT") for i in wd["ids"]]}
        return super().exec_wave(wd, prefix)

    def run_round(self, plan_path, feed=None):
        self.plans.append(json.loads(Path(plan_path).read_text(encoding="utf-8")))
        out, rc = super().run_round(plan_path, feed)
        out["accounts"] = {"A": {"retired": f"A is NOT_ACTIVE (the lane refused before any send: {CODE})",
                                 "retired_kind": "ACCOUNT_STATE", "quota_out": False},
                           "B": {"retired": "", "retired_kind": "", "quota_out": False}}
        return out, rc


def _attempts(w, sid="V1"):
    return w.state()["video"][sid]["attempts"]


def test_autopilot_refunds_a_proven_unsent_batch_and_sends_the_shot_again(tmp_path):
    w = RefusedWorld(tmp_path, refuse=1, max_attempts_per_shot=1)
\
    w.spec["accounts"] = ["A", "B"]
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    assert out["items"]["video"] == {"V1": "PASS"}            # a cap of 1 attempt: the refusal did not burn it
    assert _attempts(w) == 1
    assert len([x for x in w.sent if x["wave"]["kind"] == "video"]) == 2


def test_autopilot_does_not_count_the_refused_batch_as_a_send(tmp_path):
    w = RefusedWorld(tmp_path, refuse=1)
    w.spec["accounts"] = ["A", "B"]
    w.go()
    sends = [json.loads((w.film / "_autopilot" / "r1" / f"round_{i}" / "summary.json").read_text(encoding="utf-8"))["sent"]
             for i in range(3) if (w.film / "_autopilot" / "r1" / f"round_{i}" / "summary.json").exists()]
    assert sends and 0 in sends                                # the round of the refusal sent nothing


def test_autopilot_plans_later_rounds_without_the_not_active_account(tmp_path):
    w = RefusedWorld(tmp_path, refuse=1)
    w.spec["accounts"] = ["A", "B"]
    w.go()
    assert w.plans[0]["accounts"] == ["A", "B"]
    assert all(p["accounts"] == ["B"] for p in w.plans[1:]) and len(w.plans) >= 2
    assert w.state()["inactive_accounts"] == ["A"]
    assert "ACCOUNT_NOT_ACTIVE" in w.attention()


def test_autopilot_refusals_are_bounded_then_the_normal_cap_applies(tmp_path):
    w = RefusedWorld(tmp_path, refuse=99, max_attempts_per_shot=1)
    w.spec["accounts"] = ["A", "B"]
    out, _code = w.go()
    assert w.state()["video"]["V1"]["status"] == "CAPPED"
    assert len([x for x in w.sent if x["wave"]["kind"] == "video"]) == AP_REFUSED_MAX + 1
    assert out["code"] != "STOP_OUTAGE"                        # refusals never open the outage breaker


from film_pipeline.agentic import lane_autopilot as AP   # noqa: E402

AP_REFUSED_MAX = getattr(AP, "REFUSED_UNSENT_MAX", 2)
