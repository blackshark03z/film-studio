"""Dev Package #21: Live quota surface isolation vs historical chat scrollback."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from typing import Any, Dict, Optional

import pytest

from muse_studio.core import headless_muse_client as HMC
from muse_studio.core.headless_muse_client import (
    HeadlessMuseClient,
    QuotaExceededException,
    _LIVE_QUOTA_SURFACE_JS,
    _READONLY_IGNORE_QUOTA,
    _SEND_QUOTA_SCOPE,
)


class _DummyLocator:
    def __init__(self, body_text: str) -> None:
        self._body_text = body_text

    async def inner_text(self, timeout: int = 2000) -> str:
        return self._body_text


class _SurfacePage:
    def __init__(self, body_text: str, surface: Optional[Dict[str, Any]]) -> None:
        self._body_text = body_text
        self._surface = surface

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if script == HMC.CHALLENGE_PROBE_JS:
            return None
        if script == _LIVE_QUOTA_SURFACE_JS:
            return self._surface
        return None

    def locator(self, selector: str) -> _DummyLocator:
        assert selector == "body"
        return _DummyLocator(self._body_text)


def test_matched_quota_marker_preserves_exact_24h_marker_and_ignores_outages() -> None:
    assert (
        HeadlessMuseClient.matched_quota_marker(
            "Sorry, Account video limit for the last 24 hours reached."
        )
        == "video limit for the last 24 hours"
    )
    assert HeadlessMuseClient.matched_quota_marker("HTTP 429 Too Many Requests") == "http 429"
    assert HeadlessMuseClient.matched_quota_marker("upstream_unavailable — HTTP 429") is None
    assert HeadlessMuseClient.matched_quota_marker("Generation did not complete (limit reached)") is None
    assert HeadlessMuseClient.matched_quota_marker("Rendering 5 keyframes...") is None


def test_pre_enter_ignores_historical_scrollback_quota_but_catches_live_chrome() -> None:
    old_scrollback = (
        "Yesterday\n"
        "Account video limit for the last 24 hours reached.\n"
        "HTTP 429: limit reached on previous batch_099.\n"
    )
    tok = _SEND_QUOTA_SCOPE.set(
        {
            "submitted": False,
            "anchor": "e08atb01_s01",
            "handoff_name": "e08atb01_s01_kf_handoff.zip",
            "pre_enter_lines": None,
            "relay_lines": set(),
        }
    )
    try:
        # 1. Clean composer + historical quota scrollback -> MUST NOT raise!
        clean_page = _SurfacePage(
            body_text=old_scrollback,
            surface={
                "has_composer": True,
                "anchor_found": False,
                "chrome": "Message Muse\ne08atb01_s01_kf_handoff.zip",
                "body": old_scrollback,
                "post_anchor": "",
            },
        )
        asyncio.run(HeadlessMuseClient._check_page_errors(clean_page, "acc_test"))

        # 2. Live quota banner in composer/toast chrome -> MUST raise with exact marker!
        live_banner_page = _SurfacePage(
            body_text=old_scrollback,
            surface={
                "has_composer": True,
                "anchor_found": False,
                "chrome": "You are out of usage · Resets 9:00 PM",
                "body": old_scrollback,
                "post_anchor": "",
            },
        )
        with pytest.raises(QuotaExceededException) as exc_info:
            asyncio.run(HeadlessMuseClient._check_page_errors(live_banner_page, "acc_test"))
        assert "out of usage" in str(exc_info.value).lower()

        # 3. Full-page quota wall with no composer -> MUST raise from top body text!
        wall_page = _SurfacePage(
            body_text="Daily limit reached for this account.",
            surface={
                "has_composer": False,
                "anchor_found": False,
                "chrome": "",
                "body": "Daily limit reached for this account.",
                "post_anchor": "",
            },
        )
        with pytest.raises(QuotaExceededException) as wall_exc:
            asyncio.run(HeadlessMuseClient._check_page_errors(wall_page, "acc_test"))
        assert "limit" in str(wall_exc.value).lower()
    finally:
        _SEND_QUOTA_SCOPE.reset(tok)


def test_post_enter_distinguishes_old_scrollback_from_new_24h_video_reply() -> None:
    pre_body = "Yesterday\nAccount video limit for the last 24 hours reached.\nOld turn complete."
    pre_lines = {ln.strip().lower() for ln in pre_body.splitlines() if ln.strip()}
    tok = _SEND_QUOTA_SCOPE.set(
        {
            "submitted": True,
            "anchor": "e08atb01_v05",
            "handoff_name": "e08atb01_v05_handoff.zip",
            "pre_enter_lines": pre_lines,
            "relay_lines": {"please process e08atb01_v05_result.zip"},
        }
    )
    try:
        # 1. Before user bubble mounts (`anchor_found=False`), old lines do NOT raise:
        pending_mount_page = _SurfacePage(
            body_text=pre_body + "\nPlease process e08atb01_v05_result.zip",
            surface={
                "has_composer": True,
                "anchor_found": False,
                "chrome": "",
                "body": pre_body + "\nPlease process e08atb01_v05_result.zip",
                "post_anchor": "",
            },
        )
        asyncio.run(HeadlessMuseClient._check_page_errors(pending_mount_page, "acc_test"))

        # 2. After user bubble mounts (`anchor_found=True`), even a newly virtualized line ABOVE anchor does NOT raise
        # while post_anchor is clean:
        mounted_clean_page = _SurfacePage(
            body_text="Earlier virtualized: HTTP 429\n" + pre_body + "\ne08atb01_v05_handoff.zip\nWorking on scenes...",
            surface={
                "has_composer": True,
                "anchor_found": True,
                "chrome": "",
                "body": "Earlier virtualized: HTTP 429\n" + pre_body + "\ne08atb01_v05_handoff.zip\nWorking on scenes...",
                "post_anchor": "\nWorking on scenes...",
            },
        )
        asyncio.run(HeadlessMuseClient._check_page_errors(mounted_clean_page, "acc_test"))

        # 3. Genuine Muse 24h video quota reply AFTER our batch anchor -> MUST raise with exact 24h marker!
        reply_quota_page = _SurfacePage(
            body_text=pre_body + "\ne08atb01_v05_handoff.zip\nAccount video limit for the last 24 hours reached.",
            surface={
                "has_composer": True,
                "anchor_found": True,
                "chrome": "",
                "body": pre_body + "\ne08atb01_v05_handoff.zip\nAccount video limit for the last 24 hours reached.",
                "post_anchor": "\nAccount video limit for the last 24 hours reached.",
            },
        )
        with pytest.raises(QuotaExceededException) as q_exc:
            asyncio.run(HeadlessMuseClient._check_page_errors(reply_quota_page, "acc_test"))
        assert "video limit for the last 24 hours" in str(q_exc.value).lower()
    finally:
        _SEND_QUOTA_SCOPE.reset(tok)


def test_legacy_fallback_and_readonly_ignore_quota() -> None:
    # Outside _SEND_QUOTA_SCOPE, falls back to body.inner_text() and still includes matched marker.
    fallback_page = _SurfacePage(
        body_text="Error: HTTP 429 rate limit",
        surface=None,
    )
    with pytest.raises(QuotaExceededException) as exc_info:
        asyncio.run(HeadlessMuseClient._check_page_errors(fallback_page, "acc_test"))
    assert "http 429" in str(exc_info.value).lower()

    ro_tok = _READONLY_IGNORE_QUOTA.set(True)
    try:
        asyncio.run(HeadlessMuseClient._check_page_errors(fallback_page, "acc_test"))
    finally:
        _READONLY_IGNORE_QUOTA.reset(ro_tok)


def test_live_quota_surface_js_does_not_climb_from_form_into_main_scrollback() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    harness = f"""
const fn = {_LIVE_QUOTA_SURFACE_JS.strip()};
const ta = {{
  tagName: 'TEXTAREA',
  value: 'Relay prompt text',
  innerText: '',
  closest: (sel) => sel === 'form' ? form : null,
}};
const scrollHistory = {{
  tagName: 'DIV',
  scrollHeight: 2400,
  clientHeight: 600,
  innerText: 'Yesterday\\nAccount video limit for the last 24 hours reached.\\nHTTP 429',
  querySelector: () => null,
}};
const form = {{
  tagName: 'FORM',
  innerText: 'Attach file\\nSend',
  previousElementSibling: scrollHistory,
}};
const mainEl = {{
  tagName: 'MAIN',
  innerText: scrollHistory.innerText + '\\ne08atb01_s01_kf_handoff.zip\\nGenerating images...',
}};
form.parentElement = mainEl;
ta.parentElement = form;
global.document = {{
  body: {{ tagName: 'BODY', innerText: mainEl.innerText }},
  querySelector: (sel) => {{
    if (sel.includes('textarea')) return ta;
    if (sel === 'main') return mainEl;
    return null;
  }},
  querySelectorAll: () => [],
}};
const out = fn({{ anchor: 'e08atb01_s01', handoff: 'e08atb01_s01_kf_handoff.zip' }});
console.log(JSON.stringify(out));
"""
    proc = subprocess.run([node, "-e", harness], capture_output=True, text=True, check=True, timeout=10)
    out = json.loads(proc.stdout.strip())
    assert out["has_composer"] is True
    assert out["anchor_found"] is True
    assert "video limit" not in out["chrome"].lower()
    assert "http 429" not in out["chrome"].lower()
    assert "generating images" in out["post_anchor"].lower()
