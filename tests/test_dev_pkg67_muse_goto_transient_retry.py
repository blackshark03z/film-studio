from __future__ import annotations

import asyncio
import pytest

from muse_studio.core.headless_muse_client import HeadlessMuseClient


def test_goto_with_retry_recovers_from_single_transient_timeout() -> None:
    calls: list[tuple[str, int, str]] = []

    class FakePage:
        async def goto(self, url: str, *, timeout: int, wait_until: str) -> None:
            calls.append((url, timeout, wait_until))
            if len(calls) == 1:
                raise TimeoutError("Page.goto: Timeout 45000ms exceeded.")

    asyncio.run(
        HeadlessMuseClient._goto_with_retry(
            FakePage(), "https://muse.ai/", timeout_ms=45000, retries=1, retry_sleep_s=0.01
        )
    )
    assert len(calls) == 2
    assert calls[0] == ("https://muse.ai/", 45000, "domcontentloaded")
    assert calls[1] == ("https://muse.ai/", 60000, "domcontentloaded")


def test_goto_with_retry_does_not_swallow_non_transient_errors() -> None:
    calls = 0

    class BrokenPage:
        async def goto(self, url: str, *, timeout: int, wait_until: str) -> None:
            nonlocal calls
            calls += 1
            raise ValueError("Invalid URL protocol")

    with pytest.raises(ValueError, match="Invalid URL protocol"):
        asyncio.run(
            HeadlessMuseClient._goto_with_retry(
                BrokenPage(), "bad://url", timeout_ms=45000, retries=1, retry_sleep_s=0.01
            )
        )
    assert calls == 1


def test_start_fresh_chat_staticmethod_falls_back_to_goto_with_retry(monkeypatch) -> None:
    visited: list[str] = []

    async def fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    class FakePage:
        def locator(self, _sel: str):
            raise RuntimeError("no button")

        async def goto(self, url: str, *, timeout: int, wait_until: str) -> None:
            visited.append(url)

    asyncio.run(HeadlessMuseClient._start_fresh_chat(FakePage(), "https://muse.ai/"))
    assert visited == ["https://muse.ai/"]
