"""Late-result discovery (L47, redesigned L49 after the 2026-11-23 live probe): a sent batch with no receipt and no chat
URL. ``late_result.recover_job(discover=True)`` asks the client to look in the Muse main chat and the Activity tasks; the
client stays read-only. The client tests run on a tiny DOM built from sanitized fixtures of the live page
(tests/fixtures/muse_*.html). Fakes only: no browser, no network, no send."""
from __future__ import annotations

import asyncio
import contextlib
import json
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from muse_studio.core import headless_muse_client as H
from muse_studio.core import lane_producer as lp
from muse_studio.core import late_result as LR
from muse_studio.core.headless_muse_client import BlockedException, NeedsLoginException
from muse_studio.tests import muse_dom_fake as F
from muse_studio.tests.test_late_result_recovery import (CHAT, MUSE, FakeClient, _gave_up_job, _run,  # noqa: F401
                                                         no_unpack)
from muse_studio.tests.test_lane_reclassify import _tree

FAILURE = {"reason": "handoff_not_in_user_files", "items": 1}
CLEAR_FLAGS = {"ambiguous": False, "unread": False, "unopened_named": False, "named_unresolved": False,
               "unfinished": False}


# the first read after the listing settled (the Activity load wait): the one that finds an item again before its click
REOPEN_READ = H.ACTIVITY_SETTLE_READS + 1


class DiscoverClient(FakeClient):
    def __init__(self, *, found=CHAT, exc=None, candidates=3, scanned=3, failure=None, inconclusive=None,
                 result="zip"):
        super().__init__(result=result)   # ``result`` = what the chat-URL check finds (None: no result card there)
        self.found, self.exc, self.candidates, self.scanned, self.failure = found, exc, candidates, scanned, failure
        # a full scan reports every flag; ``inconclusive={"unfinished": True}`` overrides single ones, ``False`` = no key
        self.inconclusive = (None if inconclusive is False else {**CLEAR_FLAGS, **(inconclusive or {})})
        self.discover_calls, self.discover_kwargs = [], []

    async def discover_result_zip(self, account_id, expected_result_zip, *, max_chats=40, **kw):
        self.discover_calls.append((account_id, Path(expected_result_zip).name, max_chats))
        self.discover_kwargs.append(kw)
        if self.exc:
            raise self.exc
        out = {"path": None, "chat_url": "", "candidates": self.candidates, "scanned": self.scanned,
               "activity_items": 30, "matched": [{"names_batch": bool(self.failure), "failure": "x"}],
               "muse_failure": self.failure}
        if self.inconclusive is not None:
            out["inconclusive"] = dict(self.inconclusive)
        if self.found:
            with zipfile.ZipFile(expected_result_zip, "w") as z:
                z.writestr("readme.txt", "result")
            out.update(path=Path(expected_result_zip), chat_url=self.found)
        return out


# ---- recover_job ----------------------------------------------------------------------------------------------------
def test_without_discover_a_missing_chat_url_is_still_no_chat_url(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    client = DiscoverClient()
    out = _run(job, client)
    assert out["status"] == "NO_CHAT_URL" and client.discover_calls == [] and client.calls == []
    assert "--discover" in out["detail"]


def test_discover_finds_the_chat_and_recovers(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    client = DiscoverClient()
    out = _run(job, client, discover=True, max_chats=7)
    assert out["status"] == "RECOVERED", out
    assert client.discover_calls == [("acct-1", "b1_result.zip", 7)] and client.calls == []
    late = out["late_result"]
    assert late["chat_url"] == CHAT and late["chat_url_source"] == "discovered"


def test_discover_passes_the_batch_identity_and_the_earliest_submit_time(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    res = json.loads((job / lp.LANE_RESULT_NAME).read_text(encoding="utf-8"))
    res["unconfirmed_submissions"] = [{"submitted_epoch": 1795431800.0}, {"submitted_epoch": 1795431728.35},
                                      {"submitted_epoch": "x"}, {"submitted_epoch": True}, {"submitted_epoch": -1},
                                      "junk"]
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    client = DiscoverClient(found=None)
    _run(job, client, discover=True)
    kw = client.discover_kwargs[0]
    assert kw["batch_id"] == "b1" and kw["kind"] == "video" and kw["slot_count"] >= 1
    assert kw["submitted_epoch"] == 1795431728.35


def test_discover_without_a_submit_time_passes_none(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    client = DiscoverClient(found=None)
    _run(job, client, discover=True)
    assert client.discover_kwargs[0]["submitted_epoch"] is None


def test_discover_with_no_result_writes_only_the_check_record_and_keeps_the_lease_held(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, candidates=12, scanned=12), discover=True)
    assert out["status"] == "NO_RESULT" and (out["candidates"], out["scanned"]) == (12, 12), out
    assert out["activity_items"] == 30 and "Activity" in out["detail"]
    after = _tree(job)
    assert set(after) - set(before) == {"no_result_check.json"}
    assert {k: v for k, v in after.items() if k != "no_result_check.json"} == before   # lane_result.json untouched
    rec = json.loads(after["no_result_check.json"])
    assert rec["chat_url_source"] == "discovery" and rec["scanned"] == 12 and rec["activity_items"] == 30
    assert rec["schema"] == 2 and rec["conclusive"] is True and rec["inconclusive"] == CLEAR_FLAGS


@pytest.mark.parametrize("flags", [{"unfinished": True}, {"named_unresolved": True}, {"ambiguous": True},
                                   {"unread": True}, {"unopened_named": True}])
def test_an_inconclusive_discovery_writes_no_record(tmp_path, no_unpack, flags):
    """D29c review (MED-1): a scan that left an Activity task unfinished / unread / unresolved is not proof."""
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, inconclusive=flags), discover=True)
    assert out["status"] == "NO_RESULT" and out["no_result_record"] == "", out
    assert "inconclusive" in out["detail"] and next(iter(flags)) in out["detail"]
    assert _tree(job) == before


def test_a_scan_that_read_nothing_writes_no_record(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, candidates=0, scanned=0), discover=True)
    assert out["status"] == "NO_RESULT" and out["no_result_record"] == "" and "nothing scanned" in out["detail"], out
    assert _tree(job) == before


def test_a_discovery_without_the_inconclusive_report_writes_no_record(tmp_path, no_unpack):
    """An early-return discovery has no ``inconclusive`` key: it is not a full scan."""
    job = _gave_up_job(tmp_path, receipt=False)
    out = _run(job, DiscoverClient(found=None, inconclusive=False), discover=True)
    assert out["status"] == "NO_RESULT" and out["no_result_record"] == ""
    assert "no_result_check.json" not in _tree(job)


