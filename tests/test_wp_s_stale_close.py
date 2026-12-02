"""WP S item 0: ``lane intake --reconcile-stale --operator X`` is the audited close for a lease that went stale: a sent batch
whose result never came, held for days (3 real cases: ap5 / ap6 / s2can3 of farmer25_s2). It reuses the D29c close
(children FAILED_TERMINAL / NO_RESULT_ABANDONED, broker RECONCILE_STALE, lease RELEASED) with its own, stricter gates:
the lease is older than 48 h, Muse's read-only ``recover-result --stale-check`` searched THIS job's own batch id and left
``stale_check.json`` (a complete Activity read that reached back past the send and shows no task made since it), nothing is on
disk, nobody holds the batch lock, and an audit record is written before anything is released.
Fixtures only (tmp dirs and databases)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from film_pipeline.agentic import broker as B
from film_pipeline.agentic import lane_intake as LI
from test_late_result_intake import _gave_up_world
from test_request_held_reconcile import _lease_state
from test_s2_lite_intake import intake, states, take_files, attempt_of

ACTION = "RECONCILE_STALE"
HOUR = 3600.0
FLAGS = {"ambiguous": False, "unread": False, "unopened_named": False, "named_unresolved": False, "unfinished": False}


LIVE_DEFAULT = getattr(LI, "STALE_LIVE_CLOSE_ENABLED", None)   # read at import, before the fixture below


@pytest.fixture(autouse=True)
def _live_close_enabled_for_fixtures(monkeypatch):
    """The gates are exercised on tmp databases; the shipped default is tested by name below."""
    monkeypatch.setattr(LI, "STALE_LIVE_CLOSE_ENABLED", True, raising=False)


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _lease(w):
    with sqlite3.connect(w.broker.db_path) as conn:
        return conn.execute("SELECT leased_at, state, account_id FROM leases WHERE lease_key = ?", (w.lease_key,)).fetchone()


def _audit(w, action=ACTION):
    with sqlite3.connect(w.broker.db_path) as conn:   # explicit columns: never the lease token
        return conn.execute("SELECT child_key, action, reason FROM child_audit WHERE lease_key = ? AND action = ? "
                            "ORDER BY id", (w.lease_key, action)).fetchall()


def _scan(sent, **over):
    scan = {"items": 26, "loaded": True, "list_end": True, "rounds": 7, "collapsed_remaining": 0, "unparsed": 0,
            "oldest_epoch": sent - 5 * 86400, "oldest_group": "Nov 20", "newest_epoch": sent - 4000,
            "named_items": 0, "read_errors": 0}
    scan.update(over)
    return scan


def _error_item(batch_id, **over):
    item = {"names_batch": True, "badge": "Error", "status": f"Failed to find {batch_id} result files",
            "group": "Nov 26", "lines": ["Render 2 video shots", "Nov 26 03:15 PM"], "opened": True,
            "ambiguous": False, "failure": "", "other_batches": ["aaaaaaaaaaaa"], "time_delta_s": 12.0}
    item.update(over)
    return item


def _stale_world(tmp_path, n=2, *, lane=True, path="A", age_h=60.0):
    """A sent batch that never returned: broker lease ``age_h`` old at ``now``, prompt_send a minute after the lease, the
    Muse ``stale_check.json`` written an hour before ``now``. ``lane=False`` is the ap6 shape: the producer died before it
    wrote ``lane_result.json`` (children LANE_RESULT_MISSING; only the dispatch receipt proves the send).
    Returns ``(world, now)``."""
    if lane:
        w = _gave_up_world(tmp_path, n=n)
        w.write_lane_result([w.lane_child(i, "AMBIGUOUS") for i in range(n)], status="FAILED",
                            reason="SUBMITTED_NO_RESULT", simulate=False, account_id=w.request["account_id"])
    else:
        from s2_lite_support import make_world
        w = make_world(tmp_path, n=n)
        assert w.check(*range(n))["go"]
        w.write_ledger([w.attempt(i, "PENDING_SEND") for i in range(n)])
        first = intake(w, lane_exit_code=1)
        assert first["state"] == "AMBIGUOUS", first
        assert {r for _s, r in states(w).values()} == {"LANE_RESULT_MISSING"}, states(w)
    leased_at = _lease(w)[0]
    sent = leased_at + 60.0
    now = leased_at + age_h * HOUR
    batch_id = w.request["batch_id"]
    row = {"schema": 1, "stage": "producer.prompt_send", "status": "OK", "start": _iso(sent - 30), "end": _iso(sent),
           "wall_s": 30.0}
    (w.job_dir / "timings.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps({
        "schema": "muse_dispatch_receipt/v1", "account_id": w.request["account_id"], "chat_url": "",
        "submitted_epoch": sent, "expected_result_zip": f"{batch_id}_result.zip"}), encoding="utf-8")
    (w.batch_dir() / "render_fingerprints.json").write_text(json.dumps({"simulate": False}), encoding="utf-8")
    _write_rec(w, now, path=path)
    return w, now


def _write_rec(w, now, *, path="A", **over):
    batch_id = w.request["batch_id"]
    sent = _lease(w)[0] + 60.0
    checked = now - HOUR
    rec = {"schema": 1, "status": "STALE_CHECKED", "batch_id": batch_id, "account_id": w.request["account_id"],
           "result_zip": f"{batch_id}_result.zip", "batch_ids_searched": [batch_id], "checked_epoch": checked,
           "checked_at": _iso(checked), "send_epochs": [sent], "lane_result_present": (w.job_dir / "lane_result.json").exists(),
           "chat_url_checked": False, "page_utc_offset_min": 420, "host_utc_offset_min": 420}
    if path == "A":   # ap5: 26 Activity tasks listed back past the send, none of them this batch's
        rec.update(inconclusive=dict(FLAGS), scanned=0, candidates=0, candidates_total=0, activity_items=26,
                   scan=_scan(sent), matched=[], muse_failure=None)
    else:             # s2can3: one opened task names the batch and ended in Error
        rec.update(inconclusive={**FLAGS, "named_unresolved": True}, scanned=1, candidates=1, candidates_total=1,
                   activity_items=3,
                   scan=_scan(sent, items=3, list_end=False, named_items=1), matched=[_error_item(batch_id)],
                   muse_failure=None)
    rec.update(over)
    (w.job_dir / "stale_check.json").write_text(json.dumps(rec), encoding="utf-8")
    return rec


def _frozen(w):
    return (states(w), take_files(w), json.dumps(w.read_ledger(), sort_keys=True),
            [w.child_row(i) for i in range(len(w.slots))], len(_audit(w)), w.store.find_job(w.job["job_key"])["state"],
            _lease_state(w), (w.job_dir / "stale_close_audit.json").exists())


def _stale(w, now, **kw):
    kw.setdefault("operator", "coordinator")
    return intake(w, reconcile_stale=True, stale_operator=kw.pop("operator"), now=now, **kw)


def _refused(w, now, needle="", **kw):
    before = _frozen(w)
    out = _stale(w, now, **kw)
    assert not out["ok"] and out["changed"] is False, out
    assert needle.lower() in json.dumps(out).lower(), (needle, out)
    assert _frozen(w) == before
    assert all(w.child_row(i)["final"] == 0 for i in range(len(w.slots)))
    return out


def test_the_broker_knows_the_stale_audit_action():
    assert "RECONCILE_STALE" in B.RECONCILE_ACTIONS


# ---- the closes -------------------------------------------------------------------------------------------------------
def test_ap5_a_scan_that_reached_back_past_the_send_closes_the_job_audits_it_and_releases_the_lease(tmp_path):
    w, now = _stale_world(tmp_path, path="A")
    out = _stale(w, now)
    assert out["ok"], out
    assert states(w) == {"shot_01": ("FAILED_TERMINAL", "NO_RESULT_ABANDONED"),
                         "shot_02": ("FAILED_TERMINAL", "NO_RESULT_ABANDONED")}
    assert take_files(w) == []
    for i in (0, 1):
        a = attempt_of(w, i)
        assert a["status"] == "RESOLVED" and a["reason"] == "NO_RESULT_ABANDONED"
        row = w.child_row(i)
        assert row["final"] == 1 and row["outcome"] == "SETTLED" and row["spent"] > 0
    assert w.store.find_job(w.job["job_key"])["state"] == "FAILED"
    assert _lease_state(w) == "RELEASED"
    rows = _audit(w)
    assert [r[0] for r in rows] == [w.slot(0)["child_key"], w.slot(1)["child_key"]]
    rec_sha = hashlib.sha256((w.job_dir / "stale_check.json").read_bytes()).hexdigest()
    for i, (_ck, action, reason) in enumerate(rows):
        assert action == ACTION and "operator=coordinator" in reason and f"record_sha256={rec_sha}" in reason
        assert f"request_id={w.slot(i)['request_id']}" in reason and "path=coverage" in reason
    assert _audit(w, "RECONCILE_NO_RESULT") == []
    audit = json.loads((w.job_dir / "stale_close_audit.json").read_text(encoding="utf-8"))
    assert audit["operator"] == "coordinator" and audit["job"] == w.job["job_dir"]
    assert audit["batch_ids_searched"] == [w.request["batch_id"]] and audit["record_sha256"] == rec_sha
    assert audit["evidence_path"] == "coverage" and audit["lease"]["account_id"] == "acc_1"
    assert audit["lease"]["age_s"] >= 48 * HOUR and audit["lease"]["state"] == "ACTIVE"
    assert "lease_token" not in json.dumps(audit)


def test_ap6_a_job_with_no_lane_result_and_an_active_lease_closes_on_the_receipt_and_the_scan(tmp_path):
    w, now = _stale_world(tmp_path, lane=False, path="A")
    assert not (w.job_dir / "lane_result.json").exists() and _lease(w)[1] == "ACTIVE"
    out = _stale(w, now)
    assert out["ok"], out
    assert set(states(w).values()) == {("FAILED_TERMINAL", "NO_RESULT_ABANDONED")}
    assert _lease_state(w) == "RELEASED" and len(_audit(w)) == 2
    assert not (w.job_dir / "lane_result.json").exists()   # the close never invents a lane result


def test_a_quarantined_lease_is_still_held_so_the_close_releases_it_and_records_that_state(tmp_path):
    """ap5 and s2can3 shape: the broker already moved the lease to QUARANTINED_PENDING_RECONCILE (tmp DB fixture)."""
    w, now = _stale_world(tmp_path)
    with sqlite3.connect(w.broker.db_path) as conn:
        conn.execute("UPDATE leases SET state = ? WHERE lease_key = ?", (B.UNCERTAIN, w.lease_key))
    out = _stale(w, now)
    assert out["ok"], out
    assert _lease_state(w) == "RELEASED" and len(_audit(w)) == 2
    audit = json.loads((w.job_dir / "stale_close_audit.json").read_text(encoding="utf-8"))
    assert audit["lease"]["state"] == B.UNCERTAIN


def test_dry_run_without_the_stale_flag_is_refused_not_run_as_a_real_intake(tmp_path):
    w, now = _stale_world(tmp_path)
    before = _frozen(w)
    out = intake(w, dry_run=True)
    assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE" and "--dry-run" in out["reason"], out
    assert _frozen(w) == before


def test_dry_run_reports_the_close_and_changes_nothing(tmp_path):
    w, now = _stale_world(tmp_path)
    before = _frozen(w)
    out = _stale(w, now, dry_run=True)
    assert out["ok"] and out["code"] == "DRY_RUN" and out["would_close"] is True, out
    assert _frozen(w) == before and not (w.job_dir / "stale_close_audit.json").exists()
    assert _stale(w, now)["ok"]   # and the real run is still possible


# ---- the refusals ---------------------------------------------------------------------------------------------------------
def test_a_lease_younger_than_48_hours_is_refused(tmp_path):
    w, now = _stale_world(tmp_path, age_h=40.0)
    _refused(w, now, "48")


def test_without_an_operator_it_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    _refused(w, now, "operator", operator="")


@pytest.mark.parametrize("over,needle", [
    ({"list_end": False}, "list_end"),
    ({"collapsed_remaining": 2}, "collapsed"),
    ({"unparsed": 1}, "unparsed"),
    ({"items": 0}, "items"),
    ({"named_items": 1}, "named"),
    ({"oldest_epoch": None}, "oldest"),
    ({"oldest_epoch": "recent"}, "oldest"),
    ({"read_errors": 1}, "read_errors"),
    ({"read_errors": None}, "read_errors"),
    ({"newest_epoch": None}, "newest"),
])
def test_a_scan_that_did_not_provably_cover_the_send_is_refused(tmp_path, over, needle):
    w, now = _stale_world(tmp_path, path="A")
    sent = _lease(w)[0] + 60.0
    _write_rec(w, now, scan=_scan(sent, **over))
    _refused(w, now, needle)


def test_a_scan_that_starts_after_the_send_is_refused(tmp_path):
    w, now = _stale_world(tmp_path, path="A")
    sent = _lease(w)[0] + 60.0
    _write_rec(w, now, scan=_scan(sent, oldest_epoch=sent + 600.0))
    _refused(w, now, "oldest")
    _write_rec(w, now, scan=_scan(sent, oldest_epoch=sent - 1800.0))   # reaches back only 30 min: under the 1 h margin
    _refused(w, now, "oldest")


def test_a_record_with_no_scan_is_refused(tmp_path):
    w, now = _stale_world(tmp_path, path="A")
    _write_rec(w, now, scan=None)
    _refused(w, now, "scan")


@pytest.mark.parametrize("flag", ["ambiguous", "unread", "unopened_named", "unfinished", "named_unresolved"])
def test_any_inconclusive_flag_blocks_the_coverage_proof(tmp_path, flag):
    w, now = _stale_world(tmp_path, path="A")
    _write_rec(w, now, inconclusive={**FLAGS, flag: True})
    _refused(w, now, flag)


# ---- a task on the page is never read as "no result" (stale review H1, H2, H4) -------------------------------------------
def test_s2can3_an_error_task_that_names_the_batch_keeps_the_job_held(tmp_path):
    """The real s2can3 task: badge Error, "Failed to find <batch> result files", five other batch ids and no failure Muse
    can attribute. Reading it as "no result exists" is a judgement this gate does not make."""
    w, now = _stale_world(tmp_path, path="N")
    _refused(w, now, "named_unresolved")


@pytest.mark.parametrize("over", [{}, {"failure": "task_error", "other_batches": []}, {"badge": "Complete"},
                                  {"opened": False}])
def test_any_task_that_names_the_batch_refuses_even_with_every_flag_clear(tmp_path, over):
    """One conclusive Error task used to mask a second, unverified task naming the batch."""
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, matched=[_error_item(w.request["batch_id"], **over)], scanned=1, candidates=1,
               candidates_total=1)
    _refused(w, now, "task")


def test_an_opened_task_made_since_the_send_refuses_even_when_it_shows_only_other_batches(tmp_path):
    """The lease is exclusive: a task this account made after the send is unexplained, and its view may not show our id."""
    w, now = _stale_world(tmp_path)
    other = _error_item("bbbbbbbbbbbb", names_batch=False, other_batches=["bbbbbbbbbbbb"])
    _write_rec(w, now, matched=[other], scanned=1, candidates=1, candidates_total=1)
    _refused(w, now, "task")


@pytest.mark.parametrize("over", [
    {"candidates_total": 41}, {"candidates_total": None}, {"candidates_total": False}, {"scanned": 1},
    {"scanned": None}, {"matched": None},
])
def test_candidates_that_were_not_all_opened_or_not_counted_refuse(tmp_path, over):
    """--max-chats cuts the list: the record must say how many candidates there were before the cut."""
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, **over)
    _refused(w, now, "candidate")


def test_a_muse_failure_in_the_record_is_not_a_clean_page(tmp_path):
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, muse_failure={"reason": "task_error"})
    _refused(w, now, "muse_failure")


@pytest.mark.parametrize("after", [-60.0, 0.0, 7 * 86400.0])
def test_an_activity_task_of_any_kind_since_the_send_refuses(tmp_path, after):
    """``newest_epoch`` covers tasks outside the candidate window (more than 6 h after the send)."""
    w, now = _stale_world(tmp_path)
    sent = _lease(w)[0] + 60.0
    _write_rec(w, now, scan=_scan(sent, newest_epoch=sent + after))
    _refused(w, now, "since the send")


@pytest.mark.parametrize("over", [{"page_utc_offset_min": -480}, {"page_utc_offset_min": None},
                                  {"host_utc_offset_min": None}, {"page_utc_offset_min": 420.0}])
def test_page_times_read_in_another_time_zone_prove_nothing(tmp_path, over):
    """Activity labels carry no zone: parsed on a machine in another zone they can seem to reach past the send."""
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, **over)
    _refused(w, now, "time zone")


@pytest.mark.parametrize("over,needle", [
    ({"batch_id": "ffffffffffff"}, "batch"),
    ({"account_id": "acc_2"}, "account"),
    ({"result_zip": "other_result.zip"}, "batch"),
    ({"batch_ids_searched": ["ffffffffffff"]}, "searched"),
    ({"batch_ids_searched": []}, "searched"),
    ({"status": "FOUND_RESULT"}, "STALE_CHECKED"),
    ({"schema": 2}, "schema"),
    ({"lane_result_present": False}, "lane"),
])
def test_a_record_for_another_batch_account_or_state_is_refused(tmp_path, over, needle):
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, **over)
    _refused(w, now, needle)


def test_the_record_must_name_exactly_this_jobs_batch_id_never_an_extra_one(tmp_path):
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, batch_ids_searched=[w.request["batch_id"], "aaaaaaaaaaaa"])
    _refused(w, now, "searched")


def test_a_missing_or_unreadable_record_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    (w.job_dir / "stale_check.json").write_text("{not json", encoding="utf-8")
    _refused(w, now, "stale_check.json")
    (w.job_dir / "stale_check.json").unlink()
    _refused(w, now, "stale_check.json")


def test_a_record_from_the_future_or_an_old_one_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    _write_rec(w, now, checked_epoch=now + 3 * HOUR)
    _refused(w, now, "checked_epoch")
    _write_rec(w, now, checked_epoch=now - 30 * HOUR)
    _refused(w, now, "old")


def test_a_check_that_ran_too_soon_after_the_send_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    sent = _lease(w)[0] + 60.0
    _write_rec(w, now, checked_epoch=sent + 600.0)
    _refused(w, now, "after the send")


def test_a_result_zip_in_the_batch_dir_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    (w.batch_dir() / f"{w.request['batch_id']}_result.zip").write_bytes(b"zip")
    _refused(w, now, "result zip")


def test_a_clip_on_disk_keeps_the_job_held(tmp_path):
    w, now = _stale_world(tmp_path)
    w.write_clip(0)
    w.write_receipt(0)
    _refused(w, now)


def test_a_batch_lock_held_by_a_live_process_is_refused(tmp_path):
    from muse_studio.core.lane_producer import BatchLock
    w, now = _stale_world(tmp_path)
    with BatchLock(w.job_dir.parent.parent, w.request["batch_id"]):
        assert (w.job_dir.parent / f".{w.request['batch_id']}.lock").exists()
        _refused(w, now, "lock")
    assert _stale(w, now)["ok"]


def test_a_lane_result_with_a_late_result_or_a_result_custody_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    lane = json.loads((w.job_dir / "lane_result.json").read_text(encoding="utf-8"))
    lane["late_result"] = {"result_zip": "x_result.zip"}
    (w.job_dir / "lane_result.json").write_text(json.dumps(lane), encoding="utf-8")
    _refused(w, now, "late")


def test_a_job_with_no_proof_of_when_it_was_sent_is_refused(tmp_path):
    w, now = _stale_world(tmp_path, lane=False)
    (w.job_dir / "timings.jsonl").unlink()
    (w.batch_dir() / "dispatch_receipt.json").unlink()
    _refused(w, now)


def test_a_missing_lane_result_with_a_simulated_batch_is_refused(tmp_path):
    w, now = _stale_world(tmp_path, lane=False)
    (w.batch_dir() / "render_fingerprints.json").write_text(json.dumps({"simulate": True}), encoding="utf-8")
    _refused(w, now, "simulat")


def test_a_missing_lane_result_needs_the_dispatch_receipt_to_name_the_leased_account(tmp_path):
    w, now = _stale_world(tmp_path, lane=False)
    receipt = json.loads((w.batch_dir() / "dispatch_receipt.json").read_text(encoding="utf-8"))
    receipt["account_id"] = "acc_2"
    (w.batch_dir() / "dispatch_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    _refused(w, now, "account")


def test_a_corrupt_lane_result_is_refused_not_treated_as_missing(tmp_path):
    w, now = _stale_world(tmp_path, lane=False)
    (w.job_dir / "lane_result.json").write_text("{broken", encoding="utf-8")
    _refused(w, now, "lane")


def test_a_released_lease_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    assert _stale(w, now)["ok"]
    out = _stale(w, now)   # the job is FAILED now: nothing to close
    assert not out["ok"]


def test_the_stale_flag_is_exclusive_with_the_other_reconciles(tmp_path):
    w, now = _stale_world(tmp_path)
    before = _frozen(w)
    for flag in ("reconcile_late_result", "reconcile_no_result", "reconcile_prepared", "reconcile_request_held"):
        out = intake(w, reconcile_stale=True, stale_operator="coordinator", now=now, **{flag: True})
        assert not out["ok"] and out["code"] == "RECONCILE_NOT_APPLICABLE", (flag, out)
    assert _frozen(w) == before


def test_a_result_that_turns_up_between_the_gate_and_the_commit_refuses_the_close(tmp_path, monkeypatch):
    """Phase A reads without a lock and Muse recover-result takes none: the proof is re-run under the film locks."""
    w, now = _stale_world(tmp_path)
    real = LI._stale_problem
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            return "a result zip appeared in the batch dir", {}
        return real(*a, **k)

    monkeypatch.setattr(LI, "_stale_problem", flaky)
    before = _frozen(w)
    out = _stale(w, now)
    assert not out["ok"] and out["code"] == "RECONCILE_REFUSED" and len(calls) == 2, out
    assert _frozen(w) == before


def test_the_audit_record_is_written_before_the_lease_is_released(tmp_path, monkeypatch):
    w, now = _stale_world(tmp_path)
    seen = {}
    real = LI._post_commit

    def spy(*a, **k):
        seen["audit"] = (w.job_dir / "stale_close_audit.json").exists()
        seen["lease"] = _lease_state(w)
        return real(*a, **k)

    monkeypatch.setattr(LI, "_post_commit", spy)
    assert _stale(w, now)["ok"]
    assert seen == {"audit": True, "lease": "ACTIVE"}


def test_a_failed_audit_write_refuses_before_anything_moves(tmp_path, monkeypatch):
    w, now = _stale_world(tmp_path)
    monkeypatch.setattr(LI, "_write_stale_audit", lambda *a, **k: "disk full")
    before = _frozen(w)
    out = _stale(w, now)
    assert not out["ok"] and "audit" in json.dumps(out).lower(), out
    assert _frozen(w)[:-1] == before[:-1]


def test_the_existing_no_result_close_does_not_accept_a_stale_record(tmp_path):
    """--reconcile-no-result keeps its own gates: stale_check.json is not a no_result_check.json."""
    w, now = _stale_world(tmp_path)
    out = intake(w, reconcile_no_result=True, now=now)
    assert not out["ok"] and "no_result_check.json" in json.dumps(out), out
    assert _lease_state(w) == "ACTIVE"


def test_the_cli_passes_the_stale_flags_through(tmp_path, capsys, monkeypatch):
    from film_pipeline import cli
    seen = {}

    def fake(ref, **kw):
        seen.update(kw, ref=ref)
        return {"ok": True, "code": "DRY_RUN"}

    monkeypatch.setattr(LI, "intake_job", fake)
    from film_pipeline.agentic import lane_jobs as LJ
    LJ.JobStore(tmp_path / "jobs.sqlite3")                      # a dry run needs an existing jobs DB
    code = cli.main(["lane", "intake", "--job", "abc", "--jobs-db", str(tmp_path / "jobs.sqlite3"),
                     "--reconcile-stale", "--operator", "coordinator", "--dry-run"])
    capsys.readouterr()
    assert code == 0 and seen["ref"] == "abc"
    assert seen["reconcile_stale"] is True and seen["stale_operator"] == "coordinator" and seen["dry_run"] is True


# ---- live close guard and CLI flag scope (Codex stale review H9) ---------------------------------------------------------
def test_the_live_close_ships_disabled_and_only_a_dry_run_is_possible(tmp_path, monkeypatch):
    assert LIVE_DEFAULT is False
    monkeypatch.setattr(LI, "STALE_LIVE_CLOSE_ENABLED", False)
    w, now = _stale_world(tmp_path)
    _refused(w, now, "disabled")
    out = _stale(w, now, dry_run=True)
    assert out["ok"] and out["code"] == "DRY_RUN", out


@pytest.mark.parametrize("flags", [["--dry-run"], ["--reconcile-stale"], ["--operator", "coordinator"]])
@pytest.mark.parametrize("argv", [["run", "--plan", "plan.json"], ["autopilot", "--spec", "spec.json"],
                                  ["prepare", "--spec", "spec.json"], ["onboard", "--muse-film", "m"], ["status"],
                                  ["record-attempt"]])
def test_a_stale_close_flag_on_another_verb_is_a_usage_error_and_nothing_runs(tmp_path, capsys, monkeypatch, argv, flags):
    """``lane run --plan x --dry-run`` used to ignore the flag and really run."""
    from film_pipeline import cli
    from film_pipeline.agentic import lane_autopilot as AP
    from film_pipeline.agentic import lane_jobs as LJ
    from film_pipeline.agentic import lane_runner as LR

    def boom(*a, **k):
        raise AssertionError("the verb ran")

    monkeypatch.setattr(LR, "run_plan", boom)
    monkeypatch.setattr(AP, "run_autopilot", boom)
    monkeypatch.setattr(LJ, "JobStore", boom)
    monkeypatch.setattr(cli, "lane_onboard", boom)
    monkeypatch.setattr(cli, "_lane_record_attempt", boom)
    code = cli.main(["lane", *argv, *flags])
    out = capsys.readouterr().out
    assert code == 2 and "USAGE" in out and flags[0] in out, (code, out)


# ---- delivered media anywhere in the job dir (stale review H7) -----------------------------------------------------------
@pytest.mark.parametrize("rel,needle", [
    ("verified_clips/shot_01.mp4", "clip"),
    ("verified_clips/shot_01_receipt.json", "verified_clips"),
    ("BATCHES_V2/other/integrity_failed/shot_01.mp4", "clip"),
    ("late/SHOT_01.MP4", "clip"),
])
def test_media_anywhere_under_the_job_dir_keeps_the_job_held(tmp_path, rel, needle):
    w, now = _stale_world(tmp_path)
    p = w.job_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    _refused(w, now, needle)


def test_an_empty_verified_clips_folder_is_not_a_delivery(tmp_path):
    w, now = _stale_world(tmp_path)
    (w.job_dir / "verified_clips").mkdir()
    assert _stale(w, now)["ok"]


# ---- the broker's books must match the close (stale review H8 and the partial settle) ------------------------------------
def test_a_child_the_broker_closed_with_another_spend_is_reported_not_skipped(tmp_path, monkeypatch):
    """Between the gate and the post-commit settle somebody settled one child at 0: the stale close must say so."""
    w, now = _stale_world(tmp_path)
    real = LI._post_commit

    def race(*a, **k):
        w.broker.settle_child(w.lease_key, spent=0.0, child_key=w.slot(0)["child_key"], note="someone else")
        return real(*a, **k)

    monkeypatch.setattr(LI, "_post_commit", race)
    out = _stale(w, now)
    assert not out["ok"] and out["code"] == "STALE_CLOSE_SETTLE_FAILED" and out["changed"] is True, out
    assert any("shot_01" in f and "spent" in f for f in out["post"]["broker_settle_failures"]), out
    assert not w.store.find_job(w.job["job_key"])["broker_settled"]


def test_a_settle_that_fails_is_not_reported_ok_and_a_plain_intake_finishes_it(tmp_path, monkeypatch):
    w, now = _stale_world(tmp_path)
    real = LI.broker_api.settle
    failing = w.slot(1)["child_key"]

    def flaky(lease_key, **k):
        if k.get("child_key") == failing:
            return {"ok": False, "code": "DB_BUSY"}
        return real(lease_key, **k)

    monkeypatch.setattr(LI.broker_api, "settle", flaky)
    out = _stale(w, now)
    assert not out["ok"] and out["code"] == "STALE_CLOSE_SETTLE_FAILED", out
    assert "lane intake --job" in out["reason"] and _lease_state(w) != "RELEASED"
    monkeypatch.setattr(LI.broker_api, "settle", real)
    done = intake(w)
    assert done["ok"] or done["post"].get("broker_settled") is True, done
    assert _lease_state(w) == "RELEASED"
    assert all(w.child_row(i)["spent"] > 0 for i in range(2))


def test_the_batch_lock_is_held_while_the_decisions_are_written(tmp_path, monkeypatch):
    """Stale review H6: a Muse recovery must not run between the final gate and the decision."""
    from muse_studio.core.autoprod_orchestrator import SessionConflictError
    from muse_studio.core.lane_producer import BatchLock
    w, now = _stale_world(tmp_path)
    film = w.job_dir.parent.parent
    seen: list[str] = []
    real = LI._write_decisions

    def spy(*a, **k):
        try:
            with BatchLock(film, w.request["batch_id"]):
                seen.append("free")
        except SessionConflictError:
            seen.append("held")
        return real(*a, **k)

    monkeypatch.setattr(LI, "_write_decisions", spy)
    out = _stale(w, now)
    assert out["ok"], out
    assert seen == ["held"]
    with BatchLock(film, w.request["batch_id"]):   # let go afterwards
        pass


def test_a_batch_lock_taken_after_the_first_gate_refuses_the_commit(tmp_path, monkeypatch):
    from muse_studio.core.lane_producer import BatchLock
    w, now = _stale_world(tmp_path)
    lock = BatchLock(w.job_dir.parent.parent, w.request["batch_id"])
    real = LI.discover

    def take_then_discover(*a, **k):   # phase A's gate has passed; a recovery starts now and keeps the lock
        if not lock._lock._acquired:
            lock.__enter__()
        return real(*a, **k)

    monkeypatch.setattr(LI, "discover", take_then_discover)
    try:
        _refused(w, now, "batch lock")
    finally:
        lock.__exit__(None, None, None)


def test_a_record_older_than_two_hours_is_refused(tmp_path):
    w, now = _stale_world(tmp_path)
    rec_path = w.job_dir / LI.STALE_RECORD_NAME
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    rec["checked_epoch"] = now - 2 * 3600 - 60
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    _refused(w, now, "old")


# ---- a rehearsal never writes the jobs DB (stale review, medium) ---------------------------------------------------------
def _dry_cli(db, *extra):
    from film_pipeline import cli
    return cli.main(["lane", "intake", "--job", "abc", "--jobs-db", str(db), "--operator", "coordinator",
                     "--dry-run", *extra])


@pytest.mark.parametrize("extra", [["--reconcile-stale"], []])
def test_a_dry_run_never_creates_the_jobs_db(tmp_path, capsys, extra):
    db = tmp_path / "state" / "jobs.sqlite3"
    code = _dry_cli(db, *extra)
    out = capsys.readouterr().out
    assert code == 3 and "never creates" in out, (code, out)
    assert not db.exists() and not db.parent.exists()


def test_a_dry_run_reads_a_copy_and_never_migrates_the_jobs_db(tmp_path, capsys, monkeypatch):
    db = tmp_path / "jobs.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE marker (x INTEGER)")
    conn.commit()
    conn.close()
    before = db.read_bytes()
    seen = {}

    def fake(ref, **kw):
        seen["path"] = kw["store"].path
        seen["tables"] = {r[0] for r in kw["store"].read("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return {"ok": True, "code": "DRY_RUN"}

    monkeypatch.setattr(LI, "intake_job", fake)
    assert _dry_cli(db, "--reconcile-stale") == 0
    capsys.readouterr()
    assert seen["path"] != db and "marker" in seen["tables"] and not seen["path"].exists()   # a copy, removed afterwards
    assert db.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["jobs.sqlite3"]
