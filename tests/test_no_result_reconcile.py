"""D29c: ``lane intake --reconcile-no-result`` is the audited close for a send that never returned a result (real case
farmer25:kf_redo4a3:stills:acc_aecf92e2: prompt_send OK, render_wait ERROR, lane FAILED, children AMBIGUOUS /
LANE_CUSTODY_AMBIGUOUS, ``recover-result`` NO_RESULT hours later). Every child becomes FAILED_TERMINAL /
NO_RESULT_ABANDONED, the broker settles the normal per-child spend as RECONCILE_NO_RESULT and the lease is RELEASED.
Fixtures only (tmp dirs and databases)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from test_late_result_intake import _gave_up_world, _recover
from test_request_held_reconcile import _lease_state
from test_s2_lite_intake import intake, states, take_files, attempt_of
from test_late_result_intake import _audit_rows as _late_audit_rows

import sqlite3

ACTION = "RECONCILE_NO_RESULT"
SENT = 1_795_000_000.0                       # the prompt_send of the abandoned batch
HOUR = 3600.0
CONCLUSIVE = {"ambiguous": False, "unread": False, "unopened_named": False, "named_unresolved": False,
              "unfinished": False}          # every inconclusive flag of a full Activity discovery, all clear


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _audit(w, action=ACTION):
    with sqlite3.connect(w.broker.db_path) as conn:   # explicit columns: never the lease token
        return conn.execute("SELECT child_key, action, reason FROM child_audit WHERE lease_key = ? AND action = ? "
                            "ORDER BY id", (w.lease_key, action)).fetchall()


def _no_result_world(tmp_path, n=2, *, age_h=8.0, record=True, timing=True):
    """The gave-up world plus what ``recover-result --discover`` leaves on NO_RESULT: ``no_result_check.json`` written
    ``age_h`` hours after the prompt_send row in ``timings.jsonl``. Returns ``(world, now)``."""
    w = _gave_up_world(tmp_path, n=n)
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(n)], status="FAILED", reason="SUBMITTED_NO_RESULT",
                        simulate=False, account_id=w.request["account_id"])
    if timing:
        row = {"schema": 1, "stage": "producer.prompt_send", "status": "OK", "start": _iso(SENT - 30),
               "end": _iso(SENT), "wall_s": 30.0}
        (w.job_dir / "timings.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    checked = SENT + age_h * HOUR
    if record:
        zip_name = f"{w.request['batch_id']}_result.zip"
        (w.job_dir / "no_result_check.json").write_text(json.dumps({
            "schema": 2, "status": "NO_RESULT", "batch_id": w.request["batch_id"],
            "account_id": w.request["account_id"], "result_zip": zip_name, "checked_epoch": checked,
            "checked_at": _iso(checked), "chat_url_source": "discovery", "conclusive": True,
            "inconclusive": dict(CONCLUSIVE), "scanned": 12, "activity_items": 3,
            "matched_count": 0}), encoding="utf-8")
    return w, checked + 60.0


def _frozen(w):
    return (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True),
            [w.child_row(i) for i in range(len(w.slots))], len(_audit(w)), w.store.find_job(w.job["job_key"])["state"])


def _refused(w, now, **kw):
    before = _frozen(w)
    out = intake(w, reconcile_no_result=True, now=now, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(len(w.slots)))
    return out


def test_no_result_reconcile_closes_the_job_spends_each_child_and_releases_the_lease(tmp_path):
    w, now = _no_result_world(tmp_path)
    out = intake(w, reconcile_no_result=True, now=now)
    assert out["ok"], out
    assert states(w) == {"shot_01": ("FAILED_TERMINAL", "NO_RESULT_ABANDONED"),
                         "shot_02": ("FAILED_TERMINAL", "NO_RESULT_ABANDONED")}
    assert take_files(w) == []
    for i in (0, 1):
        a = attempt_of(w, i)
        assert a["status"] == "RESOLVED" and a["reason"] == "NO_RESULT_ABANDONED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    job = w.store.find_job(w.job["job_key"])
    assert job["state"] == "FAILED" and job["broker_settled"] == 1
    assert _lease_state(w) == "RELEASED"
    rows = _audit(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    for i, (_ck, action, reason) in enumerate(rows):
        assert action == ACTION
        assert f"request_id={w.slot(i)['request_id']}" in reason and "record=no_result_check.json" in reason
        assert "age_s=28800" in reason and "send_at=" in reason
    assert _late_audit_rows(w) == [] and "lease_token" not in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)
    evidence = json.loads(next(c for c in w.store.children(w.job["job_key"]))["evidence"])["reconcile_no_result"]
    assert evidence["age_s"] == 28800 and evidence["record"] == "no_result_check.json"


def _add_muse_failure(w):
    path = w.job_dir / "no_result_check.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec.update(outcome="MUSE_TASK_FAILED", muse_failure={"reason": "task_error", "items": 1})
    path.write_text(json.dumps(rec), encoding="utf-8")


def test_a_record_with_proven_muse_task_failure_evidence_closes_the_job(tmp_path):
    """recover-result --discover on a Muse task that ended in Error writes the NO_RESULT record plus the failure
    evidence; the same gates apply and the close goes through."""
    w, now = _no_result_world(tmp_path)
    _add_muse_failure(w)
    out = intake(w, reconcile_no_result=True, now=now)
    assert out["ok"], out
    assert {s for s, _r in states(w).values()} == {"FAILED_TERMINAL"} and _lease_state(w) == "RELEASED"


def test_a_record_with_muse_task_failure_evidence_still_obeys_the_age_gate(tmp_path):
    w, now = _no_result_world(tmp_path, age_h=1.9)
    _add_muse_failure(w)
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "run recover-result again later" in out["reason"], out


def test_a_check_less_than_two_hours_after_the_send_is_refused(tmp_path):
    w, now = _no_result_world(tmp_path, age_h=1.9)
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "run recover-result again later" in out["reason"], out
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}


def test_exactly_two_hours_is_enough(tmp_path):
    w, now = _no_result_world(tmp_path, age_h=2.0)
    assert intake(w, reconcile_no_result=True, now=now)["ok"]


@pytest.mark.parametrize("how", ["lane_result", "late_result", "zip"])
def test_a_result_that_exists_refuses_the_close(tmp_path, how):
    w, now = _no_result_world(tmp_path)
    if how == "lane_result":    # the lane itself holds a RESULT for one child
        w.write_lane_result([w.lane_child(0, "RESULT"), w.lane_child(1, "AMBIGUOUS")], status="FAILED",
                            reason="SUBMITTED_NO_RESULT", simulate=False, account_id=w.request["account_id"])
    elif how == "late_result":  # recover-result recovered it after all
        _recover(w)
    else:                       # only the zip turned up in the batch dir
        (w.batch_dir() / f"{w.request['batch_id']}_result.zip").write_bytes(b"PK\x03\x04")
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out


@pytest.mark.parametrize("what", ["missing", "other_status", "other_batch", "other_account", "future"])
def test_without_a_matching_no_result_record_nothing_is_closed(tmp_path, what):
    w, now = _no_result_world(tmp_path, record=(what != "missing"))
    path = w.job_dir / "no_result_check.json"
    if what != "missing":
        rec = json.loads(path.read_text(encoding="utf-8"))
        rec.update({"other_status": {"status": "RECOVERED"}, "other_batch": {"batch_id": "another-batch"},
                    "other_account": {"account_id": "acc_other"}, "future": {"checked_epoch": now + 9 * HOUR}}[what])
        path.write_text(json.dumps(rec), encoding="utf-8")
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out


def test_without_any_send_time_nothing_is_closed(tmp_path):
    w, now = _no_result_world(tmp_path, timing=False)
    out = _refused(w, now)
    assert "no send time" in out["reason"], out


def test_a_send_time_from_the_dispatch_receipt_counts(tmp_path):
    w, now = _no_result_world(tmp_path, timing=False)
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps({"submitted_epoch": SENT}), encoding="utf-8")
    assert intake(w, reconcile_no_result=True, now=now)["ok"]


def test_the_latest_send_time_wins(tmp_path):
    """A later submission (the dispatch receipt) shortens the age below 2 h even though an earlier prompt_send exists."""
    w, now = _no_result_world(tmp_path, age_h=8.0)
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps({"submitted_epoch": SENT + 7 * HOUR}),
                                                         encoding="utf-8")
    _refused(w, now)


def test_a_rerun_is_not_applicable_and_changes_nothing(tmp_path):
    w, now = _no_result_world(tmp_path)
    assert intake(w, reconcile_no_result=True, now=now)["ok"]
    before = _frozen(w)
    again = intake(w, reconcile_no_result=True, now=now)
    assert not again["ok"] and again["code"] == "RECONCILE_NOT_APPLICABLE" and again["changed"] is False, again
    assert _frozen(w) == before and len(_audit(w)) == 2 and _lease_state(w) == "RELEASED"


def test_a_late_result_after_the_close_is_never_registered(tmp_path):
    w, now = _no_result_world(tmp_path)
    assert intake(w, reconcile_no_result=True, now=now)["ok"]
    before = _frozen(w)
    _recover(w)                                         # the result shows up afterwards
    for flag in ("reconcile_late_result", "reconcile_no_result"):
        out = intake(w, now=now, **{flag: True})
        assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE", out
    assert take_files(w) == [] and states(w) == before[0]


def test_the_flag_is_exclusive_with_the_other_reconcile_flags(tmp_path):
    w, now = _no_result_world(tmp_path)
    out = intake(w, reconcile_no_result=True, reconcile_late_result=True, now=now)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and "exclusive" in out["reason"], out


def test_a_job_whose_children_are_not_all_held_for_lane_custody_is_not_applicable(tmp_path):
    w, now = _no_result_world(tmp_path)
    with w.store.transaction() as conn:
        conn.execute("UPDATE children SET reason = 'REQUEST_MODIFIED_OR_MISSING' WHERE slot_id = ?",
                     (w.slot(0)["slot_id"],))
    out = intake(w, reconcile_no_result=True, now=now)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False, out
    assert _audit(w) == []


def test_a_hand_settled_child_that_settled_at_zero_disagrees_and_refuses_the_whole_job(tmp_path):
    """An abandoned send is spent: a child someone already closed at 0 contradicts the decision (all-or-nothing)."""
    w, now = _no_result_world(tmp_path)
    w.broker.settle_child(w.lease_key, spent=0.0, child_key=w.slot(1)["child_key"])
    before = (states(w), take_files(w), len(_audit(w)))
    out = intake(w, reconcile_no_result=True, now=now)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED" and out["changed"] is False, out
    assert (states(w), take_files(w), len(_audit(w))) == before and w.child_row(0)["final"] == 0


def test_a_hand_settled_child_that_agrees_is_closed_without_a_second_broker_write(tmp_path):
    w, now = _no_result_world(tmp_path)
    w.broker.settle_child(w.lease_key, spent=1.0, child_key=w.slot(1)["child_key"])
    out = intake(w, reconcile_no_result=True, now=now)
    assert out["ok"], out
    assert {s for s, _r in states(w).values()} == {"FAILED_TERMINAL"}
    assert [r[0] for r in _audit(w)] == [w.slot(0)["child_key"]]            # only the open child is audited
    assert all(w.child_row(i)["final"] == 1 for i in (0, 1)) and _lease_state(w) == "RELEASED"
    marks = json.loads(next(c for c in w.store.children(w.job["job_key"]) if c["slot_id"] == w.slot(1)["slot_id"])["evidence"])
    assert "broker_already_final" in marks


# -- review fixes (MED-1 / MED-2 / LOW-2 / LOW 4 / LOW 5): only a CONCLUSIVE discovery is proof ---------------------------

def _edit_record(w, **changes):
    path = w.job_dir / "no_result_check.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec.update(changes)
    path.write_text(json.dumps(rec), encoding="utf-8")


@pytest.mark.parametrize("flag", sorted(CONCLUSIVE))
def test_an_inconclusive_discovery_flag_refuses_the_close(tmp_path, flag):
    w, now = _no_result_world(tmp_path)
    _edit_record(w, inconclusive={**CONCLUSIVE, flag: True})
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "inconclusive" in out["reason"] and flag in out["reason"], out


@pytest.mark.parametrize("what", [
    {"chat_url_source": "receipt"}, {"chat_url_source": "operator"}, {"conclusive": False}, {"conclusive": "yes"},
    {"scanned": 0}, {"scanned": None}, {"scanned": True}, {"inconclusive": {}}, {"inconclusive": None},
    {"inconclusive": "none"}, {"inconclusive": {**CONCLUSIVE, "unfinished": "no"}}])
def test_a_record_that_is_not_a_conclusive_discovery_refuses_the_close(tmp_path, what):
    w, now = _no_result_world(tmp_path)
    _edit_record(w, **what)
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE", out


def test_a_record_without_the_conclusive_fields_is_refused(tmp_path):
    """A schema-1 record (written before the discovery flags existed) can never close a job."""
    w, now = _no_result_world(tmp_path)
    path = w.job_dir / "no_result_check.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    for k in ("conclusive", "inconclusive", "chat_url_source"):
        rec.pop(k)
    path.write_text(json.dumps(rec), encoding="utf-8")
    _refused(w, now)


@pytest.mark.parametrize("who", ["lane", "record", "both"])
def test_the_account_must_be_present_on_both_sides(tmp_path, who):
    w, now = _no_result_world(tmp_path)
    if who in ("record", "both"):
        _edit_record(w, account_id="")
    if who in ("lane", "both"):
        w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in (0, 1)], status="FAILED", reason="SUBMITTED_NO_RESULT",
                            simulate=False, account_id="")
    out = _refused(w, now)
    assert "account" in out["reason"], out


def test_a_result_zip_in_a_subfolder_refuses_the_close(tmp_path):
    w, now = _no_result_world(tmp_path)
    sub = w.batch_dir() / "downloads"
    sub.mkdir()
    (sub / f"{w.request['batch_id']}_result.zip").write_bytes(b"PK\x03\x04")
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "result zip" in out["reason"], out


@pytest.mark.parametrize("what", ["batch_receipt", "unknown_file"])
def test_other_evidence_in_the_batch_dir_refuses_the_whole_job(tmp_path, what):
    w, now = _no_result_world(tmp_path)
    if what == "batch_receipt":
        (w.batch_dir() / "batch_receipt.json").write_text("{}", encoding="utf-8")
    else:
        (w.batch_dir() / "stray_receipt.json").write_text("{}", encoding="utf-8")   # a receipt for no slot
    before = _frozen(w)
    out = intake(w, reconcile_no_result=True, now=now)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and _audit(w) == []


def test_a_legacy_migrated_unknown_phase_child_refuses_the_whole_job(tmp_path):
    w, now = _no_result_world(tmp_path)
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("UPDATE lease_children SET phase = 'UNKNOWN' WHERE child_key = ?", (w.slot(1)["child_key"],))
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_REFUSED" and w.slot(1)["slot_id"] in out["reason"], out


def test_a_child_without_a_lane_entry_is_refused(tmp_path):
    """Custody None (the lane result lost one child) is not AMBIGUOUS: the abandon needs the lane's own word."""
    w, now = _no_result_world(tmp_path)
    w.write_lane_result([w.lane_child(0, "AMBIGUOUS")], status="FAILED", reason="SUBMITTED_NO_RESULT",
                        simulate=False, account_id=w.request["account_id"])
    out = _refused(w, now)
    assert out["code"] == "RECONCILE_REFUSED", out


