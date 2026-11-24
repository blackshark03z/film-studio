"""D29 request-held reconcile: the old D26 bug held finished jobs AMBIGUOUS / REQUEST_MODIFIED_OR_MISSING (the broker
children stayed open, the lease QUARANTINED_PENDING_RECONCILE). ``intake --reconcile-request-held`` registers the exact
RESULTs once the request passes its checks again, and settles the broker children with an audited
RECONCILE_REQUEST_HELD (RESULT: spent) / RECONCILE_REQUEST_HELD_FAILED (receipt-proven failure: 0). Fixtures only (tmp
dirs and databases): no real job state, broker or provider."""
from __future__ import annotations

import json
import sqlite3

from film_pipeline.agentic import broker as B
from test_s2_lite_intake import intake, states, take_files, attempt_of
from s2_lite_support import make_world


def _audit_rows(w, action="RECONCILE_REQUEST_HELD"):
    with sqlite3.connect(w.broker.db_path) as conn:   # explicit columns: never the lease token
        return conn.execute("SELECT child_key, action, reason FROM child_audit WHERE lease_key = ? AND action = ? "
                            "ORDER BY id", (w.lease_key, action)).fetchall()


def _lease_state(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT state FROM leases WHERE lease_key = ?", (w.lease_key,)).fetchone()[0]


def _held_world(tmp_path, n=2, *, failed=(), simulate=False):
    """A lane that finished (COMPLETED, files, ledger) but whose request was unusable at intake time: the job is held
    AMBIGUOUS / REQUEST_MODIFIED_OR_MISSING and the broker children are held open (lease QUARANTINED_PENDING_RECONCILE).
    The request file is then restored, as the D26 fix does for the real jobs."""
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    attempts, custody = [], []
    for i in range(n):
        if i in failed:
            w.write_receipt(i, digest="0" * 64, status="failed")
            attempts.append(w.attempt(i))
            custody.append("FAILED_TERMINAL")
        else:
            attempts.append(w.good_slot(i))
            custody.append("RESULT")
    w.write_ledger(attempts)
    w.write_lane_result([w.lane_child(i, c) for i, c in enumerate(custody)], simulate=simulate)
    path = w.job_dir / "batch_request.json"
    good = path.read_bytes()
    path.write_bytes(good + b" ")   # sha256 no longer matches the job row
    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert {r for _s, r in states(w).values()} == {"REQUEST_MODIFIED_OR_MISSING"}, states(w)
    path.write_bytes(good)
    for i in range(n):   # what the real jobs show: broker child held AMBIGUOUS, lease quarantined
        w.broker.hold_child(w.lease_key, lease_token=w.token, reason="LANE_RESULT_AWAITS_INTAKE",
                            child_key=w.slot(i)["child_key"])
    assert _lease_state(w) == B.UNCERTAIN
    assert all(w.child_row(i)["final"] == 0 for i in range(n))
    return w


def _frozen(w):
    return (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True),
            [w.child_row(i) for i in range(len(w.slots))], len(_audit_rows(w)), _lease_state(w))


def _refused(w, **kw):
    before = _frozen(w)
    out = intake(w, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(len(w.slots)))
    return out


def test_request_held_reconcile_registers_exact_results_and_releases_the_lease_with_an_audit(tmp_path):
    w = _held_world(tmp_path)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    for i in (0, 1):
        assert attempt_of(w, i)["status"] == "RESOLVED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] >= 0
    assert w.child_row(0)["spent"] > 0 and w.child_row(1)["spent"] > 0   # RESULT children are spent
    assert _lease_state(w) == "RELEASED"
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    rows = _audit_rows(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    for i, (_ck, action, reason) in enumerate(rows):
        assert action == "RECONCILE_REQUEST_HELD"
        assert f"request_id={w.slot(i)['request_id']}" in reason and f"{w.slot(i)['slot_id']}_receipt.json" in reason
    assert "lease_token" not in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)


def test_a_normal_intake_does_not_reopen_the_held_job(tmp_path):
    w = _held_world(tmp_path)
    before = _frozen(w)
    again = intake(w)
    assert again["state"] == "AMBIGUOUS" and _frozen(w) == before


def test_request_held_reconcile_refuses_when_the_request_still_mismatches(tmp_path):
    w = _held_world(tmp_path)
    path = w.job_dir / "batch_request.json"
    path.write_bytes(path.read_bytes() + b" ")   # modified again: the sha256 check fails
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "batch_request.json" in out["reason"]


def test_request_held_reconcile_refuses_a_missing_request(tmp_path):
    w = _held_world(tmp_path)
    (w.job_dir / "batch_request.json").unlink()
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE"


