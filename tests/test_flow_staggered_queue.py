"""Unit tests for `film_pipeline.providers.flow_staggered_queue`."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import pytest

from film_pipeline.providers import flow_staggered_queue as FSQ


def _make_item(
    tmp_path: Path,
    job_id: str,
    *,
    duration_s: int = 8,
    lane: str = "relaxed_0cr",
    upscale_1080p: bool = True,
    max_attempts: int = 2,
) -> FSQ.FlowQueueItem:
    pfile = tmp_path / f"{job_id}.txt"
    pfile.write_text(f"Prompt for {job_id}", encoding="utf-8")
    still = tmp_path / f"{job_id}.png"
    still.write_bytes(b"fake_png")
    return FSQ.FlowQueueItem(
        job_id=job_id,
        prompt_file=pfile,
        out_mp4=tmp_path / f"{job_id}.mp4",
        start_file=still,
        duration_s=duration_s,
        lane=lane,
        upscale_1080p=upscale_1080p,
        max_attempts=max_attempts,
    )


def test_route_ultra_job_lanes_x1_outputs_and_duration_bounds(tmp_path: Path):
    # relaxed_0cr: 4..8s -> Veo 3.1 - Lite, relaxed, 720p, x1, 0.0 credits
    r_rel = FSQ.route_ultra_job(_make_item(tmp_path, "r1", duration_s=8, lane="relaxed_0cr"))
    assert r_rel == FSQ.UltraRouteDecision(
        lane="relaxed_0cr",
        model="Veo 3.1 - Lite",
        priority="relaxed",
        resolution="720p",
        duration_s=8,
        outputs="x1",
        expected_credits=0.0,
        upscale_1080p=True,
    )

    # relaxed_0cr rejects non-{4, 6, 8}s (3, 5, 7, 9, 10, 15)
    for invalid_rel_dur in (3, 5, 7, 9, 10, 15):
        with pytest.raises(ValueError, match="relaxed_0cr"):
            FSQ.route_ultra_job(
                _make_item(tmp_path, f"bad_rel_{invalid_rel_dur}", duration_s=invalid_rel_dur, lane="relaxed_0cr")
            )

    # paid_standard / auto for discrete {4, 6, 8}s -> Veo 3.1 - Lite standard, 5.0 credits
    r_paid = FSQ.route_ultra_job(_make_item(tmp_path, "p1", duration_s=6, lane="auto", upscale_1080p=False))
    assert r_paid == FSQ.UltraRouteDecision(
        lane="paid_standard",
        model="Veo 3.1 - Lite",
        priority="standard",
        resolution="720p",
        duration_s=6,
        outputs="x1",
        expected_credits=5.0,
        upscale_1080p=False,
    )

    # paid_omni directly + paid_standard / auto for 3, 5, 7, 9..15s -> Omni 1.2 Flash tiered pricing
    for dur, expected_cr in ((3, 9.0), (5, 15.0), (7, 21.0), (9, 27.0), (10, 30.0), (11, 36.0), (15, 60.0)):
        r_omni = FSQ.route_ultra_job(_make_item(tmp_path, f"o_{dur}", duration_s=dur, lane="paid_standard"))
        assert r_omni.lane == "paid_omni"
        assert r_omni.model == "Omni 1.2 Flash"
        assert r_omni.priority == ""
        assert r_omni.resolution == "720p"
        assert r_omni.outputs == "x1"
        assert r_omni.expected_credits == expected_cr

    r_omni_direct = FSQ.route_ultra_job(_make_item(tmp_path, "o_direct", duration_s=6, lane="paid_omni"))
    assert r_omni_direct.lane == "paid_omni"
    assert r_omni_direct.model == "Omni 1.2 Flash"
    assert r_omni_direct.priority == ""
    assert r_omni_direct.expected_credits == 18.0
    argv_omni = FSQ.FlowStaggeredQueue(relaxed_project_id="projR").build_flow_send_argv(
        _make_item(tmp_path, "o_argv", duration_s=6, lane="paid_omni"),
        r_omni_direct,
        project_id="projR",
    )
    assert "--priority" not in argv_omni

    # Duration outside 3..15 rejected
    for out_of_bounds in (2, 16):
        with pytest.raises(ValueError, match="3..15s"):
            FSQ.route_ultra_job(_make_item(tmp_path, f"oob_{out_of_bounds}", duration_s=out_of_bounds, lane="auto"))


def test_owner_spend_gate_blocks_paid_batch_without_approval(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    paid_items = [_make_item(tmp_path, "paid_1", duration_s=8, lane="paid_standard")]
    called = False

    def execute_fn(item, route, project_id, release_gate):
        nonlocal called
        called = True
        release_gate()
        return {"result": "PASSED"}

    q_blocked = FSQ.FlowStaggeredQueue(
        state_dir=tmp_path / "guard",
        owner_approved_spend=False,
        execute_attempt_fn=execute_fn,
    )
    with pytest.raises(RuntimeError, match="FLOW_SPEND_APPROVAL_REQUIRED"):
        q_blocked.run_sync(paid_items)
    assert called is False

    # 0-credit relaxed_0cr batch runs WITHOUT owner_approved_spend
    zero_cr_items = [_make_item(tmp_path, "free_1", duration_s=8, lane="relaxed_0cr")]
    summary = q_blocked.run_sync(zero_cr_items)
    assert summary["status"] == "COMPLETED"
    assert summary["passed"] == 1
    assert summary["total_expected_credits"] == 0.0
    assert called is True


def test_submit_gate_released_before_render_wait_allows_6_parallel_renders(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    clock = [10_000.0]
    submit_timestamps: list[float] = []
    spacing_sleeps: list[float] = []
    all_six_in_render = asyncio.Event()
    in_render = 0

    def now_fn() -> float:
        return clock[0]

    async def fake_async_sleep(dt: float) -> None:
        spacing_sleeps.append(round(dt, 3))
        clock[0] += dt
        await asyncio.sleep(0)

    async def execute_fn(item: FSQ.FlowQueueItem, route: FSQ.UltraRouteDecision, project_id: str, release_gate):
        nonlocal in_render
        submit_timestamps.append(clock[0])
        in_render += 1
        if in_render == 6:
            all_six_in_render.set()
        # Release `_submit_gate` right after UI submit BEFORE waiting for render completion!
        release_gate()
        await asyncio.wait_for(all_six_in_render.wait(), timeout=2.0)
        await asyncio.sleep(0.01)
        in_render -= 1
        return {"result": "PASSED", "project": project_id}

    items = [
        _make_item(tmp_path, f"clip_{i}", duration_s=8, lane="relaxed_0cr" if i % 2 == 0 else "paid_standard")
        for i in range(8)
    ]
    # Ensure items 6 and 7 also complete once the first wave finishes
    wave1_done = False

    async def staged_execute_fn(item: FSQ.FlowQueueItem, route: FSQ.UltraRouteDecision, project_id: str, release_gate):
        nonlocal in_render, wave1_done
        submit_timestamps.append(clock[0])
        in_render += 1
        if in_render == 6:
            all_six_in_render.set()
        release_gate()
        if not wave1_done:
            await asyncio.wait_for(all_six_in_render.wait(), timeout=2.0)
            wave1_done = True
        await asyncio.sleep(0.01)
        in_render -= 1
        return {"result": "PASSED", "project": project_id}

    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9333",
        relaxed_project_id="proj-relaxed",
        paid_project_ids=("proj-paid-a", "proj-paid-b"),
        max_inflight=6,
        min_submit_spacing_s=5.0,
        owner_approved_spend=True,
        state_dir=tmp_path / "guard",
        execute_attempt_fn=staged_execute_fn,
        now_fn=now_fn,
        async_sleep_fn=fake_async_sleep,
    )

    summary = asyncio.run(q.run(items))
    assert summary["status"] == "COMPLETED"
    assert summary["passed"] == 8
    # Proof that 6 renders genuinely overlapped concurrently while submits were spaced >= 5.0s
    assert summary["max_concurrent_observed"] == 6
    assert submit_timestamps == [10_000.0 + 5.0 * i for i in range(8)]
    assert spacing_sleeps == [5.0] * 7

    # Check deterministic dual-lane & round-robin project routing
    proj_by_job = {r["job_id"]: r["project_id"] for r in summary["results"]}
    assert proj_by_job["clip_0"] == "proj-relaxed"
    assert proj_by_job["clip_1"] == "proj-paid-a"
    assert proj_by_job["clip_3"] == "proj-paid-b"
    assert proj_by_job["clip_5"] == "proj-paid-a"


def test_transient_flow_failed_retries_deterministically_and_rate_limit_halts_queue(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    clock = [50_000.0]
    sleeps: list[float] = []

    def now_fn() -> float:
        return clock[0]

    async def fake_async_sleep(dt: float) -> None:
        sleeps.append(round(dt, 2))
        clock[0] += dt
        await asyncio.sleep(0)

    attempts_seen: dict[str, int] = {}

    async def retry_then_pass(item, route, project_id, release_gate):
        cnt = attempts_seen.get(item.job_id, 0) + 1
        attempts_seen[item.job_id] = cnt
        release_gate()
        if item.job_id == "flaky" and cnt == 1:
            return {"result": "FLOW_FAILED"}
        return {"result": "PASSED"}

    q_retry = FSQ.FlowStaggeredQueue(
        max_inflight=2,
        min_submit_spacing_s=5.0,
        retry_backoff_s=15.0,
        state_dir=tmp_path / "guard_retry",
        execute_attempt_fn=retry_then_pass,
        now_fn=now_fn,
        async_sleep_fn=fake_async_sleep,
    )
    res_retry = q_retry.run_sync([_make_item(tmp_path, "flaky", lane="relaxed_0cr", max_attempts=2)])
    assert res_retry["status"] == "COMPLETED"
    assert res_retry["results"][0]["attempts"] == 2
    assert 15.0 in sleeps

    # Now verify immediate circuit-breaker halt on FLOW_RATE_LIMITED (zero retries, remaining items aborted)
    halt_calls: list[str] = []

    async def rate_limited_on_first(item, route, project_id, release_gate):
        halt_calls.append(item.job_id)
        release_gate()
        return {"result": "PRE_SUBMIT_ERROR FLOW_RATE_LIMITED: Requesting Too Quickly"}

    q_halt = FSQ.FlowStaggeredQueue(
        max_inflight=1,
        min_submit_spacing_s=5.0,
        retry_backoff_s=15.0,
        state_dir=tmp_path / "guard_halt",
        execute_attempt_fn=rate_limited_on_first,
        now_fn=now_fn,
        async_sleep_fn=fake_async_sleep,
    )
    batch = [_make_item(tmp_path, f"h_{i}", lane="relaxed_0cr", max_attempts=3) for i in range(3)]
    res_halt = q_halt.run_sync(batch)
    assert res_halt["status"] == "HALTED"
    assert res_halt["halted"] is True
    assert halt_calls == ["h_0"]  # h_0 was NOT retried, and h_1 / h_2 were aborted before sending!
    assert res_halt["failed"] == 1
    assert res_halt["aborted"] == 2


def test_periodic_tab_reload_and_cli_dry_run(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    clock = [80_000.0]
    reloaded: list[tuple[str, str]] = []

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt

    async def submit_fn(item, route, project_id):
        return {"submitted": item.job_id}

    async def wait_fn(item, route, project_id, handle):
        return {"result": "PASSED", "handle": handle["submitted"]}

    async def reload_fn(endpoint: str, project_id: str) -> None:
        reloaded.append((endpoint, project_id))

    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9333",
        relaxed_project_id="proj-rel",
        max_inflight=1,
        reload_every_n_sends=2,
        state_dir=tmp_path / "guard_reload",
        submit_fn=submit_fn,
        wait_and_bind_fn=wait_fn,
        reload_tab_fn=reload_fn,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    items = [_make_item(tmp_path, f"r_{i}", lane="relaxed_0cr") for i in range(4)]
    summary = q.run_sync(items)
    assert summary["status"] == "COMPLETED"
    assert summary["reloads_triggered"] == 2
    assert reloaded == [
        ("http://127.0.0.1:9333", "proj-rel"),
        ("http://127.0.0.1:9333", "proj-rel"),
    ]

    # Verify build_flow_send_argv & CLI --dry-run
    argv = q.build_flow_send_argv(items[0], FSQ.route_ultra_job(items[0]))
    assert "--staggered" in argv
    assert "--priority" in argv and "relaxed" in argv
    assert "--upscale-1080p" in argv

    spec_path = tmp_path / "queue_spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "relaxed_project_id": "proj-rel",
                "paid_project_ids": ["proj-paid"],
                "items": [
                    {
                        "job_id": "dry_1",
                        "prompt_file": str(items[0].prompt_file),
                        "out_mp4": str(items[0].out_mp4),
                        "duration_s": 10,
                        "lane": "auto",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = FSQ.main(["--spec", str(spec_path), "--dry-run", "--max-inflight", "6"])
    assert rc == 0
    out_doc = json.loads(capsys.readouterr().out)
    assert out_doc["total_expected_credits"] == 30.0
    assert out_doc["spend_approval_required"] is True
    assert out_doc["items"][0]["route"]["model"] == "Omni 1.2 Flash"


def test_shared_wave_mode_executes_one_baseline_staggered_submits_and_one_shared_scan(tmp_path: Path, monkeypatch):
    from film_pipeline.providers import flow_rate_guard as FRG

    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    clock = [20_000.0]
    baseline_calls: list[tuple[str, str, int]] = []
    submit_calls: list[dict] = []
    wait_calls: list[tuple[str, str, float, float]] = []
    reconcile_calls: list[tuple[str, str, int, list[str], int]] = []
    attempt_seen: dict[str, int] = {}

    def now_fn() -> float:
        return clock[0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    async def fake_baseline(ep: str, proj: str, scan: int = 6):
        baseline_calls.append((ep, proj, scan))
        return ["old_mid_1", "old_mid_2"]

    async def fake_submit(item: FSQ.FlowQueueItem, route, project_id: str, **kw):
        assert "--submit-only" in kw["argv"]
        assert "--before-ids-json" in kw["argv"]
        assert kw["submit_only"] is True
        assert kw["before_ids"] == ["old_mid_1", "old_mid_2"]
        submit_calls.append({"job_id": item.job_id, "t": clock[0], "argv": kw["argv"]})
        return {
            "result": "SUBMITTED_DEFERRED",
            "submission_phase": "SUBMITTED",
            "uploaded_start_token": "tok" + f":up_{item.job_id}",
        }

    async def fake_wait(ep: str, proj: str, **kw):
        wait_calls.append((ep, proj, kw["min_settle_s"], kw["poll_interval_s"]))
        # Wave 1 has all 6 slots reserved concurrently while settling!
        if len(wait_calls) == 1:
            assert FRG.active_inflight_count(ep, project_id=proj, state_dir=tmp_path / "guard", now_fn=now_fn) == 6
        clock[0] += kw["min_settle_s"]

    async def fake_reconcile(ep: str, proj: str, entries, scan: int, before_ids):
        reconcile_calls.append((ep, proj, len(entries), list(before_ids), scan))
        out = {}
        for e in entries:
            jid = e["item"].job_id
            attempt_seen[jid] = attempt_seen.get(jid, 0) + 1
            if jid == "w_3" and attempt_seen[jid] == 1:
                out[jid] = {"result": "FLOW_FAILED"}
            else:
                out[jid] = {"result": "PASSED", "media_id_tail": jid}
        return out

    items = [_make_item(tmp_path, f"w_{i}", duration_s=8, lane="relaxed_0cr", max_attempts=2) for i in range(6)]
    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9410",
        relaxed_project_id="proj-wave",
        max_inflight=6,
        min_submit_spacing_s=5.0,
        retry_backoff_s=15.0,
        state_dir=tmp_path / "guard",
        submit_fn=fake_submit,
        baseline_scan_fn=fake_baseline,
        wait_wave_settle_fn=fake_wait,
        batch_reconcile_fn=fake_reconcile,
        now_fn=now_fn,
        async_sleep_fn=fake_sleep,
    )
    assert q.effective_reconcile_mode() == "shared_wave"
    summary = q.run_sync(items)

    assert summary["status"] == "COMPLETED"
    assert summary["reconcile_mode"] == "shared_wave"
    assert summary["waves_executed"] == 2
    assert summary["passed"] == 6
    assert summary["max_concurrent_observed"] == 6
    assert FRG.active_inflight_count("http://127.0.0.1:9410", state_dir=tmp_path / "guard") == 0

    # Wave 1: 1 baseline (scan=10), 6 submits spaced 5s, 1 passive wait (45s/15s), 1 shared reconcile (scan=10)
    # Wave 2 (retry of w_3): 1 baseline (scan=8), 1 submit, 1 wait, 1 reconcile (scan=8)
    assert baseline_calls == [
        ("http://127.0.0.1:9410", "proj-wave", 10),
        ("http://127.0.0.1:9410", "proj-wave", 8),
    ]
    assert len(submit_calls) == 7
    assert [c["t"] for c in submit_calls[:6]] == [20_000.0 + 5.0 * i for i in range(6)]
    assert wait_calls == [
        ("http://127.0.0.1:9410", "proj-wave", 45.0, 15.0),
        ("http://127.0.0.1:9410", "proj-wave", 45.0, 15.0),
    ]
    assert reconcile_calls == [
        ("http://127.0.0.1:9410", "proj-wave", 6, ["old_mid_1", "old_mid_2"], 10),
        ("http://127.0.0.1:9410", "proj-wave", 1, ["old_mid_1", "old_mid_2"], 8),
    ]


def test_shared_wave_default_cdp_helpers_reduce_navigations_and_deduplicate_prompts(tmp_path: Path, monkeypatch):
    import sys
    from types import SimpleNamespace
    import patchright.async_api as pa

    tools_dir = Path(__file__).resolve().parents[1] / "tools" / "drama_flow_ui"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import flow_reconcile as fr  # noqa: E402
    import flow_send as fs  # noqa: E402

    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    gotos: list[str] = []
    home = "https://flow.google.com/project/projCdp"

    # Build 6 items: cdp_0 is a prefix of cdp_1, and old_mids[0] also holds cdp_0's prompt (must be excluded!)
    items: list[FSQ.FlowQueueItem] = []
    prompts_list = [
        "Shared quiet hallway beat.",
        "Shared quiet hallway beat. Woman opens the oak door slowly.",
    ] + [f"Unique prompt line {i}" for i in range(2, 6)]
    for i, text in enumerate(prompts_list):
        pfile = tmp_path / f"cdp_{i}.txt"
        pfile.write_text(text, encoding="utf-8")
        still = tmp_path / f"cdp_{i}.png"
        still.write_bytes(b"still")
        items.append(
            FSQ.FlowQueueItem(
                job_id=f"cdp_{i}",
                prompt_file=pfile,
                out_mp4=tmp_path / f"cdp_{i}.mp4",
                start_file=still,
                duration_s=8,
                lane="relaxed_0cr",
            )
        )

    old_mids = [f"00000000-1111-2222-3333-00000000000{k}" for k in range(6)]
    new_mids = [f"aaaaaaaa-1111-2222-3333-00000000000{k}" for k in range(6)]

    class _FakePage:
        url = home

        async def evaluate(self, js, *_a):
            if js == fs.JS_JOB_STATE:
                return {"running": False, "failed": 0, "account_warning": False, "rate_limited": False}
            return None

        async def set_viewport_size(self, *_a):
            return None

        async def keyboard_press(self, *_a):
            return None

        @property
        def keyboard(self):
            return SimpleNamespace(press=self.keyboard_press)

    fake_page = _FakePage()
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[fake_page])])
    pw = SimpleNamespace(
        chromium=SimpleNamespace(connect_over_cdp=lambda *_a, **_kw: _async_val(browser)),
        stop=lambda: _async_val(None),
    )

    async def _async_val(v):
        return v

    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=lambda: _async_val(pw)))

    async def fake_front_snapshot(_page, _home, scan=6):
        # 1 baseline scan = `scan` detail reads (`6` navigations)
        for i in range(scan):
            gotos.append(f"baseline:{i}")
        return {"before_ids": list(old_mids)}

    async def fake_scan_gallery(_page, n: int):
        # 1 shared scan = `n` detail reads (`10` navigations for N=6)
        for i in range(n):
            gotos.append(f"scan:{i}")
        details = [
            {"url": f"{home}/edit/{new_mids[i]}", "text": prompts_list[i]}
            for i in range(6)
        ] + [
            {"url": f"{home}/edit/{m}", "text": prompts_list[0] if k == 0 else "old clip"}
            for k, m in enumerate(old_mids)
        ]
        return details[:n]

    async def fake_download_nth(_page, _ctx, idx, out, *, media_id, prompt, upscale_1080p=False):
        assert upscale_1080p is True
        gotos.append(f"download:{idx}")
        Path(out).write_bytes(f"mp4-{media_id}".encode("utf-8"))
        return None

    monkeypatch.setattr(fs, "front_snapshot", fake_front_snapshot)
    monkeypatch.setattr(fr, "scan_gallery", fake_scan_gallery)
    monkeypatch.setattr(fr, "download_nth", fake_download_nth)

    clock = [30_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    seen_subprocs: list[tuple[list[str], dict[str, str]]] = []

    async def fake_create_subprocess(*argv, env=None, **_kw):
        argv_list = list(argv)
        env_map = dict(env or {})
        seen_subprocs.append((argv_list, env_map))
        assert env_map.get("AFP_FLOW_QUEUE_MANAGED") == "1"
        assert "--submit-only" in argv_list
        assert "--before-ids-json" in argv_list
        out_mp4 = Path(argv_list[3])
        out_mp4.with_suffix(".take.json").write_text(
            json.dumps({"result": "SUBMITTED_DEFERRED", "submission_phase": "SUBMITTED"}),
            encoding="utf-8",
        )

        class _FakeProc:
            returncode = 0

            async def communicate(self):
                return (b"SUBMITTED_DEFERRED\n", b"")

        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess)

    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9411",
        relaxed_project_id="projCdp",
        max_inflight=6,
        min_submit_spacing_s=5.0,
        state_dir=tmp_path / "guard_cdp",
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    summary = q.run_sync(items)

    assert summary["status"] == "COMPLETED"
    assert summary["passed"] == 6
    assert len(seen_subprocs) == 6
    # Two identical-prompt clips bound to two DISTINCT media_ids!
    bound_mids = [r["manifest"]["media_id"] for r in summary["results"]]
    assert len(set(bound_mids)) == 6
    assert set(bound_mids) == set(new_mids)
    # Total navigations: 10 (baseline) + 0 (submits) + 0 (settle) + 10 (shared scan) + 6 (downloads) = 26 (<< 90!)
    assert sum(1 for g in gotos if g.startswith("baseline:")) == 10
    assert sum(1 for g in gotos if g.startswith("scan:")) == 10
    assert sum(1 for g in gotos if g.startswith("download:")) == 6


def test_sha256_frame_cache_reuses_token_and_falls_back_once_on_start_not_found(tmp_path: Path, monkeypatch):
    from film_pipeline.providers import flow_rate_guard as FRG

    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    guard_dir = tmp_path / "guard_cache"
    ep = "http://127.0.0.1:9420"
    clock = [40_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    shared_bytes = b"SHARED-KEYFRAME-PNG-001"
    kf1 = tmp_path / "kf1.png"
    kf2 = tmp_path / "kf2_copy.png"
    kf3 = tmp_path / "kf3_evict.png"
    kf_missing = tmp_path / "kf_always_missing.png"
    for p in (kf1, kf2, kf3):
        p.write_bytes(shared_bytes)
    kf_missing.write_bytes(b"ALWAYS-MISSING-PNG-002")

    def make_kf_item(jid: str, kf: Path) -> FSQ.FlowQueueItem:
        pf = tmp_path / f"{jid}.txt"
        pf.write_text(f"Prompt {jid}", encoding="utf-8")
        return FSQ.FlowQueueItem(
            job_id=jid,
            prompt_file=pf,
            out_mp4=tmp_path / f"{jid}.mp4",
            start_file=kf,
            duration_s=8,
            lane="relaxed_0cr",
            max_attempts=1,
        )

    recorded_argvs: list[tuple[str, list[str]]] = []

    async def submit_1(item: FSQ.FlowQueueItem, route, project_id: str, **kw):
        recorded_argvs.append((item.job_id, list(kw["argv"])))
        return {
            "result": "SUBMITTED_DEFERRED",
            "submission_phase": "SUBMITTED",
            "uploaded_start_token": "tok" + ":kf12345678",
        }

    q = FSQ.FlowStaggeredQueue(
        endpoint=ep,
        relaxed_project_id="projCache",
        max_inflight=1,
        min_submit_spacing_s=5.0,
        state_dir=guard_dir,
        submit_fn=submit_1,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )

    # 1. First item uploads and records tok:kf12345678; second item (different path, identical SHA-256) reuses it!
    res1 = q.run_sync([make_kf_item("c1", kf1), make_kf_item("c2", kf2)])
    assert res1["status"] == "COMPLETED"
    assert "--upload-frames" in recorded_argvs[0][1]
    assert "--start" not in recorded_argvs[0][1]
    assert "--start" in recorded_argvs[1][1] and "tok:kf12345678" in recorded_argvs[1][1]
    assert "--upload-frames" not in recorded_argvs[1][1]

    # 2. Gallery evicted tok:kf12345678 -> c3 gets START_NOT_FOUND once, evicts cache, falls back ONCE to --upload-frames!
    evict_calls: list[list[str]] = []

    async def submit_with_eviction(item: FSQ.FlowQueueItem, route, project_id: str, **kw):
        argv = list(kw["argv"])
        evict_calls.append(argv)
        if "--start" in argv:
            return {"result": "START_NOT_FOUND tok:kf12345678"}
        return {
            "result": "SUBMITTED_DEFERRED",
            "submission_phase": "SUBMITTED",
            "uploaded_start_token": "tok" + ":fresh99999",
        }

    q.submit_fn = submit_with_eviction
    res2 = q.run_sync([make_kf_item("c3", kf3)])
    assert res2["status"] == "COMPLETED"
    assert len(evict_calls) == 2
    assert "--start" in evict_calls[0] and "--upload-frames" not in evict_calls[0]
    assert "--upload-frames" in evict_calls[1] and "--start" not in evict_calls[1]
    assert FRG.lookup_uploaded_frame_token(ep, "projCache", kf3, state_dir=guard_dir) == "tok:fresh99999"

    # 3. Pre-seeded stale cache where fallback --upload-frames ALSO fails START_NOT_FOUND -> stops after 1 fallback
    FRG.record_uploaded_frame_token(ep, "projCache", kf_missing, "tok:stale0000", state_dir=guard_dir)
    always_fail_calls: list[list[str]] = []

    async def submit_always_missing(item: FSQ.FlowQueueItem, route, project_id: str, **kw):
        always_fail_calls.append(list(kw["argv"]))
        return {"result": "START_NOT_FOUND missing"}

    q.submit_fn = submit_always_missing
    res3 = q.run_sync([make_kf_item("c4", kf_missing)])
    assert res3["status"] == "PARTIAL_FAILURE"
    assert len(always_fail_calls) == 2
    assert FRG.lookup_uploaded_frame_token(ep, "projCache", kf_missing, state_dir=guard_dir) == ""


def test_multi_account_pool_concurrent_12_renders_warning_halt_and_cli_spec(tmp_path: Path, monkeypatch, capsys):
    from film_pipeline.production import halt as H
    from film_pipeline.providers import flow_rate_guard as FRG

    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_pool.json"))
    guard_dir = tmp_path / "pool_guard"
    clock = [60_000.0]

    def now_fn() -> float:
        return clock[0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    all_twelve = asyncio.Event()
    active_by_proj: dict[str, int] = {"projA": 0, "projB": 0}

    async def concurrent_exec(item: FSQ.FlowQueueItem, route, project_id: str, release_gate):
        active_by_proj[project_id] += 1
        release_gate()
        if sum(active_by_proj.values()) == 12:
            all_twelve.set()
        await asyncio.wait_for(all_twelve.wait(), timeout=2.0)
        await asyncio.sleep(0.01)
        active_by_proj[project_id] -= 1
        return {"result": "PASSED"}

    accounts = [
        FSQ.FlowAccountEndpoint("acct_1", "http://127.0.0.1:9401", relaxed_project_id="projA", max_inflight=6),
        FSQ.FlowAccountEndpoint("acct_2", "http://127.0.0.1:9402", relaxed_project_id="projB", max_inflight=6),
    ]
    items = [_make_item(tmp_path, f"m_{i:02d}", duration_s=8, lane="relaxed_0cr") for i in range(12)]

    pool = FSQ.FlowMultiAccountPool(
        accounts,
        min_submit_spacing_s=5.0,
        state_dir=guard_dir,
        execute_attempt_fn=concurrent_exec,
        now_fn=now_fn,
        async_sleep_fn=fake_sleep,
    )
    summary = pool.run_sync(items)

    assert summary["status"] == "COMPLETED"
    assert summary["passed"] == 12
    assert summary["max_concurrent_observed"] == 12
    assert summary["per_account"]["acct_1"]["max_concurrent_observed"] == 6
    assert summary["per_account"]["acct_2"]["max_concurrent_observed"] == 6
    # Isolated per-endpoint guard state
    assert FRG._ledger_path("http://127.0.0.1:9401", state_dir=guard_dir).is_file()
    assert FRG._ledger_path("http://127.0.0.1:9402", state_dir=guard_dir).is_file()

    # Global warning isolation: warning on acct_1 triggers set_halt() and stops acct_2 with zero cross-account retry
    seen_on_acct2: list[str] = []
    acct1_warned = asyncio.Event()

    async def warn_on_acct1(item: FSQ.FlowQueueItem, route, project_id: str, release_gate):
        release_gate()
        if project_id == "projA":
            acct1_warned.set()
            return {"result": "FLOW_ACCOUNT_WARNING"}
        await asyncio.wait_for(acct1_warned.wait(), timeout=2.0)
        await asyncio.sleep(0.02)
        seen_on_acct2.append(item.job_id)
        return {"result": "PASSED"}

    pool_warn = FSQ.FlowMultiAccountPool(
        accounts,
        min_submit_spacing_s=5.0,
        state_dir=tmp_path / "pool_guard_warn",
        execute_attempt_fn=warn_on_acct1,
        now_fn=now_fn,
        async_sleep_fn=fake_sleep,
    )
    warn_items = [_make_item(tmp_path, f"w_{i:02d}", duration_s=8, lane="relaxed_0cr") for i in range(6)]
    warn_summary = pool_warn.run_sync(warn_items)
    assert warn_summary["status"] == "HALTED"
    assert warn_summary["halted"] is True
    assert H.is_halted() is True
    # No item assigned to acct_1 (even indices) was ever retried on acct_2!
    assert all(int(jid.split("_")[1]) % 2 == 1 for jid in seen_on_acct2)

    # CLI JSON spec with `"accounts": [...]`
    spec_multi = tmp_path / "multi_spec.json"
    spec_multi.write_text(
        json.dumps(
            {
                "accounts": [
                    {"account_label": "acct_1", "endpoint": "http://127.0.0.1:9401", "relaxed_project_id": "projA", "max_inflight": 6},
                    {"account_label": "acct_2", "endpoint": "http://127.0.0.1:9402", "relaxed_project_id": "projB", "max_inflight": 6},
                ],
                "items": [
                    {
                        "job_id": f"cli_{i}",
                        "prompt_file": str(items[i].prompt_file),
                        "out_mp4": str(items[i].out_mp4),
                        "duration_s": 8,
                        "lane": "relaxed_0cr",
                    }
                    for i in range(4)
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = FSQ.main(["--spec", str(spec_multi), "--dry-run"])
    assert rc == 0
    cli_doc = json.loads(capsys.readouterr().out)
    assert cli_doc["total_accounts"] == 2
    assert cli_doc["per_account"]["acct_1"]["total_items"] == 2
    assert cli_doc["per_account"]["acct_2"]["total_items"] == 2


def test_shared_wave_download_failed_retries_reconcile_only_without_resubmitting(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    clock = [50_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    items = [
        _make_item(tmp_path, "dl_recover", duration_s=8, lane="paid_standard"),
        _make_item(tmp_path, "tile_fail", duration_s=8, lane="paid_standard"),
    ]
    submits: list[str] = []
    reconcile_rounds: list[list[str]] = []

    def submit_fn(item, _route, _proj, **_kw):
        submits.append(item.job_id)
        return {"result": "SUBMITTED_DEFERRED", "submission_phase": "SUBMITTED"}

    def reconcile_fn(_ep, _proj, entries, **_kw):
        jids = [e["item"].job_id for e in entries]
        reconcile_rounds.append(jids)
        if len(reconcile_rounds) == 1:
            return {
                "dl_recover": {"result": "DOWNLOAD_FAILED", "media_id": "mid_dl_1"},
                "tile_fail": {"result": "NO_VIDEO_UNDER_TILE", "media_id": "mid_tile_2"},
            }
        return {
            "dl_recover": {"result": "PASSED", "media_id": "mid_dl_1"},
            "tile_fail": {"result": "NO_VIDEO_UNDER_TILE", "media_id": "mid_tile_2"},
        }

    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9430",
        paid_project_ids=("proj-paid-1",),
        owner_approved_spend=True,
        state_dir=tmp_path / "guard_dl",
        baseline_scan_fn=lambda *_a, **_kw: ["old_1"],
        submit_fn=submit_fn,
        batch_reconcile_fn=reconcile_fn,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    summary = q.run_sync(items)

    # Zero duplicate submit! Paid items submitted ONLY once each; reconcile retried ONLY failing items.
    assert submits == ["dl_recover", "tile_fail"]
    assert reconcile_rounds == [["dl_recover", "tile_fail"], ["dl_recover", "tile_fail"]]
    assert summary["waves_executed"] == 1
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    by_id = {r["job_id"]: r for r in summary["results"]}
    assert by_id["dl_recover"]["status"] == "PASSED"
    assert by_id["tile_fail"]["status"] == "FAILED"
    assert by_id["tile_fail"]["result"] == "NO_VIDEO_UNDER_TILE"


def test_shared_wave_baseline_scan_error_fails_closed_without_submitting(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    clock = [60_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    submitted: list[str] = []

    def boom_baseline(*_a, **_kw):
        raise ConnectionError("CDP target disconnected")

    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9431",
        relaxed_project_id="proj-rel",
        state_dir=tmp_path / "guard_base",
        baseline_scan_fn=boom_baseline,
        submit_fn=lambda item, *_a, **_kw: submitted.append(item.job_id) or {"result": "PASSED"},
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    summary = q.run_sync([_make_item(tmp_path, "b1", duration_s=8, lane="relaxed_0cr")])
    assert submitted == []
    assert summary["failed"] == 1
    assert summary["results"][0]["result"] == "PRE_SUBMIT_ERROR"
    assert "BASELINE_SCAN_FAILED" in summary["results"][0]["error"]


def test_submit_pacing_records_at_submit_completion_and_skips_pre_submit_error(tmp_path: Path, monkeypatch):
    from film_pipeline.providers import flow_rate_guard as FRG

    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    guard_dir = tmp_path / "guard_pacing"
    ep = "http://127.0.0.1:9432"
    clock = [70_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    # 1. Pre-submit error before release_gate must NOT record any ledger timestamp
    async def pre_fail_exec(_item, _route, _proj, _release_gate):
        clock[0] += 3.0
        raise RuntimeError("PRE_SUBMIT_ERROR: start upload failed")

    q_fail = FSQ.FlowStaggeredQueue(
        endpoint=ep,
        relaxed_project_id="proj-rel",
        min_submit_spacing_s=5.0,
        state_dir=guard_dir,
        execute_attempt_fn=pre_fail_exec,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    fail_sum = q_fail.run_sync([_make_item(tmp_path, "pf1", duration_s=8, lane="relaxed_0cr")])
    assert fail_sum["failed"] == 1
    assert not FRG._ledger_path(ep, state_dir=guard_dir).exists()

    # 2. Prep delay before release_gate shifts the spacing anchor to submit completion time (t + 4.0)
    submit_commit_times: list[float] = []

    async def prep_then_submit(item, _route, _proj, release_gate):
        clock[0] += 4.0  # UI prep/upload takes 4s BEFORE Enter
        release_gate()   # commit occurs NOW at Enter!
        ledger = json.loads(FRG._ledger_path(ep, state_dir=guard_dir).read_text(encoding="utf-8"))
        submit_commit_times.append(float(ledger["sends"][-1]))
        return {"result": "PASSED"}

    clock[0] = 80_000.0
    q_ok = FSQ.FlowStaggeredQueue(
        endpoint=ep,
        relaxed_project_id="proj-rel",
        min_submit_spacing_s=5.0,
        reconcile_mode="per_job",
        state_dir=guard_dir,
        execute_attempt_fn=prep_then_submit,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    ok_sum = q_ok.run_sync(
        [
            _make_item(tmp_path, "s_1", duration_s=8, lane="relaxed_0cr"),
            _make_item(tmp_path, "s_2", duration_s=8, lane="relaxed_0cr"),
        ]
    )
    assert ok_sum["passed"] == 2
    assert len(submit_commit_times) == 2
    # Commit #1 at 80004.0; job 2 enters at 80004.0, waits 5.0 -> 80009.0, preps 4.0 -> commits at 80013.0 (>= 9.0s gap)
    assert submit_commit_times[0] == 80_004.0
    assert submit_commit_times[1] - submit_commit_times[0] >= 5.0 + 4.0


def test_select_project_id_fallback_and_cli_flow_queue_subcommand(tmp_path: Path, capsys):
    from film_pipeline import cli as fp_cli

    q = FSQ.FlowStaggeredQueue(relaxed_project_id="proj-shared", paid_project_ids=())
    assert q._select_project_id(FSQ.route_ultra_job(_make_item(tmp_path, "p_std", duration_s=6, lane="paid_standard")), 0) == "proj-shared"
    assert q._select_project_id(FSQ.route_ultra_job(_make_item(tmp_path, "p_omni", duration_s=6, lane="paid_omni")), 0) == "proj-shared"

    q_paid_only = FSQ.FlowStaggeredQueue(relaxed_project_id="", paid_project_ids=("proj-p1",))
    assert q_paid_only._select_project_id(FSQ.route_ultra_job(_make_item(tmp_path, "r_fb", duration_s=8, lane="relaxed_0cr")), 0) == "proj-p1"

    pfile = tmp_path / "cli_p.txt"
    pfile.write_text("CLI flow-queue test prompt.", encoding="utf-8")
    spec = tmp_path / "cli_spec.json"
    spec.write_text(
        json.dumps(
            {
                "endpoint": "http://127.0.0.1:9433",
                "relaxed_project_id": "proj-cli",
                "items": [
                    {
                        "job_id": "cli_fq_1",
                        "prompt_file": str(pfile),
                        "out_mp4": str(tmp_path / "out.mp4"),
                        "duration_s": 6,
                        "lane": "paid_omni",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = fp_cli.main(["flow-queue", "--spec", str(spec), "--dry-run"])
    assert rc == 0
    out_doc = json.loads(capsys.readouterr().out)
    assert out_doc["total_items"] == 1
    assert out_doc["items"][0]["route"]["lane"] == "paid_omni"
    assert out_doc["items"][0]["route"]["priority"] == ""


def test_default_subprocess_attempt_holds_gate_past_submitting_pending(tmp_path: Path, monkeypatch):
    """_default_subprocess_attempt must NOT exit/release gate on PREPARING/SUBMITTING + PENDING."""
    import sys
    from film_pipeline.providers import flow_rate_guard as FRG

    trace_log = tmp_path / "trace.jsonl"
    helper_py = tmp_path / "fake_flow_send.py"
    helper_py.write_text(
        "\n".join(
            [
                "import json, sys, time",
                "from pathlib import Path",
                "job_id, take_path_s, out_mp4_s, trace_s = sys.argv[1:5]",
                "take_p = Path(take_path_s)",
                "def emit(phase, res):",
                "    now = time.monotonic()",
                "    take_p.write_text(json.dumps({'result': res, 'submission_phase': phase}), encoding='utf-8')",
                "    with open(trace_s, 'a', encoding='utf-8') as f:",
                "        f.write(json.dumps({'job': job_id, 'phase': phase, 't': now}) + '\\n')",
                "emit('PREPARING', 'PENDING')",
                "time.sleep(0.25)",
                "emit('SUBMITTING', 'PENDING')",
                "time.sleep(0.50)",
                "emit('SUBMITTED', 'PENDING')",
                "time.sleep(1.50)",
                "Path(out_mp4_s).write_bytes(b'ftypmp42')",
                "emit('DONE', 'PASSED')",
            ]
        ),
        encoding="utf-8",
    )

    def fake_build_argv(self, item, route, *, project_id="", **_kw):
        return [
            sys.executable,
            str(helper_py),
            item.job_id,
            str(item.out_mp4.with_suffix(".take.json")),
            str(item.out_mp4),
            str(trace_log),
        ]

    monkeypatch.setattr(FSQ.FlowStaggeredQueue, "build_flow_send_argv", fake_build_argv)

    guard_dir = tmp_path / "guard_subproc"
    ep = "http://127.0.0.1:9434"
    q = FSQ.FlowStaggeredQueue(
        endpoint=ep,
        relaxed_project_id="proj-sub",
        max_inflight=2,
        min_submit_spacing_s=3.0,
        reconcile_mode="per_job",
        state_dir=guard_dir,
    )
    summary = q.run_sync(
        [
            _make_item(tmp_path, "sub_1", duration_s=8, lane="relaxed_0cr"),
            _make_item(tmp_path, "sub_2", duration_s=8, lane="relaxed_0cr"),
        ]
    )
    assert summary["passed"] == 2
    assert summary["failed"] == 0

    events = [json.loads(line) for line in trace_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_key = {(e["job"], e["phase"]): float(e["t"]) for e in events}
    # Job 2 must wait >= 3.0s AFTER Job 1 reached SUBMITTED (NOT after SUBMITTING!)
    assert by_key[("sub_2", "PREPARING")] >= by_key[("sub_1", "SUBMITTED")] + 2.85
    ledger = json.loads(FRG._ledger_path(ep, state_dir=guard_dir).read_text(encoding="utf-8"))
    assert len(ledger["sends"]) == 2
    assert ledger["sends"][1] - ledger["sends"][0] >= 2.95


