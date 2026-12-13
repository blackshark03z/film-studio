"""I2 (a): the read-only page-RPC fallback used ONLY when an opened result card shows no Download button
(docs/muse/I2_NOTES.md s2.1). Mock pages only: no browser, no network."""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from muse_studio.core import headless_muse_client as H
from muse_studio.core import muse_rpc
from muse_studio.core.headless_muse_client import BlockedException, GenerationFailedException

BATCH = "4eec157c266a"
ZIP = f"{BATCH}_result.zip"
HANDOFF = f"{BATCH}_handoff.zip"
T0 = 1_764_000_000.0
RELAY = f"AFP MUSE BATCH REQUEST {BATCH}"


def zip_bytes(n: int = 3) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(n):
            z.writestr(f"S00{i}.mp4", b"x" * (300_000 + i))   # > one 512 KiB slice in total
    return buf.getvalue()


GOOD = zip_bytes()


def crc_broken(data: bytes) -> bytes:
    """A ZIP whose directory is intact (is_zipfile is True) but whose first member's bytes no longer match its CRC."""
    i = data.index(b"x" * 64)
    out = data[:i] + b"y" + data[i + 1:]
    assert zipfile.is_zipfile(io.BytesIO(out)) and zipfile.ZipFile(io.BytesIO(out)).testzip() is not None
    return out


CRC_BAD = crc_broken(GOOD)


def file_event(label: str = ZIP, path: Optional[str] = None, byte_len: Any = None, missing: Any = None) -> dict:
    f = {"label": label, "path": path if path is not None else f"sandbox://workspace/{label}",
         "byte_len": len(GOOD) if byte_len is None else byte_len,
         "variants": {"original": "https://signed.example/never-used?sig=x"}}
    if missing is not None:
        f["missing"] = missing
    return {"role": "assistant", "payload": {"data": {"file": f}}}


def user_event(*names: str) -> dict:
    return {"role": "user", "payload": {"metadata": {"attachments": [{"filename": n} for n in names]}}}


class Nothing:
    async def count(self) -> int:
        return 0


class Card:
    def __init__(self, page: "Page") -> None:
        self.page = page

    async def scroll_into_view_if_needed(self) -> None:
        pass

    async def click(self, **k: Any) -> None:
        self.page.clicked = True


class Page:
    """A Muse chat after the result card was opened: no Download button. Answers the module's page scripts like the
    gateway would and records each RPC method; a challenge can be switched on at a given point."""
    url = "https://muse.example/chat"

    def __init__(self, *, sessions: Optional[List[dict]] = None, events: Optional[List[dict]] = None,
                 blob: Optional[bytes] = GOOD, challenge_on: str = "", unavailable: bool = False,
                 button: bool = False) -> None:
        self.sessions = sessions if sessions is not None else [
            {"session_id": "s_a", "snippet": RELAY, "created_at_ms": int((T0 + 5) * 1000)}]
        self.events = events if events is not None else [user_event(HANDOFF), file_event()]
        self.blob, self.challenge_on, self.unavailable, self.button = blob, challenge_on, unavailable, button
        self.calls: List[str] = []
        self.parked: Dict[str, bytes] = {}
        self.clicked = False
        self.challenge = False

    async def evaluate(self, script: str, *a: Any) -> Any:
        arg = a[0] if a else None
        if script == H.CHALLENGE_PROBE_JS:
            return {"widget": self.challenge, "text": ""}
        if script == muse_rpc._RPC_JS:
            method, params, _ms = arg
            self.calls.append(method)
            if self.unavailable:
                return {"__muse_rpc_unavailable": True}
            if method == "sessions.list":
                return {"value": {"sessions": self.sessions}}
            return {"value": {"chat_events": self.events if params["session_id"] == "s_a" else []}}
        if script == muse_rpc._RAW_OPEN_JS:
            path, _ms, key = arg
            self.calls.append("fs.raw")
            if self.challenge_on == "fs.raw":
                self.challenge = True
            if self.blob is None or path != f"workspace/{ZIP}":
                return {"size": None}
            self.parked[key] = self.blob
            return {"size": len(self.blob)}
        if script == muse_rpc._RAW_SLICE_JS:
            import base64
            key, start, end = arg
            return base64.b64encode(self.parked[key][start:end]).decode()
        if script == muse_rpc._RAW_DROP_JS:
            self.parked.pop(arg[0], None)
            return True
        return None

    def get_by_role(self, *a: Any, **k: Any) -> Any:
        return Nothing()

    def locator(self, *a: Any, **k: Any) -> Any:
        return Nothing()


