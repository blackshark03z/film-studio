"""L47 late-result reconcile: a lane that sent its batch but gave up waiting (SUBMITTED_NO_RESULT) leaves the job
AMBIGUOUS / LANE_CUSTODY_AMBIGUOUS and the lease held; once Muse ``recover-result`` fetched the result zip and
recomputed the lane result, ``intake --reconcile-late-result`` registers the exact RESULTs and settles the broker
children with an audited RECONCILE_LATE_RESULT. Fixtures only: no Muse process, no network."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zipfile

from film_pipeline.agentic import broker as B
from test_s2_lite_intake import intake, states, take_files, attempt_of
from s2_lite_support import make_world

ZIP = "batch_result.zip"


def _audit_rows(w, action="RECONCILE_LATE_RESULT"):
    with sqlite3.connect(w.broker.db_path) as conn:   # explicit columns: never the lease token
        return conn.execute("SELECT child_key, action, reason FROM child_audit WHERE lease_key = ? AND action = ? "
                            "ORDER BY id", (w.lease_key, action)).fetchall()


def _gave_up_world(tmp_path, n=2):
    """The lane passed the pre-Enter check (broker children SUBMITTING), sent, and timed out waiting: lane result
    FAILED / SUBMITTED_NO_RESULT with every child AMBIGUOUS. A first intake holds the job AMBIGUOUS."""
    w = make_world(tmp_path, n=n)
    assert w.check(*range(n))["go"]
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(n)])
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(n)], status="FAILED",
                        reason="SUBMITTED_NO_RESULT", simulate=False)
    first = intake(w)
    assert first["state"] == "AMBIGUOUS", first
    assert {r for _s, r in states(w).values()} == {"LANE_CUSTODY_AMBIGUOUS"}, states(w)
    assert all(w.child_row(i)["final"] == 0 for i in range(n))
    return w


def _recover(w, *, custody=None, late=True, zip_sha=None):
    """What Muse ``recover-result`` leaves: the result zip in the batch dir, clips + receipts unpacked, and a
    recomputed lane result carrying the ``late_result`` record."""
    n = len(w.slots)
    zpath = w.batch_dir() / ZIP
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("readme.txt", "late result")
    for i in range(n):
        w.write_clip(i)
        w.write_receipt(i)
    custody = custody or ["RESULT"] * n
    extra = {"simulate": False}
    if late:
        extra["late_result"] = {"result_zip": ZIP,
                                "result_zip_sha256": zip_sha or hashlib.sha256(zpath.read_bytes()).hexdigest(),
                                "chat_url_source": "operator", "unpack_verified": True}
    w.write_lane_result([w.lane_child(i, c) for i, c in enumerate(custody)], **extra)


def _frozen(w):
    return (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True),
            [w.child_row(i) for i in range(len(w.slots))], len(_audit_rows(w)))


def test_reconcile_actions_include_the_late_result_transition():
    assert B.RECONCILE_ACTIONS == ("RECONCILE_RESULT", "RECONCILE_LATE_RESULT", "RECONCILE_LATE_FAILED",
                                "RECONCILE_REQUEST_HELD", "RECONCILE_REQUEST_HELD_FAILED",
                                "RECONCILE_INELIGIBLE_SPENT", "RECONCILE_NO_RESULT", "RECONCILE_STALE",
                                "RECONCILE_NOT_DELIVERED", "RECONCILE_DECLARED_LOST")


def test_late_reconcile_registers_exact_results_and_settles_the_children_with_an_audit(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w)
    out = intake(w, reconcile_late_result=True)
    assert out["ok"] and out["state"] == "REGISTERED", out
    assert states(w) == {"shot_01": ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE"),
                         "shot_02": ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")}
    assert take_files(w) == ["S1_v1_t1.mp4", "S2_v1_t1.mp4"]
    for i in (0, 1):
        assert attempt_of(w, i)["status"] == "RESOLVED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] != "NOT_SENT"
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    rows = _audit_rows(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    for i, (_ck, action, reason) in enumerate(rows):
        assert action == "RECONCILE_LATE_RESULT"
        assert f"request_id={w.slot(i)['request_id']}" in reason
        assert f"{w.slot(i)['slot_id']}_receipt.json" in reason and "source=operator" in reason
    assert "lease_token" not in json.dumps(w.store.events(job_key=w.job["job_key"]), default=str)


def test_a_normal_intake_does_not_reopen_the_held_job(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w)
    before = _frozen(w)
    again = intake(w)
    assert again["state"] == "AMBIGUOUS" and _frozen(w) == before


def _refused(w, **kw):
    before = _frozen(w)
    out = intake(w, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == [] and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(len(w.slots)))
    return out


def test_late_reconcile_refuses_without_a_late_result_record(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w, late=False)
    out = _refused(w, reconcile_late_result=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "late_result" in out["reason"]


def test_late_reconcile_refuses_when_the_zip_no_longer_matches_its_sha(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w, zip_sha="0" * 64)
    out = _refused(w, reconcile_late_result=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "sha256" in out["reason"]


def test_late_reconcile_refuses_a_missing_zip(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w)
    (w.batch_dir() / ZIP).unlink()
    out = _refused(w, reconcile_late_result=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE"


def test_late_reconcile_is_all_or_nothing(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w, custody=["RESULT", "AMBIGUOUS"])
    out = _refused(w, reconcile_late_result=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out


def test_the_two_reconcile_flags_are_exclusive(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover(w)
    out = _refused(w, reconcile_late_result=True, reconcile_prepared=True)
    assert out["code"] == "RECONCILE_NOT_APPLICABLE" and "exclusive" in out["reason"]


def test_late_reconcile_refuses_a_job_that_is_not_held_for_lane_custody(tmp_path):
    w = make_world(tmp_path)
    w.clean_run()
    assert intake(w)["state"] == "REGISTERED"
    out = intake(w, reconcile_late_result=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and out["changed"] is False


def test_late_reconcile_refuses_a_child_that_never_passed_the_pre_enter_check(tmp_path):
    # No check(): broker children stay PREPARING; the held reason is then CHILD_PREPARING_WITH_EVIDENCE or the lane
    # custody, and in either case a late reconcile must not settle a never-submitted child.
    w = make_world(tmp_path)
    w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(2)])
    w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(2)], status="FAILED",
                        reason="SUBMITTED_NO_RESULT", simulate=False)
    assert intake(w)["state"] == "AMBIGUOUS"
    _recover(w)
    _refused(w, reconcile_late_result=True)
    assert all(w.child_row(i)["phase"] == "PREPARING" for i in range(2))


def test_late_reconcile_refuses_when_a_take_destination_holds_other_bytes(tmp_path):
    """Codex L47 #1: placement must not downgrade one child while the other is committed and settled."""
    w = _gave_up_world(tmp_path)
    _recover(w)
    (w.film / "takes").mkdir(parents=True, exist_ok=True)
    (w.film / "takes" / "S2_v1_t1.mp4").write_bytes(b"someone else's take")
    before = _frozen(w)
    out = intake(w, reconcile_late_result=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED" and "shot_02" in out["reason"], out
    assert _frozen(w) == before and take_files(w) == ["S2_v1_t1.mp4"] and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(2))