def test_a_later_inconclusive_check_removes_the_older_conclusive_record(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    assert _run(job, DiscoverClient(found=None), discover=True)["no_result_record"] == "no_result_check.json"
    assert "no_result_check.json" in _tree(job)
    out = _run(job, DiscoverClient(found=None, inconclusive={"unfinished": True}), discover=True)
    assert out["no_result_record"] == "" and "no_result_check.json" not in _tree(job)


def test_a_later_chat_url_check_removes_the_older_conclusive_record(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    assert _run(job, DiscoverClient(found=None), discover=True)["no_result_record"] == "no_result_check.json"
    out = _run(job, FakeClient(result=None), chat_url_override=CHAT)
    assert out["status"] == "NO_RESULT" and "no_result_check.json" not in _tree(job)


def test_a_failed_muse_task_is_its_own_outcome_and_records_the_proof_only(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, candidates=1, scanned=1, failure=FAILURE), discover=True)
    assert out["status"] == "MUSE_TASK_FAILED", out
    assert out["evidence"] == FAILURE and out["matched"] and out["chat_url_source"] == "discovery"
    assert "handoff_not_in_user_files" in out["detail"] and "lease stays held" in out["detail"]
    after = _tree(job)
    assert set(after) - set(before) == {"no_result_check.json"} and out["no_result_record"] == "no_result_check.json"
    assert {k: v for k, v in after.items() if k != "no_result_check.json"} == before   # lane_result.json untouched
    rec = json.loads(after["no_result_check.json"])
    # the record keeps the NO_RESULT shape the AFP gate reads, plus the failure evidence
    assert rec["status"] == "NO_RESULT" and rec["chat_url_source"] == "discovery" and rec["conclusive"] is True
    assert rec["inconclusive"] == CLEAR_FLAGS and rec["scanned"] == 1
    assert rec["outcome"] == "MUSE_TASK_FAILED" and rec["muse_failure"] == FAILURE


@pytest.mark.parametrize("flags", [{"ambiguous": True}, {"unfinished": True}, {"unread": True}])
def test_a_failed_muse_task_from_an_inconclusive_scan_writes_nothing(tmp_path, no_unpack, flags):
    """Defence in depth: the client only reports a failure from a clean scan; if a flag is set anyway, no record."""
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, candidates=1, scanned=1, failure=FAILURE, inconclusive=flags),
               discover=True)
    assert out["status"] == "MUSE_TASK_FAILED" and out["no_result_record"] == "", out
    assert _tree(job) == before


def test_a_failed_muse_task_from_a_scan_that_read_nothing_writes_nothing(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, candidates=1, scanned=0, failure=FAILURE), discover=True)
    assert out["no_result_record"] == "" and _tree(job) == before


