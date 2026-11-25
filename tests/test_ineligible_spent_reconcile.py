"""D29b: a submitted-batch reconcile (--reconcile-request-held / --reconcile-late-result) settles an exact RESULT whose
shot was re-designed or removed after the send as SPENT without registering it (contract s5/s10: a redesigned take is
never a take). Job child state INELIGIBLE_SPENT (take_id empty), broker audit RECONCILE_INELIGIBLE_SPENT. Everything
else (no clip, mixed reasons, other failures) still refuses all-or-nothing. Fixtures only (tmp dirs and databases)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from test_request_held_reconcile import _audit_rows, _frozen, _held_world, _lease_state
from test_s2_lite_intake import intake, states, take_files, attempt_of

SPENT = "RECONCILE_INELIGIBLE_SPENT"


def _refused(w, **kw):
    before = _frozen(w)
    out = intake(w, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == []
    assert _audit_rows(w, SPENT) == [] and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(len(w.slots)))
    return out


@pytest.mark.parametrize("how, mark", [("redesign", "DESIGN_CHANGED"), ("remove", "SHOT_REMOVED")])
def test_design_changed_results_settle_as_spent_without_a_take_and_the_siblings_register(tmp_path, how, mark):
    w = _held_world(tmp_path, n=5)
    for i in (1, 3):
        w.redesign(i) if how == "redesign" else w.remove_shot(i)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    st = states(w)
    for i in (0, 2, 4):
        assert st[f"shot_0{i + 1}"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_REQUEST_HELD"), st
    for i in (1, 3):
        assert st[f"shot_0{i + 1}"] == ("INELIGIBLE_SPENT", f"INELIGIBLE_SPENT_{mark}"), st
    assert len(take_files(w)) == 3 and not any(f.startswith(("S2_", "S4_")) for f in take_files(w))
    children = {c["slot_id"]: c for c in w.store.children(w.job["job_key"])}
    for i in (1, 3):
        c = children[f"shot_0{i + 1}"]
        assert not c["take_id"] and not c["clip_sha256"]
        assert attempt_of(w, i)["status"] == "RESOLVED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    assert all(w.child_row(i)["final"] == 1 for i in range(5)) and _lease_state(w) == "RELEASED"
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    rows = _audit_rows(w, SPENT)
    assert [r[0] for r in rows] == [w.slot(1)["child_key"], w.slot(3)["child_key"]]
    for (_ck, action, reason), i in zip(rows, (1, 3)):
        assert action == SPENT
        assert f"request_id={w.slot(i)['request_id']}" in reason and f"ineligible={mark}" in reason
        assert "source=live_design" in reason and f"{w.slot(i)['slot_id']}_receipt.json" in reason
    assert [r[0] for r in _audit_rows(w)] == [w.slot(i)["child_key"] for i in (0, 2, 4)]
    assert "lease_token" not in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)
    kinds = [e["kind"] for e in w.store.events(job_key=w.job["job_key"])]
    assert kinds.count("CHILD_INELIGIBLE_SPENT") == 2


def test_a_design_changed_child_without_a_clip_is_refused(tmp_path):
    w = _held_world(tmp_path, n=3)
    w.redesign(1)
    clip = next(p for p in w.batch_dir().rglob("*.mp4") if p.name.startswith(w.slot(1)["slot_id"]) or w.slot(1)["slot_id"] in str(p))
    clip.unlink()
    out = _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out


def test_a_mixed_ineligible_reason_is_refused(tmp_path):
    w = _held_world(tmp_path, n=3)
    w.redesign(0)
    w.write_lane_result([w.lane_child(0), w.lane_child(1, ineligible_reason="FENCED"), w.lane_child(2)], simulate=False)
    out = _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out


def test_a_second_ineligible_source_with_another_mark_is_refused(tmp_path):
    """D29b review: the lane child says DESIGN_CHANGED but the job-dir ledger carries another mark -> both must be spendable."""
    w = _held_world(tmp_path, n=2)
    s = w.slot(0)
    entry = {"shot_id": s["shot_id"], "slot_id": s["slot_id"], "request_id": s["request_id"], "child_key": s["child_key"],
             "batch_id": w.request["batch_id"], "status": "PENDING_SEND", "result_eligible": False,
             "ineligible_reason": "FENCED"}
    (w.job_dir / "unconfirmed_submissions.json").write_text(json.dumps({"entries": [entry]}), encoding="utf-8")
    w.write_lane_result([w.lane_child(0, ineligible_reason="DESIGN_CHANGED"), w.lane_child(1)], simulate=False)
    out = _refused(w, reconcile_request_held=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out


def test_an_ineligible_spent_child_without_audit_evidence_is_never_closed_unaudited(tmp_path):
    """D29b review: if the audit evidence is gone, the post-commit settle leaves the broker child open and alarms."""
    w = _held_world(tmp_path, n=2)
    w.redesign(0)
    assert intake(w, reconcile_request_held=True, settle_broker=False)["ok"]
    assert states(w)["shot_01"][0] == "INELIGIBLE_SPENT" and w.child_row(0)["final"] == 0
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET evidence = '{}' WHERE slot_id = ?", (w.slot(0)["slot_id"],))
    intake(w)
    assert w.child_row(0)["final"] == 0 and _audit_rows(w, SPENT) == []
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 0
    assert "BROKER_SETTLE_FAILED" in [e.get("state") for e in w.store.events(job_key=w.job["job_key"])]


def test_a_design_change_on_a_non_result_child_is_not_settled_as_spent(tmp_path):
    w = _held_world(tmp_path, n=3, failed=(1,))
    w.redesign(1)   # the failed child is receipt-proven failure, not a RESULT: the old rules apply (spent 0, FAILED_TERMINAL)
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    assert states(w)["shot_02"][0] == "FAILED_TERMINAL" and _audit_rows(w, SPENT) == []


def test_a_plain_intake_does_not_settle_a_design_changed_result_as_spent(tmp_path):
    w = _held_world(tmp_path, n=2)
    w.redesign(0)
    before = _frozen(w)
    again = intake(w)
    assert again["state"] == "AMBIGUOUS" and _frozen(w) == before and _audit_rows(w, SPENT) == []


def test_the_reconcile_rerun_is_idempotent(tmp_path):
    w = _held_world(tmp_path, n=3)
    w.redesign(1)
    assert intake(w, reconcile_request_held=True)["ok"]
    before = (states(w), take_files(w), len(_audit_rows(w, SPENT)), len(_audit_rows(w)))
    again = intake(w, reconcile_request_held=True)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE" and again["changed"] is False
    plain = intake(w)
    assert plain["ok"] or plain["changed"] is False
    assert (states(w), take_files(w), len(_audit_rows(w, SPENT)), len(_audit_rows(w))) == before
    assert len(_audit_rows(w, SPENT)) == 1 and _lease_state(w) == "RELEASED"


def test_the_late_result_reconcile_settles_a_design_changed_result_as_spent_too(tmp_path):
    from test_late_result_intake import _gave_up_world, _recover, _audit_rows as late_audit
    w = _gave_up_world(tmp_path, n=3)
    _recover(w)
    w.redesign(1)
    out = intake(w, reconcile_late_result=True)
    assert out["ok"], out
    st = states(w)
    assert st["shot_01"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")
    assert st["shot_02"] == ("INELIGIBLE_SPENT", "INELIGIBLE_SPENT_DESIGN_CHANGED")
    assert st["shot_03"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")
    assert take_files(w) == ["S1_v1_t1.mp4", "S3_v1_t1.mp4"]
    assert [r[0] for r in _audit_rows(w, SPENT)] == [w.slot(1)["child_key"]]
    assert [r[0] for r in late_audit(w)] == [w.slot(0)["child_key"], w.slot(2)["child_key"]]
    assert w.child_row(1)["spent"] > 0 and all(w.child_row(i)["final"] == 1 for i in range(3))
    assert _lease_state(w) == "RELEASED"


def test_a_hand_settled_design_changed_child_that_agrees_skips_the_broker_write(tmp_path):
    w = _held_world(tmp_path, n=2)
    w.redesign(0)
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(0)["child_key"], note="hand settled")
    out = intake(w, reconcile_request_held=True)
    assert out["ok"], out
    assert states(w)["shot_01"][0] == "INELIGIBLE_SPENT" and _audit_rows(w, SPENT) == []
    assert w.child_row(0)["spent"] == 1.0 and w.child_row(1)["final"] == 1


def test_a_hand_settled_design_changed_child_at_zero_disagrees_and_refuses(tmp_path):
    w = _held_world(tmp_path, n=2)
    w.redesign(0)
    w.broker.settle_child(w.lease_key, spent=0.0, child_key=w.slot(0)["child_key"], note="hand settled")
    before = (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True))
    out = intake(w, reconcile_request_held=True)
    assert not out["ok"] and out["changed"] is False, out
    assert (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True)) == before
