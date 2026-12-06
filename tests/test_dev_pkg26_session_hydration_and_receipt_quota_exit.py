"""Dev Package #26:
1. `HeadlessMuseClient._wait_for_session_chat_ready`: waits for SPA composer hydration after `domcontentloaded`
   (preventing false `NEEDS_LOGIN` throws when a valid proxy session takes >2.0s to mount `<textarea>`), while
   returning `False` early on genuine login/auth redirects or onboarding screens.
2. `HeadlessMuseClient.matched_quota_marker` + `lane_producer.exit_code_for`: recognizes VM-packaged 24h video
   budget receipts (`"media generation did not complete; daily video limit for the last 24 hours reached (429)"`
   and `"video_daily_budget_exhausted"`) as `EXIT_QUOTA_OUT` (`8`) when 0 clips passed so `lane_intake` parks the
   account cleanly instead of spinning every 60s, while preserving `OUTAGE_MARKERS` on real 502/503 outages.
"""

from __future__ import annotations

import asyncio
from typing import Any, List

from muse_studio.core import headless_muse_client as HMC
from muse_studio.core import lane_producer as LP
from muse_studio.core.headless_muse_client import HeadlessMuseClient


class _HydratingLocator:
    def __init__(self, text_fn) -> None:
        self._text_fn = text_fn

    async def inner_text(self, timeout: int = 2000) -> str:
        return self._text_fn()


class _HydratingPage:
    def __init__(self, *, ready_on_poll: int = 3, url: str = "https://muse.ai/", body: str = "Loading workspace...") -> None:
        self.url = url
        self._body = body
        self.polls = 0
        self._ready_on_poll = ready_on_poll

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        return None

    def locator(self, selector: str) -> _HydratingLocator:
        return _HydratingLocator(lambda: self._body)


def test_session_chat_ready_waits_for_slow_spa_hydration_and_exits_early_on_login_wall(monkeypatch) -> None:
    client = object.__new__(HeadlessMuseClient)
    page = _HydratingPage(ready_on_poll=3)

    async def _fake_ready(p: Any, allow_onboarding_pending: bool = False) -> bool:
        p.polls += 1
        return p.polls >= p._ready_on_poll

    monkeypatch.setattr(HeadlessMuseClient, "_is_chat_ready", staticmethod(_fake_ready))
    assert asyncio.run(client._wait_for_session_chat_ready(page, "acc_test", max_wait_s=6.0)) is True
    assert page.polls == 3

    # Genuine login redirect returns False without hanging forever
    login_page = _HydratingPage(ready_on_poll=999, url="https://muse.ai/login", body="Sign in to continue")
    assert asyncio.run(client._wait_for_session_chat_ready(login_page, "acc_test", max_wait_s=5.0)) is False


def test_vm_receipt_24h_video_limit_with_generation_prefix_maps_to_exit_quota_out() -> None:
    # Real VM receipt from job aa66651e35ff: starts with "media generation did not complete;" AND carries 24h limit!
    vm_reason = "media generation did not complete; daily video limit for the last 24 hours reached (429) - no video was produced"
    assert HeadlessMuseClient.matched_quota_marker(vm_reason) == "video limit for the last 24 hours"
    assert HeadlessMuseClient.is_quota_out_text(vm_reason) is True

    # Real VM receipt from job 2d9ad8544b34:
    vm_reason_2 = "media.generate_video returned a quota warning (429 video_daily_budget_exhausted: video limit for the last 24 hours reached)"
    assert HeadlessMuseClient.is_quota_out_text(vm_reason_2) is True

    # Generic outage strings remain False!
    assert HeadlessMuseClient.is_quota_out_text("Generation did not complete, please try again") is False
    assert HeadlessMuseClient.is_quota_out_text("upstream_unavailable: HTTP 503; rate limit reached") is False

    # 0-pass INCOMPLETE lane_result with VM quota receipt -> EXIT_QUOTA_OUT (8)
    incomplete_quota_res = {
        "status": "INCOMPLETE",
        "reason": "SLOTS_NOT_ALL_RESULT",
        "passed_count": 0,
        "halted": None,
        "halt_publication": None,
        "children": [
            {"slot_id": "SHOT_001_CH01", "custody": "FAILED_TERMINAL", "reason": vm_reason},
            {"slot_id": "SHOT_002_CH01", "custody": "FAILED_TERMINAL", "reason": "Not attempted: stop-at-quota-warnings"},
        ],
    }
    assert LP.exit_code_for(incomplete_quota_res) == LP.EXIT_QUOTA_OUT

    # Partial batch where 1 clip succeeded (`passed_count == 1` / `custody == RESULT`) stays EXIT_INCOMPLETE so clip registers!
    partial_res = {
        **incomplete_quota_res,
        "passed_count": 1,
        "children": [
            {"slot_id": "SHOT_001_CH01", "custody": "RESULT", "reason": "RESULT_RECEIVED"},
            {"slot_id": "SHOT_002_CH01", "custody": "FAILED_TERMINAL", "reason": vm_reason},
        ],
    }
    assert LP.exit_code_for(partial_res) == LP.EXIT_INCOMPLETE
