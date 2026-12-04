"""Unit tests for `film_pipeline.providers.flow_rate_guard`."""
from __future__ import annotations

from pathlib import Path
import pytest

from film_pipeline.production import halt as H
from film_pipeline.providers import flow_rate_guard as FRG


def test_verify_single_flow_tab_rejects_multi_tab_burst():
    tabs = FRG.verify_single_flow_tab(
        ["chrome://newtab/", "https://flow.google.com/project/abc-123"]
    )
    assert tabs == ["https://flow.google.com/project/abc-123"]

    with pytest.raises(RuntimeError, match="MULTI_TAB_FORBIDDEN"):
        FRG.verify_single_flow_tab(
            [
                "https://flow.google.com/project/abc-123",
                "https://flow.google.com/project/abc-123",
            ]
        )


def test_acquire_endpoint_lock_blocks_concurrent_caller(tmp_path: Path):
    ep = "http://127.0.0.1:9333"
    with FRG.acquire_endpoint_lock(ep, state_dir=tmp_path, timeout_s=0.1):
        with pytest.raises(RuntimeError, match="FLOW_CONCURRENT_SESSION_REFUSED"):
            with FRG.acquire_endpoint_lock(ep, state_dir=tmp_path, timeout_s=0.05):
                pass


def test_enforce_send_rate_limit_cooldown_and_hourly_cap(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    ep = "http://127.0.0.1:9444"
    clock = [1_000_000.0]
    slept: list[float] = []

    def now_fn() -> float:
        return clock[0]

    def sleep_fn(dt: float) -> None:
        slept.append(dt)
        clock[0] += dt

    r1 = FRG.enforce_send_rate_limit(
        ep, min_interval_s=60.0, max_hourly_sends=3, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
    )
    assert r1["allowed"] is True and r1["waited_s"] == 0.0

    # 10s later -> 50s remaining (> 25s max_inline_wait_s) -> refused immediately
    clock[0] += 10.0
    with pytest.raises(RuntimeError, match="FLOW_COOLDOWN_ACTIVE"):
        FRG.enforce_send_rate_limit(
            ep, min_interval_s=60.0, max_hourly_sends=3, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
        )

    # 40s more (total 50s elapsed -> 10s remaining <= 25s) -> waits deterministically 10s and allows
    clock[0] += 40.0
    r2 = FRG.enforce_send_rate_limit(
        ep, min_interval_s=60.0, max_hourly_sends=3, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
    )
    assert r2["waited_s"] == 10.0 and slept == [10.0]

    clock[0] += 65.0
    FRG.enforce_send_rate_limit(
        ep, min_interval_s=60.0, max_hourly_sends=3, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
    )

    # 4th send within the same hour hits max_hourly_sends=3
    clock[0] += 65.0
    with pytest.raises(RuntimeError, match="FLOW_HOURLY_CAP_REACHED"):
        FRG.enforce_send_rate_limit(
            ep, min_interval_s=60.0, max_hourly_sends=3, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
        )


def test_check_warning_text_sets_halt_immediately(tmp_path: Path, monkeypatch):
    halt_file = tmp_path / "halt_warn.json"
    monkeypatch.setenv("AFP_HALT_FILE", str(halt_file))
    with pytest.raises(RuntimeError, match="ACCOUNT_WARNING_OR_CAPTCHA"):
        FRG.check_warning_text_and_halt("Chúng tôi nhận thấy có hoạt động bất thường nào đó trên tài khoản.")
    assert H.is_halted() is True
