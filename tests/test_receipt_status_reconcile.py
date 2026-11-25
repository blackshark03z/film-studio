"""D29e: the in-chat agent writes ``"status": "succeeded"`` in a verified-clip receipt; ``OK_STATUSES`` only knew "ok" /
"completed", so the job was held AMBIGUOUS / RECEIPT_STATUS_UNKNOWN (a sibling with an explicit failure receipt was already
FAILED_TERMINAL / RECEIPT_EXPLICIT_FAILURE). "succeeded" / "success" are now OK (exact, case-insensitive), and
``intake --reconcile-request-held`` re-opens RECEIPT_STATUS_UNKNOWN children, leaving an already-failed sibling as it is.
Fixtures only (tmp dirs and databases): no real job state, broker or provider."""
from __future__ import annotations

import json
import sqlite3

import pytest

from film_pipeline.agentic import broker as B
from film_pipeline.agentic import lane_intake as LI
from film_pipeline.agentic.lane_intake import _status_class
from test_request_held_reconcile import _audit_rows, _frozen, _lease_state
from test_s2_lite_intake import intake, states, take_files, attempt_of
from s2_lite_support import make_world

UNKNOWN = "RECEIPT_STATUS_UNKNOWN"
FAILED = ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE")
OLD_OK = {"ok", "completed"}


# ---- 1. _status_class -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["succeeded", "success", "SUCCEEDED", "Success", "ok", "COMPLETED", "completed"])
def test_ok_statuses_are_recognised_case_insensitively(status):
    assert _status_class({"status": status}) == "ok"


@pytest.mark.parametrize("status", ["succeeded2", "successful", "succeed", " succeeded", "weird", "", "done", 1, True, ["succeeded"]])
def test_other_statuses_are_still_unknown(status):
    assert _status_class({"status": status}) == "unknown"


def test_failed_statuses_and_a_missing_status_are_unchanged():
    assert _status_class({"status": "failed"}) == "failed"
    assert _status_class({}) == "ok"


# ---- fixtures ---------------------------------------------------------------------------------------------------------

def _lane(tmp_path, n, *, status="succeeded", failed=(), second_status=None):
    """A finished lane: clips + receipts + ledger + lane_result. Children in ``failed`` carry an explicit failure receipt and
    no clip; the rest carry ``status`` (or ``second_status`` for the last non-failed child)."""
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    attempts, custody = [], []
    ok = [i for i in range(n) if i not in failed]
    for i in range(n):
        if i in failed:
            w.write_receipt(i, digest="0" * 64, status="failed", error="integrity_check_failed")
            custody.append("FAILED_TERMINAL")
        else:
            w.write_clip(i)
            w.write_receipt(i, status=second_status if (second_status and i == ok[-1]) else status)
            custody.append("RESULT")
        attempts.append(w.attempt(i))
    w.write_ledger(attempts)
    w.write_lane_result([w.lane_child(i, c) for i, c in enumerate(custody)], simulate=False)
    return w


def _status_held_world(tmp_path, n=2, *, failed=(), failed_broker_open=True, status="succeeded", second_status=None):
    """The real 475a-style shape: the receipts say "succeeded", the OLD ``OK_STATUSES`` held the clip children AMBIGUOUS /
    RECEIPT_STATUS_UNKNOWN on the first intake only (the receipt files never change afterwards), a sibling with a failure
    receipt is already FAILED_TERMINAL / RECEIPT_EXPLICIT_FAILURE, and the held children are held open at the broker."""
    w = _lane(tmp_path, n, status=status, failed=failed, second_status=second_status)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(LI, "OK_STATUSES", OLD_OK)
        first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    st = states(w)
    for i in range(n):
        key = f"shot_{i + 1:02d}"
        assert st[key] == (FAILED if i in failed else ("AMBIGUOUS", UNKNOWN)), st
    for i in range(n):
        if i in failed:
            continue
        w.broker.hold_child(w.lease_key, lease_token=w.token, reason="LANE_RESULT_AWAITS_INTAKE",
                            child_key=w.slot(i)["child_key"])
    for i in failed:
        if failed_broker_open:
            if w.child_row(i)["final"] == 1:   # the normal intake already closed it: re-open is not possible, keep as it is
                continue
        else:
            if w.child_row(i)["final"] == 0:
                w.broker.settle_child(w.lease_key, spent=0, child_key=w.slot(i)["child_key"], note="failed receipt")
    assert _lease_state(w) == B.UNCERTAIN, _lease_state(w)
    return w


