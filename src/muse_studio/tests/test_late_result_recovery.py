"""L47 late-result recovery: the dispatch receipt, the chat-URL filter and ``late_result.recover_job`` against a fake
client (no browser, no network, no send)."""
from __future__ import annotations

import asyncio
import json
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from muse_studio.core import late_result as LR
from muse_studio.core import lane_producer as lp
from muse_studio.core.headless_muse_client import (BlockedException, NeedsLoginException, read_dispatch_receipt,
                                                    safe_chat_url, write_dispatch_receipt)
from muse_studio.tests.test_lane_reclassify import _job, _result, _tree

MUSE = "https://muse.example.test/"
CHAT = "https://muse.example.test/chat/abc123"


# ---- safe_chat_url / dispatch receipt -------------------------------------------------------------------------------
@pytest.mark.parametrize("url,want", [
    (CHAT, CHAT),
    (CHAT + "?s=q1#frag", CHAT),                           # query + fragment may carry session state: dropped
    ("https://MUSE.example.test/chat/abc123", "https://MUSE.example.test/chat/abc123"),
    ("https://evil.example.test/chat/abc123", ""),         # another host
    ("http://muse.example.test/chat/abc123", ""),          # another scheme
    ("https://u" + chr(64) + "muse.example.test/chat/abc123", ""),  # userinfo in the netloc
    ("https://muse.example.test/", ""),                    # the root is no chat
    ("javascript:alert(1)", ""),
    ("", ""),
    (None, ""),
])
def test_safe_chat_url(url, want):
    assert safe_chat_url(url, MUSE) == want


def test_dispatch_receipt_round_trip(tmp_path):
    rec = {"account_id": "acct-1", "batch_zip": "b1.zip", "expected_result_zip": "b1_result.zip",
           "submitted_at": "2026-11-23T00:00:00Z", "chat_url": CHAT}
    assert write_dispatch_receipt(tmp_path / "b", rec)
    assert read_dispatch_receipt(tmp_path / "b") == rec
    assert not list((tmp_path / "b").glob("*.tmp"))
    assert read_dispatch_receipt(tmp_path / "missing") is None


# ---- recover_job ----------------------------------------------------------------------------------------------------
class FakeClient:
    muse_url = MUSE
    account_manager = None

    def __init__(self, *, result="zip", exc=None):
        self.result, self.exc, self.calls = result, exc, []

    async def recover_result_zip(self, account_id, chat_url, expected_result_zip, wait_seconds=60.0):
        self.calls.append((account_id, chat_url, Path(expected_result_zip).name))
        if self.exc:
            raise self.exc
        if self.result is None:
            return None
        with zipfile.ZipFile(expected_result_zip, "w") as z:
            z.writestr("readme.txt", "result")
        return Path(expected_result_zip)


def _gave_up_job(tmp_path, *, receipt=True, account="acct-1"):
    """A sent batch whose lane gave up waiting: lane_result FAILED / SUBMITTED_NO_RESULT, clips not yet ingested by
    any classifier (the fixture batch already holds the files a real unpack would write)."""
    job = _job(tmp_path, status="FAILED")
    res = _result(job)
    res["reason"] = "SUBMITTED_NO_RESULT"
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    if receipt:
        write_dispatch_receipt(job / lp.BATCHES_DIR / "b1", {"account_id": account, "batch_zip": "b1.zip",
                                                              "expected_result_zip": "b1_result.zip",
                                                              "submitted_at": "2026-11-23T00:00:00Z",
                                                              "chat_url": CHAT})
    return job


@pytest.fixture
def no_unpack(monkeypatch):
    """The packager has its own tests; here the fixture batch already holds the unpacked files."""
    calls = []
    monkeypatch.setattr(LR, "_unpack", lambda *a, **k: calls.append(a) or {"verified": True})
    return calls


def _run(job, client, **kw):
    return asyncio.run(LR.recover_job(job, client, now=1_800_000_000, **kw))