@pytest.fixture
def quiet(monkeypatch: Any) -> List[Any]:
    halts: List[Any] = []
    monkeypatch.setattr(H.send_halt, "publish_halt", lambda info: halts.append(info))

    async def no_sleep(*_a: Any) -> None:
        return None
    monkeypatch.setattr(H.asyncio, "sleep", no_sleep)
    monkeypatch.delenv("MUSE_RPC_DOWNLOAD_FALLBACK", raising=False)
    return halts


def receipt(tmp: Path, **over: Any) -> Dict[str, Any]:
    rec = {"schema": "muse_dispatch_receipt/v1", "account_id": "acct-1", "handoff_zip": HANDOFF,
           "expected_result_zip": ZIP, "submitted_at": "", "submitted_epoch": T0, "chat_url": "", **over}
    rec = {k: v for k, v in rec.items() if v is not None}
    assert H.write_dispatch_receipt(tmp, rec)
    return rec


def download(tmp: Path, page: Page, **kw: Any) -> Path:
    client = object.__new__(H.HeadlessMuseClient)
    return asyncio.run(client._download_from_card(page, Card(page), tmp / ZIP, ZIP, "acct-1", **kw))


def nothing_written(tmp: Path) -> bool:
    return not (tmp / ZIP).exists() and not list(tmp.glob("*.part"))


# ---- the fallback saves the right bytes --------------------------------------------------------------------------------
def test_no_button_then_the_rpc_saves_the_exact_zip(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path)
    page = Page()
    assert download(tmp_path, page) == tmp_path / ZIP
    assert (tmp_path / ZIP).read_bytes() == GOOD
    assert not list(tmp_path.glob("*.part")) and page.parked == {}          # the parked Blob is released
    assert page.calls == ["sessions.list", "chat.history", "chat.history", "fs.raw"]
    rec = H.read_dispatch_receipt(tmp_path)
    assert rec["muse_session_id"] == "s_a" and rec["muse_session_source"] == "download_fallback"
    assert quiet == []


@pytest.mark.parametrize("message,expected", [
    ("GatewayRequestError: media request timed out: fs.raw", "GATEWAY_MEDIA_TIMEOUT"),
    ("muse_rpc: timeout fs.raw", "READ_FAILED"),
])
def test_readonly_media_failure_reports_safe_cause_and_never_writes_zip(
    tmp_path: Path, quiet: List[Any], monkeypatch: Any, message: str, expected: str,
) -> None:
    receipt(tmp_path)
    page = Page()
    async def failed_read(*args, **kwargs):
        raise muse_rpc.MuseRpcError(message + " private-provider-detail")

    monkeypatch.setattr(muse_rpc, "read_sandbox_file", failed_read)
    monkeypatch.setattr(H, "download_button_wait_seconds", lambda: 0)
    with pytest.raises(GenerationFailedException):
        download(tmp_path, page)
    assert nothing_written(tmp_path)
    text = (tmp_path / "timings.jsonl").read_text(encoding="utf8")
    row = json.loads(text)
    assert row["stage"] == "download.media" and row["status"] == expected
    assert row["reason"] == f"announced_bytes={len(GOOD)}"
    assert "private-provider-detail" not in text and HANDOFF not in text and not quiet


def test_a_session_already_in_the_receipt_skips_the_listing(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path, muse_session_id="s_a", muse_session_source="sessions.list")
    page = Page()
    download(tmp_path, page)
    assert (tmp_path / ZIP).read_bytes() == GOOD
    assert page.calls == ["chat.history", "fs.raw"]
    assert H.read_dispatch_receipt(tmp_path)["muse_session_source"] == "sessions.list"


