"""Unit tests for `film_pipeline.providers.flow_rate_guard` (v1 + v2 Ultra 25k controls)."""
from __future__ import annotations

from pathlib import Path
import pytest

from film_pipeline.production import halt as H
from film_pipeline.providers import flow_rate_guard as FRG


# ---- Existing v1 tests (100% backward compatibility) ----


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


# ---- v2: 1. Model Sunset & Alias Normalizer ----


def test_resolve_active_flow_model_upgrades_deprecated_and_canonicalizes():
    for dep in ("Veo 3.1 Fast", "veo 3.1 - fast", "Veo 3.1 Quality", "VEO 3.1 - QUALITY"):
        resolved, upgraded_from = FRG.resolve_active_flow_model(dep)
        assert resolved == "Veo 3.1 - Lite"
        assert upgraded_from == dep
        with pytest.raises(RuntimeError, match="FLOW_MODEL_DEPRECATED"):
            FRG.resolve_active_flow_model(dep, strict=True)

    for dep_omni in ("Omni 1.1 Flash", "omni flash 1.1"):
        resolved, upgraded_from = FRG.resolve_active_flow_model(dep_omni)
        assert resolved == "Omni 1.2 Flash"
        assert upgraded_from == dep_omni
        with pytest.raises(RuntimeError, match="FLOW_MODEL_DEPRECATED"):
            FRG.resolve_active_flow_model(dep_omni, strict=True)

    assert FRG.resolve_active_flow_model("Veo 3.1 Lite") == ("Veo 3.1 - Lite", None)
    assert FRG.resolve_active_flow_model("Veo 3.1 - Lite") == ("Veo 3.1 - Lite", None)
    assert FRG.resolve_active_flow_model("Omni Flash 1.2") == ("Omni 1.2 Flash", None)
    assert FRG.resolve_active_flow_model("Omni 1.2 Flash") == ("Omni 1.2 Flash", None)
    assert FRG.resolve_active_flow_model("Custom Experimental v9") == ("Custom Experimental v9", None)


# ---- v2: 2. Controlled Multi-Tab Budget ----


def test_verify_flow_tab_budget_dual_lane_and_edit_subview_ignored():
    urls = [
        "chrome://newtab/",
        "https://flow.google.com/project/relaxed-lane",
        "https://flow.google.com/project/relaxed-lane/edit/550e8400-e29b-41d4-a716-446655440000",
        "https://labs.google/fx/tools/flow/project/paid-lane-1?hl=vi",
        "https://flow.google.com/project/paid-lane-2/",
    ]
    tabs = FRG.verify_flow_tab_budget(urls, max_tabs=3)
    assert tabs == [
        "https://flow.google.com/project/relaxed-lane",
        "https://labs.google/fx/tools/flow/project/paid-lane-1",
        "https://flow.google.com/project/paid-lane-2",
    ]

    # Single-tab mode still ignores `/edit/<uuid>` subview on that single project
    assert FRG.verify_single_flow_tab(urls[:3]) == ["https://flow.google.com/project/relaxed-lane"]

    # Exceeding budget -> MULTI_TAB_FORBIDDEN
    with pytest.raises(RuntimeError, match="MULTI_TAB_FORBIDDEN"):
        FRG.verify_flow_tab_budget(urls, max_tabs=2)

    # Hard clamp `<= 4` even if caller passes max_tabs=99
    five_tabs = [f"https://flow.google.com/project/p{i}" for i in range(5)]
    with pytest.raises(RuntimeError, match="MULTI_TAB_FORBIDDEN"):
        FRG.verify_flow_tab_budget(five_tabs, max_tabs=99)


# ---- v2: 3. In-Flight Concurrency Governor ----