def test_recovered_from_the_receipt_chat_url(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "RECOVERED", out
    assert client.calls == [("acct-1", CHAT, "b1_result.zip")] and len(no_unpack) == 1
    res = _result(job)
    assert res["status"] == "COMPLETED" and [c["custody"] for c in res["children"]] == ["RESULT"] * 3
    late = res["late_result"]
    assert late["result_zip"] == "b1_result.zip" and late["chat_url_source"] == "dispatch_receipt"
    assert len(late["result_zip_sha256"]) == 64 and late["chat_url"] == CHAT and late["unpack_verified"] is True
    assert (job / lp.BATCHES_DIR / "b1" / "b1_result.zip").is_file()
    assert "cookie" not in json.dumps(out).lower()


def test_a_chat_url_no_result_writes_no_record_and_keeps_the_lease_held(tmp_path, no_unpack):
    """D29c review (MED-1): a chat-URL check proves nothing (the chat may redirect or be another chat), so it leaves no
    record AFP could abandon the send on. Only ``--discover`` with a conclusive scan writes one."""
    job = _gave_up_job(tmp_path)
    before = _tree(job)
    out = _run(job, FakeClient(result=None))
    assert out["status"] == "NO_RESULT" and no_unpack == [] and out["no_result_record"] == ""
    assert "use --discover" in out["detail"] and "lease stays held" in out["detail"]
    assert _tree(job) == before   # nothing written at all: lane_result.json untouched, no record


def test_no_chat_url_without_receipt_or_operator_url(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    client = FakeClient()
    before = _tree(job)
    out = _run(job, client)
    assert out["status"] == "NO_CHAT_URL" and client.calls == [] and _tree(job) == before


def test_operator_chat_url_is_used_and_filtered(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    client = FakeClient()
    out = _run(job, client, chat_url_override=CHAT + "?q=x")
    assert out["status"] == "RECOVERED", out
    assert _result(job)["late_result"]["chat_url"] == CHAT and _result(job)["late_result"]["chat_url_source"] == "operator"


def test_bad_operator_chat_url_is_refused(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    client = FakeClient()
    out = _run(job, client, chat_url_override="https://evil.example.test/chat/x")
    assert out["status"] == "BAD_CHAT_URL" and client.calls == []


def test_an_existing_result_zip_is_reused_without_download(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    with zipfile.ZipFile(job / lp.BATCHES_DIR / "b1" / "b1_result.zip", "w") as z:   # the Owner saved it from the chat
        z.writestr("readme.txt", "result")
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "RECOVERED" and client.calls == []
    assert _result(job)["late_result"]["chat_url_source"] == "existing_file"


def test_receipt_for_another_account_is_refused(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, account="acct-other")
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "ACCOUNT_MISMATCH" and client.calls == []


def test_blocked_publishes_the_halt(tmp_path, no_unpack, monkeypatch):
    job = _gave_up_job(tmp_path)
    seen = []
    monkeypatch.setattr(LR.send_halt, "record_block", lambda *a, **k: seen.append((a, k)))
    before = _tree(job)
    out = _run(job, FakeClient(exc=BlockedException("captcha")))
    assert out["status"] == "BLOCKED" and len(seen) == 1 and seen[0][1]["simulate"] is False
    assert _tree(job) == before


def test_needs_login_is_reported_not_retried(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path)
    out = _run(job, FakeClient(exc=NeedsLoginException("login needed")))
    assert out["status"] == "NEEDS_LOGIN"


@pytest.mark.parametrize("status,reason", [("COMPLETED", "ALL_SLOTS_RESULT"), ("FAILED", "NEVER_SENT")])
def test_only_a_sent_batch_without_result_is_recoverable(tmp_path, no_unpack, status, reason):
    job = _gave_up_job(tmp_path)
    res = _result(job)
    res["status"], res["reason"] = status, reason
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "NOT_APPLICABLE" and client.calls == []


def test_quota_out_after_send_with_ambiguous_and_receipt_is_recoverable(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=True)
    res = _result(job)
    res["status"], res["reason"] = "FAILED", lp.QUOTA_OUT_REASON
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "RECOVERED", out
    assert _result(job)["status"] == "COMPLETED"


def test_quota_out_without_dispatch_receipt_is_not_recoverable(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=False)
    res = _result(job)
    res["status"], res["reason"] = "FAILED", lp.QUOTA_OUT_REASON
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "NOT_APPLICABLE" and client.calls == []


def test_quota_out_without_ambiguous_children_is_not_recoverable(tmp_path, no_unpack):
    job = _gave_up_job(tmp_path, receipt=True)
    res = _result(job)
    res["status"], res["reason"] = "FAILED", lp.QUOTA_OUT_REASON
    for c in res["children"]:
        c["custody"] = "NOT_SENT"
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    client = FakeClient()
    out = _run(job, client)
    assert out["status"] == "NOT_APPLICABLE" and client.calls == []


def test_reclassify_refuses_a_failed_run_without_a_late_result(tmp_path):
    job = _gave_up_job(tmp_path)
    with pytest.raises(lp.LaneRefusal):
        lp.reclassify_job(job)


# ---- _download_from_card: a challenge once the card is open trips the halt (Codex L47 #2) ----------------------------
class _Nothing:
    async def count(self):
        return 0


class _ChallengeAfterClickPage:
    """The chat passed its check; clicking the result card shows a CAPTCHA and no Download button."""
    url = CHAT

    def __init__(self):
        self.clicked = False

    async def evaluate(self, script, *a):
        from muse_studio.core.headless_muse_client import CHALLENGE_PROBE_JS
        if script == CHALLENGE_PROBE_JS:
            return {"widget": self.clicked, "text": ""}
        return None

    def get_by_role(self, *a, **k):
        return _Nothing()

    def locator(self, *a, **k):
        return _Nothing()


@pytest.mark.parametrize("name,override,expected_ms", [
    ("b1_result.zip", None, 180000),
    ("b1_result.zip", "600000", 600000),
    ("b1_kf_result.zip", None, 180000),
])
def test_result_start_budget_reaches_browser(tmp_path, monkeypatch, name, override, expected_ms):
    """A slow video attachment can be ready long before the browser raises its download event."""
    from muse_studio.core import headless_muse_client as H

    for var in (H.DOWNLOAD_START_TIMEOUT_MS_ENV, H.DOWNLOAD_TIMEOUT_MS_ENV, "MUSE_RPC_DOWNLOAD_FIRST"):
        monkeypatch.delenv(var, raising=False)
    if override is not None:
        monkeypatch.setenv(H.DOWNLOAD_START_TIMEOUT_MS_ENV, override)
    monkeypatch.setattr(H.asyncio, "sleep", AsyncMock())
    client = object.__new__(H.HeadlessMuseClient)
    click = AsyncMock()
    monkeypatch.setattr(client, "_find_download_button", AsyncMock(return_value=SimpleNamespace(first=SimpleNamespace(click=click))))
    monkeypatch.setattr(client, "_check_page_errors", AsyncMock())
    rpc = AsyncMock(return_value=False)
    monkeypatch.setattr(client, "_rpc_fallback_download", rpc)

    async def save_as(path):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("result", "ok")

    class Page(_ChallengeAfterClickPage):
        @asynccontextmanager
        async def expect_download(self, *, timeout):
            assert timeout == expected_ms
            async def value():
                return SimpleNamespace(suggested_filename=name, save_as=save_as)
            yield SimpleNamespace(value=value())

    page = Page()
    card = _Card(page)
    card.inner_text = AsyncMock(return_value=name)
    dst = tmp_path / name
    H.stage_timings.bind_substeps(tmp_path)
    try:
        assert asyncio.run(client._download_from_card(page, card, dst, name, exact_name=True)) == dst
    finally:
        H.stage_timings.bind_substeps(None)
    assert zipfile.is_zipfile(dst)
    click.assert_awaited_once()
    rpc.assert_not_awaited()
    rows = [json.loads(line) for line in (tmp_path / "timings.jsonl").read_text().splitlines()]
    assert [(row["stage"], row["status"]) for row in rows] == [("producer.download_start", "OK")]


def test_video_start_budget_respects_cap_and_explicit_setting():
    from muse_studio.core import headless_muse_client as H

    assert H.download_start_timeout_ms({H.DOWNLOAD_TIMEOUT_MS_ENV: "260000"}, is_video_zip=True) == 180000
    assert H.download_start_timeout_ms(
        {H.DOWNLOAD_START_TIMEOUT_MS_ENV: "600000", H.DOWNLOAD_TIMEOUT_MS_ENV: "260000"}, is_video_zip=True,
    ) == 260000
    assert H.download_start_timeout_ms({H.DOWNLOAD_START_TIMEOUT_MS_ENV: "270000"}, is_video_zip=True) == 270000
    for raw in ("not-a-number", "inf", "nan"):
        assert H.download_start_timeout_ms({H.DOWNLOAD_START_TIMEOUT_MS_ENV: raw}, is_video_zip=True) == 180000


class _Card:
    def __init__(self, page):
        self.page = page

    async def scroll_into_view_if_needed(self):
        pass

    async def click(self, **k):
        self.page.clicked = True


def test_a_challenge_after_opening_the_card_is_a_block_not_a_failure(tmp_path, monkeypatch):
    from muse_studio.core import headless_muse_client as H
    halts = []
    monkeypatch.setattr(H.send_halt, "publish_halt", lambda info: halts.append(info))

    async def no_sleep(*_a):
        return None
    monkeypatch.setattr(H.asyncio, "sleep", no_sleep)
    client = object.__new__(H.HeadlessMuseClient)
    page = _ChallengeAfterClickPage()
    with pytest.raises(BlockedException):
        asyncio.run(client._download_from_card(page, _Card(page), tmp_path / "b1_result.zip", "b1_result.zip",
                                               "acct-1"))
    assert len(halts) == 1 and not (tmp_path / "b1_result.zip").exists()


@pytest.mark.parametrize("batch_id", ["../../victim", "..{0}..{0}victim".format(chr(92)), "b2", "b1/../b1"])
def test_a_batch_id_that_is_not_the_job_dir_name_is_refused(tmp_path, no_unpack, batch_id):
    """Codex L47 #3: a request-derived batch_id must never steer the zip path outside the job. The request AND the
    lane result carry the same escaped id (so the older old-vs-request guard passes) and the escaped dir exists."""
    job = _gave_up_job(tmp_path)
    req = json.loads((job / lp.REQUEST_NAME).read_text(encoding="utf-8"))
    req["batch_id"] = batch_id
    (job / lp.REQUEST_NAME).write_text(json.dumps(req), encoding="utf-8")
    res = _result(job)
    res["batch_id"] = batch_id
    lp.write_json_durable(job / lp.LANE_RESULT_NAME, res)
    (job / lp.BATCHES_DIR / batch_id).mkdir(parents=True, exist_ok=True)   # the escaped target exists
    client = FakeClient()
    before = _tree(job)
    out = _run(job, client)
    assert out["status"] == "NOT_APPLICABLE" and client.calls == [] and _tree(job) == before, out
    assert "job dir name" in out["detail"] or "escapes" in out["detail"], out


def test_a_download_that_is_a_challenge_page_is_a_block(tmp_path, monkeypatch):
    """Codex L47 round 2: the download itself succeeds but is not a ZIP and a challenge is on screen."""
    from muse_studio.core import headless_muse_client as H
    halts = []
    monkeypatch.setattr(H.send_halt, "publish_halt", lambda info: halts.append(info))

    async def no_sleep(*_a):
        return None
    monkeypatch.setattr(H.asyncio, "sleep", no_sleep)

    class _Btn:
        async def count(self):
            return 1

        @property
        def first(self):
            return self

        async def click(self, **k):
            page.challenge = True

    class _Dl:
        async def save_as(self, path):
            Path(path).write_text("<html>captcha</html>", encoding="utf-8")

    class _Info:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        @property
        def value(self):
            async def _v():
                return _Dl()
            return _v()

    class _Page(_ChallengeAfterClickPage):
        challenge = False

        async def evaluate(self, script, *a):
            from muse_studio.core.headless_muse_client import CHALLENGE_PROBE_JS
            return {"widget": self.challenge, "text": ""} if script == CHALLENGE_PROBE_JS else None

        def get_by_role(self, *a, **k):
            return _Btn()

        def expect_download(self, **k):
            return _Info()

    page = _Page()
    client = object.__new__(H.HeadlessMuseClient)
    with pytest.raises(BlockedException):
        asyncio.run(client._download_from_card(page, _Card(page), tmp_path / "b1_result.zip", "b1_result.zip", "acct-1"))
    assert len(halts) == 1


@pytest.mark.parametrize("mode", ["event_timeout", "value_timeout", "rpc_miss", "challenge", "quota", "foreign",
                                  "save_timeout"])
def test_s2_d6_download_fallback_requires_timeout_before_a_file_is_served(tmp_path, monkeypatch, mode):
    from muse_studio.core import headless_muse_client as H

    class PlaywrightTimeoutError(Exception):
        pass

    timeout = PlaywrightTimeoutError("download timed out") if mode == "event_timeout" else asyncio.TimeoutError()
    expected = tmp_path / "b1_result.zip"
    events, halts = [], []
    save_as = AsyncMock(side_effect=timeout)
    monkeypatch.setattr(H.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(H.send_halt, "publish_halt", lambda info: halts.append(info))
    client = object.__new__(H.HeadlessMuseClient)

    class Page(_ChallengeAfterClickPage):
        waiting = False

        async def evaluate(self, script, *args):
            if script == H.CHALLENGE_PROBE_JS:
                events.append("check")
                return {"widget": self.waiting and mode == "challenge", "text": ""}
            return None

        def locator(self, selector):
            text = "quota exceeded" if self.waiting and mode == "quota" else ""
            return SimpleNamespace(inner_text=AsyncMock(return_value=text))

        @asynccontextmanager
        async def expect_download(self, **kwargs):
            self.waiting = True
            events.append("wait")
            if mode == "event_timeout":
                yield None
                raise timeout

            async def value():
                if mode in ("foreign", "save_timeout"):
                    served = "other_result.zip" if mode == "foreign" else expected.name
                    return SimpleNamespace(suggested_filename=served, save_as=save_as)
                raise timeout

            yield SimpleNamespace(value=value())

    async def rpc(_page, path, name, account, _halt_gate):
        events.append("rpc")
        assert path == expected and name == expected.name and account == "acct-1"
        return mode != "rpc_miss"

    page = Page()
    card = _Card(page)
    card.inner_text = AsyncMock(return_value=expected.name)
    click = AsyncMock()
    monkeypatch.setattr(client, "_find_download_button", AsyncMock(return_value=SimpleNamespace(
        first=SimpleNamespace(click=click))))
    monkeypatch.setattr(client, "_rpc_fallback_download", rpc)
    exceptions = {"challenge": BlockedException, "quota": H.QuotaExceededException,
                  "foreign": H.GenerationFailedException, "save_timeout": type(timeout), "rpc_miss": type(timeout)}
    run = client._download_from_card(page, card, expected, expected.name, "acct-1", exact_name=True)
    if mode in exceptions:
        with pytest.raises(exceptions[mode]) as exc:
            asyncio.run(run)
        if mode in ("save_timeout", "rpc_miss"):
            assert exc.value is timeout
    else:
        assert asyncio.run(run) == expected
    click.assert_awaited_once()
    fallback = mode in ("event_timeout", "value_timeout", "rpc_miss")
    assert events == ["check", "wait", "check"] + (["rpc"] if fallback else [])
    assert len(halts) == (1 if mode == "challenge" else 0)
    assert save_as.await_count == (1 if mode == "save_timeout" else 0)