def test_late_recovery_mode_also_gets_the_fallback(tmp_path: Path, quiet: List[Any], monkeypatch: Any) -> None:
    receipt(tmp_path)
    monkeypatch.setattr(H, "raise_if_halted", lambda *_a: None)
    download(tmp_path, Page(), honour_halt=True)
    assert (tmp_path / ZIP).read_bytes() == GOOD


# ---- the button path is untouched -----------------------------------------------------------------------------------------
def test_with_a_download_button_the_rpc_is_never_called(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path)

    class Btn:
        async def count(self) -> int:
            return 1

        @property
        def first(self) -> "Btn":
            return self

        async def click(self, **k: Any) -> None:
            pass

    class Dl:
        async def save_as(self, path: str) -> None:
            Path(path).write_bytes(GOOD)

    class Info:
        async def __aenter__(self) -> "Info":
            return self

        async def __aexit__(self, *a: Any) -> bool:
            return False

        @property
        def value(self) -> Any:
            async def _v() -> Dl:
                return Dl()
            return _v()

    class BtnPage(Page):
        def get_by_role(self, *a: Any, **k: Any) -> Any:
            return Btn()

        def expect_download(self, **k: Any) -> Info:
            return Info()

    page = BtnPage()
    download(tmp_path, page)
    assert (tmp_path / ZIP).read_bytes() == GOOD and page.calls == []


# ---- every identity failure: the original error, nothing written ---------------------------------------------------------
def fails_closed(tmp: Path, page: Page) -> None:
    with pytest.raises(GenerationFailedException, match="không thấy nút Download"):
        download(tmp, page)
    assert nothing_written(tmp)


@pytest.mark.parametrize("case,page", [
    ("no session names the batch", Page(sessions=[])),
    ("two sessions confirmed", Page(sessions=[{"session_id": "s_a", "snippet": RELAY, "created_at_ms": T0 * 1000},
                                              {"session_id": "s_a", "snippet": RELAY, "created_at_ms": T0 * 1000}])),
    ("session older than the send", Page(sessions=[{"session_id": "s_a", "snippet": RELAY,
                                                    "created_at_ms": int((T0 - 3600) * 1000)}])),
    ("handoff is another zip", Page(events=[user_event("aaaaaaaaaaaa_handoff.zip"), file_event()])),
    ("no assistant file", Page(events=[user_event(HANDOFF)])),
    ("two assistant files", Page(events=[user_event(HANDOFF), file_event(), file_event()])),
    ("label is another zip", Page(events=[user_event(HANDOFF), file_event(label=f"aaaaaaaaaaaa_result.zip")])),
    ("path is not ours", Page(events=[user_event(HANDOFF), file_event(path=f"sandbox://workspace/../x/{ZIP}")])),
    ("path is a url", Page(events=[user_event(HANDOFF), file_event(path=f"https://x/{ZIP}")])),
    ("file marked missing", Page(events=[user_event(HANDOFF), file_event(missing=True)])),
    ("byte_len not an int", Page(events=[user_event(HANDOFF), file_event(byte_len="3828471")])),
    ("byte_len zero", Page(events=[user_event(HANDOFF), file_event(byte_len=0)])),
    ("size differs from byte_len", Page(events=[user_event(HANDOFF), file_event(byte_len=len(GOOD) + 1)])),
    ("fs.raw gives no blob", Page(blob=None)),
    ("bytes are not a zip", Page(blob=b"<html>nope</html>" * 10,
                                 events=[user_event(HANDOFF), file_event(byte_len=170)])),
    ("bytes are a broken zip", Page(blob=GOOD[:-40] + b"\0" * 40)),
    ("a member fails its crc", Page(blob=CRC_BAD)),
    ("no gateway runtime", Page(unavailable=True)),
])
def test_an_identity_or_content_failure_raises_the_original_error(tmp_path: Path, quiet: List[Any], case: str,
                                                                  page: Page) -> None:
    receipt(tmp_path)
    fails_closed(tmp_path, page)