def test_inflight_governor_cap_clamping_and_ttl_pruning(tmp_path: Path):
    ep = "http://127.0.0.1:9333"
    clock = [5_000.0]
    now_fn = lambda: clock[0]

    # Reserve up to max_inflight=3 across two projects
    FRG.reserve_inflight_slot(ep, "j1", project_id="p_rel", lane="relaxed_0cr", max_inflight=3, ttl_s=100.0, state_dir=tmp_path, now_fn=now_fn)
    FRG.reserve_inflight_slot(ep, "j2", project_id="p_paid", lane="paid_standard", max_inflight=3, ttl_s=100.0, state_dir=tmp_path, now_fn=now_fn)
    s3 = FRG.reserve_inflight_slot(ep, "j3", project_id="p_paid", lane="paid_standard", max_inflight=3, ttl_s=100.0, state_dir=tmp_path, now_fn=now_fn)
    assert s3["active_count"] == 3
    assert FRG.active_inflight_count(ep, state_dir=tmp_path, now_fn=now_fn) == 3
    assert FRG.active_inflight_count(ep, project_id="p_paid", state_dir=tmp_path, now_fn=now_fn) == 2

    # 4th distinct job hits cap
    with pytest.raises(RuntimeError, match="FLOW_INFLIGHT_CAP_REACHED: 3/3"):
        FRG.reserve_inflight_slot(ep, "j4", max_inflight=3, ttl_s=100.0, state_dir=tmp_path, now_fn=now_fn)

    # Re-reserving an already active job_id refreshes it without breaching cap
    FRG.reserve_inflight_slot(ep, "j3", project_id="p_paid", max_inflight=3, ttl_s=100.0, state_dir=tmp_path, now_fn=now_fn)

    # Release j2 -> remaining = 2 -> j4 can now reserve
    rem = FRG.release_inflight_slot(ep, "j2", state_dir=tmp_path, now_fn=now_fn)
    assert rem == 2
    FRG.reserve_inflight_slot(ep, "j4", max_inflight=3, ttl_s=100.0, state_dir=tmp_path, now_fn=now_fn)

    # Advance clock past TTL (100s) -> stale slots auto-pruned
    clock[0] += 105.0
    assert FRG.active_inflight_count(ep, state_dir=tmp_path, now_fn=now_fn) == 0

    # Hard ceiling clamp: passing max_inflight=50 clamps effective_cap to HARD_MAX_INFLIGHT=10
    for i in range(FRG.HARD_MAX_INFLIGHT):
        rec = FRG.reserve_inflight_slot(ep, f"hard_{i}", max_inflight=50, state_dir=tmp_path, now_fn=now_fn)
        assert rec["effective_cap"] == 10
    with pytest.raises(RuntimeError, match="FLOW_INFLIGHT_CAP_REACHED: 10/10"):
        FRG.reserve_inflight_slot(ep, "hard_overflow", max_inflight=50, state_dir=tmp_path, now_fn=now_fn)


# ---- v2: 4 & 5. Staggered Submit Spacing, Toast Cooldown vs Warning Halt ----


def test_staggered_spacing_and_rate_limit_toast_cooldown(tmp_path: Path, monkeypatch):
    halt_file = tmp_path / "halt_v2.json"
    monkeypatch.setenv("AFP_HALT_FILE", str(halt_file))
    ep = "http://127.0.0.1:9555"
    clock = [20_000.0]
    slept: list[float] = []

    def now_fn() -> float:
        return clock[0]

    def sleep_fn(dt: float) -> None:
        slept.append(round(dt, 4))
        clock[0] += dt

    # Floor clamps min_spacing_s=1.0 -> 3.0s deterministic minimum
    r1 = FRG.enforce_staggered_submit_spacing(
        ep, min_spacing_s=1.0, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
    )
    assert r1["effective_spacing_s"] == 3.0 and r1["waited_s"] == 0.0

    # 1.5s later with default 5.0s spacing -> deterministic 3.5s sleep
    clock[0] += 1.5
    r2 = FRG.enforce_staggered_submit_spacing(
        ep, min_spacing_s=5.0, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
    )
    assert r2["waited_s"] == 3.5 and slept == [3.5]

    # Rate-limit toast triggers 15m endpoint cooldown (NOT machine-wide set_halt)
    with pytest.raises(RuntimeError, match="FLOW_RATE_LIMITED"):
        FRG.check_page_notices(
            "Toast: Requesting Too Quickly. Please slow down.",
            ep,
            cooldown_s=900.0,
            state_dir=tmp_path,
            now_fn=now_fn,
        )
    assert H.is_halted() is False

    # During cooldown, staggered submit spacing & check_endpoint_cooldown fail closed immediately
    clock[0] += 60.0
    with pytest.raises(RuntimeError, match="FLOW_RATE_LIMITED_COOLDOWN"):
        FRG.enforce_staggered_submit_spacing(
            ep, min_spacing_s=5.0, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
        )

    # After 900s cooldown expires, submissions resume cleanly
    clock[0] += 850.0
    r3 = FRG.enforce_staggered_submit_spacing(
        ep, min_spacing_s=5.0, state_dir=tmp_path, now_fn=now_fn, sleep_fn=sleep_fn
    )
    assert r3["allowed"] is True

    # Hard verification/CAPTCHA banner still triggers machine-wide set_halt via check_page_notices
    with pytest.raises(RuntimeError, match="ACCOUNT_WARNING_OR_CAPTCHA"):
        FRG.check_page_notices(
            "Please complete reCAPTCHA to verify you are human",
            ep,
            state_dir=tmp_path,
            now_fn=now_fn,
        )
    assert H.is_halted() is True


