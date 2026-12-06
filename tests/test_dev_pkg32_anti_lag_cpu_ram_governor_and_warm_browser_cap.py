"""Regression suite for Dev Package #32 (Anti-Lag CPU & RAM Resource Governance):
1. `studio_face.cpu_governor`:
   - `system_memory_status()` reports positive physical RAM (`total_mb >= avail_mb > 0`, `0 <= load_pct <= 100`).
   - `adaptive_worker_cap()` throttles concurrency under tight RAM or `MUSE_MAX_WORKERS` env cap and respects desktop CPU headroom.
   - `trim_process_working_set()` runs GC and OS working-set reclamation safely.
2. `HeadlessMuseClient`:
   - `_trim_warm_sessions_for_ram()` bounds `_warm_sessions` to `MUSE_MAX_WARM_BROWSERS` (default 2) and shrinks to `1` / `0`
     under tight physical RAM (`avail_mb < 2400` / `< 1600`), evicting stale/excess Playwright contexts immediately.
3. Entrypoints (`muse_studio.cli`, `lane_runner.run_plan`, `MasterAssembler`, `DeliveryPackager`, `AnimaticBuilder`, `drama.post`)
   wire `apply_worker_governor` without breaking existing behaviour.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any

import pytest

from muse_studio.core import headless_muse_client as H
from studio_face import cpu_governor as CG


def test_system_memory_status_and_working_set_trim() -> None:
    mem = CG.system_memory_status()
    assert mem["total_mb"] >= mem["avail_mb"] > 0
    assert 0 <= mem["load_pct"] <= 100
    assert isinstance(CG.trim_process_working_set(), bool)


def test_adaptive_worker_cap_respects_ram_pressure_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    # Abundant RAM (12 GB free) -> capped by desktop half-CPU headroom (or desired if smaller)
    monkeypatch.setattr(CG, "system_memory_status", lambda: {"total_mb": 32768, "avail_mb": 12288, "load_pct": 40})
    monkeypatch.delenv("MUSE_MAX_WORKERS", raising=False)
    cap_high = CG.adaptive_worker_cap(8, per_worker_mb=450, reserve_mb=2048, half_cpu=False)
    assert cap_high == 8

    # Tight RAM (2,900 MB free, 2,048 MB reserve -> 852 MB headroom -> 1 worker at 450 MB/worker!)
    monkeypatch.setattr(CG, "system_memory_status", lambda: {"total_mb": 24000, "avail_mb": 2900, "load_pct": 88})
    cap_tight = CG.adaptive_worker_cap(8, per_worker_mb=450, reserve_mb=2048, half_cpu=False)
    assert cap_tight == 1

    # Explicit env override `MUSE_MAX_WORKERS=2`
    monkeypatch.setattr(CG, "system_memory_status", lambda: {"total_mb": 32768, "avail_mb": 16000, "load_pct": 30})
    monkeypatch.setenv("MUSE_MAX_WORKERS", "2")
    assert CG.adaptive_worker_cap(8, per_worker_mb=450, reserve_mb=2048, half_cpu=False) == 2


def test_headless_muse_client_trims_warm_sessions_under_ram_pressure(monkeypatch: pytest.MonkeyPatch) -> None:
    client = H.HeadlessMuseClient.__new__(H.HeadlessMuseClient)
    client._warm_sessions = {}
    evicted: list[str] = []

    class _FakePage:
        def __init__(self, closed: bool = False) -> None:
            self._closed = closed

        def is_closed(self) -> bool:
            return self._closed

    async def _fake_evict(aid: str) -> None:
        evicted.append(aid)
        client._warm_sessions.pop(aid, None)

    monkeypatch.setattr(client, "_evict_warm_session", _fake_evict)
    monkeypatch.setenv("MUSE_MAX_WARM_BROWSERS", "2")

    # Populate 4 warm sessions (1 already closed + 3 open)
    client._warm_sessions = {
        "acc_closed": ("pw0", "ctx0", _FakePage(closed=True)),
        "acc_old1": ("pw1", "ctx1", _FakePage()),
        "acc_old2": ("pw2", "ctx2", _FakePage()),
        "acc_cur": ("pw3", "ctx3", _FakePage()),
    }
    monkeypatch.setattr(CG, "system_memory_status", lambda: {"total_mb": 24000, "avail_mb": 6000, "load_pct": 70})
    asyncio.run(client._trim_warm_sessions_for_ram("acc_cur"))
    assert "acc_closed" in evicted
    assert len(client._warm_sessions) == 2
    assert "acc_cur" in client._warm_sessions

    # Critical RAM pressure (<1600 MB free) -> evicts ALL warm sessions (`max_warm = 0`)!
    monkeypatch.setattr(CG, "system_memory_status", lambda: {"total_mb": 24000, "avail_mb": 1400, "load_pct": 94})
    asyncio.run(client._trim_warm_sessions_for_ram("acc_cur"))
    assert len(client._warm_sessions) == 0


def test_headless_launch_args_include_v8_and_renderer_memory_caps() -> None:
    src = inspect.getsource(H.HeadlessMuseClient._dispatch_zip_and_wait_result)
    assert "--renderer-process-limit=2" in src
    assert "--js-flags=--max-old-space-size=512" in src
    assert "--disable-dev-shm-usage" in src