def test_no_receipt_means_no_rpc_at_all(tmp_path: Path, quiet: List[Any]) -> None:
    page = Page()
    fails_closed(tmp_path, page)
    assert page.calls == []


def test_a_receipt_without_a_handoff_name_means_no_rpc_at_all(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path, handoff_zip=None)
    page = Page()
    fails_closed(tmp_path, page)
    assert page.calls == []


def test_a_receipt_for_another_zip_means_no_rpc_at_all(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path, expected_result_zip="aaaaaaaaaaaa_result.zip")
    page = Page()
    fails_closed(tmp_path, page)
    assert page.calls == []


def test_the_kill_switch_restores_the_old_raise(tmp_path: Path, quiet: List[Any], monkeypatch: Any) -> None:
    receipt(tmp_path)
    monkeypatch.setenv("MUSE_RPC_DOWNLOAD_FALLBACK", "0")
    page = Page()
    fails_closed(tmp_path, page)
    assert page.calls == []


def test_a_broken_zip_leaves_no_part_file_and_keeps_an_existing_target_untouched(tmp_path: Path,
                                                                                 quiet: List[Any]) -> None:
    receipt(tmp_path)
    (tmp_path / ZIP).write_bytes(b"old")
    with pytest.raises(GenerationFailedException):
        download(tmp_path, Page(blob=GOOD[:-40] + b"\0" * 40))
    assert (tmp_path / ZIP).read_bytes() == b"old" and not list(tmp_path.glob("*.part"))


# ---- a challenge is a block, never a plain failure -------------------------------------------------------------------------
def test_a_challenge_during_the_read_is_a_block_and_nothing_is_saved(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path)
    with pytest.raises(BlockedException):
        download(tmp_path, Page(challenge_on="fs.raw"))
    assert len(quiet) == 1 and nothing_written(tmp_path)


@pytest.mark.parametrize("on", ["sessions.list", "chat.history"])
def test_a_challenge_that_breaks_an_identity_call_is_a_block(tmp_path: Path, quiet: List[Any], on: str) -> None:
    receipt(tmp_path)

    class BreakingPage(Page):
        async def evaluate(self, script: str, *a: Any) -> Any:
            if script == muse_rpc._RPC_JS and a[0][0] == on:
                self.calls.append(on)
                self.challenge = True
                raise RuntimeError("gateway gone")
            return await super().evaluate(script, *a)

    page = BreakingPage()
    with pytest.raises(BlockedException):
        download(tmp_path, page)
    assert len(quiet) == 1 and "fs.raw" not in page.calls and nothing_written(tmp_path)


def test_a_challenge_with_a_failed_proof_is_a_block(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path)

    class LatePage(Page):
        async def evaluate(self, script: str, *a: Any) -> Any:
            if script == muse_rpc._RPC_JS and a[0][0] == "chat.history":
                self.challenge = True             # shown while the history is read; the proof then fails
            return await super().evaluate(script, *a)

    page = LatePage(events=[user_event(HANDOFF)])
    with pytest.raises(BlockedException):
        download(tmp_path, page)
    assert "fs.raw" not in page.calls and nothing_written(tmp_path)


def test_a_crc_broken_zip_keeps_an_existing_target_untouched(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path)
    (tmp_path / ZIP).write_bytes(b"old")
    with pytest.raises(GenerationFailedException):
        download(tmp_path, Page(blob=CRC_BAD))
    assert (tmp_path / ZIP).read_bytes() == b"old" and not list(tmp_path.glob("*.part"))


def test_a_challenge_after_opening_the_card_never_reaches_the_rpc(tmp_path: Path, quiet: List[Any]) -> None:
    receipt(tmp_path)

    class ChallengePage(Page):
        async def evaluate(self, script: str, *a: Any) -> Any:
            if script == H.CHALLENGE_PROBE_JS:
                return {"widget": self.clicked, "text": ""}
            return await super().evaluate(script, *a)

    page = ChallengePage()
    with pytest.raises(BlockedException):
        download(tmp_path, page)
    assert page.calls == [] and nothing_written(tmp_path)