def test_late_reconcile_settles_nothing_when_a_register_is_refused_after_placement(tmp_path, monkeypatch):
    from film_pipeline.production import takes as T
    real = T.register_take

    def flaky(afp_root, film_id, shot_id, *a, **k):
        if shot_id == w.slot(1)["shot_id"]:
            raise ValueError("refused")
        return real(afp_root, film_id, shot_id, *a, **k)

    w = _gave_up_world(tmp_path)
    _recover(w)
    ledger_before = json.dumps(w.read_ledger(), sort_keys=True)
    monkeypatch.setattr(T, "register_take", flaky)
    out = intake(w, reconcile_late_result=True)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED", out
    assert json.dumps(w.read_ledger(), sort_keys=True) == ledger_before and _audit_rows(w) == []
    assert all(w.child_row(i)["final"] == 0 for i in range(2))
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}
    monkeypatch.setattr(T, "register_take", real)   # the re-run is idempotent and completes
    again = intake(w, reconcile_late_result=True)
    assert again["ok"] and again["state"] == "REGISTERED", again
    assert all(w.child_row(i)["final"] == 1 for i in range(2))


# ---- D27: a mixed batch (RESULTs + receipt-proven failures) -------------------------------------------------------------
def _recover_mixed(w, failed=(1,), *, failed_receipt=True, failed_clip=False):
    """An outage leaves some slots RESULT and others FAILED_TERMINAL (502/503 receipts, no clip)."""
    n = len(w.slots)
    zpath = w.batch_dir() / ZIP
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("readme.txt", "late result")
    custody = []
    for i in range(n):
        if i in failed:
            if failed_clip:
                w.write_clip(i)
            if failed_receipt:
                w.write_receipt(i, digest="0" * 64, status="failed")
            custody.append("FAILED_TERMINAL")
        else:
            w.write_clip(i)
            w.write_receipt(i)
            custody.append("RESULT")
    late = {"result_zip": ZIP, "result_zip_sha256": hashlib.sha256(zpath.read_bytes()).hexdigest(),
            "chat_url_source": "operator", "unpack_verified": True}
    w.write_lane_result([w.lane_child(i, c) for i, c in enumerate(custody)], simulate=False, late_result=late)


