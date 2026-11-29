"""WP S item 0: the read-only evidence AFP ``lane intake --reconcile-stale`` closes a 48 h-old send on.

Muse side only: how far one Activity listing reached (``activity_scan_summary`` / ``discover_result_zip["scan"]``) and
``late_result.stale_check`` (``recover-result --stale-check``), which writes ``stale_check.json`` for a job that may have
NO ``lane_result.json`` (the producer was killed before it wrote one). Never a send, never a login."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

from muse_studio.core import headless_muse_client as H
from muse_studio.core import lane_producer as lp
from muse_studio.core import late_result as LR
from muse_studio.core.headless_muse_client import BlockedException, NeedsLoginException, write_dispatch_receipt
from muse_studio.tests import test_late_result_discovery as D
from muse_studio.tests.test_late_result_discovery import (FakePage, _discover, _no_sleep, _scan_client,  # noqa: F401
                                                          SUB_9428)
from muse_studio.tests.test_late_result_recovery import CHAT, FakeClient, _gave_up_job
from muse_studio.tests.test_lane_reclassify import _tree

NOW_LOCAL = datetime(2026, 11, 29, 12, 0)


def _it(key, group, time_txt, title="Render 6 video shots", status="Done"):
    return {"key": key, "group": group, "expanded": True, "lines": [title, status, time_txt]}


# ---- activity_scan_summary ------------------------------------------------------------------------------------------
def test_the_summary_reports_how_far_back_the_listing_reached():
    items = [_it("0", "Today", "09:10"), _it("1", "Nov 28", "23:59"), _it("2", "Nov 26", "15:30"),
             _it("3", "Nov 26", "14:05", status="Failed to find b1 result files")]
    s = H.activity_scan_summary(items, {"list_end": True, "rounds": 4, "collapsed_remaining": 0}, NOW_LOCAL, "b1")
    assert s["items"] == 4 and s["list_end"] is True and s["rounds"] == 4 and s["collapsed_remaining"] == 0
    assert s["unparsed"] == 0 and s["oldest_epoch"] == datetime(2026, 11, 26, 14, 5).timestamp()
    assert s["newest_epoch"] == datetime(2026, 11, 29, 9, 10).timestamp() and s["oldest_group"] == "Nov 26"
    assert s["named_items"] == 1


def test_an_unparseable_group_or_time_is_counted_and_never_taken_as_the_oldest():
    items = [_it("0", "Nov 28", "10:00"), _it("1", "Last month", "10:00"), _it("2", "Nov 20", "soon")]
    s = H.activity_scan_summary(items, {"list_end": True}, NOW_LOCAL, "b1")
    assert s["unparsed"] == 2 and s["oldest_epoch"] == datetime(2026, 11, 28, 10, 0).timestamp()


def test_header_only_entries_are_not_items_and_missing_stats_are_not_a_finished_scan():
    items = [{"key": "", "hkey": "0", "group": "Nov 25", "expanded": False, "lines": []}, _it("0", "Today", "09:10")]
    s = H.activity_scan_summary(items, None, NOW_LOCAL, "b1")
    assert s["items"] == 1 and s["list_end"] is False and s["collapsed_remaining"] is None


def test_the_batch_id_is_matched_as_a_whole_token():
    items = [_it("0", "Today", "09:10", status="Failed to find b10 result files")]
    assert H.activity_scan_summary(items, {}, NOW_LOCAL, "b1")["named_items"] == 0
    assert H.activity_scan_summary(items, {}, NOW_LOCAL, "b10")["named_items"] == 1


def test_no_items_has_no_oldest_epoch():
    s = H.activity_scan_summary([], {"list_end": True}, NOW_LOCAL, "b1")
    assert s["items"] == 0 and s["oldest_epoch"] is None and s["newest_epoch"] is None


# ---- the client records the stats of its own listing ----------------------------------------------------------------
def test_discovery_reports_the_scan_of_the_whole_list(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "aaaaaaaaaaaa_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    scan = out["scan"]
    assert scan["items"] == out["activity_items"] == 30 and scan["list_end"] is True
    assert scan["collapsed_remaining"] == 0 and scan["unparsed"] == 0 and scan["named_items"] == 0
    assert scan["oldest_epoch"] == datetime(2026, 11, 20, 10, 3).timestamp()
    assert scan["newest_epoch"] == datetime(2026, 11, 23, 18, 3).timestamp()


def test_a_listing_cut_short_by_the_round_limit_is_not_a_finished_scan(monkeypatch):
    a = [_it("0", "Today", "18:03")]
    page = D._ScrollPage([a] * 50)          # the list keeps moving: the round limit ends the scan
    c = _scan_client(monkeypatch, page)
    got = asyncio.run(c.list_activity_items(page, "acct-1", max_rounds=3))
    assert len(got) == 1
    assert c.last_activity_stats["list_end"] is False and c.last_activity_stats["rounds"] == 3


def test_a_listing_that_stops_moving_is_a_finished_scan(monkeypatch):
    a = [_it("0", "Today", "18:03")]
    b = a + [_it("1", "Nov 20", "16:35")]
    page = D._ScrollPage([a, b])
    c = _scan_client(monkeypatch, page)
    asyncio.run(c.list_activity_items(page, "acct-1"))
    assert c.last_activity_stats["list_end"] is True and c.last_activity_stats["collapsed_remaining"] == 0


def test_a_group_that_stays_collapsed_is_counted(monkeypatch):
    head = {"key": "", "hkey": "0", "group": "Nov 25", "expanded": False, "lines": []}
    page = D._ScrollPage([[_it("0", "Today", "18:03"), head]])
    c = _scan_client(monkeypatch, page)

    async def no_expand(*_a, **_k):
        return False
    c._expand_collapsed_groups = no_expand
    asyncio.run(c.list_activity_items(page, "acct-1"))
    assert c.last_activity_stats["collapsed_remaining"] == 1


# ---- stale_check ----------------------------------------------------------------------------------------------------
SENT = 1_795_000_000.0
NOW = SENT + 70 * 3600.0


class StaleClient(FakeClient):
    """Chat-URL check finds nothing by default; discovery returns what the test says."""

    def __init__(self, *, chat="none", found=False, exc=None, scan=None, matched=None, scanned=0):
        super().__init__(result=None if chat == "none" else "zip")
        self.found, self.exc, self.scan, self.matched, self.scanned = found, exc, scan, matched or [], scanned
        self.discover_calls, self.discover_kwargs = [], []

    async def discover_result_zip(self, account_id, expected_result_zip, *, max_chats=40, **kw):
        self.discover_calls.append((account_id, Path(expected_result_zip).name, max_chats))
        self.discover_kwargs.append(kw)
        if self.exc:
            raise self.exc
        out = {"path": None, "chat_url": "", "candidates": len(self.matched), "scanned": self.scanned,
               "activity_items": 26, "matched": list(self.matched), "muse_failure": None,
               "inconclusive": dict(D.CLEAR_FLAGS), "scan": dict(self.scan or SCAN_OK)}
        if self.found:
            Path(expected_result_zip).write_bytes(b"PK\x05\x06" + b"\0" * 18)
            out.update(path=Path(expected_result_zip))
        return out


SCAN_OK = {"items": 26, "list_end": True, "rounds": 5, "collapsed_remaining": 0, "unparsed": 0,
           "oldest_epoch": SENT - 5 * 86400.0, "oldest_group": "Nov 20", "newest_epoch": NOW - 3600.0,
           "named_items": 0}
ERR_ITEM = {"names_batch": True, "badge": "Error", "status": "Failed to find b1 result files", "summary": "x" * 900,
            "failed_steps": [], "other_batches": ["abc"], "failure": "", "group": "Nov 27",
            "lines": ["Render 3 video shots", "Failed to find b1 result files", "1:15 am"], "opened": True,
            "ambiguous": False, "time_delta_s": 40.0}


def _ap6_job(tmp_path, *, lane_result=False, receipt=True, epoch=SENT):
    """A sent batch whose producer died before any lane_result.json was written (only the dispatch receipt exists)."""
    job = _gave_up_job(tmp_path, receipt=False)
    if not lane_result:
        (job / lp.LANE_RESULT_NAME).unlink()
    if receipt:
        write_dispatch_receipt(job / lp.BATCHES_DIR / "b1", {
            "account_id": "acct-1", "batch_zip": "b1.zip", "expected_result_zip": "b1_result.zip",
            "submitted_at": "2026-11-26T16:02:00Z", "submitted_epoch": epoch, "chat_url": CHAT})
    return job


def _check(job, client, **kw):
    return asyncio.run(LR.stale_check(job, client, now=NOW, **kw))


def _record(job):
    return json.loads((job / LR.STALE_RECORD_NAME).read_text(encoding="utf-8"))


def test_a_job_without_lane_result_gets_a_check_record_from_its_receipt_alone(tmp_path):
    job = _ap6_job(tmp_path)
    before = _tree(job)
    client = StaleClient(scanned=0)
    out = _check(job, client)
    assert out["status"] == "STALE_CHECKED", out
    assert client.discover_calls == [("acct-1", "b1_result.zip", 40)]
    kw = client.discover_kwargs[0]
    assert kw["batch_id"] == "b1" and kw["kind"] == "video" and kw["slot_count"] == 3 and kw["submitted_epoch"] == SENT
    after = _tree(job)
    assert set(after) - set(before) == {LR.STALE_RECORD_NAME}                       # nothing else written
    assert {k: v for k, v in after.items() if k != LR.STALE_RECORD_NAME} == before   # no lane_result.json invented
    rec = _record(job)
    assert rec["schema"] == 1 and rec["batch_id"] == "b1" and rec["account_id"] == "acct-1"
    assert rec["batch_ids_searched"] == ["b1"] and rec["result_zip"] == "b1_result.zip"
    assert rec["checked_epoch"] == NOW and rec["checked_at"].endswith("Z") and rec["send_epochs"] == [SENT]
    assert rec["lane_result_present"] is False and rec["chat_url_checked"] is True
    assert rec["scan"] == SCAN_OK and rec["inconclusive"] == D.CLEAR_FLAGS and rec["scanned"] == 0
    assert rec["activity_items"] == 26 and rec["muse_failure"] is None


def test_the_matched_tasks_are_kept_compact_with_the_lines_that_name_the_batch(tmp_path):
    job = _ap6_job(tmp_path)
    out = _check(job, StaleClient(matched=[ERR_ITEM], scanned=1))
    assert out["status"] == "STALE_CHECKED"
    m = _record(job)["matched"]
    assert len(m) == 1 and m[0]["names_batch"] is True and m[0]["badge"] == "Error" and m[0]["opened"] is True
    assert m[0]["ambiguous"] is False and m[0]["group"] == "Nov 27" and m[0]["status"].startswith("Failed to find")
    assert m[0]["lines"][-1] == "1:15 am" and m[0]["other_batches"] == ["abc"]
    assert "summary" not in m[0] and len(json.dumps(m[0])) < 700


def test_a_failed_sent_batch_with_its_lane_result_is_checked_the_same_way(tmp_path):
    job = _gave_up_job(tmp_path)         # FAILED / SUBMITTED_NO_RESULT with a receipt
    before = (job / lp.LANE_RESULT_NAME).read_bytes()
    out = _check(job, StaleClient())
    assert out["status"] == "STALE_CHECKED" and _record(job)["lane_result_present"] is True
    assert (job / lp.LANE_RESULT_NAME).read_bytes() == before


def test_every_send_epoch_the_muse_side_knows_goes_into_the_record(tmp_path):
    job = _ap6_job(tmp_path)
    lane = {"status": "FAILED", "reason": "SUBMITTED_NO_RESULT", "batch_id": "b1", "account_id": "acct-1",
            "unconfirmed_submissions": [{"submitted_epoch": SENT - 300.0}, {"submitted_epoch": "junk"}]}
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, lane)
    client = StaleClient()
    _check(job, client)
    assert _record(job)["send_epochs"] == [SENT - 300.0, SENT]
    assert client.discover_kwargs[0]["submitted_epoch"] == SENT - 300.0           # discovery starts at the earliest


def test_no_dispatch_receipt_is_not_applicable_and_writes_nothing(tmp_path):
    job = _ap6_job(tmp_path, receipt=False)
    before = _tree(job)
    client = StaleClient()
    out = _check(job, client)
    assert out["status"] == "NOT_APPLICABLE" and "receipt" in out["detail"] and client.discover_calls == []
    assert _tree(job) == before


@pytest.mark.parametrize("status,reason", [("COMPLETED", "ALL_SLOTS_RESULT"), ("FAILED", "NOT_SENT"),
                                           ("INCOMPLETE", "SLOTS_NOT_ALL_RESULT")])
def test_a_job_with_any_other_lane_result_is_not_applicable(tmp_path, status, reason):
    job = _ap6_job(tmp_path)
    lane = {"status": status, "reason": reason, "batch_id": "b1", "account_id": "acct-1"}
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, lane)
    client = StaleClient()
    out = _check(job, client)
    assert out["status"] == "NOT_APPLICABLE" and client.discover_calls == [] and not (job / LR.STALE_RECORD_NAME).exists()


def test_a_lane_result_for_another_account_is_a_mismatch(tmp_path):
    job = _gave_up_job(tmp_path, account="acct-2")   # the receipt names acct-2, the lane result acct-1
    out = _check(job, StaleClient())
    assert out["status"] == "ACCOUNT_MISMATCH" and not (job / LR.STALE_RECORD_NAME).exists()


def test_a_receipt_for_another_result_zip_is_a_mismatch(tmp_path):
    job = _ap6_job(tmp_path)
    write_dispatch_receipt(job / lp.BATCHES_DIR / "b1", {"account_id": "acct-1", "expected_result_zip": "other_result.zip",
                                                         "submitted_epoch": SENT})
    assert _check(job, StaleClient())["status"] == "ACCOUNT_MISMATCH"


def test_a_result_zip_on_disk_is_a_late_recovery_not_a_stale_close(tmp_path):
    job = _ap6_job(tmp_path)
    (job / lp.BATCHES_DIR / "b1" / "b1_result.zip").write_bytes(b"PK\x05\x06" + b"\0" * 18)
    (job / LR.STALE_RECORD_NAME).write_text("{}", encoding="utf-8")                   # an older record no longer stands
    client = StaleClient()
    out = _check(job, client)
    assert out["status"] == "FOUND_RESULT" and client.discover_calls == [] and not (job / LR.STALE_RECORD_NAME).exists()


def test_a_result_found_in_the_receipt_chat_is_reported_and_nothing_is_unpacked(tmp_path, monkeypatch):
    job = _ap6_job(tmp_path)
    monkeypatch.setattr(LR, "_unpack", lambda *a, **k: pytest.fail("a stale check never unpacks"))
    client = StaleClient(chat="zip")
    before_lane = (job / lp.LANE_RESULT_NAME).exists()
    out = _check(job, client)
    assert out["status"] == "FOUND_RESULT" and client.discover_calls == []
    assert (job / lp.LANE_RESULT_NAME).exists() == before_lane and not (job / LR.STALE_RECORD_NAME).exists()


def test_a_result_found_by_discovery_is_reported_and_leaves_no_record(tmp_path, monkeypatch):
    job = _ap6_job(tmp_path)
    monkeypatch.setattr(LR, "_unpack", lambda *a, **k: pytest.fail("a stale check never unpacks"))
    (job / LR.STALE_RECORD_NAME).write_text("{}", encoding="utf-8")
    out = _check(job, StaleClient(found=True))
    assert out["status"] == "FOUND_RESULT" and not (job / LR.STALE_RECORD_NAME).exists()


@pytest.mark.parametrize("exc,status", [(NeedsLoginException("no session"), "NEEDS_LOGIN"),
                                        (RuntimeError("page crashed"), "RECOVER_ERROR")])
def test_a_failed_check_writes_no_record_and_removes_an_older_one(tmp_path, exc, status):
    job = _ap6_job(tmp_path)
    (job / LR.STALE_RECORD_NAME).write_text("{}", encoding="utf-8")
    out = _check(job, StaleClient(exc=exc))
    assert out["status"] == status and not (job / LR.STALE_RECORD_NAME).exists()


def test_a_challenge_page_publishes_the_halt(tmp_path, monkeypatch):
    job = _ap6_job(tmp_path)
    seen = []
    monkeypatch.setattr(LR.send_halt, "record_block", lambda *a, **k: seen.append(a))
    out = _check(job, StaleClient(exc=BlockedException("captcha")))
    assert out["status"] == "BLOCKED" and len(seen) == 1 and not (job / LR.STALE_RECORD_NAME).exists()


def test_a_later_check_replaces_the_older_record_atomically(tmp_path):
    job = _ap6_job(tmp_path)
    _check(job, StaleClient())
    first = _record(job)
    asyncio.run(LR.stale_check(job, StaleClient(scan=dict(SCAN_OK, list_end=False)), now=NOW + 60))
    second = _record(job)
    assert second["checked_epoch"] == first["checked_epoch"] + 60 and second["scan"]["list_end"] is False
    assert not list(job.glob("*.tmp"))


def test_a_discovery_without_the_scan_report_records_none(tmp_path):
    job = _ap6_job(tmp_path)

    class NoScan(StaleClient):
        async def discover_result_zip(self, *a, **k):
            out = await super().discover_result_zip(*a, **k)
            out.pop("scan")
            return out
    assert _check(job, NoScan())["status"] == "STALE_CHECKED"
    assert _record(job)["scan"] is None