def test_a_machine_wide_halt_stops_the_fallback_before_the_read(tmp_path: Path, quiet: List[Any],
                                                               monkeypatch: Any) -> None:
    receipt(tmp_path)
    page = Page()
    seen: List[str] = []

    def halted(*_a: Any) -> None:
        seen.append("gate")
        if "chat.history" in page.calls:          # the halt lands while the identity is being proven
            raise H.HaltedException("halted")
    monkeypatch.setattr(H, "raise_if_halted", halted)
    with pytest.raises(H.HaltedException):
        download(tmp_path, page, honour_halt=True)
    assert "fs.raw" not in page.calls and nothing_written(tmp_path)


# ---- the read primitive and the allowlist ----------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["workspace/../secret.zip", "/workspace/a.zip", "workspace/a/b.zip", "other/a.zip",
                                  "sandbox://workspace/a.zip", "workspace/", "workspace/a zip.zip"])
def test_read_sandbox_file_refuses_a_path_outside_the_grammar(path: str) -> None:
    page = Page()
    with pytest.raises(muse_rpc.MuseRpcError):
        asyncio.run(muse_rpc.read_sandbox_file(page, path, expected_size=10))
    assert page.calls == []


def test_fs_raw_is_only_reachable_through_the_read_primitive() -> None:
    assert "fs.raw" not in muse_rpc.READ_METHODS
    with pytest.raises(muse_rpc.MuseRpcError):
        asyncio.run(muse_rpc.rpc_read(Page(), "fs.raw", {"path": f"workspace/{ZIP}"}))
    src = inspect.getsource(muse_rpc)
    literals = set(re.findall(r"['\"]([a-z_]+\.[a-z_]+)['\"]", src))
    assert literals <= {"sessions.list", "chat.history", "fs.raw"}, literals
    assert "'fs.raw'" in muse_rpc._RAW_OPEN_JS and "fs.raw" not in muse_rpc._RPC_JS
    assert "sendRequest" not in muse_rpc._RAW_SLICE_JS and "sendRequest" not in muse_rpc._RAW_DROP_JS


def test_the_signed_url_is_never_read() -> None:
    src = (inspect.getsource(muse_rpc) + inspect.getsource(H.HeadlessMuseClient._rpc_fallback_download)
           + inspect.getsource(H.HeadlessMuseClient._rpc_fallback_attempt))
    assert "variants" not in src and "original" not in src and "http" not in src


@pytest.mark.parametrize("sessions", [[], [{"session_id": "s_a", "snippet": "another batch", "created_at_ms": 0}]])
def test_a_halt_raised_while_the_proof_fails_is_a_halt(tmp_path: Path, quiet: List[Any], monkeypatch: Any,
                                                       sessions: List[dict]) -> None:
    receipt(tmp_path)
    page = Page(sessions=sessions)

    def halted(*_a: Any) -> None:
        if "sessions.list" in page.calls:         # the halt lands during the lookup that finds no session
            raise H.HaltedException("halted")
    monkeypatch.setattr(H, "raise_if_halted", halted)
    with pytest.raises(H.HaltedException):
        download(tmp_path, page, honour_halt=True)
    assert "fs.raw" not in page.calls and nothing_written(tmp_path)


@pytest.mark.parametrize("epoch", ["not-a-number", [1, 2], {"t": 1}])
def test_a_malformed_submitted_epoch_raises_the_original_error(tmp_path: Path, quiet: List[Any], epoch: Any) -> None:
    receipt(tmp_path, submitted_epoch=epoch)
    page = Page()
    fails_closed(tmp_path, page)
    assert "fs.raw" not in page.calls


