"""WP S (i): a batch the lane refused with ACCOUNT_NOT_ACTIVE must be proven NOT_SENT and sent again on a live account.

The lane engine returns that refusal before ``record_before_enter``, so there is no film-ledger attempt (and on a fresh
film no ledger file at all). Fixture shape: C:/Temp/muse_ma_probe job cced2977f376 (2026-11-29)."""
from __future__ import annotations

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


# ---- the runner: a proven-unsent ACCOUNT_NOT_ACTIVE batch goes to another live account ------------------------------
from pathlib import Path   # noqa: E402

from film_pipeline.agentic import lane_runner as LR   # noqa: E402
from test_lane_runner import Fake, make_plan, run, spec_argv, wave   # noqa: E402


class RefusingFake(Fake):
    """Account ``bad`` is NOT ACTIVE in Muse's registry: the producer refuses with BLOCKED_NO_ACCOUNTS (exit 2) and
    intake settles the children NOT_SENT; every other account delivers."""

    def __init__(self, tmp: Path, bad: str = "A", proven: bool = True) -> None:
        super().__init__()
        self.bad, self.proven = bad, proven
        self.jobs_root = (tmp / "jobs").as_posix()
        self.accts: dict = {}
        self.producer_rc = self._producer
        self.intake_override = self._intake

    def _producer(self, acct, wave_id):
        jd = Path(self.jobs_root) / f"job-{wave_id}"
        jd.mkdir(parents=True, exist_ok=True)
        self.accts[wave_id] = acct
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
        return {"ok": True, "code": "OK" if self.proven else "ATTENTION", "state": state,
                "children": [{"slot_id": s, "state": state, "reason": "LANE_NOT_SENT_PROVEN_SETTLED"}
                             for s in ("s1", "s2")]}


def test_runner_reroutes_a_proven_unsent_refusal_to_a_live_account(tmp_path):
    fake = RefusingFake(tmp_path)
    out = run(make_plan(tmp_path, [wave("w1", spec_args=["--take-index", "1"])], accounts=("A", "B")), fake)
    waves = out["waves"]
    assert out["accounts"]["A"]["retired"] and out["accounts"]["A"]["retired_kind"] == "ACCOUNT_STATE"
    assert waves["w1"]["state"] == "FAILED"
    again = [w for w in waves if w != "w1"]
    assert len(again) == 1 and waves[again[0]]["state"] == "DONE" and waves[again[0]]["account"] == "B"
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


def test_runner_reroute_stops_when_no_other_live_account_is_left(tmp_path):
    fake = RefusingFake(tmp_path)
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A",)), fake)
    assert [w for w in out["waves"] if w != "w1"] == []
    assert out["accounts"]["A"]["retired"]


def test_runner_reroute_respects_a_plan_that_turned_resends_off(tmp_path):
    fake = RefusingFake(tmp_path)
    out = run(make_plan(tmp_path, [wave("w1")], accounts=("A", "B"), outage_resend_max=0), fake)
    assert [w for w in out["waves"] if w != "w1"] == []
    assert out["accounts"]["A"]["retired_kind"] == "ACCOUNT_STATE"   # still routed around for later waves
