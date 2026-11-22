"""Round B fix F3 (pilot-2b defect D2): the lane calls the AFP broker around the Enter (contract section 11, "Pre-Enter gate").

Order: film-ledger record -> broker batch check -> Enter -> mark per child. Two layers:
* unit tests of ``lane_producer.BrokerGate`` with a fake bridge (no process, no I/O);
* real-mode (non-simulate) lane runs as a subprocess with a stub Muse client and a scripted fake bridge (the WRAPPER patches
  ``real_stub`` / ``fake_broker`` / ``close_after_check`` in ``test_round_a_lane_muse``). Nothing here touches Muse, a
  browser or a real broker: the invariant under test is "no Enter unless the check answered OK for exactly these children".
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from muse_studio.core import broker_bridge as bb
from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_round_a_lane_muse import (  # noqa: F401  (fixtures + helpers of the Muse-half lane tests)
    ACCOUNT, TOKEN, Env, env, film_attempts, make_request, result_of, tree_text)

KEYS = ["b1:ck1", "b1:ck2"]


# ---- unit: BrokerGate with a fake bridge -------------------------------------------------------------------------------
class FakeBridge:
    """Scripted check / mark; records every call. The gate is only ever handed this object, never the real bridge."""

    def __init__(self, check: Any = None, mark: Any = None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self._check, self._mark = check, mark

    def check(self, **kw: Any) -> Any:
        self.calls.append({"fn": "check", **{k: v for k, v in kw.items() if k != "lease_token"},
                           "token_ok": kw.get("lease_token") == TOKEN})
        if isinstance(self._check, BaseException):
            raise self._check
        return self._check or bb.BridgeResult(bb.Outcome.OK, "CHECK_GO")

    def mark(self, **kw: Any) -> Any:
        self.calls.append({"fn": "mark", **{k: v for k, v in kw.items() if k != "lease_token"},
                           "token_ok": kw.get("lease_token") == TOKEN})
        if isinstance(self._mark, BaseException):
            raise self._mark
        return self._mark or bb.BridgeResult(bb.Outcome.OK, "MARKED")


def gate_of(bridge: FakeBridge, keys: Optional[List[str]] = None) -> lp.BrokerGate:
    return lp.BrokerGate(lease_key="L-1", token=lp.LeaseToken(TOKEN), epoch=7, incarnation_id="inc-1",
                         child_keys=list(keys or KEYS), bridge=bridge)


def R(kind: str, code: str = "", reason: str = "", data: Optional[dict] = None) -> Any:
    return bb.BridgeResult(bb.Outcome[kind], code, reason, data or {})


def test_gate_check_ok_allows_exactly_one_enter() -> None:
    bridge = FakeBridge()
    gate = gate_of(bridge)
    assert gate.before_enter(lambda: True) is True
    assert gate.consulted and gate.check_ok and gate.enter_issued and gate.refusal is None
    (call,) = bridge.calls
    assert call["fn"] == "check" and call["child_keys"] == KEYS and call["token_ok"]
    assert (call["lease_key"], call["epoch"], call["incarnation"]) == ("L-1", 7, "inc-1")
    # a second ask can never open a second Enter and never calls the broker again
    assert gate.before_enter(lambda: True) is False
    assert len(bridge.calls) == 1


def test_gate_check_ok_but_own_gate_closed_means_no_enter() -> None:
    gate = gate_of(FakeBridge())
    assert gate.before_enter(lambda: False) is False
    assert gate.check_ok and not gate.enter_issued and gate.refusal is None
    gate = gate_of(FakeBridge())

    def boom() -> bool:
        raise RuntimeError("probe exploded")
    assert gate.before_enter(boom) is False and not gate.enter_issued


@pytest.mark.parametrize("answer,refusal,refused", [
    (R("NOT_SENT_PROVEN", "NOT_SENT_PROVEN", "LEASE_NOT_HELD", {"cause": "LEASE_NOT_HELD"}), "NOT_SENT_PROVEN", False),
    (R("REFUSED", "ALREADY_SUBMITTING", "x"), "UNCERTAIN", True),
    (R("UNCERTAIN", "", "timeout"), "UNCERTAIN", False),
    (OSError("exploded"), "UNCERTAIN", False),
])
def test_gate_no_enter_unless_check_ok(answer: Any, refusal: str, refused: bool) -> None:
    bridge = FakeBridge(check=answer)
    gate = gate_of(bridge)
    assert gate.before_enter(lambda: True) is False
    assert gate.consulted and not gate.check_ok and not gate.enter_issued
    assert (gate.refusal, gate.refusal_refused) == (refusal, refused)
    assert [c["fn"] for c in bridge.calls] == ["check"]


def test_gate_mark_each_reports_failures_and_report_has_no_token() -> None:
    bridge = FakeBridge(mark=R("REFUSED", "STALE_INCARNATION", "x"))
    gate = gate_of(bridge)
    failures = gate.mark_each("NOT_SENT", "ENTER_NOT_ISSUED")
    assert [f["child_key"] for f in failures] == KEYS
    assert [(c["state"], c["reason"], c["epoch"], c["incarnation"]) for c in bridge.calls] == \
        [("NOT_SENT", "ENTER_NOT_ISSUED", 7, "inc-1")] * 2
    assert gate_of(FakeBridge(mark=OSError("x"))).mark_each("AMBIGUOUS", "r")[0]["code"] == "BRIDGE_OSError"
    assert gate_of(FakeBridge()).mark_each("AMBIGUOUS", "r") == []
    assert TOKEN not in json.dumps(gate.report())


def test_gate_hold_after_send_marks_every_child_ambiguous() -> None:
    bridge = FakeBridge()
    gate = gate_of(bridge)
    gate.before_enter(lambda: True)
    gate.hold_after_send([{"child_key": KEYS[0], "custody": "RESULT"}, {"child_key": KEYS[1], "custody": "AMBIGUOUS"}])
    marks = [c for c in bridge.calls if c["fn"] == "mark"]
    assert [(m["child_key"], m["state"], m["reason"]) for m in marks] == [
        (KEYS[0], "AMBIGUOUS", "LANE_RESULT_AWAITS_INTAKE"), (KEYS[1], "AMBIGUOUS", "LANE_AMBIGUOUS_AWAITS_INTAKE")]
    assert all(m["token_ok"] and m["incarnation"] == "inc-1" and m["epoch"] == 7 for m in marks)
    rep = gate.report()
    assert rep["enter_issued"] and rep["mark_failures"] == [] and TOKEN not in json.dumps(rep)


# ---- real-mode lane runs (subprocess, stub client, scripted bridge) ----------------------------------------------------
def real(env: Env, monkeypatch: Any, *, check: str = "ok", stub: str = "ok", mark: str = "ok",
         extra: str = "", req: Optional[dict] = None) -> "tuple[dict, Any]":
    monkeypatch.setenv("LANE_TEST_ACCOUNT", ACCOUNT)
    monkeypatch.setenv("LANE_TEST_TOKEN", TOKEN)
    monkeypatch.setenv("LANE_TEST_CHECK", check)
    monkeypatch.setenv("LANE_TEST_STUB", stub)
    monkeypatch.setenv("LANE_TEST_MARK", mark)
    req = req or make_request(env.film)
    patches = "real_stub,fake_broker" + (f",{extra}" if extra else "")
    run = env.run(env.argv(req, env.request_file(req), simulate=False), patches=patches)
    return req, run


def bridge_log(env: Env) -> List[dict]:
    p = Path(env.marker + ".bridge")
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def entered(env: Env) -> bool:
    return Path(env.marker + ".enter").exists()


def no_token_anywhere(env: Env, run: Any) -> None:
    assert TOKEN not in run.out and TOKEN not in run.err
    assert TOKEN not in tree_text(env.tmp)


def children_of(req: dict) -> List[str]:
    return [s["child_key"] for s in req["slots"]]


def test_real_check_ok_then_one_enter_then_marks(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch)
    assert run.code == 0, run.out + run.err
    log = bridge_log(env)
    checks = [r for r in log if r["fn"] == "check"]
    marks = [r for r in log if r["fn"] == "mark"]
    # exactly one batch check, for exactly these children, BEFORE the Enter; every mark after it
    assert len(checks) == 1 and checks[0]["child_keys"] == children_of(req) and checks[0]["entered"] is False
    assert checks[0]["token_ok"] and checks[0]["epoch"] == req["lease"]["epoch"]
    assert checks[0]["lease_key"] == req["lease"]["lease_key"]
    assert log[0]["fn"] == "check" and [r["fn"] for r in log[1:]] == ["mark", "mark"]
    assert [m["child_key"] for m in marks] == children_of(req)
    assert all(m["state"] == "AMBIGUOUS" and m["entered"] is True and m["token_ok"] for m in marks)
    assert all(m["incarnation"] == checks[0]["incarnation"] for m in marks)
    res = result_of(env, req)
    assert res["status"] == "COMPLETED" and [c["custody"] for c in res["children"]] == ["RESULT", "RESULT"]
    assert res["incarnation_id"] == checks[0]["incarnation"]
    assert res["broker"]["check_ok"] and res["broker"]["enter_issued"] and res["broker"]["mark_failures"] == []
    # the film-ledger attempt was recorded before the Enter and is untouched by the lane afterwards
    assert [a["status"] for a in film_attempts(env)] == ["PENDING_SEND"] * 2
    no_token_anywhere(env, run)


def test_real_check_not_sent_proven_means_no_enter_and_a_fence(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch, check="not_sent")
    assert run.code == 1 and not entered(env), run.out + run.err
    assert [r["fn"] for r in bridge_log(env)] == ["check"]          # no mark: the broker closed the children itself
    res = result_of(env, req)
    assert (res["status"], res["reason"]) == ("REFUSED", "BROKER_NOT_SENT_PROVEN")
    assert all(c["custody"] == "NOT_SENT_PROVEN" and c["reason"] == "BROKER_NOT_SENT_PROVEN" for c in res["children"])
    assert res["children"][0]["evidence"]["broker_check"]["refusal"] == "NOT_SENT_PROVEN"
    ledger = json.loads((env.job_dir(req) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert all(e["status"] == "RESOLVED" and e["reason"] == "NOT_SENT" and e["fenced"] is True
               for e in ledger["entries"])
    assert res["broker"]["refusal"] == "NOT_SENT_PROVEN" and not res["broker"]["enter_issued"]
    no_token_anywhere(env, run)


@pytest.mark.parametrize("check", ["uncertain", "raise"])
def test_real_check_uncertain_means_no_enter_and_ambiguous(env: Env, monkeypatch: Any, check: str) -> None:
    req, run = real(env, monkeypatch, check=check)
    assert run.code == 1 and not entered(env), run.out + run.err
    assert [r["fn"] for r in bridge_log(env)] == ["check"]          # nothing is marked: settle-not-sent stays possible
    res = result_of(env, req)
    assert (res["status"], res["reason"]) == ("UNCERTAIN", "BROKER_CHECK_UNCERTAIN")
    assert all(c["custody"] == "AMBIGUOUS" for c in res["children"])
    ledger = json.loads((env.job_dir(req) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert all(e["status"] == "UNCONFIRMED" and not e["result_eligible"] for e in ledger["entries"])
    assert [a["status"] for a in film_attempts(env)] == ["PENDING_SEND"] * 2   # still blocking
    no_token_anywhere(env, run)


def test_real_check_refused_means_no_enter_and_children_held(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch, check="refused")
    assert not entered(env), run.out + run.err
    log = bridge_log(env)
    assert [r["fn"] for r in log] == ["check", "mark", "mark"]
    assert all(m["state"] == "AMBIGUOUS" and m["reason"] == "BROKER_CHECK_REFUSED" for m in log[1:])
    res = result_of(env, req)
    assert res["reason"] == "BROKER_CHECK_UNCERTAIN" and all(c["custody"] == "AMBIGUOUS" for c in res["children"])
    no_token_anywhere(env, run)


def test_real_enter_not_issued_after_a_passed_check(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch, check="ok_then_close", extra="close_after_check")
    assert not entered(env), run.out + run.err
    log = bridge_log(env)
    assert [(r["fn"], r.get("state"), r.get("reason")) for r in log] == [
        ("check", None, None), ("mark", "NOT_SENT", "ENTER_NOT_ISSUED"), ("mark", "NOT_SENT", "ENTER_NOT_ISSUED")]
    res = result_of(env, req)
    assert res["reason"] == "ENTER_NOT_ISSUED" and all(c["custody"] == "NOT_SENT_PROVEN" for c in res["children"])
    assert res["broker"]["check_ok"] and not res["broker"]["enter_issued"]
    no_token_anywhere(env, run)


@pytest.mark.parametrize("mark", ["refused", "raise"])
def test_real_enter_not_issued_and_the_mark_fails_is_ambiguous(env: Env, monkeypatch: Any, mark: str) -> None:
    req, run = real(env, monkeypatch, check="ok_then_close", mark=mark, extra="close_after_check")
    assert not entered(env), run.out + run.err
    res = result_of(env, req)
    assert res["reason"] == "ENTER_NOT_ISSUED_MARK_FAILED"
    assert all(c["custody"] == "AMBIGUOUS" for c in res["children"])
    assert len(res["broker"]["mark_failures"]) == 2


def test_real_a_failure_after_the_enter_holds_the_children(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch, stub="crash_after_enter")
    assert entered(env), run.out + run.err
    res = result_of(env, req)
    assert all(c["custody"] == "AMBIGUOUS" and c["reason"] == "SUBMITTED_NO_RESULT" for c in res["children"])
    log = bridge_log(env)
    assert [r["fn"] for r in log] == ["check", "mark", "mark"] and all(r["state"] == "AMBIGUOUS" for r in log[1:])
    no_token_anywhere(env, run)


def test_real_a_client_that_never_asks_the_guard_is_ambiguous(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch, stub="bypass")
    res = result_of(env, req)
    assert (res["status"], res["reason"]) == ("UNCERTAIN", "GATE_NOT_CONSULTED")
    assert all(c["custody"] == "AMBIGUOUS" for c in res["children"])
    assert bridge_log(env) == []        # no check happened, so nothing may be marked: the result is not RESULT either


def test_real_a_client_without_a_lease_guard_is_refused_before_the_record(env: Env, monkeypatch: Any) -> None:
    req, run = real(env, monkeypatch, stub="no_kw")
    assert not entered(env), run.out + run.err
    res = result_of(env, req)
    assert (res["status"], res["reason"]) == ("REFUSED", "NO_LEASE_GUARD")
    assert all(c["custody"] == "NOT_SENT_PROVEN" for c in res["children"])
    assert film_attempts(env) == [] and bridge_log(env) == []


def test_simulate_never_calls_the_broker_gate(env: Env, monkeypatch: Any) -> None:
    monkeypatch.setenv("LANE_TEST_TOKEN", TOKEN)
    req = make_request(env.film)
    run = env.lane(req, patches="fake_broker")
    assert run.code == 0, run.out + run.err
    assert bridge_log(env) == []
    assert "broker" not in result_of(env, req)