def test_primary_persistent_session_with_your_files_path_succeeds(tmp_path: Path, quiet: List[Any]) -> None:
    class PrimaryPage(Page):
        async def evaluate(self, script: str, *a: Any) -> Any:
            arg = a[0] if a else None
            if script == muse_rpc._RPC_JS and isinstance(arg, list) and arg[0] == "chat.history":
                assert arg[1].get("limit", 0) >= 1000
            if script == muse_rpc._RAW_OPEN_JS and isinstance(arg, list) and arg[0] == f"workspace/your_files/{ZIP}":
                self.calls.append("fs.raw")
                self.parked[arg[2]] = self.blob
                return {"size": len(self.blob)}
            return await super().evaluate(script, *a)

    receipt(tmp_path)
    page = PrimaryPage(
        sessions=[{"session_id": "s_a", "snippet": "assistant reply", "created_at_ms": int((T0 - 7200) * 1000),
                   "is_primary": True}],
        events=[user_event(HANDOFF), file_event(path=f"sandbox://workspace/your_files/{ZIP}")],
    )
    assert download(tmp_path, page) == tmp_path / ZIP
    assert (tmp_path / ZIP).read_bytes() == GOOD


def test_wait_chat_ready_polls_until_hydrated(monkeypatch: Any) -> None:
    c = object.__new__(H.HeadlessMuseClient)
    checks = []

    async def fast_sleep(*_a: Any) -> None:
        return None

    async def no_err(*_a: Any, **_k: Any) -> None:
        return None

    async def ready(*_a: Any, **_k: Any) -> bool:
        checks.append(1)
        return len(checks) >= 3

    monkeypatch.setattr(H.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(c, "_check_page_errors", no_err)
    monkeypatch.setattr(c, "_is_chat_ready", ready)
    assert asyncio.run(c._wait_chat_ready(object(), "acct-1")) is True
    assert len(checks) == 3


def test_wait_chat_ready_extends_past_ssr_prehydration_shell(monkeypatch: Any) -> None:
    c = object.__new__(H.HeadlessMuseClient)
    pre_calls = []

    class PrehydratePage:
        async def evaluate(self, _script: str) -> bool:
            pre_calls.append(1)
            return len(pre_calls) < 11

    async def fast_sleep(*_a: Any) -> None:
        return None

    async def no_err(*_a: Any, **_k: Any) -> None:
        return None

    async def ssr_ready(*_a: Any, **_k: Any) -> bool:
        return True

    monkeypatch.setattr(H.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(c, "_check_page_errors", no_err)
    monkeypatch.setattr(c, "_is_chat_ready", ssr_ready)
    assert asyncio.run(c._wait_chat_ready(PrehydratePage(), "acct-1", polls=7, max_hydration_polls=15)) is True
    assert len(pre_calls) == 11


def test_readonly_ignore_quota_and_download_timeout(monkeypatch: Any) -> None:
    assert H.download_timeout_ms({}) == 600000
    assert H.download_timeout_ms({H.DOWNLOAD_TIMEOUT_MS_ENV: "420000"}) == 420000

    class QuotaLoc:
        async def inner_text(self, **_k: Any) -> str:
            return "video limit for the last 24 hours"

    class QuotaPage:
        def __init__(self, widget: bool = False) -> None:
            self.widget = widget

        async def evaluate(self, script: str, *_a: Any) -> Any:
            if script == H.CHALLENGE_PROBE_JS:
                return {"widget": self.widget, "text": ""}
            return None

        def locator(self, _sel: str) -> Any:
            return QuotaLoc()

    # Default context still raises QuotaExceededException
    with pytest.raises(H.QuotaExceededException):
        asyncio.run(H.HeadlessMuseClient._check_page_errors(QuotaPage(), "acct-1"))

    # Read-only recovery context ignores quota-in-chat-text while keeping BlockedException active
    async def check_readonly(widget: bool) -> None:
        tok = H._READONLY_IGNORE_QUOTA.set(True)
        try:
            await H.HeadlessMuseClient._check_page_errors(QuotaPage(widget=widget), "acct-1")
        finally:
            H._READONLY_IGNORE_QUOTA.reset(tok)

    monkeypatch.setattr(H, "trip_block", lambda reason, *_a: BlockedException(reason))
    asyncio.run(check_readonly(False))
    with pytest.raises(BlockedException):
        asyncio.run(check_readonly(True))