def _refused(w, **kw):
    before = _frozen(w)
    out = intake(w, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []
    assert _audit_rows(w, "RECONCILE_REQUEST_HELD_FAILED") == []
    return out


# ---- 2. a plain intake --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["succeeded", "success", "SUCCEEDED", "Success"])
def test_a_plain_intake_registers_a_succeeded_receipt(tmp_path, status):
    w = _lane(tmp_path, 2, status=status)
    out = intake(w)
    assert out["state"] == "REGISTERED", out
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    assert {r for _s, r in states(w).values()} != {UNKNOWN}


@pytest.mark.parametrize("status", ["weird", "succeeded2", "successful", "done"])
def test_a_plain_intake_still_holds_an_unknown_status(tmp_path, status):
    w = _lane(tmp_path, 1, status=status)
    out = intake(w)
    assert out["state"] == "AMBIGUOUS" and states(w)["shot_01"] == ("AMBIGUOUS", UNKNOWN) and take_files(w) == []


def test_a_plain_intake_with_a_failure_receipt_sibling_keeps_the_failure_and_registers_the_rest(tmp_path):
    w = _lane(tmp_path, 3, failed=(2,))
    intake(w)
    assert states(w)["shot_03"] == FAILED
    assert states(w)["shot_01"][0] == "REGISTERED" and states(w)["shot_02"][0] == "REGISTERED"


# ---- 3. the audited reconcile -------------------------------------------------------------------------------------------

def test_a_normal_intake_does_not_reopen_the_status_held_job(tmp_path):
    w = _status_held_world(tmp_path)
    before = _frozen(w)
    assert intake(w)["state"] == "AMBIGUOUS" and _frozen(w) == before


def test_the_reconcile_registers_succeeded_receipts_and_releases_the_lease_with_an_audit(tmp_path):
    w = _status_held_world(tmp_path)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    for i in (0, 1):
        assert attempt_of(w, i)["status"] == "RESOLVED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    assert _lease_state(w) == "RELEASED"
    rows = _audit_rows(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    assert all(a == "RECONCILE_REQUEST_HELD" for _c, a, _r in rows)
    assert UNKNOWN in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)   # the original hold is kept


def test_the_reconcile_is_idempotent_after_it_settled(tmp_path):
    w = _status_held_world(tmp_path)
    assert intake(w, reconcile_request_held=True)["ok"]
    rows, files = _audit_rows(w), take_files(w)
    again = intake(w, reconcile_request_held=True)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE"
    assert _audit_rows(w) == rows and take_files(w) == files


# ---- 4. the mixed job: held children + a sibling already FAILED_TERMINAL / RECEIPT_EXPLICIT_FAILURE ------------------------

def _sibling_snapshot(w, i):
    """Everything the reconcile must NOT change for an already-failed sibling (row, ledger attempt, event count)."""
    key = f"shot_{i + 1:02d}"
    ev = [e for e in w.store.events(job_key=w.job["job_key"]) if e["slot_id"] == key]
    return states(w)[key], attempt_of(w, i), len(ev)


def test_the_mixed_job_reconciles_four_held_children_and_leaves_the_failed_one_as_it_is(tmp_path):
    w = _status_held_world(tmp_path, n=5, failed=(4,))
    sibling = _sibling_snapshot(w, 4)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    st = states(w)
    for k in ("shot_01", "shot_02", "shot_03", "shot_04"):
        assert st[k] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD"), st
    assert st["shot_05"] == FAILED
    assert _sibling_snapshot(w, 4) == sibling   # row, ledger attempt and events: untouched
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4", "S3_v1_t1.mp4", "S4_v1_t1.mp4"]
    assert [r[0] for r in _audit_rows(w)] == [w.slot(i)["child_key"] for i in range(4)]
    assert _audit_rows(w, "RECONCILE_REQUEST_HELD_FAILED") == []   # the sibling is not re-recorded
    for i in range(4):
        assert w.child_row(i)["final"] == 1 and w.child_row(i)["spent"] > 0
    assert w.child_row(4)["final"] == 1 and w.child_row(4)["spent"] == 0.0
    assert _lease_state(w) == "RELEASED"
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1


@pytest.mark.parametrize("failed_broker_open", [True, False])
def test_the_mixed_job_settles_or_keeps_the_failed_siblings_broker_child_at_zero(tmp_path, failed_broker_open):
    w = _status_held_world(tmp_path, n=3, failed=(2,), failed_broker_open=failed_broker_open)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    assert w.child_row(2)["final"] == 1 and w.child_row(2)["outcome"] == "SETTLED" and w.child_row(2)["spent"] == 0.0
    assert _lease_state(w) == "RELEASED"
    assert [r[0] for r in _audit_rows(w)] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]


