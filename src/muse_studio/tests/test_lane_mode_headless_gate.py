"""STUDIO_LANE_MODE=1: the headless client's pre-submit gate refuses a real send without a lease_guard (no broker CHECK_GO).

A fake page records every keystroke, so "no Enter" is checked directly. No browser, no network."""
import asyncio
from pathlib import Path

import pytest

from muse_studio.core import headless_muse_client as hmc
from muse_studio.core.headless_muse_client import HeadlessMuseClient
from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_lane_broker_gate import FakeBridge, R, gate_of
from muse_studio.tests.test_review6_fixes import _FakeAccounts, _FakePage


def _dispatch(tmp_path: Path, monkeypatch, lease_guard):
    real_sleep = asyncio.sleep

    async def fast_sleep(*a, **k):
        await real_sleep(0)

    async def noop(*a, **k):
        return None

    async def ready(*a, **k):
        return True

    monkeypatch.setattr(hmc.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(HeadlessMuseClient, "_start_fresh_chat", staticmethod(noop))
    monkeypatch.setattr(HeadlessMuseClient, "_check_page_errors", classmethod(lambda cls, p, *a, **k: noop()))
    monkeypatch.setattr(HeadlessMuseClient, "_is_chat_ready", staticmethod(ready))
    page = _FakePage()
    client = HeadlessMuseClient(_FakeAccounts())
    client.enable_warm_pool(True)
    client._warm_sessions["acc_x"] = (None, None, page)
    zp = tmp_path / "h.zip"
    zp.write_bytes(b"x")
    try:
        asyncio.run(client._dispatch_zip_and_wait_result("acc_x", zp, "msg", tmp_path / "r.zip", timeout_seconds=0,
                                                         lease_guard=lease_guard))
    except Exception as exc:   # past the gate the fake page has no result card: any later error is fine here
        return page, exc
    return page, None


def test_lane_mode_without_lease_guard_is_refused_before_enter(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    page, exc = _dispatch(tmp_path, monkeypatch, None)
    assert isinstance(exc, hmc.LeaseLostException) and "LANE_MODE_STANDALONE_REFUSED" in str(exc), exc
    assert "press:Enter" not in page.events and not getattr(exc, "submitted", False)


@pytest.mark.parametrize("plain", [lambda: True, lambda: False])
def test_lane_mode_with_a_plain_callable_guard_is_refused_before_enter(tmp_path, monkeypatch, plain):
    """Codex R3 #1: a non-broker callback must not stand in for CHECK_GO."""
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    page, exc = _dispatch(tmp_path, monkeypatch, plain)
    assert isinstance(exc, hmc.LeaseLostException) and "LANE_MODE_STANDALONE_REFUSED" in str(exc), exc
    assert "press:Enter" not in page.events


def test_lane_mode_with_a_broker_guard_that_says_go_reaches_enter(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    bridge = FakeBridge()
    page, exc = _dispatch(tmp_path, monkeypatch, lp.BrokerLeaseGuard(gate_of(bridge), lambda: True))
    assert "press:Enter" in page.events
    assert "LANE_MODE_STANDALONE_REFUSED" not in str(exc)
    assert [c["fn"] for c in bridge.calls] == ["check"]


def test_lane_mode_with_a_broker_guard_that_refuses_never_presses_enter(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    bridge = FakeBridge(check=R("NOT_SENT_PROVEN", "NOT_GO"))
    page, exc = _dispatch(tmp_path, monkeypatch, lp.BrokerLeaseGuard(gate_of(bridge), lambda: True))
    assert isinstance(exc, hmc.LeaseLostException) and "press:Enter" not in page.events


def test_broker_lease_guard_needs_a_real_broker_gate():
    with pytest.raises(TypeError):
        lp.BrokerLeaseGuard(object(), lambda: True)


def test_without_lane_mode_a_missing_lease_guard_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDIO_LANE_MODE", raising=False)
    page, exc = _dispatch(tmp_path, monkeypatch, None)
    assert "press:Enter" in page.events
    assert "LANE_MODE_STANDALONE_REFUSED" not in str(exc)


def test_simulated_batches_never_reach_the_gate_in_lane_mode(tmp_path, monkeypatch):
    """simulate=True takes the synthetic-zip branch of generate_*_batch: no page, no gate, no Enter."""
    monkeypatch.setenv("STUDIO_LANE_MODE", "1")
    reached = []

    async def boom(*a, **k):
        reached.append(True)

    monkeypatch.setattr(HeadlessMuseClient, "_dispatch_zip_and_wait_result", boom)
    monkeypatch.setattr(HeadlessMuseClient, "_simulate_keyframe_zip", staticmethod(lambda *a, **k: None))

    def fail_unpack(*a, **k):
        raise RuntimeError("stop after the simulate branch")

    monkeypatch.setattr(hmc.BatchPackager, "unpack_keyframe_result", staticmethod(fail_unpack))
    monkeypatch.setattr(hmc.BatchPackager, "create_keyframe_handoff", staticmethod(lambda *a, **k: (Path("z"), "m")))
    client = HeadlessMuseClient(_FakeAccounts())
    with pytest.raises(RuntimeError, match="stop after the simulate branch"):
        asyncio.run(client.generate_keyframes_batch("acc_x", [], "B1", tmp_path, simulate=True))
    assert reached == []