# ---- v2: 6. Periodic Session / Tab Cache Hygiene Tracker ----


def test_tab_refresh_tracker_waits_for_zero_inflight(tmp_path: Path):
    ep = "http://127.0.0.1:9666"
    clock = [30_000.0]
    now_fn = lambda: clock[0]

    # Active render on p1 blocks `needs_reload` even when threshold reached
    FRG.reserve_inflight_slot(ep, "active_1", project_id="p1", state_dir=tmp_path, now_fn=now_fn)
    s1 = FRG.record_completed_send_for_refresh(ep, "p1", reload_every_n=2, state_dir=tmp_path, now_fn=now_fn)
    assert s1 == {"sends_since_reload": 1, "needs_reload": False}

    s2 = FRG.record_completed_send_for_refresh(ep, "p1", reload_every_n=2, state_dir=tmp_path, now_fn=now_fn)
    assert s2 == {"sends_since_reload": 2, "needs_reload": False}

    # Once p1 drains inflight renders, next completed check reports needs_reload=True
    FRG.release_inflight_slot(ep, "active_1", state_dir=tmp_path, now_fn=now_fn)
    s3 = FRG.record_completed_send_for_refresh(ep, "p1", reload_every_n=2, state_dir=tmp_path, now_fn=now_fn)
    assert s3 == {"sends_since_reload": 3, "needs_reload": True}

    # Reset after reload
    FRG.mark_tab_refreshed(ep, "p1", state_dir=tmp_path, now_fn=now_fn)
    s4 = FRG.record_completed_send_for_refresh(ep, "p1", reload_every_n=2, state_dir=tmp_path, now_fn=now_fn)
    assert s4 == {"sends_since_reload": 1, "needs_reload": False}


def test_async_endpoint_lock_and_split_wait_commit_spacing(tmp_path: Path):
    import asyncio

    ep = "http://127.0.0.1:9677"
    clock = [40_000.0]
    now_fn = lambda: clock[0]

    # Wait-only spacing does NOT write .ledger.json until explicit commit
    res_wait = asyncio.run(
        FRG.wait_staggered_submit_spacing_async(
            ep, min_spacing_s=5.0, state_dir=tmp_path, now_fn=now_fn, async_sleep_fn=asyncio.sleep
        )
    )
    assert res_wait["allowed"] is True
    assert not FRG._ledger_path(ep, state_dir=tmp_path).exists()

    cnt = FRG.commit_staggered_submit_spacing(ep, state_dir=tmp_path, now_fn=now_fn)
    assert cnt == 1
    assert FRG._ledger_path(ep, state_dir=tmp_path).exists()

    # acquire_endpoint_lock_async yields via async_sleep_fn instead of blocking time.sleep
    sleeps: list[float] = []
    lock_clock = [0.0]

    async def fake_async_sleep(dt: float) -> None:
        sleeps.append(dt)
        lock_clock[0] += dt
        await asyncio.sleep(0)

    async def exercise_lock():
        with FRG.acquire_endpoint_lock(ep, state_dir=tmp_path, timeout_s=1.0):
            with pytest.raises(RuntimeError, match="FLOW_CONCURRENT_SESSION_REFUSED"):
                async with FRG.acquire_endpoint_lock_async(
                    ep,
                    state_dir=tmp_path,
                    timeout_s=0.6,
                    clock=lambda: lock_clock[0],
                    async_sleep_fn=fake_async_sleep,
                ):
                    pass
        async with FRG.acquire_endpoint_lock_async(
            ep,
            state_dir=tmp_path,
            timeout_s=0.6,
            clock=lambda: lock_clock[0],
            async_sleep_fn=fake_async_sleep,
        ) as lock_path:
            assert lock_path.exists()

    asyncio.run(exercise_lock())
    assert sleeps and all(dt == 0.25 for dt in sleeps)

