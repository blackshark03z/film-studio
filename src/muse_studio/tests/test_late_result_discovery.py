"""L47 chat discovery: a sent batch with no receipt and no chat URL. ``late_result.recover_job(discover=True)`` asks the
client to scan the account's recent chats; the client scans read-only. Fakes only: no browser, no network, no send."""
from __future__ import annotations

import asyncio
import contextlib
import json
import zipfile
from pathlib import Path

import pytest

from muse_studio.core import headless_muse_client as H
from muse_studio.core import late_result as LR
from muse_studio.core.headless_muse_client import BlockedException, NeedsLoginException
from muse_studio.tests.test_late_result_recovery import (CHAT, MUSE, FakeClient, _gave_up_job, _run,  # noqa: F401
                                                         no_unpack)
from muse_studio.tests.test_lane_reclassify import _tree


class DiscoverClient(FakeClient):
    def __init__(self, *, found=CHAT, exc=None, candidates=3, scanned=3):
        super().__init__()
        self.found, self.exc, self.candidates, self.scanned = found, exc, candidates, scanned
        self.discover_calls = []

    async def discover_result_zip(self, account_id, expected_result_zip, *, max_chats=40, **_k):
        self.discover_calls.append((account_id, Path(expected_result_zip).name, max_chats))
        if self.exc:
            raise self.exc
        out = {"path": None, "chat_url": "", "candidates": self.candidates, "scanned": self.scanned}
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