def test_request_held_reconcile_refuses_a_mixed_child_reason(tmp_path):
    w = _held_world(tmp_path)
    with w.store.transaction() as conn:   # one child is held for another reason
        conn.execute("UPDATE children SET reason = 'LANE_CUSTODY_AMBIGUOUS' WHERE slot_id = ?", (w.slot(1)["slot_id"],))
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "LANE_CUSTODY_AMBIGUOUS" in out["reason"]


def test_request_held_reconcile_refuses_a_child_that_already_has_a_take(tmp_path):
    w = _held_world(tmp_path)
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET take_id = 'T-existing' WHERE slot_id = ?", (w.slot(0)["slot_id"],))
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE"


def test_request_held_reconcile_refuses_a_simulated_run(tmp_path):
    w = _held_world(tmp_path, simulate=True)
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "real run" in out["reason"]


def test_request_held_reconcile_refuses_a_simulation_sidecar(tmp_path):
    w = _held_world(tmp_path)
    (w.batch_dir() / "render_fingerprints.json").write_text(json.dumps({"simulate": True}), encoding="utf-8")
    out = _refused(w, reconcile_request_held=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "simulated" in out["reason"]


def test_request_held_reconcile_is_all_or_nothing(tmp_path):
    w = _held_world(tmp_path)
    w.write_lane_result([w.lane_child(0), w.lane_child(1, "AMBIGUOUS")], simulate=False)
    out = _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out


def test_request_held_reconcile_refuses_a_job_that_is_not_held(tmp_path):
    w = make_world(tmp_path)
    w.clean_run()
    assert intake(w)["state"] == "REGISTERED"
    out = intake(w, reconcile_request_held=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False


def test_the_reconcile_flags_are_exclusive(tmp_path):
    w = _held_world(tmp_path)
    for other in ({"reconcile_late_result": True}, {"reconcile_prepared": True}):
        out = _refused(w, reconcile_request_held=True, **other)
        assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "exclusive" in out["reason"]


def test_request_held_reconcile_accepts_a_receipt_proven_failure_at_zero(tmp_path):
    w = _held_world(tmp_path, n=3, failed=(1,))
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    st = states(w)
    assert st["shot_01"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD")
    assert st["shot_02"] == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE_REQUEST_HELD")
    assert st["shot_03"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD")
    assert take_files(w) == ["S1_v1_t1.mp4", "S3_v1_t1.mp4"]
    assert [r[0] for r in _audit_rows(w)] == [w.slot(0)["child_key"], w.slot(2)["child_key"]]
    failed = _audit_rows(w, "RECONCILE_REQUEST_HELD_FAILED")
    assert [r[0] for r in failed] == [w.slot(1)["child_key"]]
    assert f"request_id={w.slot(1)['request_id']}" in failed[0][2] and "status=failed" in failed[0][2]
    assert w.child_row(1)["spent"] == 0.0 and w.child_row(0)["spent"] > 0
    assert all(w.child_row(i)["final"] == 1 for i in range(3)) and _lease_state(w) == "RELEASED"


def test_request_held_reconcile_keeps_the_job_held_when_a_failed_child_has_a_clip(tmp_path):
    w = _held_world(tmp_path, failed=(1,))
    w.write_clip(1)   # a "failed" child that also left a clip is not receipt-proven
    out = _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out
    assert _audit_rows(w, "RECONCILE_REQUEST_HELD_FAILED") == []


def _hand_settle(w, spent_by_index):
    for i, spent in spent_by_index.items():
        w.broker.settle_child(w.lease_key, spent=spent, child_key=w.slot(i)["child_key"], note="hand settled")
    assert all(w.child_row(i)["final"] == 1 for i in spent_by_index)


def test_request_held_reconcile_accepts_a_hand_settled_child_that_agrees_and_skips_the_broker_write(tmp_path):
    w = _held_world(tmp_path, n=3, failed=(1,))
    _hand_settle(w, {0: 1.0, 1: 0.0, 2: 1.0})
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    assert take_files(w) == ["S1_v1_t1.mp4", "S3_v1_t1.mp4"]
    assert _audit_rows(w) == [] and _audit_rows(w, "RECONCILE_REQUEST_HELD_FAILED") == []
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    assert [w.child_row(i)["spent"] for i in range(3)] == [1.0, 0.0, 1.0]


def test_request_held_reconcile_refuses_a_hand_settled_child_that_disagrees(tmp_path):
    w = _held_world(tmp_path)
    _hand_settle(w, {0: 1.0, 1: 0.0})   # RESULT child settled at 0
    before = (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True))
    out = intake(w, reconcile_request_held=True)
    assert not out["ok"] and out["changed"] is False, out
    assert (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True)) == before


def test_request_held_reconcile_is_idempotent_after_it_settled(tmp_path):
    w = _held_world(tmp_path)
    assert intake(w, reconcile_request_held=True)["ok"]
    again = intake(w, reconcile_request_held=True)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE" and again["changed"] is False
    assert len(_audit_rows(w)) == 2 and _lease_state(w) == "RELEASED"
