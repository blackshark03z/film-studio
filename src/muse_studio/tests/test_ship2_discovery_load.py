"""WP ship2-readiness W1 follow-up (ship1e): discovery waits for the Activity list to load, so an unloaded "0 tasks" is
never a result, and ``--stale-check`` reads the thread for the relay message (evidence (d)). Fakes only: no browser, no
network, no send."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from muse_studio.core import headless_muse_client as H
from muse_studio.core import late_result as LR
from muse_studio.core.headless_muse_client import BlockedException, ThreadNotLoadedException
from muse_studio.tests.test_late_result_discovery import (DiscoverClient, FakePage, _discover, _no_sleep,  # noqa: F401
                                                          _scan_client, SUB_9428)
from muse_studio.tests.test_late_result_recovery import CHAT, MUSE, _gave_up_job, _run, no_unpack  # noqa: F401
from muse_studio.tests.test_lane_reclassify import _tree
from muse_studio.tests.test_wp_s_stale_check import StaleClient, _ap6_job, _check, _record


def _row(key, time_txt, group="Today"):
    return {"key": key, "group": group, "expanded": True, "lines": ["Render 6 video shots", "Done", time_txt]}


A, B = _row("0", "18:03"), _row("1", "17:10")


class _Button:
    first = property(lambda self: self)

    async def count(self):
        return 1

    async def click(self, timeout=0):
        return None


class LoadPage:
    """An Activity panel whose Nth read returns ``reads[N]`` (the last one repeats)."""

    def __init__(self, *reads):
        self.reads, self.n = list(reads), 0

    async def evaluate(self, script, *a):
        if script == H.ACTIVITY_ITEMS_JS:
            self.n += 1
            return [dict(r) for r in self.reads[min(self.n, len(self.reads)) - 1]]
        if script == H.ACTIVITY_SCROLL_JS:
            return False
        raise AssertionError("unexpected script")

    def locator(self, _sel):
        return _Button()


def _list(monkeypatch, page):
    c = _scan_client(monkeypatch, page)
    got = asyncio.run(c.list_activity_items(page, "acct-1"))
    return [it["lines"][-1] for it in got], c.last_activity_stats


@pytest.mark.parametrize("reads", [([], [], [], [], [A, B]), ([A], [A], [A], [A, B])],
                         ids=["late", "row-by-row"])
def test_the_list_is_read_after_it_stopped_changing(monkeypatch, reads):
    times, stats = _list(monkeypatch, LoadPage(*reads))
    assert times == ["18:03", "17:10"] and stats["loaded"] is True and stats["load_wait_s"] > 0, stats
    assert stats["load_reason"] == ""


@pytest.mark.parametrize("reads, why", [
    (([],), "no task row appeared"),
    (([{"key": "", "hkey": "0", "group": "Today", "expanded": True, "lines": []}],), "no task row appeared"),
])
def test_an_empty_panel_never_counts_as_loaded(monkeypatch, reads, why):
    times, stats = _list(monkeypatch, LoadPage(*reads))
    assert times == [] and stats["loaded"] is False and stats["load_wait_s"] >= H.ACTIVITY_LOAD_MAX_S
    assert stats["load_reason"].startswith("ACTIVITY_NOT_LOADED") and why in stats["load_reason"]


def test_a_list_that_keeps_changing_is_not_loaded(monkeypatch):
    reads = [[_row("0", f"18:{i:02d}")] for i in range(60)]
    _times, stats = _list(monkeypatch, LoadPage(*reads))
    assert stats["loaded"] is False and "kept changing" in stats["load_reason"], stats


@pytest.mark.parametrize("value, got", [("", 90.0), ("junk", 90.0), ("nan", 90.0), ("3", 10.0), ("120", 120.0)])
def test_the_load_cap_env(value, got):
    assert H.activity_load_max_seconds({H.ACTIVITY_LOAD_MAX_S_ENV: value}) == got


class EmptyPanel(FakePage):
    async def evaluate(self, script, *a):
        if script == H.ACTIVITY_ITEMS_JS:
            return []
        return await super().evaluate(script, *a)


def test_a_discovery_of_an_unloaded_panel_is_inconclusive_and_says_why(tmp_path, monkeypatch):
    page = EmptyPanel("muse_activity_panel.html")
    out = _discover(_scan_client(monkeypatch, page), tmp_path / "9428125c72e4_result.zip", slot_count=6,
                    submitted_epoch=SUB_9428)
    assert out["scanned"] == 0 and out["inconclusive"]["not_loaded"] is True and out["muse_failure"] is None
    assert out["scan"]["loaded"] is False and "ACTIVITY_NOT_LOADED" in out["scan"]["load_reason"]
    assert "thread" not in out                      # only --stale-check asks for the thread


def test_an_unloaded_list_writes_no_no_result_record(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    client = DiscoverClient(found=None, candidates=2, scanned=2, inconclusive={"not_loaded": True})
    out = _run(job, client, discover=True)
    assert out["status"] == "NO_RESULT" and out["no_result_record"] == "" and "not_loaded" in out["detail"], out
    assert _tree(job) == before


# ---- the request thread -------------------------------------------------------------------------------------------
class _Body:
    def __init__(self, page):
        self.page = page

    async def inner_text(self, timeout=0):
        return self.page.views[self.page.url][self.page.pos]


class ThreadPage:
    """``views[url]`` = the text visible at each scroll position, newest first."""

    def __init__(self, views, *, stuck=False, redirect=None, goto_error=None, cards=()):
        self.views, self.stuck, self.redirect, self.goto_error = views, stuck, dict(redirect or {}), goto_error
        self.cards, self.url, self.pos, self.visited = set(cards), "", 0, []

    async def goto(self, url, **_k):
        self.visited.append(url)
        if self.goto_error:
            raise self.goto_error
        self.url, self.pos = self.redirect.get(url, url), 0

    async def evaluate(self, script, *a):
        if script == H.THREAD_BOTTOM_JS:
            return 1
        assert script == H.THREAD_UP_JS
        if self.stuck:
            return {"moved": 0, "below": 1}
        if self.pos + 1 < len(self.views[self.url]):
            self.pos += 1
            return {"moved": 1, "below": int(self.pos + 1 < len(self.views[self.url]))}
        return {"moved": 0, "below": 0}

    def locator(self, sel):
        assert sel == "body"
        return _Body(self)


def _chats(monkeypatch, page, chat_url="", *, loaded=True, block=False):
    c = _scan_client(monkeypatch, page, block_when=(lambda _pg: True) if block else None)

    async def wait(self_, pg, account_id, receipt):
        if not loaded:
            raise ThreadNotLoadedException("THREAD_NOT_LOADED after 120.0s")
    monkeypatch.setattr(H.HeadlessMuseClient, "_wait_for_thread_loaded", wait)
    return asyncio.run(c._scan_request_chats(page, "acct-1", "b1", "b1_result.zip", chat_url))


OTHER = ["AFP MUSE BATCH REQUEST 0a1b2c3d4e5f", "AFP MUSE BATCH REQUEST xb1 b10", "older talk"]


def test_a_thread_read_to_its_top_without_the_request(monkeypatch):
    info, card = _chats(monkeypatch, ThreadPage({MUSE: OTHER}))
    assert card is None and info["loaded"] and info["top_reached"] and not info["request_seen"], info
    assert info["chats"] == 1 and info["scrolls"] >= len(OTHER) and info["receipt_chat_scanned"] is False


@pytest.mark.parametrize("views, seen", [
    (OTHER, True),
    (["Home Chats Library " * 20], False),                       # chrome only: the history may not have rendered
    (["AFP MUSE BATCH REQUEST", "talk"], False),
    (["AFP MUSE BATCH REQUEST\nLibrary", "AFP MUSE KEYFRAME BATCH library"], False),   # chrome, not an id
    (["AFP MUSE KEYFRAME BATCH 0a1b2c3d4e5f"], True),
])
def test_another_relay_message_is_the_proof_that_history_rendered(monkeypatch, views, seen):
    info, _ = _chats(monkeypatch, ThreadPage({MUSE: views}))
    assert info["history_seen"] is seen, info


@pytest.mark.parametrize("thread_check", [False, True])
def test_the_stale_check_opens_a_task_started_long_after_the_send(tmp_path, monkeypatch, thread_check):
    page = FakePage("muse_activity_panel.html", {("Today", "18:03"): "muse_task_dialog_error.html"})
    c = _scan_client(monkeypatch, page)

    async def chats(self_, *a, **k):
        return {}, None
    monkeypatch.setattr(H.HeadlessMuseClient, "_scan_request_chats", chats)
    out = _discover(c, tmp_path / "ffffffffffff_result.zip", slot_count=99, submitted_epoch=SUB_9428 - 8 * 3600,
                    thread_check=thread_check)
    assert (("Today", "18:03") in page.clicks) is thread_check, (out["candidates_total"], page.clicks)


def test_a_request_further_up_is_seen(monkeypatch):
    info, _ = _chats(monkeypatch, ThreadPage({MUSE: OTHER + ["AFP MUSE KEYFRAME BATCH b1\nb1_handoff.zip"]}))
    assert info["request_seen"] is True and info["top_reached"] is False, info


@pytest.mark.parametrize("case", ["stuck", "not_loaded", "goto_error"])
def test_a_thread_that_cannot_be_read_whole_proves_nothing(monkeypatch, case):
    page = ThreadPage({MUSE: OTHER}, stuck=case == "stuck",
                      goto_error=RuntimeError("navigation timeout") if case == "goto_error" else None)
    info, card = _chats(monkeypatch, page, loaded=case != "not_loaded")
    assert card is None and info["top_reached"] is False and info["reason"], info


def test_the_chat_the_send_recorded_is_read_too(monkeypatch):
    page = ThreadPage({MUSE: OTHER, CHAT: ["AFP MUSE BATCH REQUEST b1"]})
    info, _ = _chats(monkeypatch, page, CHAT)
    assert page.visited == [MUSE, CHAT] and info["request_seen"] and info["chats"] == 2, info
    page = ThreadPage({MUSE: OTHER, CHAT: ["empty side chat"]})
    info, _ = _chats(monkeypatch, page, CHAT)
    assert info["receipt_chat_scanned"] and info["top_reached"] and not info["request_seen"], info


def test_a_recorded_chat_that_redirects_is_not_read(monkeypatch):
    info, _ = _chats(monkeypatch, ThreadPage({MUSE: OTHER}, redirect={CHAT: MUSE}), CHAT)
    assert info["receipt_chat_scanned"] is False and info["loaded"] is False and "redirected" in info["reason"], info


def test_a_card_met_while_reading_the_thread_is_returned(monkeypatch):
    info, card = _chats(monkeypatch, ThreadPage({MUSE: OTHER}, cards=["b1_result.zip"]))
    assert card == ("card", "b1_result.zip") and info["top_reached"] is False


def test_a_challenge_during_the_thread_read_propagates(monkeypatch):
    with pytest.raises(BlockedException):
        _chats(monkeypatch, ThreadPage({MUSE: OTHER}), block=True)


def test_the_stale_check_asks_for_the_thread_and_records_it(tmp_path):
    thread = {"loaded": True, "top_reached": True, "request_seen": False, "chats": 2, "receipt_chat_scanned": True}

    class WithThread(StaleClient):
        async def discover_result_zip(self, *a, **kw):
            out = await super().discover_result_zip(*a, **kw)
            return {**out, "thread": dict(thread)}
    job = _ap6_job(tmp_path)
    client = WithThread(scanned=0)
    assert _check(job, client)["status"] == "STALE_CHECKED"
    kw = client.discover_kwargs[0]
    assert kw["thread_check"] is True and kw["thread_chat_url"] == CHAT
    assert _record(job)["thread"] == thread
    json.dumps(_record(job))
    assert LR.STALE_RECORD_NAME == "stale_check.json" and Path(job).is_dir()