def test_an_unclean_failed_muse_task_check_removes_the_older_conclusive_record(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    assert _run(job, DiscoverClient(found=None), discover=True)["no_result_record"] == "no_result_check.json"
    out = _run(job, DiscoverClient(found=None, failure=FAILURE, inconclusive={"ambiguous": True}), discover=True)
    assert out["no_result_record"] == "" and "no_result_check.json" not in _tree(job)


def test_discover_is_not_used_when_a_chat_url_finds_the_result(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)   # the receipt carries a chat URL
    client = DiscoverClient()
    out = _run(job, client, discover=True)
    assert out["status"] == "RECOVERED" and client.discover_calls == [] and len(client.calls) == 1
    assert out["late_result"]["chat_url_source"] == "dispatch_receipt"


def test_discover_is_not_used_without_the_flag_when_a_chat_url_is_known(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)
    client = DiscoverClient(result=None)
    out = _run(job, client)
    assert out["status"] == "NO_RESULT" and client.discover_calls == [] and len(client.calls) == 1
    assert out["no_result_record"] == "" and "use --discover" in out["detail"]


def test_receipt_chat_url_with_discover_and_a_conclusive_scan_writes_the_record(tmp_path, no_unpack):
    """D29c gap on the real job 7b6707c5fb12: every dispatched job has a receipt chat URL, and --discover used to be
    ignored then. The chat is checked first; when it holds nothing, the Activity tasks are searched too."""
    job = _gave_up_job(tmp_path)
    client = DiscoverClient(found=None, result=None)
    out = _run(job, client, discover=True)
    assert out["status"] == "NO_RESULT" and out["chat_url_source"] == "discovery", out
    assert len(client.calls) == 1 and len(client.discover_calls) == 1
    assert out["no_result_record"] == "no_result_check.json"
    rec = json.loads(_tree(job)["no_result_check.json"])
    assert rec["schema"] == 2 and rec["conclusive"] is True and rec["inconclusive"] == CLEAR_FLAGS


def test_receipt_chat_url_with_discover_and_an_inconclusive_scan_writes_no_record(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)
    before = _tree(job)
    client = DiscoverClient(found=None, result=None, inconclusive={"unfinished": True})
    out = _run(job, client, discover=True)
    assert out["status"] == "NO_RESULT" and out["no_result_record"] == "" and "unfinished" in out["detail"], out
    assert len(client.calls) == 1 and len(client.discover_calls) == 1
    assert _tree(job) == before


def test_receipt_chat_url_with_discover_recovers_a_zip_found_only_in_the_activity_tasks(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)
    client = DiscoverClient(result=None)   # the receipt chat is empty, the Activity scan finds the card
    out = _run(job, client, discover=True)
    assert out["status"] == "RECOVERED", out
    assert len(client.calls) == 1 and len(client.discover_calls) == 1
    assert out["late_result"]["chat_url_source"] == "discovered"


def test_receipt_chat_url_with_discover_records_a_proven_failed_muse_task(tmp_path, no_unpack):
    """The real job 7b6707c5fb12: receipt chat URL, Muse task badge Error -> MUSE_TASK_FAILED, and the record exists."""
    job = _gave_up_job(tmp_path)
    out = _run(job, DiscoverClient(found=None, result=None, failure=FAILURE), discover=True)
    assert out["status"] == "MUSE_TASK_FAILED" and out["no_result_record"] == "no_result_check.json", out
    rec = json.loads(_tree(job)["no_result_check.json"])
    assert rec["status"] == "NO_RESULT" and rec["outcome"] == "MUSE_TASK_FAILED" and rec["conclusive"] is True


def test_discover_is_not_used_when_the_zip_is_already_on_disk(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    batch = next((job / "BATCHES_V2").iterdir())
    with zipfile.ZipFile(batch / "b1_result.zip", "w") as z:
        z.writestr("readme.txt", "result")
    client = DiscoverClient()
    out = _run(job, client, discover=True)
    assert out["status"] == "RECOVERED" and client.discover_calls == [] and client.calls == []
    assert out["late_result"]["chat_url_source"] == "existing_file"


def test_discover_block_publishes_the_halt(tmp_path, no_unpack, monkeypatch):
    job = _gave_up_job(tmp_path, receipt=False)
    seen = []
    monkeypatch.setattr(LR.send_halt, "record_block", lambda *a, **k: seen.append((a, k)))
    before = _tree(job)
    out = _run(job, DiscoverClient(exc=BlockedException("captcha")), discover=True)
    assert out["status"] == "BLOCKED" and len(seen) == 1 and seen[0][1]["simulate"] is False
    assert _tree(job) == before


def test_an_unexpected_discovery_error_is_recover_error_and_writes_nothing(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(exc=TimeoutError("navigation timeout 30000ms")), discover=True)
    assert out["status"] == "RECOVER_ERROR" and out["detail"].startswith("TimeoutError: navigation timeout"), out
    assert "lease stays held" in out["detail"]
    assert _tree(job) == before


def test_discover_needs_login_is_reported(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    out = _run(job, DiscoverClient(exc=NeedsLoginException("login needed")), discover=True)
    assert out["status"] == "NEEDS_LOGIN"


# ---- pure helpers: Activity time, ranking, dialog evidence ----------------------------------------------------------
NOW = datetime(2026, 11, 23, 19, 0)


def test_activity_item_time_reads_the_date_groups_and_clock_formats():
    t = H.activity_item_time
    assert t("Today", "18:03", NOW) == datetime(2026, 11, 23, 18, 3)
    assert t("Yesterday", "23:59", NOW) == datetime(2026, 11, 22, 23, 59)
    assert t("Nov 20", "16:35", NOW) == datetime(2026, 11, 20, 16, 35)
    assert t("20 Nov", "6:03 PM", NOW) == datetime(2026, 11, 20, 18, 3)
    assert t("24 thg 11", "12:05 am", NOW) == datetime(2025, 11, 24, 0, 5)       # a future date is last year's
    assert t("Dec 30", "10:00", datetime(2027, 1, 2, 9, 0)) == datetime(2026, 12, 30, 10, 0)
    for bad in (("Today", "25:00"), ("Today", "13:00 pm"), ("Someday", "10:00"), ("Feb 30", "10:00"),
                ("Today", "Searched files")):
        assert t(bad[0], bad[1], NOW) is None, bad


def test_activity_item_time_honours_an_explicit_year():
    t = H.activity_item_time
    assert t("Nov 20, 2025", "16:35", NOW) == datetime(2025, 11, 20, 16, 35)
    assert t("20 Nov 2025", "16:35", NOW) == datetime(2025, 11, 20, 16, 35)
    assert t("24 thg 11, 2025", "12:05 am", NOW) == datetime(2025, 11, 24, 0, 5)


def _items(name):
    return F.activity_items(F.load(name))


def test_ranking_keeps_the_task_started_right_after_the_submit():
    sub = datetime(2026, 11, 23, 18, 2, 8).timestamp()
    got = H.rank_activity_items(_items("muse_activity_panel.html"), batch_id="9428125c72e4", kind="video",
                                slot_count=6, submitted_epoch=sub, now_local=NOW, limit=40)
    assert [(g["group"], g["lines"][0], g["lines"][-1]) for g in got] == [("Today", "Render 6 video shots", "18:03")]
    assert got[0]["time_delta_s"] == 52.0


def test_ranking_puts_a_fitting_title_before_a_closer_time_and_respects_the_limit():
    sub = datetime(2026, 11, 23, 17, 0, 30).timestamp()
    items = _items("muse_activity_panel_kf.html")
    got = H.rank_activity_items(items, batch_id="d150f9635380", kind="stills", slot_count=3, submitted_epoch=sub,
                                now_local=NOW, limit=40)
    assert [g["lines"][-1] for g in got] == ["17:01", "17:08", "17:24"]   # 16:45 and older started before the send
    assert len(H.rank_activity_items(items, batch_id="d150f9635380", kind="stills", slot_count=3,
                                     submitted_epoch=sub, now_local=NOW, limit=2)) == 2


def test_ranking_puts_an_item_naming_the_batch_first_even_outside_the_window():
    sub = datetime(2026, 11, 23, 17, 0, 30).timestamp()
    items = _items("muse_activity_panel_kf.html")
    got = H.rank_activity_items(items, batch_id="fb5a8245f4e7", kind="stills", slot_count=3, submitted_epoch=sub,
                                now_local=NOW, limit=40)
    assert got[0]["lines"][0] == "Generate 4 keyframes for batch fb5a8245f4e7"
    # A prefix of a batch id inside a longer id is not a name match: page order stays.
    got = H.rank_activity_items(items, batch_id="fb5a82", kind="stills", slot_count=None, submitted_epoch=None,
                                now_local=NOW, limit=40)
    assert got[0]["lines"][-1] == "17:24"


def test_ranking_without_a_submit_time_keeps_fitting_titles_in_page_order():
    items = _items("muse_activity_panel_nofiles.html")
    got = H.rank_activity_items(items, batch_id="4c05690f085d", kind="video", slot_count=6, submitted_epoch=None,
                                now_local=NOW, limit=40)
    assert got and all("keyframe" not in g["lines"][0].lower() for g in got)
    assert got[0]["lines"] == ["Render 6 video shots", "Searched workspace for S01–S06 files", "17:22"]


def test_title_fits_checks_kind_and_shot_count():
    assert H._title_fits("Render 6 video shots", "video", 6)
    assert not H._title_fits("Render 6 video shots", "video", 4)
    assert not H._title_fits("Generate 3 keyframes", "video", 3)
    assert H._title_fits("Generate two keyframes", "stills", 2)
    assert H._title_fits("Generate keyframes from handoff", "stills", 3)


def _dialog(name):
    return F.task_dialog(F.load(name))


def test_dialog_evidence_of_the_missing_handoff_is_a_muse_failure():
    ev = H.task_dialog_evidence(_dialog("muse_task_dialog_error.html"), "9428125c72e4")
    assert ev["names_batch"] and ev["badge"] == "Error" and ev["failure"] == "handoff_not_in_user_files"
    assert ev["failed_steps"] == ["Verified 9428125c72e4_handoff.zip receipt"]
    assert not H.task_dialog_evidence(_dialog("muse_task_dialog_error.html"), "9428125c72")["names_batch"]


def test_dialog_evidence_of_a_complete_task_that_rendered_nothing_is_a_muse_failure():
    ev = H.task_dialog_evidence(_dialog("muse_task_dialog_complete_nofiles.html"), "4c05690f085d")
    assert ev["names_batch"] and ev["badge"] == "Complete" and ev["failure"], ev
    assert ev["summary"]


def test_dialog_evidence_of_a_finished_keyframe_task_is_not_a_failure():
    ev = H.task_dialog_evidence(_dialog("muse_task_dialog_complete_kf.html"), "d150f9635380")
    assert ev["names_batch"] and ev["badge"] == "Complete" and ev["failure"] == "", ev
    assert H.task_dialog_evidence(None, "b1") == {"names_batch": False, "badge": "", "title": "", "status": "",
                                                  "summary": "", "failed_steps": [], "other_batches": [],
                                                  "failure": ""}


def test_dialog_evidence_needs_a_finished_task_and_reads_only_its_status_and_summary():
    quoted = 'Ran `ls user/files/b1_handoff.zip || echo "NOT FOUND in user/files"`'
    ok = {"badge": "Complete", "title": "Render 6 video shots", "status": "Rendered 6 shots and packaged the result",
          "failed_steps": ["Checked b1_handoff.zip receipt"],
          "text": "Render 6 video shots\n" + quoted + "\nSummary\nAll 6 shots of b1 rendered."}
    ev = H.task_dialog_evidence(ok, "b1")
    assert ev["names_batch"] and ev["failure"] == "", ev      # quoted command + a superseded failed step: no failure
    for badge in ("Running", "Queued", ""):                    # an unfinished / unknown task never proves a failure
        d = dict(ok, badge=badge, status="Render receipt not found in user files")
        assert H.task_dialog_evidence(d, "b1")["failure"] == "", badge
    err = dict(ok, badge="Error", text="Render 6 video shots\n" + quoted + "\nSummary\nThe task stopped.")
    assert H.task_dialog_evidence(dict(err, status="Stopped"), "b1")["failure"] == "task_error"
    assert H.task_dialog_evidence(dict(err, status="Render receipt not found in user files"),
                                  "b1")["failure"] == "handoff_not_in_user_files"
    bad = dict(ok, status="Couldn't render any shot", text="b1\nSummary\nNo video was produced.")
    assert H.task_dialog_evidence(bad, "b1")["failure"] == "nothing_rendered"
    # a finished task whose summary also claims success is contradictory: inconclusive, never a failure
    assert H.task_dialog_evidence(dict(ok, status="Couldn't render any shot"), "b1")["failure"] == ""
    assert H.task_dialog_evidence(dict(ok, badge="Error", status="Final cleanup failed"), "b1")["failure"] == ""


def test_dialog_evidence_naming_another_batch_is_not_attributable():
    d = {"badge": "Complete", "title": "Render 6 video shots", "status": "Render receipt not found in user files",
         "failed_steps": [], "text": "Read memory for 9428125c72e4\nChecked dd79a0dd7dc1_handoff.zip\n"
                                     "Summary\nThe handoff was not found in user files."}
    ev = H.task_dialog_evidence(d, "9428125c72e4")
    assert ev["names_batch"] and ev["other_batches"] == ["dd79a0dd7dc1"] and ev["failure"] == "", ev
    for other in ("Ran ls user/files/b2_handoff.zip", "Listed abcdef012345 files"):
        ev = H.task_dialog_evidence(dict(d, text="b1\n" + other + "\nSummary\nNothing was found."), "b1")
        assert ev["other_batches"] and ev["failure"] == "", ev
    ev = H.task_dialog_evidence(dict(d, text="Checked b1_handoff.zip\nSummary\nNothing was found."), "b1")
    assert ev["other_batches"] == [] and ev["failure"] == "handoff_not_in_user_files", ev


def test_dialog_evidence_of_a_complete_task_that_retried_successfully_is_not_a_failure():
    d = {"badge": "Complete", "title": "Render 6 video shots", "status": "Rendered and packaged all 6 shots",
         "failed_steps": [], "text": "b1\nSummary\nThe first attempt could not render S06; I retried successfully and "
                                     "packaged all six shots."}
    assert H.task_dialog_evidence(d, "b1")["failure"] == ""
    # the success sits in a later paragraph of the summary
    d2 = dict(d, status="Completed", text="b1\nSummary\nThe first attempt could not render S06.\n"
                                          "I retried successfully and packaged b1_result.zip.")
    assert H.task_dialog_evidence(d2, "b1")["failure"] == ""
    # a summary cut off by the dialog text cap is inconclusive
    d3 = dict(d, status="Completed", text="b1\nSummary\nI could not render any shot.\n" + "x" * H._TASK_DIALOG_TEXT_CAP)
    assert H.task_dialog_evidence(d3, "b1")["failure"] == ""
    d4 = dict(d3, text="b1\nSummary\nI could not render any shot.\nNo video was produced.")
    assert H.task_dialog_evidence(d4, "b1")["failure"] == "nothing_rendered"
    # a status cut at the dialog's status cap is inconclusive
    d5 = dict(d4, status="Could not render any shot. " + "x" * H._TASK_STATUS_CAP)
    assert H.task_dialog_evidence(d5, "b1")["failure"] == ""
    # one shot that could not render, the rest generated and on their way: not a whole-batch failure
    d6 = dict(d, status="Completed", text="b1\nSummary\nI could not render S06. Generated five videos; "
                                          "ZIP delivery is in progress.")
    assert H.task_dialog_evidence(d6, "b1")["failure"] == ""
    d7 = dict(d, status="Completed", text="b1\nSummary\nI couldn't render them yet.")
    assert H.task_dialog_evidence(d7, "b1")["failure"] == "nothing_rendered"
    # some shots rendered, then "could not render any more": a partial result, never a failure of the batch
    for summ in ("Rendered S01 through S05; could not render any more shots.",
                 "Could not render any further shots.", "Produced 4 videos. Nothing was rendered for S05-S06."):
        d8 = dict(d, status="Completed", text="b1\nSummary\n" + summ)
        assert H.task_dialog_evidence(d8, "b1")["failure"] == "", summ


# ---- the client: discovery on the fixture DOM -----------------------------------------------------------------------
class _Kb:
    def __init__(self, page):
        self.page = page

    async def press(self, key):
        self.page.keys.append(key)
        self.page.dialog = None


class _Loc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    async def count(self):
        return int(self.page.dialog is not None) if "Close" in self.sel else 1

    async def click(self, timeout=0):
        self.page.on_click(self.sel)


class FakePage:
    """The live Muse page as the fixtures show it. Only the calls a read-only discovery may make exist; anything else
    (fill, type, an unknown script or selector) fails the test."""

    def __init__(self, panel, dialogs=None, *, cards=(), cards_on_open=None, panel_open=True, scroll_up_reveals=None,
                 collapsed=(), on_items=None):
        self.panel = F.load(panel)
        for h in self._headers():
            if h.inner_text().strip() in collapsed:
                h.attrs["aria-expanded"] = "false"
        self.on_items, self.enumerations, self.expanded = on_items, 0, []
        self.dialogs = dict(dialogs or {})               # (group, time) -> dialog fixture
        self.cards = set(cards)                          # result zips visible in the main chat
        self.cards_on_open = dict(cards_on_open or {})   # (group, time) -> zip that renders once the task is opened
        self.panel_open, self.scroll_up_reveals = panel_open, scroll_up_reveals
        self.dialog = None
        self.url, self.visited, self.clicks, self.closes, self.keys, self.scripts = MUSE, [], [], 0, [], []
        self.utc_offset = 420
        self.keyboard = _Kb(self)

    async def goto(self, url, **_k):
        self.visited.append(url)
        self.url = url

    async def evaluate(self, script, *a):
        self.scripts.append(script)
        if script == H.ACTIVITY_ITEMS_JS:
            if not self.panel_open:
                return []
            self.enumerations += 1
            if self.on_items:
                self.on_items(self)
            return F.activity_items(self.panel)
        if script == H.ACTIVITY_SCROLL_JS:
            return False
        if script == getattr(H, "PAGE_UTC_OFFSET_JS", None):
            if self.utc_offset is None:
                raise RuntimeError("execution context was destroyed")
            return self.utc_offset
        if script == H.TASK_DIALOG_JS:
            return F.task_dialog(self.dialog) if self.dialog is not None else None
        if script == H.CHAT_SCROLL_UP_JS:
            if self.scroll_up_reveals:
                self.cards.add(self.scroll_up_reveals)
                self.scroll_up_reveals = None
                return 1
            return 0
        raise AssertionError("unexpected script")

    def locator(self, sel):
        assert sel in ('button[aria-label="Activity"]:visible', '[role="dialog"] button[aria-label="Close"]') or \
            sel.startswith(("[data-afp-activity=", "[data-afp-group=")), sel
        return _Loc(self, sel)

    def _headers(self):
        return [x for x in self.panel.walk() if x.tag == "button" and "aria-expanded" in x.attrs
                and x.parent is not None and x.parent.tag == "h3"]

    def item_node(self, time_txt):
        return next(x for x in self.panel.walk() if x.tag == "button" and x.inner_text().split("\n")[-1] == time_txt)

    def set_line(self, time_txt, old, new):
        """Change one text line of the item at `time_txt` (a running task's status moves on)."""
        node = self.item_node(time_txt)
        for n in [node] + list(node.walk()):
            n.kids = [new if isinstance(k, str) and k.strip() == old else k for k in n.kids]

    def on_click(self, sel):
        if sel.startswith('button[aria-label="Activity"]'):
            self.panel_open = True
            return
        if "Close" in sel:
            self.closes += 1
            self.dialog = None
            return
        if sel.startswith("[data-afp-group="):
            h = next(x for x in self._headers() if x.attrs.get("data-afp-group") == sel.split('"')[1])
            h.attrs["aria-expanded"] = "true"
            self.expanded.append(h.inner_text().strip())
            return
        key = sel.split('"')[1]
        node = next(x for x in self.panel.walk() if x.attrs.get("data-afp-activity") == key)
        lines = [s for s in node.inner_text().split("\n") if s.strip()]
        group = next(it["group"] for it in F.activity_items(self.panel) if it["lines"] == lines[:4])
        where = (group, lines[-1])
        self.clicks.append(where)
        self.dialog = F.load(self.dialogs[where]) if where in self.dialogs else None
        if where in self.cards_on_open:
            self.cards.add(self.cards_on_open[where])


def _client():
    c = object.__new__(H.HeadlessMuseClient)
    c.muse_url = MUSE
    return c


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def fast(*_a, **_k):
        return None
    monkeypatch.setattr(H.asyncio, "sleep", fast)
    monkeypatch.setattr(H, "raise_if_halted", lambda *a, **k: None)


def _scan_client(monkeypatch, page, *, block_when=None, ready=True):
    c = _client()

    @contextlib.asynccontextmanager
    async def session(account_id, check=None):
        yield page
    c._readonly_session = session

    async def check_errors(pg, account_id=None, batch_id=None):
        if block_when and block_when(pg):
            raise BlockedException("captcha")

    async def is_ready(pg, **_k):
        return ready

    async def find_card(pg, name, exact=False):
        assert exact is True              # discovery never takes a substring match
        return ("card", name) if name in pg.cards else None

    async def download(self_, pg, card, dest, name, account_id=None, honour_halt=False, exact_name=False):
        assert card == ("card", name) and honour_halt is True    # discovery's download honours the halt
        assert exact_name is True                                 # and re-checks the card's exact name

        with zipfile.ZipFile(dest, "w") as z:
            z.writestr("readme.txt", "result")
        return Path(dest)
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors",
                        classmethod(lambda cls, *a, **k: check_errors(*a, **k)))
    monkeypatch.setattr(H.HeadlessMuseClient, "_is_chat_ready", staticmethod(is_ready))
    monkeypatch.setattr(H.HeadlessMuseClient, "_find_attachment_card", staticmethod(find_card))
    monkeypatch.setattr(H.HeadlessMuseClient, "_download_from_card", download)
    return c


SUB_9428 = datetime(2026, 11, 23, 18, 2, 8).timestamp()
SUB_4C05 = datetime(2026, 11, 23, 17, 21, 30).timestamp()
SUB_D150 = datetime(2026, 11, 23, 17, 0, 30).timestamp()
T_NOW = NOW.timestamp()


def _discover(c, dest, **kw):
    return asyncio.run(c.discover_result_zip("acct-1", dest, now=T_NOW, **kw))


def test_the_missing_handoff_task_is_reported_as_a_muse_failure(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert out["path"] is None and out["chat_url"] == "" and out["activity_items"] == 30
    assert (out["candidates"], out["scanned"]) == (1, 1) and page.clicks == [("Today", "18:03")] and page.closes == 1
    assert out["muse_failure"] == {"reason": "handoff_not_in_user_files", "items": 1}
    ev = out["matched"][0]
    assert ev["names_batch"] and ev["opened"] and ev["badge"] == "Error" and ev["time_delta_s"] == 52.0
    assert not (tmp_path / "9428125c72e4_result.zip").exists()
    assert page.visited == [MUSE]


def test_a_complete_task_that_rendered_nothing_is_a_muse_failure(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_nofiles.html", {("Today", "17:22"): "muse_task_dialog_complete_nofiles.html"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "4c05690f085d_result.zip", slot_count=6, submitted_epoch=SUB_4C05)
    assert out["path"] is None and out["scanned"] == 1 and out["muse_failure"], out
    assert out["matched"][0]["names_batch"] and out["matched"][0]["badge"] == "Complete"


def test_no_muse_failure_when_no_opened_task_names_the_batch(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "aaaaaaaaaaaa_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert out["scanned"] == 1 and out["muse_failure"] is None and not out["matched"][0]["names_batch"]


def test_a_card_already_in_the_main_chat_is_downloaded_without_opening_the_panel(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_kf.html", cards={"d150f9635380_kf_result.zip"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "d150f9635380_kf_result.zip", slot_count=3, submitted_epoch=SUB_D150)
    assert zipfile.is_zipfile(out["path"]) and out["chat_url"] == "" and out["scanned"] == 0
    assert H.ACTIVITY_ITEMS_JS not in page.scripts and page.clicks == []


def test_an_older_card_found_by_scrolling_the_chat_up_is_downloaded(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_kf.html", scroll_up_reveals="d150f9635380_kf_result.zip")
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "d150f9635380_kf_result.zip", slot_count=3, submitted_epoch=SUB_D150)
    assert zipfile.is_zipfile(out["path"]) and page.clicks == []


def test_a_card_that_renders_after_opening_a_task_stops_the_scan_there(tmp_path, monkeypatch):
    dialogs = {("Today", t): "muse_task_dialog_complete_kf.html" for t in ("17:01", "17:08", "17:24")}
    page = FakePage("muse_activity_panel_kf.html", dialogs,
                    cards_on_open={("Today", "17:08"): "d150f9635380_kf_result.zip"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "d150f9635380_kf_result.zip", slot_count=3, submitted_epoch=SUB_D150)
    assert zipfile.is_zipfile(out["path"]) and out["scanned"] == 2 and out["candidates"] == 3
    assert page.clicks == [("Today", "17:01"), ("Today", "17:08")]   # 17:24 was never opened
    assert out["muse_failure"] is None


def test_another_batchs_card_is_never_taken(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_kf.html", cards={"0a720b6ff9bf_kf_result.zip"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "d150f9635380_kf_result.zip", slot_count=3, submitted_epoch=SUB_D150)
    assert out["path"] is None and out["scanned"] == 3 and out["muse_failure"] is None
    assert not (tmp_path / "d150f9635380_kf_result.zip").exists()


def test_the_panel_is_opened_when_it_is_closed(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"}, panel_open=False)
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert page.panel_open and out["activity_items"] == 30 and out["scanned"] == 1


def test_max_chats_caps_the_tasks_opened(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_kf.html")
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "d150f9635380_kf_result.zip", max_chats=1, slot_count=3, submitted_epoch=SUB_D150)
    assert out["candidates"] == 1 and out["scanned"] == 1 and len(page.clicks) == 1
    assert out["matched"][0]["opened"] is False     # no dialog showed: recorded, not a failure


def test_a_challenge_stops_the_scan_at_once(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_kf.html")
    c = _scan_client(monkeypatch, page, block_when=lambda pg: bool(pg.clicks))
    with pytest.raises(BlockedException):
        _discover(c, tmp_path / "d150f9635380_kf_result.zip", slot_count=3, submitted_epoch=SUB_D150)
    assert len(page.clicks) == 1                    # the second task was never opened


def test_a_halt_published_during_the_pause_stops_the_next_click(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel_kf.html")
    c = _scan_client(monkeypatch, page)
    state = {"halted": False}

    async def sleep(seconds, *_a, **_k):
        if seconds == 7.7:                # the pause between two tasks: another lane trips the halt meanwhile
            state["halted"] = True

    def halted(*_a, **_k):
        if state["halted"]:
            raise BlockedException("machine-wide halt")
    monkeypatch.setattr(H.asyncio, "sleep", sleep)
    monkeypatch.setattr(H, "raise_if_halted", halted)
    with pytest.raises(BlockedException):
        _discover(c, tmp_path / "d150f9635380_kf_result.zip", pause_s=7.7, slot_count=3, submitted_epoch=SUB_D150)
    assert len(page.clicks) == 1


def test_a_lapsed_session_is_needs_login_never_a_login(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html")
    c = _scan_client(monkeypatch, page, ready=False)
    with pytest.raises(NeedsLoginException):
        _discover(c, tmp_path / "9428125c72e4_result.zip")
    assert page.visited == [MUSE] and page.clicks == [] and H.ACTIVITY_ITEMS_JS not in page.scripts


def test_an_item_whose_status_line_moved_on_is_still_opened(tmp_path, monkeypatch):
    def tick(pg):
        if pg.enumerations == REOPEN_READ:          # between the listing and the open, the running task's status changes
            pg.set_line("18:03", "Render receipt not found in user files", "Stopped: receipt not found in user files")
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"}, on_items=tick)
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert page.enumerations >= REOPEN_READ and page.clicks == [("Today", "18:03")] and out["muse_failure"], out


def test_two_items_with_the_same_identity_and_no_exact_match_are_never_clicked(tmp_path, monkeypatch):
    def tick(pg):
        if pg.enumerations == REOPEN_READ:          # 17:01 is now ambiguous: two tasks, neither shows the listed status
            pg.set_line("17:01", "Generated 3 keyframes and prepared zip delivery", "Working")
            pg.set_line("17:08", "17:08", "17:01")
    page = FakePage("muse_activity_panel_kf.html", on_items=tick)
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "d150f9635380_kf_result.zip", slot_count=3, submitted_epoch=SUB_D150)
    assert ("Today", "17:01") not in page.clicks and out["path"] is None, page.clicks


def test_a_halt_published_while_the_list_is_read_again_stops_the_click(tmp_path, monkeypatch):
    state = {"halted": False}

    def tick(pg):
        if pg.enumerations == REOPEN_READ:
            state["halted"] = True

    def halted(*_a, **_k):
        if state["halted"]:
            raise BlockedException("machine-wide halt")
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"}, on_items=tick)
    c = _scan_client(monkeypatch, page)
    monkeypatch.setattr(H, "raise_if_halted", halted)
    with pytest.raises(BlockedException):
        _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert page.clicks == []


def _clone(node, parent):
    n = F.Node(node.tag, dict(node.attrs), parent)
    n.kids = [k if isinstance(k, str) else _clone(k, n) for k in node.kids]
    return n


def test_a_twin_task_with_the_same_title_and_time_blocks_the_failure_verdict(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    node = page.item_node("18:03")
    twin = _clone(node, node.parent)
    node.parent.kids.insert(node.parent.kids.index(node) + 1, twin)
    for n in [twin] + list(twin.walk()):      # the twin is still running
        n.kids = ["Rendering shots" if isinstance(k, str) and k.strip() == "Render receipt not found in user files"
                  else k for k in n.kids]
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert out["activity_items"] == 31 and out["candidates"] == 2, out
    assert all(e["ambiguous"] for e in out["matched"]) and out["muse_failure"] is None


def test_a_twin_that_appears_when_the_item_is_found_again_blocks_the_failure_verdict(tmp_path, monkeypatch):
    def tick(pg):
        if pg.enumerations == REOPEN_READ:          # listed alone; a running twin shows up before the click
            node = pg.item_node("18:03")
            twin = _clone(node, node.parent)
            node.parent.kids.insert(node.parent.kids.index(node) + 1, twin)
            for n in [twin] + list(twin.walk()):
                n.kids = ["Rendering shots" if isinstance(k, str) and
                          k.strip() == "Render receipt not found in user files" else k for k in n.kids]
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"}, on_items=tick)
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    first = out["matched"][0]
    assert first["opened"] and first["failure"] and first["ambiguous"], first
    assert out["muse_failure"] is None, out


def test_a_candidate_whose_dialog_could_not_be_read_blocks_the_failure_verdict(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    node = page.item_node("18:03")
    later = _clone(node, node.parent)               # a later render task whose dialog never shows
    node.parent.kids.insert(node.parent.kids.index(node), later)
    for n in [later] + list(later.walk()):
        n.kids = ["18:20" if isinstance(k, str) and k.strip() == "18:03" else
                  "Rendering shots" if isinstance(k, str) and k.strip() == "Render receipt not found in user files"
                  else k for k in n.kids]
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert out["candidates"] == 2 and out["scanned"] == 2, out
    assert [e["opened"] for e in out["matched"]].count(False) == 1
    assert any(e["names_batch"] and e["failure"] for e in out["matched"])
    assert out["inconclusive"]["unread"] and out["muse_failure"] is None, out


def _later_task(page, status):
    node = page.item_node("18:03")
    later = _clone(node, node.parent)
    node.parent.kids.insert(node.parent.kids.index(node), later)
    for n in [later] + list(later.walk()):
        n.kids = ["18:20" if isinstance(k, str) and k.strip() == "18:03" else
                  status if isinstance(k, str) and k.strip() == "Render receipt not found in user files"
                  else k for k in n.kids]


def _running_dialog(monkeypatch):
    """The error dialog of 9428125c72e4 turned into a running task that no longer shows the batch id."""
    html = (F.FIXTURES / "muse_task_dialog_error.html").read_text(encoding="utf-8")
    html = html.replace(">Error<", ">Running<").replace("9428125c72e4", "")
    real = F.load
    monkeypatch.setattr(F, "load", lambda name: F.parse(html) if name == "RUNNING" else real(name))


@pytest.mark.parametrize("status,named", [("Processing 9428125c72e4", True), ("Rendering shots", False)])
def test_an_opened_task_still_running_blocks_the_failure_verdict(tmp_path, monkeypatch, status, named):
    _running_dialog(monkeypatch)
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html",
                                                 ("Today", "18:20"): "RUNNING"})
    _later_task(page, status)
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert out["scanned"] == 2 and all(e["opened"] for e in out["matched"]), out
    running = next(e for e in out["matched"] if e["badge"] == "Running")
    assert not running["names_batch"] and not running["other_batches"], running
    assert out["inconclusive"]["named_unresolved"] is named and out["inconclusive"]["unfinished"], out
    assert out["muse_failure"] is None, out


def test_listed_tasks_keep_a_stable_identity_when_dom_keys_are_recycled(monkeypatch):
    a = {"group": "Today", "expanded": True, "lines": ["Render 6 video shots", "Receipt not found", "18:03"]}
    b = {"group": "Today", "expanded": True, "lines": ["Render 6 video shots", "Processing 9428125c72e4", "18:20"]}
    page = _ScrollPage([[dict(a, key="0")], [dict(b, key="0"), dict(a, key="1")]])   # b appears above a
    c = _scan_client(monkeypatch, page)
    got = asyncio.run(c.list_activity_items(page, "acct-1"))
    assert sorted(it["lines"][-1] for it in got) == ["18:03", "18:20"]
    assert len({it["key"] for it in got}) == 1 and len({it["uid"] for it in got}) == 2


def test_a_listed_task_naming_the_batch_that_was_not_opened_blocks_the_failure_verdict(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert not any(out["inconclusive"].values()), out["inconclusive"]
    assert out["muse_failure"]
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    page.set_line("18:03", "Render receipt not found in user files", "Receipt for 9428125c72e4 not found")
    page.set_line("16:35", "Generated 3 keyframes and verified receipt", "Retried batch 9428125c72e4 render")
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428, max_chats=1)
    assert out["scanned"] == 1 and page.clicks == [("Today", "18:03")], out
    assert out["inconclusive"]["unopened_named"] and out["muse_failure"] is None, out


def _download_page(state, clicks):
    class Card:
        async def scroll_into_view_if_needed(self):
            pass

        async def click(self, **_k):
            clicks.append("card")
            state["halted"] = True            # another lane trips the halt while the attachment opens

        async def dispatch_event(self, _e):
            clicks.append("card-dispatch")

    class Btn:
        async def count(self):
            return 1

        @property
        def first(self):
            return self

        async def click(self, **_k):
            clicks.append("download")

    class Pg:
        async def evaluate(self, *_a):
            return None

        def get_by_role(self, *_a, **_k):
            return Btn()

        def expect_download(self, **_k):
            raise AssertionError("the download must not start after a halt")
    return Card(), Pg()


def test_the_discovery_download_stops_at_a_halt_between_its_clicks(tmp_path, monkeypatch):
    state, clicks = {"halted": False}, []

    def halted(*_a, **_k):
        if state["halted"]:
            raise H.HaltedException("machine-wide halt")
    monkeypatch.setattr(H, "raise_if_halted", halted)

    async def no_errors(*_a, **_k):
        return None
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors", classmethod(lambda cls, *a, **k: no_errors()))
    card, pg = _download_page(state, clicks)
    with pytest.raises(H.HaltedException):
        asyncio.run(_client()._download_from_card(pg, card, tmp_path / "b1_result.zip", "b1_result.zip", "acct-1",
                                                  honour_halt=True))
    assert clicks == ["card"] and not (tmp_path / "b1_result.zip").exists()


class _SwapCard:
    """A live card locator: after the scroll the virtualised list remounts another batch's card at its index."""

    def __init__(self, before, after, clicks, pin=True):
        self.text, self.after, self.clicks = before, after, clicks
        if not pin:
            self.element_handle = None

    async def element_handle(self, timeout=0):
        self.clicks.append("pin")
        return self

    async def scroll_into_view_if_needed(self):
        self.text = self.after

    async def inner_text(self, timeout=0):
        return self.text

    async def click(self, **_k):
        self.clicks.append("card")

    async def dispatch_event(self, _e):
        self.clicks.append("card-dispatch")


class _DlPage:
    def __init__(self, clicks, served):
        self.clicks, self.served = clicks, served

    async def evaluate(self, *_a):
        return None

    def get_by_role(self, *_a, **_k):
        page = self

        class Btn:
            first = property(lambda self_: self_)

            async def count(self_):
                return 1

            async def click(self_, **_k):
                page.clicks.append("download")
        return Btn()

    def expect_download(self, **_k):
        page = self

        class Dl:
            suggested_filename = page.served

            async def save_as(self_, path):
                with zipfile.ZipFile(path, "w") as z:
                    z.writestr("readme.txt", "result")

        class Ctx:
            async def __aenter__(self_):
                fut =asyncio.get_running_loop().create_future()
                fut.set_result(Dl())
                self_.value = fut
                return self_

            async def __aexit__(self_, *a):
                return False
        return Ctx()


def _no_waits(monkeypatch):
    async def none(*_a, **_k):
        return None
    monkeypatch.setattr(H.asyncio, "sleep", none)
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors", classmethod(lambda cls, *a, **k: none()))


@pytest.mark.parametrize("after", ["old-9428125c72e4_result.zip\nZIP", "aaaaaaaaaaaa_result.zip\nZIP", ""])
def test_a_card_swapped_by_the_scroll_is_never_opened_or_saved(tmp_path, monkeypatch, after):
    _no_waits(monkeypatch)
    clicks = []
    card = _SwapCard("9428125c72e4_result.zip\nZIP", after, clicks)
    dest = tmp_path / "9428125c72e4_result.zip"
    with pytest.raises(H.GenerationFailedException):
        asyncio.run(_client()._download_from_card(_DlPage(clicks, dest.name), card, dest, dest.name, "acct-1",
                                                  honour_halt=True, exact_name=True))
    assert clicks == ["pin"] and not dest.exists(), clicks


def test_a_download_served_under_another_batchs_name_is_not_saved(tmp_path, monkeypatch):
    _no_waits(monkeypatch)
    monkeypatch.setattr(H, "raise_if_halted", lambda *a, **k: None)
    clicks = []
    name = "9428125c72e4_result.zip"
    dest = tmp_path / name
    for served in ("aaaaaaaaaaaa_result.zip", "aaaaaaaaaaaa.zip", "old-9428125c72e4_result.zip"):
        card = _SwapCard(name + "\nZIP", name + "\nZIP", clicks)
        with pytest.raises(H.GenerationFailedException):
            asyncio.run(_client()._download_from_card(_DlPage(clicks, served), card, dest, name, "acct-1",
                                                      honour_halt=True, exact_name=True))
        assert not dest.exists(), served
    for served in (name, "9428125c72e4_result (1).zip", "download.zip", ""):
        card = _SwapCard(name + "\nZIP", name + "\nZIP", clicks, pin=False)
        got = asyncio.run(_client()._download_from_card(_DlPage(clicks, served), card, dest, name, "acct-1",
                                                        honour_halt=True, exact_name=True))
        assert got == dest and zipfile.is_zipfile(dest), served
        dest.unlink()


def test_a_challenge_shown_during_the_scroll_stops_the_card_click(tmp_path, monkeypatch):
    _no_waits(monkeypatch)
    clicks, seen = [], {"challenge": False}
    name = "9428125c72e4_result.zip"

    class Card(_SwapCard):
        async def scroll_into_view_if_needed(self):
            seen["challenge"] = True          # the challenge page appears while the list scrolls

    async def check(cls, pg, account_id=None, batch_id=None):
        if seen["challenge"]:
            raise BlockedException("captcha")
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors", classmethod(check))
    with pytest.raises(BlockedException):
        asyncio.run(_client()._download_from_card(_DlPage(clicks, name), Card(name, name, clicks), tmp_path / name,
                                                  name, "acct-1", honour_halt=True, exact_name=True))
    assert clicks == ["pin"] and not (tmp_path / name).exists(), clicks


def test_receipt_chat_recovery_honours_the_halt_and_pins_the_card(tmp_path, monkeypatch):
    c, seen = _client(), {}

    class Pg:
        url = MUSE + "/chat/abc"

        async def goto(self, *_a, **_k):
            return None

    @contextlib.asynccontextmanager
    async def session(account_id, check=None):
        yield Pg()
    c._readonly_session = session

    async def none(*_a, **_k):
        return None

    async def ready(_pg, **_k):
        return True

    async def find(pg, name, exact=False):
        return ("card", name)

    async def download(self_, pg, card, dest, name, account_id=None, honour_halt=False, exact_name=False):
        seen.update(honour_halt=honour_halt, exact_name=exact_name)
        return Path(dest)
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors", classmethod(lambda cls, *a, **k: none()))
    monkeypatch.setattr(H.HeadlessMuseClient, "_is_chat_ready", staticmethod(ready))
    monkeypatch.setattr(H.HeadlessMuseClient, "_find_attachment_card", staticmethod(find))
    monkeypatch.setattr(H.HeadlessMuseClient, "_download_from_card", download)
    monkeypatch.setattr(H, "safe_chat_url", lambda u, base: u)
    got = asyncio.run(c.recover_result_zip("acct-1", Pg.url, tmp_path / "b1_result.zip", wait_seconds=0))
    assert got == tmp_path / "b1_result.zip" and seen == {"honour_halt": True, "exact_name": True}

    def halted(*_a, **_k):
        raise H.HaltedException("machine-wide halt")
    monkeypatch.setattr(H, "raise_if_halted", halted)
    seen.clear()
    with pytest.raises(H.HaltedException):
        asyncio.run(c.recover_result_zip("acct-1", Pg.url, tmp_path / "b1_result.zip", wait_seconds=0))
    assert seen == {}


class _ScrollPage:
    """Activity list that adds an older group only after three scrolls (a group spanning several viewports)."""

    def __init__(self, batches):
        self.batches, self.i = batches, 0

    async def evaluate(self, script, *a):
        if script == H.ACTIVITY_ITEMS_JS:
            return self.batches[min(self.i, len(self.batches) - 1)]
        if script == H.ACTIVITY_SCROLL_JS:
            self.i += 1
            return self.i < len(self.batches)
        raise AssertionError("unexpected script")


def test_scrolling_continues_past_rounds_that_add_nothing(monkeypatch):
    a = [{"key": "0", "group": "Today", "expanded": True, "lines": ["Render 6 video shots", "Running", "18:03"]}]
    b = a + [{"key": "1", "group": "Nov 20", "expanded": True, "lines": ["Render 6 video shots", "Done", "16:35"]}]
    page = _ScrollPage([a, a, a, b])
    c = _scan_client(monkeypatch, page)
    got = asyncio.run(c.list_activity_items(page, "acct-1"))
    assert [it["lines"][-1] for it in got] == ["18:03", "16:35"] and not any(it["dup"] for it in got)


def test_a_collapsed_date_group_is_expanded_and_searched(tmp_path, monkeypatch):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"},
                    collapsed=("Today",))
    c = _scan_client(monkeypatch, page)
    out = _discover(c, tmp_path / "9428125c72e4_result.zip", slot_count=6, submitted_epoch=SUB_9428)
    assert page.expanded == ["Today"] and out["activity_items"] == 30
    assert page.clicks == [("Today", "18:03")] and out["muse_failure"]["reason"] == "handoff_not_in_user_files"


# ---- the real card finder on the live chat DOM ----------------------------------------------------------------------
class _CardEl:
    def __init__(self, node):
        self.node = node

    async def inner_text(self, timeout=0):
        return F.card_text(self.node)


class _CardLoc:
    def __init__(self, els):
        self.els = els

    async def count(self):
        return len(self.els)

    def nth(self, i):
        return self.els[i]


class _ChatPage:
    def __init__(self, root):
        self.root = root

    def locator(self, sel):
        prefix = '[role="button"]:has-text("'
        assert sel.startswith(prefix) and sel.endswith('")'), sel
        return _CardLoc([_CardEl(n) for n in F.role_buttons_with_text(self.root, sel[len(prefix):-2])])


def test_the_real_card_finder_on_the_live_chat_cards():
    pg = _ChatPage(F.load("muse_chat_result_cards.html"))
    finder = H.HeadlessMuseClient._find_attachment_card
    el = asyncio.run(finder(pg, "d150f9635380_kf_result.zip", exact=True))
    assert el is not None and F.card_text(el.node) == "d150f9635380_kf_result.zip\nZIP"
    # The aria-live "Assistant message: X_result.zip" spans are not role=button cards: never a match.
    assert asyncio.run(finder(pg, "45c093c8b32e_kf_result.zip", exact=True)) is None
    assert asyncio.run(finder(pg, "ffffffffffff_kf_result.zip", exact=True)) is None


def test_exact_name_does_not_match_another_batchs_zip():
    assert H._has_exact_name("b1_result.zip 12 KB", "b1_result.zip")
    assert H._has_exact_name("Download (b1_result.zip)", "b1_result.zip")
    assert H._has_exact_name("b1_result.zip\nZIP", "b1_result.zip")
    assert not H._has_exact_name("xb1_result.zip 12 KB", "b1_result.zip")
    assert not H._has_exact_name("old-b1_result.zip", "b1_result.zip")
    assert not H._has_exact_name("b1_result.zip.bak", "b1_result.zip")


def test_the_real_card_finder_skips_a_longer_named_card_when_exact(monkeypatch):
    class _El:
        def __init__(self, text):
            self.text = text

        async def inner_text(self, timeout=0):
            return self.text

    class _Loc2:
        def __init__(self, els):
            self.els = els

        async def count(self):
            return len(self.els)

        def nth(self, i):
            return self.els[i]

    class _Pg:
        def __init__(self, texts):
            self.loc = _Loc2([_El(t) for t in texts])

        def locator(self, _sel):
            return self.loc
    finder = H.HeadlessMuseClient._find_attachment_card
    pg = _Pg(["b1_result.zip", "xb1_result.zip"])             # the newest card (checked first) is another batch's
    assert asyncio.run(finder(pg, "b1_result.zip", exact=True)) is pg.loc.els[0]
    assert asyncio.run(finder(pg, "b1_result.zip")) is pg.loc.els[1]   # the send path keeps its substring match


def test_the_session_refuses_an_account_that_is_not_ready():
    class AM:
        def get_account(self, _id):
            return {"status": "NEEDS_LOGIN"}
    c = _client()
    c.account_manager = AM()

    async def go():
        async with c._readonly_session("acct-1"):
            pass
    with pytest.raises(NeedsLoginException):
        asyncio.run(go())


# ---- the CLI --------------------------------------------------------------------------------------------------------
def test_cli_passes_discover_and_max_chats(tmp_path, monkeypatch):
    from muse_studio import pool_runner as PR
    from muse_studio.core import late_result
    seen = {}

    async def fake_recover(job_dir, client, **kw):
        seen.update(kw)
        return {"status": seen.get("_status", "NO_RESULT"), "detail": ""}
    monkeypatch.setattr(late_result, "recover_job", fake_recover)
    args = PR.build_parser().parse_args(["recover-result", str(tmp_path), "--discover", "--max-chats", "9",
                                         "--accounts-file", str(tmp_path / "a.json"), "--profiles-dir",
                                         str(tmp_path / "p")])
    assert PR._main_recover_result(args) == 3
    assert seen["discover"] is True and seen["max_chats"] == 9 and seen["chat_url_override"] is None
    args = PR.build_parser().parse_args(["recover-result", str(tmp_path), "--accounts-file",
                                         str(tmp_path / "a.json"), "--profiles-dir", str(tmp_path / "p")])
    PR._main_recover_result(args)
    assert seen["discover"] is False


def test_cli_exit_code_of_a_failed_muse_task_is_6(tmp_path, monkeypatch):
    from muse_studio import pool_runner as PR
    from muse_studio.core import late_result

    async def fake_recover(job_dir, client, **kw):
        return {"status": "MUSE_TASK_FAILED", "detail": "", "evidence": FAILURE}
    monkeypatch.setattr(late_result, "recover_job", fake_recover)
    args = PR.build_parser().parse_args(["recover-result", str(tmp_path), "--discover", "--accounts-file",
                                         str(tmp_path / "a.json"), "--profiles-dir", str(tmp_path / "p")])
    assert PR._main_recover_result(args) == PR.MUSE_TASK_FAILED_EXIT_CODE == 6


def test_cli_exit_code_of_a_recover_error_is_1(tmp_path, monkeypatch):
    from muse_studio import pool_runner as PR
    from muse_studio.core import late_result

    async def fake_recover(job_dir, client, **kw):
        return {"status": "RECOVER_ERROR", "detail": "TimeoutError: x; nothing unpacked, the lease stays held"}
    monkeypatch.setattr(late_result, "recover_job", fake_recover)
    args = PR.build_parser().parse_args(["recover-result", str(tmp_path), "--discover", "--accounts-file",
                                         str(tmp_path / "a.json"), "--profiles-dir", str(tmp_path / "p")])
    assert PR._main_recover_result(args) == 1