def test_the_mixed_job_is_idempotent_and_adds_no_second_audit(tmp_path):
    w = _status_held_world(tmp_path, n=3, failed=(2,))
    assert intake(w, reconcile_request_held=True)["ok"]
    rows, files, snap = _audit_rows(w), take_files(w), _sibling_snapshot(w, 2)
    again = intake(w, reconcile_request_held=True)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE"
    assert _audit_rows(w) == rows and take_files(w) == files and _sibling_snapshot(w, 2) == snap


def test_the_mixed_job_refuses_everything_when_the_failed_sibling_broker_child_was_settled_as_a_result(tmp_path):
    """All-or-nothing: the failure must still agree with the broker (a settled-spent child is not a failure)."""
    w = _status_held_world(tmp_path, n=3, failed=(2,), failed_broker_open=False)
    with sqlite3.connect(w.broker.db_path) as conn:   # force a disagreeing final row: spent > 0 on a FAILED_TERMINAL child
        conn.execute("UPDATE lease_children SET spent = 5 WHERE child_key = ?", (w.slot(2)["child_key"],))
    before = _frozen(w)
    out = intake(w, reconcile_request_held=True)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []
    assert _lease_state(w) == B.UNCERTAIN
    assert states(w)["shot_01"] == ("AMBIGUOUS", UNKNOWN)


# ---- 5. what still refuses ----------------------------------------------------------------------------------------------

def test_a_child_whose_status_is_still_unknown_refuses_the_whole_reconcile(tmp_path):
    w = _status_held_world(tmp_path, n=3, second_status="weird")   # shot_03 still carries a status nobody knows
    out = _refused(w, reconcile_request_held=True)
    assert states(w)["shot_03"] == ("AMBIGUOUS", UNKNOWN) and states(w)["shot_01"] == ("AMBIGUOUS", UNKNOWN), out
    assert _lease_state(w) == B.UNCERTAIN


def test_a_mixed_job_with_a_still_unknown_child_refuses_and_leaves_the_failed_sibling_alone(tmp_path):
    w = _status_held_world(tmp_path, n=4, failed=(3,), second_status="weird")
    sibling = _sibling_snapshot(w, 3)
    _refused(w, reconcile_request_held=True)
    assert _sibling_snapshot(w, 3) == sibling and states(w)["shot_04"] == FAILED
    assert _lease_state(w) == B.UNCERTAIN


def test_a_job_whose_only_children_are_already_failed_is_not_applicable(tmp_path):
    w = _lane(tmp_path, 2, failed=(0, 1))
    first = intake(w)
    assert {s for s in states(w).values()} == {FAILED}, (first, states(w))
    before = _frozen(w)
    out = intake(w, reconcile_request_held=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert _frozen(w) == before and _audit_rows(w) == []


def test_a_sibling_failed_for_another_reason_refuses(tmp_path):
    w = _status_held_world(tmp_path, n=3, failed=(2,))
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET reason = 'RECEIPT_EXPLICIT_FAILURE_LATE' WHERE job_key = ? AND slot_id = 'shot_03'",
                     (w.job["job_key"],))
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out