@pytest.mark.parametrize("race", ["zip", "late_result", "record_inconclusive", "record_removed"])
def test_a_result_that_lands_between_phase_a_and_the_commit_refuses_under_the_locks(tmp_path, monkeypatch, race):
    """Phase A runs without a lock and recover-result takes none: the proof is re-run under the film locks."""
    from film_pipeline.agentic import lane_intake
    w, now = _no_result_world(tmp_path)
    real = lane_intake._recheck_design

    def racing(*a, **kw):
        if race == "zip":
            (w.batch_dir() / f"{w.request['batch_id']}_result.zip").write_bytes(b"PK\x03\x04")
        elif race == "late_result":
            _recover(w)
        elif race == "record_inconclusive":
            _edit_record(w, inconclusive={**CONCLUSIVE, "unfinished": True})
        else:
            (w.job_dir / "no_result_check.json").unlink()
        return real(*a, **kw)

    monkeypatch.setattr(lane_intake, "_recheck_design", racing)
    before = _frozen(w)
    out = intake(w, reconcile_no_result=True, now=now)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED" and out["changed"] is False, out
    assert "no longer holds" in out["reason"], out
    assert _frozen(w) == before and take_files(w) == [] and _audit(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in (0, 1)) and _lease_state(w) != "RELEASED"
