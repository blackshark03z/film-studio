"""Compare the real Flow queues on deterministic, entirely offline workloads."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from film_pipeline.providers import flow_staggered_queue as flow
from film_pipeline.providers.flow_rate_guard import active_inflight_count


CAPS = (1, 3, 6, 10)
JOBS = 20
SPACING_S = 8
RENDER_S = 90
SLOW_RENDER_S = 210
BASELINE_S = 2
PREP_S = 2
SCAN_S = 3
DOWNLOAD_S = 2
MODES = ("shared_wave", "per_job")


class VirtualLoop(asyncio.SelectorEventLoop):
    """Advance to the next timer only after all ready callbacks can run."""

    def __init__(self) -> None:
        super().__init__()
        self.virtual_time = 100_000.0

    def time(self) -> float:
        return self.virtual_time

    def _run_once(self) -> None:
        # CPython event-loop internals keep concurrent sleeps on one timeline.
        # Each run has a virtual deadline, so there is always a pending timer.
        if not self._ready and self._scheduled:
            self.virtual_time = max(self.virtual_time, self._scheduled[0].when())
        super()._run_once()


@dataclass
class JobTrace:
    kind: str
    endpoint: str = ""
    submit_started_s: float = 0
    submitted_s: float = 0
    render_ready_s: float = 0
    scans_s: list[float] = field(default_factory=list)
    downloaded_s: float | None = None


class MockProvider:
    def __init__(self, case: str, endpoints_by_project: dict[str, str]) -> None:
        self.traces: dict[str, JobTrace] = {}
        mixed_jobs = {0: "slow", 2: "recover", 3: "unknown"} if case == "mixed" else {}
        for i in range(JOBS):
            self.traces[f"job-{i:02}"] = JobTrace(mixed_jobs.get(i, "regular"))
        self.endpoints_by_project = endpoints_by_project
        self.start = asyncio.get_running_loop().time()
        self.submits = Counter()
        self.baselines = 0
        self.scan_calls = 0
        self.polls = 0

    def elapsed(self) -> float:
        return asyncio.get_running_loop().time() - self.start

    async def baseline(self, endpoint, project, **kwargs):
        assert endpoint == self.endpoints_by_project[project]
        self.baselines += 1
        await asyncio.sleep(BASELINE_S)
        return ["synthetic-old-card"]

    async def submit(self, item, route, project, *, submit_only, before_ids, **kwargs):
        assert route.expected_credits == 0 and not route.upscale_1080p
        trace = self.traces[item.job_id]
        trace.endpoint = self.endpoints_by_project[project]
        trace.submit_started_s = self.elapsed()
        if not submit_only:
            before_ids = await self.baseline(trace.endpoint, project)
        assert before_ids == ["synthetic-old-card"]
        await asyncio.sleep(PREP_S)
        self.submits[item.job_id] += 1
        trace.submitted_s = self.elapsed()
        trace.render_ready_s = trace.submitted_s + (
            SLOW_RENDER_S if trace.kind == "slow" else RENDER_S
        )
        return {
            "result": "SUBMITTED_DEFERRED",
            "submission_phase": "SUBMITTED",
            "before_ids": before_ids,
        }

    async def settle(self, endpoint, project, *, wave_submit_end_t, min_settle_s, poll_interval_s):
        assert endpoint == self.endpoints_by_project[project]
        # Synthetic readiness follows the 45 s minimum and 15 s poll cadence.
        while True:
            self.polls += 1
            age = self.elapsed() - (wave_submit_end_t - self.start)
            running = any(
                trace.endpoint == endpoint and trace.render_ready_s > self.elapsed()
                for trace in self.traces.values()
            )
            if age >= min_settle_s and not running:
                return
            step = min(poll_interval_s, min_settle_s - age) if age < min_settle_s else poll_interval_s
            await asyncio.sleep(step)

    async def bind(self, item):
        trace = self.traces[item.job_id]
        assert self.elapsed() >= trace.render_ready_s
        trace.scans_s.append(self.elapsed())
        if trace.kind == "unknown":
            return {"result": "UNBOUND", "scan_verified": False, "submission_phase": "SUBMITTED"}
        await asyncio.sleep(DOWNLOAD_S)
        if trace.kind == "recover" and len(trace.scans_s) == 1:
            return {"result": "DOWNLOAD_FAILED", "submission_phase": "SUBMITTED"}
        item.out_mp4.write_text(item.job_id, encoding="ascii")
        trace.downloaded_s = self.elapsed()
        return {"result": "PASSED", "media_id": item.job_id}

    async def scan(self, endpoint, project, entries, *, before_ids, **kwargs):
        assert endpoint == self.endpoints_by_project[project]
        assert before_ids == ["synthetic-old-card"]
        self.scan_calls += 1
        await asyncio.sleep(SCAN_S)
        results = {}
        for entry in entries:
            item = entry["item"]
            assert self.traces[item.job_id].endpoint == endpoint
            results[item.job_id] = await self.bind(item)
        return results

    async def wait_and_bind(self, item, route, project, submit_handle):
        trace = self.traces[item.job_id]
        await asyncio.sleep(trace.render_ready_s - self.elapsed())
        results = await self.scan(
            trace.endpoint, project, [{"item": item}], before_ids=submit_handle["before_ids"]
        )
        return {**submit_handle, **results[item.job_id]}


async def run_case(root: Path, mode: str, cap: int, endpoints: int, case: str) -> dict:
    root.mkdir()
    accounts = [
        flow.FlowAccountEndpoint(f"mock-{i}", f"http://mock-{i}.invalid", f"mock-project-{i}", max_inflight=cap)
        for i in range(endpoints)
    ]
    provider = MockProvider(case, {acct.relaxed_project_id: acct.endpoint for acct in accounts})
    items = []
    for jid in provider.traces:
        prompt = root / f"{jid}.txt"
        prompt.write_text(f"Synthetic prompt for {jid}.", encoding="ascii")
        items.append(flow.FlowQueueItem(
            job_id=jid, prompt_file=prompt, out_mp4=root / f"{jid}.mp4",
            start_token=jid, lane="relaxed_0cr", upscale_1080p=False,
        ))
    guard_dir = root / "guard"
    args = {
        "min_submit_spacing_s": SPACING_S,
        "state_dir": guard_dir,
        "reconcile_mode": mode,
        "submit_fn": provider.submit,
        "wait_and_bind_fn": provider.wait_and_bind,
        "baseline_scan_fn": provider.baseline,
        "wait_wave_settle_fn": provider.settle,
        "batch_reconcile_fn": provider.scan,
        "now_fn": asyncio.get_running_loop().time,
    }
    if endpoints == 1:
        account = accounts[0]
        queue = flow.FlowStaggeredQueue(
            endpoint=account.endpoint, relaxed_project_id=account.relaxed_project_id,
            max_inflight=cap, **args,
        )
    else:
        queue = flow.FlowMultiAccountPool(accounts, **args)

    summary = await asyncio.wait_for(queue.run(items), timeout=3600)
    makespan = provider.elapsed()
    expected_failed = int(case == "mixed")
    assert summary["status"] == ("PARTIAL_FAILURE" if expected_failed else "COMPLETED")
    assert summary["passed"] == JOBS - expected_failed and summary["failed"] == expected_failed
    assert summary["aborted"] == summary["total_expected_credits"] == 0
    assert provider.submits == Counter(dict.fromkeys(provider.traces, 1))
    if endpoints == 1:
        assert summary["reconcile_mode"] == mode
    else:
        assert summary["active_accounts"] == endpoints
        for account_summary in summary["per_account"].values():
            assert account_summary["assigned"] == JOBS // endpoints
            assert 1 <= account_summary["max_concurrent_observed"] <= cap
    assert len(summary["results"]) == JOBS
    assert 1 <= summary["max_concurrent_observed"] <= endpoints * cap
    for account in accounts:
        submitted = sorted(
            trace.submitted_s for trace in provider.traces.values() if trace.endpoint == account.endpoint
        )
        assert len(submitted) == JOBS // endpoints
        assert all(b - a >= SPACING_S for a, b in zip(submitted, submitted[1:]))
        assert not active_inflight_count(
            account.endpoint, state_dir=guard_dir, now_fn=args["now_fn"]
        )

    traces = []
    for item, result in zip(items, summary["results"]):
        trace = provider.traces[item.job_id]
        expected_scans = 2 if trace.kind == "recover" or (
            trace.kind == "unknown" and mode == "per_job"
        ) else 1
        assert len(trace.scans_s) == expected_scans
        assert item.job_id == result["job_id"] and result["attempts"] == 1
        assert provider.endpoints_by_project[result["project_id"]] == trace.endpoint
        if trace.kind == "unknown":
            assert result["status"] == "FAILED" and result["result"] == "UNBOUND"
            assert not item.out_mp4.exists()
        else:
            assert trace.downloaded_s is not None and result["status"] == "PASSED"
            assert item.out_mp4.read_text(encoding="ascii") == result["manifest"]["media_id"] == item.job_id
        traces.append({"job_id": item.job_id, "status": result["status"], **vars(trace)})
    ready = sorted(trace.downloaded_s for trace in provider.traces.values() if trace.downloaded_s is not None)
    return {
        "case": case, "endpoints": endpoints, "cap": cap, "mode": mode,
        "passed": summary["passed"], "failed": summary["failed"],
        "peak": summary["max_concurrent_observed"], "makespan_s": makespan,
        "p95_s": ready[math.ceil(0.95 * len(ready)) - 1],
        "clips_per_sim_hour": round(3600 * len(ready) / makespan, 1),
        "baselines": provider.baselines, "scan_calls": provider.scan_calls, "settle_polls": provider.polls,
        "submits": sum(provider.submits.values()), "duplicates": sum(n - 1 for n in provider.submits.values()),
        "jobs": traces,
    }


def unexpected_live_call(*args, **kwargs):
    raise AssertionError("An offline benchmark must use mock provider callbacks.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print results and per-job traces as JSON.")
    config = parser.parse_args()
    if not __debug__:
        parser.error("Run without Python optimization so benchmark checks stay enabled.")
    with TemporaryDirectory(prefix="filmstudio-flow-bench-") as scratch, ExitStack() as stack:
        root = Path(scratch)
        stack.enter_context(patch.dict(os.environ, {
            "FILM_STUDIO_TEST_ROOT": scratch,
            "AFP_STATE_DIR": scratch,
            "AFP_HALT_FILE": str(root / "halt.json"),
            "AFP_FLOW_GUARD_DIR": str(root / "guard"),
        }))
        for name in (
            "_default_subprocess_attempt", "_default_baseline_scan_over_cdp",
            "_default_wait_wave_settle_over_cdp", "_default_batch_reconcile_over_cdp",
            "_default_reload_tab_over_cdp",
        ):
            stack.enter_context(patch.object(flow.FlowStaggeredQueue, name, unexpected_live_call))
        rows = []
        for case in ("regular", "mixed"):
            for endpoints in (1, 2):
                for cap in CAPS:
                    for mode in MODES:
                        with asyncio.Runner(loop_factory=VirtualLoop) as runner:
                            rows.append(runner.run(run_case(
                                root / f"{case}-{endpoints}-{cap}-{mode}", mode, cap, endpoints, case,
                            )))
    if config.json:
        print(json.dumps(rows, indent=2))
    else:
        keys = tuple(key for key in rows[0] if key != "jobs")
        print("\t".join(keys))
        for row in rows:
            print("\t".join(str(row[key]) for key in keys))


if __name__ == "__main__":
    main()