def test_late_reconcile_accepts_a_mixed_batch_results_at_spend_failures_at_zero(tmp_path):
    w = _gave_up_world(tmp_path, n=3)
    _recover_mixed(w, failed=(1,))
    out = intake(w, reconcile_late_result=True)
    assert out["ok"], out
    st = states(w)
    assert st["shot_01"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")
    assert st["shot_02"] == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE_LATE")
    assert st["shot_03"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")
    assert take_files(w) == ["S1_v1_t1.mp4", "S3_v1_t1.mp4"]
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    assert [r[0] for r in _audit_rows(w)] == [w.slot(0)["child_key"], w.slot(2)["child_key"]]
    failed = _audit_rows(w, "RECONCILE_LATE_FAILED")
    assert [r[0] for r in failed] == [w.slot(1)["child_key"]]
    assert f"request_id={w.slot(1)['request_id']}" in failed[0][2] and "status=failed" in failed[0][2]
    assert all(w.child_row(i)["final"] == 1 for i in range(3))


def test_late_reconcile_keeps_the_job_held_when_a_failed_child_has_no_receipt(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover_mixed(w, failed=(1,), failed_receipt=False)
    out = _refused(w, reconcile_late_result=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out
    assert _audit_rows(w, "RECONCILE_LATE_FAILED") == []


def test_late_reconcile_refuses_a_failed_child_that_has_a_clip(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover_mixed(w, failed=(1,), failed_clip=True)
    out = _refused(w, reconcile_late_result=True)
    assert {s for s, _r in states(w).values()} == {"AMBIGUOUS"}, out
    assert _audit_rows(w, "RECONCILE_LATE_FAILED") == []


def _failed_run(w, failed=(0,)):
    """A lane that finished: some slots RESULT, the others FAILED_TERMINAL with their own failed receipt, no clip."""
    n = len(w.slots)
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
    w.write_lane_result([w.lane_child(i, c) for i, c in enumerate(custody)])


def test_normal_intake_settles_a_failed_receipt_child_at_zero_and_a_result_at_spend(tmp_path):
    w = make_world(tmp_path, n=2)
    _failed_run(w, failed=(0,))
    out = intake(w)
    assert out["post"].get("broker_settled") is True, out
    assert states(w)["shot_01"] == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE")
    failed, ok = w.child_row(0), w.child_row(1)
    assert (failed["final"], failed["spent"]) == (1, 0.0)
    assert ok["final"] == 1 and ok["spent"] > 0
    assert _audit_rows(w, "RECONCILE_LATE_FAILED") == []   # a normal settle needs no reconcile audit


def test_normal_intake_failed_children_do_not_clear_a_quota_out_park(tmp_path):
    w = make_world(tmp_path, n=1)
    _failed_run(w, failed=(0,))
    aid = w.store.find_job(w.job["job_key"])["account_id"]
    out = intake(w, lane_exit_code=8)
    assert out["post"].get("quota_out_parked") is True and out["post"].get("broker_settled") is True, out
    assert w.child_row(0)["spent"] == 0.0
    with sqlite3.connect(w.broker.db_path) as conn:
        until, strikes = conn.execute("SELECT quota_out_until, quota_out_strikes FROM accounts WHERE account_id = ?",
                                      (aid,)).fetchone()
    assert until is not None and strikes == 1   # the park (and its strike count) survived the settle


def test_late_reconcile_of_only_failed_children_settles_them_at_zero(tmp_path):
    w = _gave_up_world(tmp_path)
    _recover_mixed(w, failed=(0, 1))
    out = intake(w, reconcile_late_result=True)
    assert out["ok"], out
    assert {s for s, _r in states(w).values()} == {"FAILED_TERMINAL"}
    assert len(_audit_rows(w, "RECONCILE_LATE_FAILED")) == 2 and take_files(w) == []


def _hand_settle(w, spent_by_index):
    """What an operator did before D27/D29 existed: close broker children with a plain settle (no audit action)."""
    for i, spent in spent_by_index.items():
        w.broker.settle_child(w.lease_key, spent=spent, child_key=w.slot(i)["child_key"], note="hand settled")
    assert all(w.child_row(i)["final"] == 1 for i in spent_by_index)


def _child_evidence(w, i):
    return json.loads(w.store.children(w.job["job_key"])[i]["evidence"] or "{}")


def test_late_reconcile_accepts_a_hand_settled_child_only_when_it_agrees_and_skips_the_broker_write(tmp_path):
    w = _gave_up_world(tmp_path, n=3)
    _recover_mixed(w, failed=(1,))
    _hand_settle(w, {0: 1.0, 1: 0.0, 2: 1.0})
    out = intake(w, reconcile_late_result=True)
    assert out["ok"], out
    st = states(w)
    assert [st[k][0] for k in sorted(st)] == ["REGISTERED", "FAILED_TERMINAL", "REGISTERED"]
    assert take_files(w) == ["S1_v1_t1.mp4", "S3_v1_t1.mp4"]
    assert _audit_rows(w) == [] and _audit_rows(w, "RECONCILE_LATE_FAILED") == []   # no second settle, no audit row
    assert out["post"].get("broker_settled") is True and w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    assert [w.child_row(i)["spent"] for i in range(3)] == [1.0, 0.0, 1.0]
    assert _child_evidence(w, 0)["broker_already_final"] == {"outcome": "SETTLED", "spent": 1.0, "custody": "RESULT"}
    assert _child_evidence(w, 1)["broker_already_final"]["spent"] == 0.0


def test_late_reconcile_refuses_a_hand_settled_result_child_with_zero_spend(tmp_path):
    w = _gave_up_world(tmp_path, n=2)
    _recover_mixed(w, failed=())
    _hand_settle(w, {0: 1.0, 1: 0.0})   # a RESULT settled at 0 disagrees with the decision
    before = _frozen(w)
    out = intake(w, reconcile_late_result=True)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == []


def test_late_reconcile_refuses_a_hand_settled_failed_child_with_spend(tmp_path):
    w = _gave_up_world(tmp_path, n=2)
    _recover_mixed(w, failed=(1,))
    _hand_settle(w, {0: 1.0, 1: 1.0})   # a failed receipt settled as spent disagrees
    before = _frozen(w)
    out = intake(w, reconcile_late_result=True)
    assert not out["ok"] and out["changed"] is False, out
    assert _frozen(w) == before and take_files(w) == []


def test_late_reconcile_with_one_final_and_one_open_child_settles_only_the_open_one(tmp_path):
    w = _gave_up_world(tmp_path, n=2)
    _recover_mixed(w, failed=())
    _hand_settle(w, {0: 1.0})   # child 1 stays open and is settled by the audited reconcile
    out = intake(w, reconcile_late_result=True)
    assert out["ok"], out
    assert [r[0] for r in _audit_rows(w)] == [w.slot(1)["child_key"]]
    assert all(w.child_row(i)["final"] == 1 for i in (0, 1)) and w.store.find_job(w.job["job_key"])["broker_settled"] == 1


def _recover_batch_failed_only(w, failed_idx=0, *, reason_text="video_daily_budget_exhausted",
                               add_request_id=True, batch_id_top=True, string_only=False,
                               custody_reason="RECEIPT_MISSING", extra_zip_clip=False):
    n = len(w.slots)
    zpath = w.batch_dir() / ZIP
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("readme.txt", "late result")
        if extra_zip_clip:
            z.writestr(f"{w.slot(failed_idx)['slot_id']}.mp4", b"orphan-bytes")
    shots_rows = []
    failed_rows = []
    kids = []
    for i in range(n):
        s = w.slot(i)
        if i == failed_idx:
            if string_only:
                failed_rows.append(s["slot_id"])
            else:
                row = {"slot_id": s["slot_id"], "shot_id": s["shot_id"], "status": "failed",
                       "reason": reason_text, "output_file": f"{s['slot_id']}.mp4"}
                if add_request_id:
                    row["request_id"] = s["request_id"]
                failed_rows.append(row)
            kids.append({**w.lane_child(i, "AMBIGUOUS"), "reason": custody_reason})
        else:
            w.write_clip(i)
            w.write_receipt(i)
            shots_rows.append({"slot_id": s["slot_id"], "shot_id": s["shot_id"],
                               "request_id": s["request_id"], "status": "ok"})
            kids.append(w.lane_child(i, "RESULT"))
    br = {"shots": shots_rows, "failed_shots": failed_rows}
    if batch_id_top:
        br["batch_id"] = w.job["job_dir"]
    (w.batch_dir() / "batch_receipt.json").write_text(json.dumps(br), encoding="utf-8")
    late = {"result_zip": ZIP, "result_zip_sha256": hashlib.sha256(zpath.read_bytes()).hexdigest(),
            "chat_url_source": "discovery", "unpack_verified": True}
    w.write_lane_result(kids, simulate=False, late_result=late)


def test_late_reconcile_accepts_batch_receipt_failed_shots_only_with_exact_identity(tmp_path):
    w = _gave_up_world(tmp_path, n=3)
    _recover_batch_failed_only(w, failed_idx=0)
    # plain intake MUST still refuse without --reconcile-late-result
    assert intake(w)["state"] == "AMBIGUOUS"
    out = intake(w, reconcile_late_result=True)
    assert out["ok"], out
    st = states(w)
    assert st["shot_01"] == ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE_LATE")
    assert st["shot_02"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")
    assert st["shot_03"] == ("REGISTERED", "RESULT_EXACT_EVIDENCE_LATE")
    assert take_files(w) == ["S2_v1_t1.mp4", "S3_v1_t1.mp4"]
    assert w.store.find_job(w.job["job_key"])["broker_settled"] == 1
    assert [w.child_row(i)["spent"] for i in range(3)] == [0.0, 1.0, 1.0]
    failed = _audit_rows(w, "RECONCILE_LATE_FAILED")
    assert [r[0] for r in failed] == [w.slot(0)["child_key"]]
    assert f"request_id={w.slot(0)['request_id']}" in failed[0][2] and "#failed_shots" in failed[0][2]


def test_late_reconcile_refuses_batch_failed_shots_without_exact_guards(tmp_path):
    bad_cases = [
        ("missing_request_id", {"add_request_id": False}),
        ("string_only_failed_shots", {"string_only": True}),
        ("empty_reason", {"reason_text": "   "}),
        ("not_receipt_missing_custody", {"custody_reason": "SUBMITTED_NO_RESULT"}),
        ("missing_batch_id", {"batch_id_top": False}),
        ("clip_in_zip", {"extra_zip_clip": True}),
    ]
    for label, kw in bad_cases:
        w = _gave_up_world(tmp_path / label, n=2)
        _recover_batch_failed_only(w, failed_idx=0, **kw)
        before = _frozen(w)
        out = intake(w, reconcile_late_result=True)
        assert not out["ok"] and out["code"] == "RECONCILE_REFUSED" and out["changed"] is False, (label, out)
        assert _frozen(w) == before and take_files(w) == [], label