def test_discover_with_no_result_writes_nothing_and_keeps_the_lease_held(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    before = _tree(job)
    out = _run(job, DiscoverClient(found=None, candidates=12, scanned=12), discover=True)
    assert out["status"] == "NO_RESULT" and (out["candidates"], out["scanned"]) == (12, 12), out
    assert _tree(job) == before


def test_discover_is_not_used_when_a_chat_url_is_known(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)   # the receipt carries a chat URL
    client = DiscoverClient()
    out = _run(job, client, discover=True)
    assert out["status"] == "RECOVERED" and client.discover_calls == [] and len(client.calls) == 1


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


def test_discover_needs_login_is_reported(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    out = _run(job, DiscoverClient(exc=NeedsLoginException("login needed")), discover=True)
    assert out["status"] == "NEEDS_LOGIN"


# ---- the client: link collection ------------------------------------------------------------------------------------
class _Page:
    """Only the calls a read-only scan may make. Anything else (click, fill, keyboard, ...) is an AttributeError."""

    def __init__(self, pages=None, hrefs=None):
        self.pages = dict(pages or {})      # url -> {"card": bool, "redirect": url}
        self.hrefs = list(hrefs or [])
        self.url = MUSE
        self.visited, self.scrolls = [], 0

    async def goto(self, url, **_k):
        self.visited.append(url)
        self.url = self.pages.get(url, {}).get("redirect", url)

    async def evaluate(self, script, *a):
        if script == H.COLLECT_LINKS_JS:
            return list(self.hrefs)
        if script == H.SCROLL_SIDEBAR_JS:
            self.scrolls += 1
            return 1
        return None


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


def test_collect_chat_links_keeps_only_safe_distinct_chat_urls_in_page_order():
    page = _Page(hrefs=[
        "https://muse.example.test/chat/c1", "https://muse.example.test/chat/c1",           # duplicate
        "https://muse.example.test/chat/c2?utm=x#frag",                                      # query dropped
        "https://elsewhere.example.test/chat/c9",                                           # other host
        "https://muse.example.test/", "https://muse.example.test/settings/profile",          # root, site page
        "https://muse.example.test/pricing", "mailto:someone", "",                           # not chats
        "https://muse.example.test/chat/c3",
    ])
    got = asyncio.run(_client().collect_chat_links(page, 10))
    assert got == ["https://muse.example.test/chat/c1", "https://muse.example.test/chat/c2",
                   "https://muse.example.test/chat/c3"]
    assert asyncio.run(_client().collect_chat_links(_Page(hrefs=page.hrefs), 2)) == got[:2]


def test_collect_chat_links_scrolls_the_sidebar_only_while_new_links_appear():
    page = _Page(hrefs=["https://muse.example.test/chat/c1"])
    assert asyncio.run(_client().collect_chat_links(page, 50)) == ["https://muse.example.test/chat/c1"]
    assert 1 <= page.scrolls <= 3   # the second round found nothing new: it stopped


# ---- the client: the scan -------------------------------------------------------------------------------------------
def _scan_client(monkeypatch, page, *, card_on=(), block_on=None, tmp=None):
    c = _client()

    @contextlib.asynccontextmanager
    async def session(account_id, check=None):
        yield page
    c._readonly_session = session
    checked = []

    async def check_errors(pg, account_id=None, batch_id=None):
        checked.append(pg.url)
        if block_on and pg.url == block_on:
            raise BlockedException("captcha")

    async def ready(pg):
        return "/login" not in pg.url   # a lapsed session lands on the login page

    async def find_card(pg, name, exact=False):
        return ("card", pg.url) if pg.url in card_on else None

    async def download(self_, pg, card, dest, name, account_id=None):
        Path(dest).write_bytes(b"")
        with zipfile.ZipFile(dest, "w") as z:
            z.writestr("readme.txt", "result")
        return Path(dest)
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors", classmethod(lambda cls, *a, **k: check_errors(*a, **k)))
    monkeypatch.setattr(H.HeadlessMuseClient, "_is_chat_ready", staticmethod(ready))
    monkeypatch.setattr(H.HeadlessMuseClient, "_find_attachment_card", staticmethod(find_card))
    monkeypatch.setattr(H.HeadlessMuseClient, "_download_from_card", download)
    return c, checked


CHATS = [f"https://muse.example.test/chat/c{i}" for i in range(1, 6)]


def test_the_scan_opens_chats_newest_first_and_stops_at_the_one_with_the_card(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS)
    c, _checked = _scan_client(monkeypatch, page, card_on={CHATS[2]})
    out = asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip"))
    assert out["chat_url"] == CHATS[2] and out["scanned"] == 3 and out["candidates"] == 5
    assert page.visited == [MUSE] + CHATS[:3]                  # nothing after the match was opened
    assert zipfile.is_zipfile(out["path"])


def test_the_scan_reports_no_result_and_downloads_nothing(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS)
    c, _checked = _scan_client(monkeypatch, page, card_on=())
    out = asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip", max_chats=4))
    assert out["path"] is None and out["scanned"] == 4 and out["candidates"] == 4
    assert not (tmp_path / "b1_result.zip").exists()


def test_a_challenge_stops_the_scan_at_once(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS)
    c, _checked = _scan_client(monkeypatch, page, card_on={CHATS[4]}, block_on=CHATS[1])
    with pytest.raises(BlockedException):
        asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip"))
    assert page.visited == [MUSE, CHATS[0], CHATS[1]]          # c3..c5 were never opened


def test_a_chat_that_redirects_to_another_ready_page_is_skipped_not_searched(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS[:3], pages={CHATS[0]: {"redirect": MUSE + "pricing"}})
    c, _checked = _scan_client(monkeypatch, page, card_on={CHATS[0], CHATS[1]})
    out = asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip"))
    assert out["chat_url"] == CHATS[1] and out["scanned"] == 2


def test_a_session_that_lapses_mid_scan_is_needs_login_not_no_result(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS, pages={CHATS[1]: {"redirect": MUSE + "login"}})
    c, _checked = _scan_client(monkeypatch, page, card_on={CHATS[4]})
    with pytest.raises(NeedsLoginException):
        asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip"))
    assert page.visited == [MUSE, CHATS[0], CHATS[1]]


def test_a_challenge_revealed_while_scrolling_the_sidebar_stops_collection(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS)
    c, _checked = _scan_client(monkeypatch, page, card_on={CHATS[0]})

    async def check_errors(pg, account_id=None, batch_id=None):
        if page.scrolls:                  # the challenge shows up after the lazy load
            raise BlockedException("captcha")
    monkeypatch.setattr(H.HeadlessMuseClient, "_check_page_errors", classmethod(lambda cls, *a, **k: check_errors(*a, **k)))
    with pytest.raises(BlockedException):
        asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip"))
    assert page.visited == [MUSE]         # no chat was opened


def test_a_halt_published_during_the_pause_stops_the_next_navigation(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS)
    c, _checked = _scan_client(monkeypatch, page)
    state = {"halted": False}

    async def sleep(seconds, *_a, **_k):
        if seconds == 7.7:                # the pause between two chats: another lane trips the halt meanwhile
            state["halted"] = True

    def halted(*_a, **_k):
        if state["halted"]:
            raise BlockedException("machine-wide halt")
    monkeypatch.setattr(H.asyncio, "sleep", sleep)
    monkeypatch.setattr(H, "raise_if_halted", halted)
    with pytest.raises(BlockedException):
        asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip", pause_s=7.7))
    assert page.visited == [MUSE, CHATS[0]]      # c2 was never opened


def test_exact_name_does_not_match_another_batchs_zip():
    assert H._has_exact_name("b1_result.zip 12 KB", "b1_result.zip")
    assert H._has_exact_name("Download (b1_result.zip)", "b1_result.zip")
    assert not H._has_exact_name("xb1_result.zip 12 KB", "b1_result.zip")
    assert not H._has_exact_name("old-b1_result.zip", "b1_result.zip")
    assert not H._has_exact_name("b1_result.zip.bak", "b1_result.zip")


def test_the_real_card_finder_skips_a_longer_named_card_when_exact(monkeypatch):
    class _El:
        def __init__(self, text):
            self.text = text

        async def inner_text(self, timeout=0):
            return self.text

    class _Loc:
        def __init__(self, els):
            self.els = els

        async def count(self):
            return len(self.els)

        def nth(self, i):
            return self.els[i]

    class _Pg:
        def __init__(self, texts):
            self.loc = _Loc([_El(t) for t in texts])

        def locator(self, _sel):
            return self.loc
    finder = H.HeadlessMuseClient._find_attachment_card
    pg = _Pg(["b1_result.zip", "xb1_result.zip"])             # the newest card (checked first) is another batch's
    assert asyncio.run(finder(pg, "b1_result.zip", exact=True)) is pg.loc.els[0]
    assert asyncio.run(finder(pg, "b1_result.zip")) is pg.loc.els[1]   # the send path keeps its substring match


def test_a_lapsed_session_is_needs_login_never_a_login(tmp_path, monkeypatch):
    page = _Page(hrefs=CHATS)
    c, _checked = _scan_client(monkeypatch, page)

    async def not_ready(pg):
        return False
    monkeypatch.setattr(H.HeadlessMuseClient, "_is_chat_ready", staticmethod(not_ready))
    with pytest.raises(NeedsLoginException):
        asyncio.run(c.discover_result_zip("acct-1", tmp_path / "b1_result.zip"))
    assert page.visited == [MUSE]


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
        return {"status": "NO_RESULT", "detail": ""}
    monkeypatch.setattr(late_result, "recover_job", fake_recover)
    args = PR.build_parser().parse_args(["recover-result", str(tmp_path), "--discover", "--max-chats", "9", "--accounts-file",
                                          str(tmp_path / "a.json"), "--profiles-dir", str(tmp_path / "p")])
    assert PR._main_recover_result(args) == 3
    assert seen["discover"] is True and seen["max_chats"] == 9 and seen["chat_url_override"] is None
    args = PR.build_parser().parse_args(["recover-result", str(tmp_path), "--accounts-file",
                                                    str(tmp_path / "a.json"), "--profiles-dir", str(tmp_path / "p")])
    PR._main_recover_result(args)
    assert seen["discover"] is False
