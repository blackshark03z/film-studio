"""Native Deterministic Staggered Dual-Lane Batch Queue Runner for Google Flow (Ultra 25k).

Safe in-house alternative to 3rd-party Chrome bulk extensions (`AutoFlow`, `VeoBulk`):
- Zero anti-bot evasion, zero fingerprint spoofing, zero random timing jitter, zero CAPTCHA solving.
- Enforces `outputs = "x1"` and routes Ultra clips deterministically across:
  * `relaxed_0cr`: `Veo 3.1 - Lite` (`relaxed`, `720p`, `4..8s`, `0.0` credits, optional 0-credit `1080p` upscale)
  * `paid_standard`: `Veo 3.1 - Lite` (`standard`, `720p`, `4..8s`, `5.0` credits)
  * `paid_omni`: `Omni 1.2 Flash` (`standard`, `720p`, `3s` / `9s` / `10s`, `3 * duration_s` credits)
- Holds `_submit_gate` (`asyncio.Lock`) ONLY during UI submission + deterministic submit spacing (`>= 5.0s`),
  releasing it immediately via `release_submit_gate` before the `45-120s` render wait so up to `max_inflight`
  (`6`, hard max `10`) renders overlap concurrently.
- Enforces `OWNER_POLICY.md` item 2 (`FLOW_SPEND_APPROVAL_REQUIRED` whenever total expected credits `> 0`
  without `owner_approved_spend=True`).
- Prevents `Retry-All` storms via deterministic `retry_backoff_s` (`15.0s`) and one-by-one `_submit_gate`
  re-acquisition; halts remaining queue items immediately on `ACCOUNT_WARNING`, `FLOW_RATE_LIMITED`, or
  `PRODUCTION_HALT`.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Mapping, Sequence

from film_pipeline.production.halt import is_halted, read_halt, set_halt
from film_pipeline.production.runtime import atomic_json
from film_pipeline.providers.flow_rate_guard import (
    DEFAULT_MAX_INFLIGHT,
    DEFAULT_MIN_SUBMIT_SPACING_S,
    DEFAULT_RELOAD_EVERY_N_SENDS,
    DEFAULT_STAGGERED_LOCK_TIMEOUT_S,
    HARD_MAX_INFLIGHT,
    MIN_SUBMIT_SPACING_FLOOR_S,
    _endpoint_slug,
    _state_dir,
    acquire_endpoint_lock,
    acquire_endpoint_lock_async,
    active_inflight_count,
    commit_staggered_submit_spacing,
    enforce_staggered_submit_spacing_async,
    evict_uploaded_frame_token,
    lookup_uploaded_frame_token,
    mark_tab_refreshed,
    record_completed_send_for_refresh,
    record_uploaded_frame_token,
    release_inflight_slot,
    reserve_inflight_slot,
    resolve_active_flow_model,
    set_endpoint_cooldown,
    wait_staggered_submit_spacing_async,
)

ROOT = Path(__file__).resolve().parents[3]
_REPO_FLOW_DIR = ROOT / "tools" / "drama_flow_ui"
_PKG_FLOW_DIR = Path(__file__).resolve().parent / "_flow_ui"
PLACEHOLDER_END_TOKEN = "tok" + ":<TAIL_OF_UPLOADED_END_FRAME>"

WAVE_MIN_SETTLE_S = 45.0
WAVE_POLL_INTERVAL_S = 15.0
WAVE_TIMEOUT_S = 600.0

GLOBAL_HALT_MARKERS = (
    "ACCOUNT_WARNING",
    "CAPTCHA",
)

HALT_RESULT_MARKERS = (
    "ACCOUNT_WARNING",
    "FLOW_RATE_LIMITED",
    "PRODUCTION_HALT",
    "HALT_PENDING",
    "CAPTCHA",
    "MULTI_TAB_FORBIDDEN",
)

RETRYABLE_RESULT_MARKERS = (
    "FLOW_FAILED",
    "TIMEOUT",
    "SEND_FAILED",
)

RECONCILE_ONLY_RETRY_MARKERS = (
    "DOWNLOAD_FAILED",
    "NO_VIDEO_UNDER_TILE",
)

NON_SUBMITTED_RESULT_MARKERS = (
    "PRE_SUBMIT_ERROR",
    "ABORTED",
    "SETTINGS_NOT_SET",
    "START_NOT_FOUND",
    "END_NOT_FOUND",
    "MULTI_TAB_FORBIDDEN",
    "ACCOUNT_WARNING",
    "CAPTCHA",
    "FLOW_RATE_LIMITED",
    "PRODUCTION_HALT",
    "HALT_PENDING",
    "STILL_RUNNING",
    "COOLDOWN",
    "NOT_SUBMITTED",
)


@dataclass(frozen=True)
class FlowAccountEndpoint:
    """Isolated browser account endpoint configuration for parallel multi-account Flow execution."""

    account_label: str
    endpoint: str
    relaxed_project_id: str = ""
    paid_project_ids: tuple[str, ...] = ()
    max_inflight: int = DEFAULT_MAX_INFLIGHT

    def __post_init__(self) -> None:
        label = str(self.account_label or "").strip()
        if not label:
            raise ValueError("FlowAccountEndpoint.account_label must be non-empty")
        ep = str(self.endpoint or "").strip()
        if not ep:
            raise ValueError("FlowAccountEndpoint.endpoint must be non-empty")
        object.__setattr__(self, "account_label", label)
        object.__setattr__(self, "endpoint", ep)
        object.__setattr__(self, "relaxed_project_id", str(self.relaxed_project_id or "").strip())
        object.__setattr__(
            self,
            "paid_project_ids",
            tuple(str(pid).strip() for pid in (self.paid_project_ids or ()) if str(pid).strip()),
        )
        object.__setattr__(self, "max_inflight", max(1, min(int(self.max_inflight), HARD_MAX_INFLIGHT)))


@dataclass
class FlowQueueItem:
    job_id: str
    prompt_file: Path
    out_mp4: Path
    start_file: Path | None = None
    end_file: Path | None = None
    start_token: str = ""
    end_token: str = ""
    duration_s: int = 8
    lane: str = "auto"
    upscale_1080p: bool = True
    max_attempts: int = 2

    def __post_init__(self) -> None:
        self.job_id = str(self.job_id or "").strip()
        if not self.job_id:
            raise ValueError("FlowQueueItem.job_id must be non-empty")
        self.prompt_file = Path(self.prompt_file)
        self.out_mp4 = Path(self.out_mp4)
        self.start_file = (
            Path(self.start_file)
            if self.start_file is not None and str(self.start_file).strip() != ""
            else None
        )
        self.end_file = (
            Path(self.end_file)
            if self.end_file is not None and str(self.end_file).strip() != ""
            else None
        )
        self.start_token = str(self.start_token or "").strip()
        self.end_token = str(self.end_token or "").strip()
        if isinstance(self.duration_s, bool):
            raise ValueError(f"Invalid boolean duration_s={self.duration_s!r}")
        self.duration_s = int(self.duration_s)
        self.lane = str(self.lane or "auto").strip()
        self.upscale_1080p = bool(self.upscale_1080p)
        self.max_attempts = max(1, int(self.max_attempts))


@dataclass(frozen=True)
class UltraRouteDecision:
    lane: str
    model: str
    priority: str
    resolution: str
    duration_s: int
    outputs: str
    expected_credits: float
    upscale_1080p: bool


def route_ultra_job(item: FlowQueueItem) -> UltraRouteDecision:
    """Deterministically map a `FlowQueueItem` onto an Ultra 25k Flow lane (`outputs='x1'` always)."""
    if isinstance(item.duration_s, bool):
        raise ValueError(f"Invalid duration_s={item.duration_s!r}")
    dur = int(item.duration_s)
    if dur < 3 or dur > 10:
        raise ValueError(
            f"Unsupported Flow Ultra duration_s={dur} for job '{item.job_id}': "
            "must be within 3..10s (0-credit 1080p upscale & Omni 1.2 Flash 720p cap at 10s)"
        )

    lane_key = str(item.lane or "auto").strip().lower()
    upscale = bool(item.upscale_1080p)

    if lane_key == "relaxed_0cr":
        if dur < 4 or dur > 8:
            raise ValueError(
                f"Unsupported duration_s={dur} for relaxed_0cr job '{item.job_id}': "
                "'Veo 3.1 - Lite' Lower Priority supports 4..8s only"
            )
        return UltraRouteDecision(
            lane="relaxed_0cr",
            model="Veo 3.1 - Lite",
            priority="relaxed",
            resolution="720p",
            duration_s=dur,
            outputs="x1",
            expected_credits=0.0,
            upscale_1080p=upscale,
        )

    if lane_key == "paid_omni":
        return UltraRouteDecision(
            lane="paid_omni",
            model="Omni 1.2 Flash",
            priority="",
            resolution="720p",
            duration_s=dur,
            outputs="x1",
            expected_credits=float(3 * dur),
            upscale_1080p=upscale,
        )

    if lane_key in ("paid_standard", "auto"):
        if 4 <= dur <= 8:
            return UltraRouteDecision(
                lane="paid_standard",
                model="Veo 3.1 - Lite",
                priority="standard",
                resolution="720p",
                duration_s=dur,
                outputs="x1",
                expected_credits=5.0,
                upscale_1080p=upscale,
            )
        return UltraRouteDecision(
            lane="paid_omni",
            model="Omni 1.2 Flash",
            priority="",
            resolution="720p",
            duration_s=dur,
            outputs="x1",
            expected_credits=float(3 * dur),
            upscale_1080p=upscale,
        )

    raise ValueError(
        f"Unsupported lane={item.lane!r} for job '{item.job_id}'; "
        "expected 'relaxed_0cr', 'paid_standard', 'paid_omni', or 'auto'"
    )


async def _maybe_await(val: Any) -> Any:
    if inspect.isawaitable(val):
        return await val
    return val


def _resolve_flow_send_script() -> Path:
    repo_candidate = _REPO_FLOW_DIR / "flow_send.py"
    if repo_candidate.is_file():
        return repo_candidate
    return _PKG_FLOW_DIR / "flow_send.py"


def _matches_any_marker(text: str, markers: Sequence[str]) -> bool:
    upper = str(text or "").upper()
    return any(m in upper for m in markers)


def _manifest_looks_submitted(manifest: Mapping[str, Any]) -> bool:
    phase = str(manifest.get("submission_phase") or "").upper()
    if phase in ("SUBMITTED", "WAITING", "RENDERING", "RECONCILING", "DONE"):
        return True
    res = str(manifest.get("result") or "").upper()
    err = str(manifest.get("error") or "").upper()
    if not res or res in ("PREPARING", "PENDING"):
        return False
    if _matches_any_marker(res, NON_SUBMITTED_RESULT_MARKERS) or _matches_any_marker(
        err, NON_SUBMITTED_RESULT_MARKERS
    ):
        return False
    return True


def _normalize_attempt_manifest(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        doc = dict(raw)
        doc.setdefault("result", "UNKNOWN")
        return doc
    if isinstance(raw, str):
        return {"result": raw}
    return {"result": "PASSED" if bool(raw) else "FLOW_FAILED"}


def _trigger_global_halt_if_warning(reason: str) -> None:
    if _matches_any_marker(reason, GLOBAL_HALT_MARKERS) and not is_halted():
        set_halt(reason, source="flow_staggered_queue")


def _call_with_optional_kwargs(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    accepted = kwargs if has_var_kw else {
        k: v
        for k, v in kwargs.items()
        if k in params and params[k].kind != inspect.Parameter.POSITIONAL_ONLY
    }
    return fn(*args, **accepted)


class FlowStaggeredQueue:
    """Async staggered dual-lane Flow batch runner with overlapping renders and serialized submit spacing."""

    def __init__(
        self,
        endpoint: str = "http://127.0.0.1:9333",
        relaxed_project_id: str = "",
        paid_project_ids: Sequence[str] = (),
        max_inflight: int = DEFAULT_MAX_INFLIGHT,
        min_submit_spacing_s: float = DEFAULT_MIN_SUBMIT_SPACING_S,
        reload_every_n_sends: int = DEFAULT_RELOAD_EVERY_N_SENDS,
        retry_backoff_s: float = 15.0,
        owner_approved_spend: bool = False,
        state_dir: Path | None = None,
        submit_fn: Callable[..., Any] | None = None,
        wait_and_bind_fn: Callable[..., Any] | None = None,
        execute_attempt_fn: Callable[..., Any] | None = None,
        reload_tab_fn: Callable[..., Any] | None = None,
        now_fn: Any = time.time,
        sleep_fn: Any = time.sleep,
        async_sleep_fn: Any = None,
        reconcile_mode: str = "shared_wave",
        wave_min_settle_s: float = WAVE_MIN_SETTLE_S,
        wave_poll_interval_s: float = WAVE_POLL_INTERVAL_S,
        wave_timeout_s: float = WAVE_TIMEOUT_S,
        baseline_scan_fn: Callable[..., Any] | None = None,
        wait_wave_settle_fn: Callable[..., Any] | None = None,
        batch_reconcile_fn: Callable[..., Any] | None = None,
        _render_observer: Callable[[int], None] | None = None,
    ) -> None:
        if reconcile_mode not in ("shared_wave", "per_job"):
            raise ValueError(f"Unsupported reconcile_mode={reconcile_mode!r}; expected 'shared_wave' or 'per_job'")
        self.endpoint = str(endpoint or "http://127.0.0.1:9333").strip()
        self.relaxed_project_id = str(relaxed_project_id or "").strip()
        self.paid_project_ids = tuple(
            str(pid).strip() for pid in (paid_project_ids or ()) if str(pid).strip()
        )
        self.max_inflight = max(1, min(int(max_inflight), HARD_MAX_INFLIGHT))
        self.min_submit_spacing_s = max(MIN_SUBMIT_SPACING_FLOOR_S, float(min_submit_spacing_s))
        self.reload_every_n_sends = max(1, int(reload_every_n_sends))
        self.retry_backoff_s = max(0.0, float(retry_backoff_s))
        self.owner_approved_spend = bool(owner_approved_spend)
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.reconcile_mode = reconcile_mode
        self.wave_min_settle_s = max(0.0, float(wave_min_settle_s))
        self.wave_poll_interval_s = max(0.1, float(wave_poll_interval_s))
        self.wave_timeout_s = max(1.0, float(wave_timeout_s))

        self.submit_fn = submit_fn
        self.wait_and_bind_fn = wait_and_bind_fn
        self.execute_attempt_fn = execute_attempt_fn
        self.reload_tab_fn = reload_tab_fn
        self.baseline_scan_fn = baseline_scan_fn
        self.wait_wave_settle_fn = wait_wave_settle_fn
        self.batch_reconcile_fn = batch_reconcile_fn
        self._render_observer = _render_observer

        self.now_fn = now_fn
        self.sleep_fn = sleep_fn
        if async_sleep_fn is not None:
            self.async_sleep_fn = async_sleep_fn
        elif sleep_fn is not time.sleep:
            async def _delegated_sleep(dt: float) -> None:
                sleep_fn(dt)
                await asyncio.sleep(0)
            self.async_sleep_fn = _delegated_sleep
        else:
            self.async_sleep_fn = asyncio.sleep

        self._submit_gate = asyncio.Lock()

    def effective_reconcile_mode(self) -> str:
        """Resolve effective reconciliation mode, preserving per_job compatibility for legacy callbacks."""
        if self.reconcile_mode == "per_job":
            return "per_job"
        if self.execute_attempt_fn is not None or (
            self.wait_and_bind_fn is not None and self.batch_reconcile_fn is None
        ):
            return "per_job"
        return "shared_wave"

    def _notify_render_delta(self, delta: int) -> None:
        if self._render_observer is not None:
            self._render_observer(delta)

    def _select_project_id(self, route: UltraRouteDecision, paid_ordinal: int) -> str:
        if route.lane == "relaxed_0cr":
            return self.relaxed_project_id or (self.paid_project_ids[0] if self.paid_project_ids else "")
        if self.paid_project_ids:
            return self.paid_project_ids[paid_ordinal % len(self.paid_project_ids)]
        return self.relaxed_project_id

    def _resolve_frame_tokens(
        self,
        item: FlowQueueItem,
        project_id: str,
        *,
        force_upload: bool = False,
        use_frame_cache: bool = True,
    ) -> tuple[str, str, bool, bool]:
        start_tok = "" if force_upload else item.start_token
        end_tok = "" if force_upload else item.end_token
        used_cached_start = False
        used_cached_end = False
        if use_frame_cache and not force_upload:
            if not start_tok and item.start_file is not None:
                cached_s = lookup_uploaded_frame_token(
                    self.endpoint, project_id, item.start_file, state_dir=self.state_dir
                )
                if cached_s:
                    start_tok = cached_s
                    used_cached_start = True
            if not end_tok and item.end_file is not None:
                cached_e = lookup_uploaded_frame_token(
                    self.endpoint, project_id, item.end_file, state_dir=self.state_dir
                )
                if cached_e:
                    end_tok = cached_e
                    used_cached_end = True
        return (start_tok, end_tok, used_cached_start, used_cached_end)

    def _cache_tokens_from_manifest(
        self,
        item: FlowQueueItem,
        project_id: str,
        manifest: Mapping[str, Any],
    ) -> None:
        if item.start_file is not None:
            up_start = str(manifest.get("uploaded_start_token") or "").strip()
            if up_start:
                record_uploaded_frame_token(
                    self.endpoint,
                    project_id,
                    item.start_file,
                    up_start,
                    state_dir=self.state_dir,
                    now_fn=self.now_fn,
                )
        if item.end_file is not None:
            up_end = str(manifest.get("uploaded_end_token") or "").strip()
            if up_end:
                record_uploaded_frame_token(
                    self.endpoint,
                    project_id,
                    item.end_file,
                    up_end,
                    state_dir=self.state_dir,
                    now_fn=self.now_fn,
                )

    def _evict_stale_cache_on_not_found(
        self,
        item: FlowQueueItem,
        project_id: str,
        res_code: str,
        used_cached_start: bool,
        used_cached_end: bool,
    ) -> bool:
        upper = str(res_code or "").upper()
        evicted = False
        if used_cached_start and item.start_file is not None and (
            "START_NOT_FOUND" in upper or "START_NOT_SET" in upper
        ):
            evict_uploaded_frame_token(
                self.endpoint,
                project_id,
                item.start_file,
                state_dir=self.state_dir,
                now_fn=self.now_fn,
            )
            evicted = True
        if used_cached_end and item.end_file is not None and (
            "END_NOT_FOUND" in upper or "END_NOT_SET" in upper
        ):
            evict_uploaded_frame_token(
                self.endpoint,
                project_id,
                item.end_file,
                state_dir=self.state_dir,
                now_fn=self.now_fn,
            )
            evicted = True
        return evicted

    def plan(self, items: Sequence[FlowQueueItem]) -> dict[str, Any]:
        """Deterministically route all items, assign project tabs, and sum expected credits without sending."""
        planned_entries: list[dict[str, Any]] = []
        paid_ordinal = 0
        total_credits = 0.0
        for item in items:
            route = route_ultra_job(item)
            canonical_model, _ = resolve_active_flow_model(route.model, strict=True)
            if canonical_model != route.model:
                route = UltraRouteDecision(
                    lane=route.lane,
                    model=canonical_model,
                    priority=route.priority,
                    resolution=route.resolution,
                    duration_s=route.duration_s,
                    outputs=route.outputs,
                    expected_credits=route.expected_credits,
                    upscale_1080p=route.upscale_1080p,
                )
            if route.lane == "relaxed_0cr":
                project_id = self._select_project_id(route, 0)
            else:
                project_id = self._select_project_id(route, paid_ordinal)
                paid_ordinal += 1
            total_credits += route.expected_credits
            planned_entries.append(
                {
                    "job_id": item.job_id,
                    "out_mp4": str(item.out_mp4),
                    "project_id": project_id,
                    "max_attempts": item.max_attempts,
                    "route": asdict(route),
                }
            )
        return {
            "endpoint": self.endpoint,
            "max_inflight": self.max_inflight,
            "min_submit_spacing_s": self.min_submit_spacing_s,
            "reload_every_n_sends": self.reload_every_n_sends,
            "total_items": len(planned_entries),
            "total_expected_credits": round(total_credits, 2),
            "owner_approved_spend": self.owner_approved_spend,
            "spend_approval_required": bool(total_credits > 0.0 and not self.owner_approved_spend),
            "items": planned_entries,
        }

    def build_flow_send_argv(
        self,
        item: FlowQueueItem,
        route: UltraRouteDecision,
        *,
        project_id: str = "",
        submit_only: bool = False,
        skip_front_snapshot: bool = False,
        before_ids_json: Path | None = None,
        force_upload: bool = False,
        use_frame_cache: bool = True,
    ) -> list[str]:
        """Build deterministic `flow_send.py --staggered` argv for a single routed queue item."""
        resolved_model, _ = resolve_active_flow_model(route.model, strict=True)
        flow_send = _resolve_flow_send_script()
        start_tok, end_tok, _, _ = self._resolve_frame_tokens(
            item,
            project_id,
            force_upload=force_upload,
            use_frame_cache=use_frame_cache,
        )
        argv = [
            sys.executable,
            str(flow_send),
            str(item.prompt_file),
            str(item.out_mp4),
            "--staggered",
        ]
        if start_tok:
            argv += ["--start", start_tok]
            if item.start_file is not None:
                argv += ["--start-file", str(item.start_file)]
            if item.end_file is not None:
                if end_tok:
                    argv += ["--end", end_tok, "--end-file", str(item.end_file)]
                elif not item.start_token:
                    argv += ["--upload-frames", "--end-file", str(item.end_file)]
                else:
                    argv += ["--end", PLACEHOLDER_END_TOKEN, "--end-file", str(item.end_file)]
        elif item.start_file is not None:
            argv += ["--upload-frames", "--start-file", str(item.start_file)]
            if item.end_file is not None:
                argv += ["--end-file", str(item.end_file)]

        argv += [
            "--expected-credits",
            str(route.expected_credits),
            "--model",
            resolved_model,
            "--duration",
            str(route.duration_s),
            "--resolution",
            route.resolution,
        ]
        if route.priority:
            argv += ["--priority", route.priority]
        if route.upscale_1080p:
            argv += ["--upscale-1080p"]
        if submit_only:
            argv += ["--submit-only"]
        elif skip_front_snapshot:
            argv += ["--skip-front-snapshot"]
        if before_ids_json is not None:
            argv += ["--before-ids-json", str(before_ids_json)]
        return argv

    async def _default_subprocess_attempt(
        self,
        item: FlowQueueItem,
        route: UltraRouteDecision,
        project_id: str,
        release_submit_gate: Callable[[], None],
        *,
        submit_only: bool = False,
        skip_front_snapshot: bool = False,
        before_ids_json: Path | None = None,
        force_upload: bool = False,
        use_frame_cache: bool = True,
        on_submitted: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Invoke `flow_send.py --staggered`, releasing `_submit_gate` once UI submission completes."""
        argv = self.build_flow_send_argv(
            item,
            route,
            project_id=project_id,
            submit_only=submit_only,
            skip_front_snapshot=skip_front_snapshot,
            before_ids_json=before_ids_json,
            force_upload=force_upload,
            use_frame_cache=use_frame_cache,
        )
        manifest_path = item.out_mp4.with_suffix(".take.json")
        if not item.out_mp4.exists() and manifest_path.is_file():
            try:
                manifest_path.unlink()
            except OSError:
                pass

        child_env = os.environ.copy()
        child_env["AFP_FLOW_CDP"] = self.endpoint
        child_env["AFP_FLOW_PROJECT"] = project_id
        child_env["AFP_FLOW_QUEUE_MANAGED"] = "1"
        if self.state_dir is not None:
            child_env["AFP_FLOW_GUARD_DIR"] = str(self.state_dir)

        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=child_env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        submitted_recorded = False

        def _record_submitted_once() -> None:
            nonlocal submitted_recorded
            if not submitted_recorded and on_submitted is not None:
                submitted_recorded = True
                on_submitted()

        # Monitor `<stem>.take.json` until `flow_send.py` moves past PREPARING/submitting (or exits early),
        # then immediately release `_submit_gate` so the next queued clip can submit after `min_submit_spacing_s`.
        submit_wait_deadline = time.monotonic() + 90.0
        while proc.returncode is None and time.monotonic() < submit_wait_deadline:
            if manifest_path.is_file():
                try:
                    doc = json.loads(manifest_path.read_text(encoding="utf-8"))
                    phase = str(doc.get("submission_phase") or "").upper()
                    res = str(doc.get("result") or "").upper()
                    if phase in ("SUBMITTED", "WAITING", "RENDERING", "RECONCILING", "DONE") or (
                        res and res not in ("PREPARING", "PENDING")
                    ):
                        if phase in ("SUBMITTED", "WAITING", "RENDERING", "RECONCILING", "DONE") or res in (
                            "SUBMITTED_DEFERRED",
                            "PASSED",
                        ):
                            _record_submitted_once()
                        release_submit_gate()
                        break
                except (OSError, ValueError):
                    pass
            await asyncio.sleep(0.2)

        release_submit_gate()
        _, stderr_bytes = await proc.communicate()
        if manifest_path.is_file():
            try:
                body = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(body, dict):
                    body.setdefault("returncode", proc.returncode)
                    if _manifest_looks_submitted(body):
                        _record_submitted_once()
                    return body
            except (OSError, ValueError):
                pass
        stderr_tail = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()[-240:]
        return {
            "result": "NO_MANIFEST" if proc.returncode == 0 else "SEND_FAILED",
            "returncode": proc.returncode,
            "stderr": stderr_tail,
        }

    async def _default_reload_tab_over_cdp(self, endpoint: str, project_id: str) -> None:  # pragma: no cover - live browser
        from patchright.async_api import async_playwright

        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.connect_over_cdp(endpoint, timeout=30000)
            if not browser.contexts:
                return
            ctx = browser.contexts[0]
            for page in ctx.pages:
                u = str(page.url or "")
                if ("flow.google.com/project/" in u or "labs.google/fx/tools/flow/project/" in u) and (
                    not project_id or f"/project/{project_id}" in u
                ):
                    await page.reload(wait_until="domcontentloaded", timeout=30000)
                    break
        finally:
            await pw.stop()

    async def _invoke_attempt(
        self,
        item: FlowQueueItem,
        route: UltraRouteDecision,
        project_id: str,
        release_submit_gate: Callable[[], None],
        *,
        submit_only: bool = False,
        skip_front_snapshot: bool = False,
        before_ids_json: Path | None = None,
        before_ids: Sequence[str] = (),
        force_upload: bool = False,
        on_submitted: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if self.execute_attempt_fn is not None:
            gate_released = False

            def _release_on_exec() -> None:
                nonlocal gate_released
                if not gate_released:
                    gate_released = True
                    if on_submitted is not None:
                        on_submitted()
                release_submit_gate()

            raw = await _maybe_await(
                self.execute_attempt_fn(item, route, project_id, _release_on_exec)
            )
            norm = _normalize_attempt_manifest(raw)
            if not gate_released and on_submitted is not None and _manifest_looks_submitted(norm):
                on_submitted()
            return norm

        if self.submit_fn is not None:
            argv = self.build_flow_send_argv(
                item,
                route,
                project_id=project_id,
                submit_only=submit_only,
                skip_front_snapshot=skip_front_snapshot,
                before_ids_json=before_ids_json,
                force_upload=force_upload,
            )
            submit_handle = await _maybe_await(
                _call_with_optional_kwargs(
                    self.submit_fn,
                    item,
                    route,
                    project_id,
                    argv=argv,
                    submit_only=submit_only,
                    skip_front_snapshot=skip_front_snapshot,
                    before_ids=list(before_ids),
                    before_ids_json=before_ids_json,
                    force_upload=force_upload,
                )
            )
            norm_submit = _normalize_attempt_manifest(submit_handle)
            if on_submitted is not None and _manifest_looks_submitted(norm_submit):
                on_submitted()
            release_submit_gate()
            if not submit_only and self.wait_and_bind_fn is not None:
                raw = await _maybe_await(
                    self.wait_and_bind_fn(item, route, project_id, submit_handle)
                )
                return _normalize_attempt_manifest(raw)
            return norm_submit

        return await self._default_subprocess_attempt(
            item,
            route,
            project_id,
            release_submit_gate,
            submit_only=submit_only,
            skip_front_snapshot=skip_front_snapshot,
            before_ids_json=before_ids_json,
            force_upload=force_upload,
            on_submitted=on_submitted,
        )

    async def _default_baseline_scan_over_cdp(  # pragma: no cover - live browser
        self,
        endpoint: str,
        project_id: str,
        scan: int = 8,
    ) -> list[str]:
        flow_dir = _resolve_flow_send_script().parent
        if str(flow_dir) not in sys.path:
            sys.path.insert(0, str(flow_dir))
        import flow_send as fs  # noqa: E402
        from patchright.async_api import async_playwright

        async with acquire_endpoint_lock_async(
            endpoint,
            state_dir=self.state_dir,
            timeout_s=DEFAULT_STAGGERED_LOCK_TIMEOUT_S,
            async_sleep_fn=self.async_sleep_fn,
        ):
            pw = await async_playwright().start()
            try:
                browser = await pw.chromium.connect_over_cdp(endpoint, timeout=30000)
                if not browser.contexts:
                    return []
                ctx = browser.contexts[0]
                page = fs.select_flow_page(ctx.pages, project_id)
                if page is None:
                    return []
                job = await page.evaluate(fs.JS_JOB_STATE)
                if job.get("account_warning"):
                    raise RuntimeError(f"ACCOUNT_WARNING_OR_CAPTCHA: {fs.ACCOUNT_WARNING}")
                if job.get("rate_limited"):
                    set_endpoint_cooldown(
                        endpoint, reason=fs.RATE_LIMITED, state_dir=self.state_dir, now_fn=self.now_fn
                    )
                    raise RuntimeError(f"FLOW_RATE_LIMITED: {fs.RATE_LIMITED}")
                await page.set_viewport_size({"width": 1280, "height": 720})
                await page.keyboard.press("Escape")
                snap = await fs.front_snapshot(page, page.url, scan=scan)
                return list((snap or {}).get("before_ids") or [])
            finally:
                await pw.stop()

    async def _default_wait_wave_settle_over_cdp(  # pragma: no cover - live browser
        self,
        endpoint: str,
        project_id: str,
        wave_submit_end_t: float,
    ) -> None:
        flow_dir = _resolve_flow_send_script().parent
        if str(flow_dir) not in sys.path:
            sys.path.insert(0, str(flow_dir))
        import flow_send as fs  # noqa: E402
        from patchright.async_api import async_playwright

        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.connect_over_cdp(endpoint, timeout=30000)
            ctx = browser.contexts[0] if browser.contexts else None
            page = fs.select_flow_page(ctx.pages, project_id) if ctx else None
            while True:
                elapsed = max(0.0, float(self.now_fn()) - wave_submit_end_t)
                running = False
                if page is not None:
                    try:
                        job = await page.evaluate(fs.JS_JOB_STATE)
                        if job.get("account_warning"):
                            raise RuntimeError(f"ACCOUNT_WARNING_OR_CAPTCHA: {fs.ACCOUNT_WARNING}")
                        if job.get("rate_limited"):
                            set_endpoint_cooldown(
                                endpoint,
                                reason=fs.RATE_LIMITED,
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                            )
                            raise RuntimeError(f"FLOW_RATE_LIMITED: {fs.RATE_LIMITED}")
                        running = bool(job.get("running"))
                    except RuntimeError:
                        raise
                    except Exception:  # noqa: BLE001 - transient navigation while tab renders
                        running = True
                if elapsed >= self.wave_min_settle_s and not running:
                    return
                if elapsed >= self.wave_timeout_s:
                    return
                if elapsed < self.wave_min_settle_s:
                    step_s = min(self.wave_poll_interval_s, max(1.0, self.wave_min_settle_s - elapsed))
                else:
                    step_s = self.wave_poll_interval_s
                await self.async_sleep_fn(step_s)
        finally:
            await pw.stop()

    async def _default_batch_reconcile_over_cdp(  # pragma: no cover - live browser
        self,
        endpoint: str,
        project_id: str,
        wave_entries: Sequence[Mapping[str, Any]],
        scan: int,
        before_ids: Sequence[str],
    ) -> dict[str, dict[str, Any]]:
        flow_dir = _resolve_flow_send_script().parent
        if str(flow_dir) not in sys.path:
            sys.path.insert(0, str(flow_dir))
        import flow_bind as fb  # noqa: E402
        import flow_reconcile as fr  # noqa: E402
        import flow_send as fs  # noqa: E402
        from patchright.async_api import async_playwright

        out_map: dict[str, dict[str, Any]] = {}
        async with acquire_endpoint_lock_async(
            endpoint,
            state_dir=self.state_dir,
            timeout_s=DEFAULT_STAGGERED_LOCK_TIMEOUT_S,
            async_sleep_fn=self.async_sleep_fn,
        ):
            pw = await async_playwright().start()
            try:
                browser = await pw.chromium.connect_over_cdp(endpoint, timeout=30000)
                if not browser.contexts:
                    return {
                        e["item"].job_id: {"result": "UNBOUND", "error": "NO_FLOW_CONTEXT"}
                        for e in wave_entries
                    }
                ctx = browser.contexts[0]
                page = fs.select_flow_page(ctx.pages, project_id)
                if page is None:
                    return {
                        e["item"].job_id: {"result": "UNBOUND", "error": "NO_FLOW_TAB"}
                        for e in wave_entries
                    }
                job = await page.evaluate(fs.JS_JOB_STATE)
                if job.get("account_warning"):
                    raise RuntimeError(f"ACCOUNT_WARNING_OR_CAPTCHA: {fs.ACCOUNT_WARNING}")
                if job.get("rate_limited"):
                    set_endpoint_cooldown(
                        endpoint, reason=fs.RATE_LIMITED, state_dir=self.state_dir, now_fn=self.now_fn
                    )
                    raise RuntimeError(f"FLOW_RATE_LIMITED: {fs.RATE_LIMITED}")
                await page.set_viewport_size({"width": 1280, "height": 720})
                await page.keyboard.press("Escape")
                details = await fr.scan_gallery(page, scan)
                wave_stems_by_dir: dict[Path, set[str]] = {}
                for entry in wave_entries:
                    out_p = entry["item"].out_mp4
                    wave_stems_by_dir.setdefault(out_p.parent, set()).add(out_p.stem)
                known_by_dir = {
                    parent: fr.known_ids(parent, parent, frozenset(stems))
                    for parent, stems in wave_stems_by_dir.items()
                }
                claimed_ids: set[str] = set()
                before_set = {str(x) for x in (before_ids or ()) if str(x)}
                prompt_entries: list[tuple[dict[str, Any], str]] = [
                    (entry, entry["item"].prompt_file.read_text(encoding="utf-8").strip())
                    for entry in wave_entries
                ]
                # Match longest prompts first so a shorter prompt that is a substring of another
                # wave prompt does not collide as AMBIGUOUS once the longer clip is claimed.
                prompt_entries.sort(key=lambda pair: -len(pair[1]))
                for entry, prompt in prompt_entries:
                    item: FlowQueueItem = entry["item"]
                    route: UltraRouteDecision = entry["route"]
                    excluded = known_by_dir.get(item.out_mp4.parent, set()) | before_set | claimed_ids
                    res = fb.reconcile(prompt, details, excluded)
                    if res["result"] == "BOUND":
                        mid = res["media_id"]
                        claimed_ids.add(mid)
                        failed = await fr.download_nth(
                            page,
                            ctx,
                            res["index"],
                            item.out_mp4,
                            media_id=mid,
                            prompt=prompt,
                            upscale_1080p=route.upscale_1080p,
                        )
                        if failed:
                            out_map[item.job_id] = {
                                "result": failed,
                                "media_id": mid,
                                "media_id_tail": mid[-8:],
                                "scanned": len(details),
                            }
                        else:
                            data = item.out_mp4.read_bytes()
                            manifest = {
                                "result": "PASSED",
                                "binding": "SHARED_WAVE_RECONCILE",
                                "media_id": mid,
                                "media_id_tail": mid[-8:],
                                "file": item.out_mp4.name,
                                "sha256": hashlib.sha256(data).hexdigest(),
                                "bytes": len(data),
                                "duration_s": fs.probe_duration(item.out_mp4),
                                "scanned": len(details),
                            }
                            take_path = item.out_mp4.with_suffix(".take.json")
                            prev_take = {}
                            if take_path.is_file():
                                try:
                                    prev_take = json.loads(take_path.read_text(encoding="utf-8"))
                                except (OSError, ValueError):
                                    prev_take = {}
                            if isinstance(prev_take, dict):
                                atomic_json(take_path, {**prev_take, **manifest})
                            out_map[item.job_id] = manifest
                    elif res["result"] == "AMBIGUOUS":
                        out_map[item.job_id] = {
                            "result": "AMBIGUOUS",
                            "media_ids": res.get("media_ids", []),
                            "scanned": len(details),
                        }
                    else:
                        out_map[item.job_id] = {
                            "result": "UNBOUND",
                            "why": res.get("why", "NOT_IN_GALLERY"),
                            "scanned": len(details),
                        }
                return out_map
            finally:
                await pw.stop()

    def _route_batch(
        self, items: Sequence[FlowQueueItem]
    ) -> tuple[list[tuple[int, FlowQueueItem, UltraRouteDecision, str]], float]:
        routed_batch: list[tuple[int, FlowQueueItem, UltraRouteDecision, str]] = []
        paid_ordinal = 0
        total_expected_credits = 0.0

        for idx, item in enumerate(items):
            route = route_ultra_job(item)
            canonical_model, _ = resolve_active_flow_model(route.model, strict=True)
            if canonical_model != route.model:
                route = UltraRouteDecision(
                    lane=route.lane,
                    model=canonical_model,
                    priority=route.priority,
                    resolution=route.resolution,
                    duration_s=route.duration_s,
                    outputs=route.outputs,
                    expected_credits=route.expected_credits,
                    upscale_1080p=route.upscale_1080p,
                )
            if route.lane == "relaxed_0cr":
                project_id = self._select_project_id(route, 0)
            else:
                project_id = self._select_project_id(route, paid_ordinal)
                paid_ordinal += 1
            total_expected_credits += route.expected_credits
            routed_batch.append((idx, item, route, project_id))
        return (routed_batch, total_expected_credits)

    async def run(self, items: Sequence[FlowQueueItem]) -> dict[str, Any]:
        """Execute `items` with staggered UI submits (`>= 5.0s`), overlapping renders (`<= max_inflight`), and spend/halt gates."""
        self._submit_gate = asyncio.Lock()
        routed_batch, total_expected_credits = self._route_batch(items)

        # OWNER_POLICY.md item 2: Flow spend ALWAYS requires explicit Owner approval before sending anything
        if total_expected_credits > 0.0 and not self.owner_approved_spend:
            raise RuntimeError(
                f"FLOW_SPEND_APPROVAL_REQUIRED: batch expects {total_expected_credits:.1f} Flow credits; "
                "set owner_approved_spend=True (--owner-approved-spend) per OWNER_POLICY.md"
            )

        if self.effective_reconcile_mode() == "shared_wave":
            return await self._run_shared_wave(routed_batch, total_expected_credits)
        return await self._run_per_job(routed_batch, total_expected_credits)

    async def _run_per_job(
        self,
        routed_batch: list[tuple[int, FlowQueueItem, UltraRouteDecision, str]],
        total_expected_credits: float,
    ) -> dict[str, Any]:
        inflight_sem = asyncio.Semaphore(self.max_inflight)
        results: list[dict[str, Any] | None] = [None] * len(routed_batch)
        halt_reason: str = ""
        active_renders = 0
        max_concurrent_observed = 0
        reloads_triggered = 0
        pending_reload_projects: set[str] = set()
        uses_mock_runner = self.execute_attempt_fn is not None or self.submit_fn is not None

        def trigger_queue_halt(reason: str) -> None:
            nonlocal halt_reason
            if not halt_reason:
                halt_reason = str(reason or "PRODUCTION_HALT").strip()
            _trigger_global_halt_if_warning(halt_reason)

        async def maybe_execute_tab_reload(project_id: str) -> None:
            nonlocal reloads_triggered
            proj_key = project_id or "default"
            if proj_key not in pending_reload_projects:
                return
            if self.reload_tab_fn is None and uses_mock_runner:
                pending_reload_projects.discard(proj_key)
                return

            async with self._submit_gate:
                if proj_key not in pending_reload_projects or halt_reason:
                    return
                if (
                    active_inflight_count(
                        self.endpoint,
                        project_id=project_id,
                        state_dir=self.state_dir,
                        now_fn=self.now_fn,
                    )
                    != 0
                ):
                    return
                reload_callable = self.reload_tab_fn or self._default_reload_tab_over_cdp
                await _maybe_await(reload_callable(self.endpoint, project_id))
                mark_tab_refreshed(
                    self.endpoint,
                    project_id,
                    state_dir=self.state_dir,
                    now_fn=self.now_fn,
                )
                pending_reload_projects.discard(proj_key)
                reloads_triggered += 1

        async def run_one_item(
            idx: int,
            item: FlowQueueItem,
            route: UltraRouteDecision,
            project_id: str,
        ) -> None:
            nonlocal active_renders, max_concurrent_observed

            attempts = 0
            last_manifest: dict[str, Any] = {}
            last_error = ""
            force_upload = False
            cache_fallback_used = False

            while attempts < item.max_attempts:
                if halt_reason or is_halted():
                    if not halt_reason and is_halted():
                        trigger_queue_halt(
                            f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                        )
                    results[idx] = {
                        "job_id": item.job_id,
                        "status": "ABORTED",
                        "result": "ABORTED_BY_HALT",
                        "attempts": attempts,
                        "project_id": project_id,
                        "route": asdict(route),
                        "out_mp4": str(item.out_mp4),
                        "manifest": last_manifest,
                        "error": halt_reason,
                    }
                    return

                used_cached_start = False
                used_cached_end = False
                async with inflight_sem:
                    if halt_reason or is_halted():
                        if not halt_reason and is_halted():
                            trigger_queue_halt(
                                f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                            )
                        results[idx] = {
                            "job_id": item.job_id,
                            "status": "ABORTED",
                            "result": "ABORTED_BY_HALT",
                            "attempts": attempts,
                            "project_id": project_id,
                            "route": asdict(route),
                            "out_mp4": str(item.out_mp4),
                            "manifest": last_manifest,
                            "error": halt_reason,
                        }
                        return

                    attempts += 1
                    slot_id = f"{item.job_id}#a{attempts}"
                    slot_reserved = False
                    gate_held = False
                    counted_render = False

                    await self._submit_gate.acquire()
                    gate_held = True

                    def release_submit_gate() -> None:
                        nonlocal gate_held
                        if gate_held:
                            gate_held = False
                            self._submit_gate.release()

                    try:
                        if halt_reason or is_halted():
                            attempts -= 1
                            if not halt_reason and is_halted():
                                trigger_queue_halt(
                                    f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                                )
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "ABORTED",
                                "result": "ABORTED_BY_HALT",
                                "attempts": attempts,
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": last_manifest,
                                "error": halt_reason,
                            }
                            return

                        _, _, used_cached_start, used_cached_end = self._resolve_frame_tokens(
                            item, project_id, force_upload=force_upload
                        )
                        reserve_inflight_slot(
                            self.endpoint,
                            slot_id,
                            project_id=project_id,
                            lane=route.lane,
                            max_inflight=self.max_inflight,
                            state_dir=self.state_dir,
                            now_fn=self.now_fn,
                        )
                        slot_reserved = True
                        counted_render = True
                        active_renders += 1
                        self._notify_render_delta(1)
                        if active_renders > max_concurrent_observed:
                            max_concurrent_observed = active_renders

                        await wait_staggered_submit_spacing_async(
                            self.endpoint,
                            min_spacing_s=self.min_submit_spacing_s,
                            max_inline_wait_s=max(15.0, self.min_submit_spacing_s + 10.0),
                            state_dir=self.state_dir,
                            now_fn=self.now_fn,
                            async_sleep_fn=self.async_sleep_fn,
                        )

                        def _commit_per_job_submit() -> None:
                            commit_staggered_submit_spacing(
                                self.endpoint,
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                            )

                        manifest = await self._invoke_attempt(
                            item,
                            route,
                            project_id,
                            release_submit_gate,
                            force_upload=force_upload,
                            on_submitted=_commit_per_job_submit,
                        )
                        last_manifest = manifest
                        self._cache_tokens_from_manifest(item, project_id, manifest)
                        res_code = str(manifest.get("result") or "")
                        last_error = str(manifest.get("error") or res_code)
                    except Exception as exc:  # noqa: BLE001
                        err_text = str(exc) or type(exc).__name__
                        last_error = err_text
                        last_manifest = {"result": err_text, "error": err_text}
                        res_code = err_text
                    finally:
                        if counted_render:
                            active_renders = max(0, active_renders - 1)
                            self._notify_render_delta(-1)
                        release_submit_gate()
                        if slot_reserved:
                            release_inflight_slot(
                                self.endpoint,
                                slot_id,
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                            )

                if (
                    not cache_fallback_used
                    and (used_cached_start or used_cached_end)
                    and self._evict_stale_cache_on_not_found(
                        item, project_id, res_code, used_cached_start, used_cached_end
                    )
                ):
                    cache_fallback_used = True
                    force_upload = True
                    attempts -= 1
                    continue

                # Evaluate outcome outside `inflight_sem` so slot/semaphore are already freed
                if res_code == "PASSED" and not halt_reason:
                    refresh_info = record_completed_send_for_refresh(
                        self.endpoint,
                        project_id,
                        reload_every_n=self.reload_every_n_sends,
                        state_dir=self.state_dir,
                        now_fn=self.now_fn,
                    )
                    if int(refresh_info.get("sends_since_reload", 0)) >= self.reload_every_n_sends:
                        pending_reload_projects.add(project_id or "default")
                    if refresh_info.get("needs_reload") or (project_id or "default") in pending_reload_projects:
                        await maybe_execute_tab_reload(project_id)

                    results[idx] = {
                        "job_id": item.job_id,
                        "status": "PASSED",
                        "result": "PASSED",
                        "attempts": attempts,
                        "project_id": project_id,
                        "route": asdict(route),
                        "out_mp4": str(item.out_mp4),
                        "manifest": last_manifest,
                        "error": "",
                    }
                    return

                # Check if a global halt or rate-limit circuit breaker fired
                if _matches_any_marker(res_code, HALT_RESULT_MARKERS) or _matches_any_marker(
                    last_error, HALT_RESULT_MARKERS
                ) or is_halted():
                    reason = (
                        res_code
                        if _matches_any_marker(res_code, HALT_RESULT_MARKERS)
                        else (
                            last_error
                            if _matches_any_marker(last_error, HALT_RESULT_MARKERS)
                            else f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                        )
                    )
                    trigger_queue_halt(reason)
                    results[idx] = {
                        "job_id": item.job_id,
                        "status": "FAILED",
                        "result": res_code or "HALTED",
                        "attempts": attempts,
                        "project_id": project_id,
                        "route": asdict(route),
                        "out_mp4": str(item.out_mp4),
                        "manifest": last_manifest,
                        "error": reason,
                    }
                    return

                # If pending reload was waiting for active renders on `project_id` to drain, check now
                if (project_id or "default") in pending_reload_projects:
                    await maybe_execute_tab_reload(project_id)

                # Retry only transient failures (`FLOW_FAILED`, `TIMEOUT`, etc.) with deterministic backoff
                is_retryable = _matches_any_marker(res_code, RETRYABLE_RESULT_MARKERS)
                if not is_retryable or attempts >= item.max_attempts:
                    results[idx] = {
                        "job_id": item.job_id,
                        "status": "FAILED",
                        "result": res_code or "FAILED",
                        "attempts": attempts,
                        "project_id": project_id,
                        "route": asdict(route),
                        "out_mp4": str(item.out_mp4),
                        "manifest": last_manifest,
                        "error": last_error,
                    }
                    return

                if self.retry_backoff_s > 0.0 and not halt_reason:
                    await self.async_sleep_fn(self.retry_backoff_s)

            # Loop exhausted (defensive fallback)
            results[idx] = {
                "job_id": item.job_id,
                "status": "FAILED",
                "result": str(last_manifest.get("result") or "FAILED"),
                "attempts": attempts,
                "project_id": project_id,
                "route": asdict(route),
                "out_mp4": str(item.out_mp4),
                "manifest": last_manifest,
                "error": last_error,
            }

        tasks = [
            asyncio.create_task(run_one_item(idx, item, route, project_id))
            for idx, item, route, project_id in routed_batch
        ]
        if tasks:
            await asyncio.gather(*tasks)

        # Final sweep in case a tab reached `reload_every_n_sends` while sibling renders were still draining
        for proj in list(pending_reload_projects):
            actual_proj = "" if proj == "default" else proj
            await maybe_execute_tab_reload(actual_proj)

        final_results = [r for r in results if r is not None]
        passed_count = sum(1 for r in final_results if r["status"] == "PASSED")
        failed_count = sum(1 for r in final_results if r["status"] == "FAILED")
        aborted_count = sum(1 for r in final_results if r["status"] == "ABORTED")

        if halt_reason:
            overall_status = "HALTED"
        elif failed_count == 0 and aborted_count == 0:
            overall_status = "COMPLETED"
        else:
            overall_status = "PARTIAL_FAILURE"

        return {
            "status": overall_status,
            "halted": bool(halt_reason),
            "halt_reason": halt_reason,
            "reconcile_mode": "per_job",
            "total_items": len(final_results),
            "passed": passed_count,
            "failed": failed_count,
            "aborted": aborted_count,
            "total_expected_credits": round(total_expected_credits, 2),
            "max_concurrent_observed": max_concurrent_observed,
            "reloads_triggered": reloads_triggered,
            "results": final_results,
        }

    async def _run_shared_wave(
        self,
        routed_batch: list[tuple[int, FlowQueueItem, UltraRouteDecision, str]],
        total_expected_credits: float,
    ) -> dict[str, Any]:
        results: list[dict[str, Any] | None] = [None] * len(routed_batch)
        attempts_by_idx: dict[int, int] = {idx: 0 for idx, *_ in routed_batch}
        last_manifest_by_idx: dict[int, dict[str, Any]] = {idx: {} for idx, *_ in routed_batch}
        halt_reason: str = ""
        active_renders = 0
        max_concurrent_observed = 0
        reloads_triggered = 0
        waves_executed = 0
        pending_reload_projects: set[str] = set()
        uses_mock_wave = self.submit_fn is not None or self.batch_reconcile_fn is not None

        def trigger_queue_halt(reason: str) -> None:
            nonlocal halt_reason
            if not halt_reason:
                halt_reason = str(reason or "PRODUCTION_HALT").strip()
            _trigger_global_halt_if_warning(halt_reason)

        async def maybe_execute_tab_reload(project_id: str) -> None:
            nonlocal reloads_triggered
            proj_key = project_id or "default"
            if proj_key not in pending_reload_projects:
                return
            if self.reload_tab_fn is None and uses_mock_wave:
                pending_reload_projects.discard(proj_key)
                return

            async with self._submit_gate:
                if proj_key not in pending_reload_projects or halt_reason:
                    return
                if (
                    active_inflight_count(
                        self.endpoint,
                        project_id=project_id,
                        state_dir=self.state_dir,
                        now_fn=self.now_fn,
                    )
                    != 0
                ):
                    return
                reload_callable = self.reload_tab_fn or self._default_reload_tab_over_cdp
                await _maybe_await(reload_callable(self.endpoint, project_id))
                mark_tab_refreshed(
                    self.endpoint,
                    project_id,
                    state_dir=self.state_dir,
                    now_fn=self.now_fn,
                )
                pending_reload_projects.discard(proj_key)
                reloads_triggered += 1

        def _mark_aborted(entry_tuple: tuple[int, FlowQueueItem, UltraRouteDecision, str]) -> None:
            idx, item, route, project_id = entry_tuple
            if results[idx] is not None:
                return
            results[idx] = {
                "job_id": item.job_id,
                "status": "ABORTED",
                "result": "ABORTED_BY_HALT",
                "attempts": attempts_by_idx[idx],
                "project_id": project_id,
                "route": asdict(route),
                "out_mp4": str(item.out_mp4),
                "manifest": last_manifest_by_idx[idx],
                "error": halt_reason,
            }

        pending_queue = list(routed_batch)
        while pending_queue:
            if halt_reason or is_halted():
                if not halt_reason and is_halted():
                    trigger_queue_halt(
                        f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                    )
                for rem in pending_queue:
                    _mark_aborted(rem)
                break

            wave = pending_queue[: self.max_inflight]
            pending_queue = pending_queue[self.max_inflight :]
            waves_executed += 1

            # 1. ONE Pre-Wave Baseline Scan per active (endpoint, project_id)
            wave_proj_counts: dict[str, int] = {}
            for _, _, _, proj in wave:
                wave_proj_counts[proj] = wave_proj_counts.get(proj, 0) + 1
            wave_projects = list(dict.fromkeys(proj for _, _, _, proj in wave))
            before_ids_by_project: dict[str, list[str]] = {}
            before_ids_file_by_project: dict[str, Path | None] = {}
            failed_baseline_projects: dict[str, str] = {}
            for project_id in wave_projects:
                if halt_reason or is_halted():
                    if not halt_reason and is_halted():
                        trigger_queue_halt(
                            f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                        )
                    break
                baseline_scan = max(8, wave_proj_counts.get(project_id, 0) + 4)
                try:
                    if self.baseline_scan_fn is not None:
                        raw_scan = await _maybe_await(
                            _call_with_optional_kwargs(
                                self.baseline_scan_fn,
                                self.endpoint,
                                project_id,
                                scan=baseline_scan,
                            )
                        )
                        ids = (
                            list(raw_scan.get("before_ids") or [])
                            if isinstance(raw_scan, Mapping)
                            else list(raw_scan or [])
                        )
                    elif uses_mock_wave:
                        ids = []
                    else:
                        ids = await self._default_baseline_scan_over_cdp(
                            self.endpoint, project_id, scan=baseline_scan
                        )
                except Exception as exc:  # noqa: BLE001
                    err_text = str(exc) or type(exc).__name__
                    if _matches_any_marker(err_text, HALT_RESULT_MARKERS) or is_halted():
                        trigger_queue_halt(err_text)
                        break
                    failed_baseline_projects[project_id] = err_text
                    continue

                before_ids_by_project[project_id] = [str(x).strip() for x in ids if str(x).strip()]
                proj_slug = project_id or "default"
                bpath = (
                    _state_dir(self.state_dir)
                    / f"{_endpoint_slug(self.endpoint)}_{proj_slug}_w{waves_executed}.before_ids.json"
                )
                atomic_json(bpath, {"before_ids": before_ids_by_project[project_id]})
                before_ids_file_by_project[project_id] = bpath

            if halt_reason:
                for entry_tuple in wave + pending_queue:
                    _mark_aborted(entry_tuple)
                break

            # 2. Staggered Zero-Navigation Submits (--submit-only)
            submitted_by_project: dict[str, list[dict[str, Any]]] = {}
            held_slots: dict[int, tuple[str, str]] = {}
            retry_wave_items: list[tuple[int, FlowQueueItem, UltraRouteDecision, str]] = []

            try:
                for wave_pos, (idx, item, route, project_id) in enumerate(wave):
                    if halt_reason or is_halted():
                        if not halt_reason and is_halted():
                            trigger_queue_halt(
                                f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                            )
                        for rem in wave[wave_pos:]:
                            _mark_aborted(rem)
                        break

                    if project_id in failed_baseline_projects:
                        err_msg = f"BASELINE_SCAN_FAILED: {failed_baseline_projects[project_id]}"
                        results[idx] = {
                            "job_id": item.job_id,
                            "status": "FAILED",
                            "result": "PRE_SUBMIT_ERROR",
                            "attempts": attempts_by_idx[idx],
                            "project_id": project_id,
                            "route": asdict(route),
                            "out_mp4": str(item.out_mp4),
                            "manifest": {"result": "PRE_SUBMIT_ERROR", "error": err_msg},
                            "error": err_msg,
                        }
                        continue

                    force_upload = False
                    cache_fallback_used = False
                    while True:
                        attempts_by_idx[idx] += 1
                        attempt_no = attempts_by_idx[idx]
                        slot_id = f"{item.job_id}#a{attempt_no}"
                        slot_reserved = False
                        gate_held = False
                        counted_render = False
                        used_cached_start = False
                        used_cached_end = False

                        await self._submit_gate.acquire()
                        gate_held = True

                        def release_submit_gate() -> None:
                            nonlocal gate_held
                            if gate_held:
                                gate_held = False
                                self._submit_gate.release()

                        try:
                            if halt_reason or is_halted():
                                attempts_by_idx[idx] -= 1
                                if not halt_reason and is_halted():
                                    trigger_queue_halt(
                                        f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                                    )
                                _mark_aborted((idx, item, route, project_id))
                                res_code = "ABORTED_BY_HALT"
                                last_error = halt_reason
                                break

                            _, _, used_cached_start, used_cached_end = self._resolve_frame_tokens(
                                item, project_id, force_upload=force_upload
                            )
                            reserve_inflight_slot(
                                self.endpoint,
                                slot_id,
                                project_id=project_id,
                                lane=route.lane,
                                max_inflight=self.max_inflight,
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                            )
                            slot_reserved = True
                            counted_render = True
                            active_renders += 1
                            self._notify_render_delta(1)
                            if active_renders > max_concurrent_observed:
                                max_concurrent_observed = active_renders

                            await wait_staggered_submit_spacing_async(
                                self.endpoint,
                                min_spacing_s=self.min_submit_spacing_s,
                                max_inline_wait_s=max(15.0, self.min_submit_spacing_s + 10.0),
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                                async_sleep_fn=self.async_sleep_fn,
                            )

                            def _commit_wave_submit() -> None:
                                commit_staggered_submit_spacing(
                                    self.endpoint,
                                    state_dir=self.state_dir,
                                    now_fn=self.now_fn,
                                )

                            manifest = await self._invoke_attempt(
                                item,
                                route,
                                project_id,
                                release_submit_gate,
                                submit_only=True,
                                skip_front_snapshot=True,
                                before_ids_json=before_ids_file_by_project.get(project_id),
                                before_ids=before_ids_by_project.get(project_id, ()),
                                force_upload=force_upload,
                                on_submitted=_commit_wave_submit,
                            )
                            last_manifest_by_idx[idx] = manifest
                            self._cache_tokens_from_manifest(item, project_id, manifest)
                            res_code = str(manifest.get("result") or "")
                            last_error = str(manifest.get("error") or res_code)
                        except Exception as exc:  # noqa: BLE001
                            err_text = str(exc) or type(exc).__name__
                            last_error = err_text
                            manifest = {"result": err_text, "error": err_text}
                            last_manifest_by_idx[idx] = manifest
                            res_code = err_text
                        finally:
                            release_submit_gate()

                        if res_code == "ABORTED_BY_HALT":
                            if counted_render:
                                active_renders = max(0, active_renders - 1)
                                self._notify_render_delta(-1)
                            if slot_reserved:
                                release_inflight_slot(
                                    self.endpoint, slot_id, state_dir=self.state_dir, now_fn=self.now_fn
                                )
                            break

                        # Stale SHA-256 frame cache miss -> evict and fall back ONCE to --upload-frames
                        if (
                            not cache_fallback_used
                            and (used_cached_start or used_cached_end)
                            and self._evict_stale_cache_on_not_found(
                                item, project_id, res_code, used_cached_start, used_cached_end
                            )
                        ):
                            if counted_render:
                                active_renders = max(0, active_renders - 1)
                                self._notify_render_delta(-1)
                            if slot_reserved:
                                release_inflight_slot(
                                    self.endpoint, slot_id, state_dir=self.state_dir, now_fn=self.now_fn
                                )
                            cache_fallback_used = True
                            force_upload = True
                            attempts_by_idx[idx] -= 1
                            continue

                        # Global halt / rate limit check
                        if _matches_any_marker(res_code, HALT_RESULT_MARKERS) or _matches_any_marker(
                            last_error, HALT_RESULT_MARKERS
                        ) or is_halted():
                            if counted_render:
                                active_renders = max(0, active_renders - 1)
                                self._notify_render_delta(-1)
                            if slot_reserved:
                                release_inflight_slot(
                                    self.endpoint, slot_id, state_dir=self.state_dir, now_fn=self.now_fn
                                )
                            reason = (
                                res_code
                                if _matches_any_marker(res_code, HALT_RESULT_MARKERS)
                                else (
                                    last_error
                                    if _matches_any_marker(last_error, HALT_RESULT_MARKERS)
                                    else f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                                )
                            )
                            trigger_queue_halt(reason)
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "FAILED",
                                "result": res_code or "HALTED",
                                "attempts": attempts_by_idx[idx],
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": manifest,
                                "error": reason,
                            }
                            break

                        # Successful deferred submit -> keep slot reserved until shared reconcile!
                        phase = str(manifest.get("submission_phase") or "").upper()
                        if res_code in ("SUBMITTED_DEFERRED", "PENDING") or (
                            phase == "SUBMITTED"
                            and res_code != "PASSED"
                            and not _matches_any_marker(res_code, RETRYABLE_RESULT_MARKERS)
                        ):
                            if slot_reserved:
                                held_slots[idx] = (slot_id, project_id)
                            submitted_by_project.setdefault(project_id, []).append(
                                {
                                    "idx": idx,
                                    "item": item,
                                    "route": route,
                                    "project_id": project_id,
                                    "submit_manifest": manifest,
                                }
                            )
                            break

                        # Non-deferred immediate pass (e.g. mock submit_fn returned PASSED)
                        if counted_render:
                            active_renders = max(0, active_renders - 1)
                            self._notify_render_delta(-1)
                        if slot_reserved:
                            release_inflight_slot(
                                self.endpoint, slot_id, state_dir=self.state_dir, now_fn=self.now_fn
                            )

                        if res_code == "PASSED":
                            refresh_info = record_completed_send_for_refresh(
                                self.endpoint,
                                project_id,
                                reload_every_n=self.reload_every_n_sends,
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                            )
                            if int(refresh_info.get("sends_since_reload", 0)) >= self.reload_every_n_sends:
                                pending_reload_projects.add(project_id or "default")
                            if refresh_info.get("needs_reload") or (
                                project_id or "default"
                            ) in pending_reload_projects:
                                await maybe_execute_tab_reload(project_id)
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "PASSED",
                                "result": "PASSED",
                                "attempts": attempts_by_idx[idx],
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": manifest,
                                "error": "",
                            }
                            break

                        if (
                            _matches_any_marker(res_code, RETRYABLE_RESULT_MARKERS)
                            and attempts_by_idx[idx] < item.max_attempts
                        ):
                            retry_wave_items.append((idx, item, route, project_id))
                        else:
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "FAILED",
                                "result": res_code or "FAILED",
                                "attempts": attempts_by_idx[idx],
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": manifest,
                                "error": last_error,
                            }
                        break

                wave_submit_end_t = float(self.now_fn())

                # 3. Passive Render Settlement + ONE Shared Single-Scan Reconcile per project_id
                for project_id, entries in submitted_by_project.items():
                    if halt_reason or is_halted():
                        if not halt_reason and is_halted():
                            trigger_queue_halt(
                                f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                            )
                        for entry in entries:
                            idx = entry["idx"]
                            if idx in held_slots:
                                sid, _ = held_slots.pop(idx)
                                active_renders = max(0, active_renders - 1)
                                self._notify_render_delta(-1)
                                release_inflight_slot(
                                    self.endpoint, sid, state_dir=self.state_dir, now_fn=self.now_fn
                                )
                            _mark_aborted((idx, entry["item"], entry["route"], project_id))
                        continue

                    try:
                        if self.wait_wave_settle_fn is not None:
                            await _maybe_await(
                                _call_with_optional_kwargs(
                                    self.wait_wave_settle_fn,
                                    self.endpoint,
                                    project_id,
                                    wave_submit_end_t=wave_submit_end_t,
                                    min_settle_s=self.wave_min_settle_s,
                                    poll_interval_s=self.wave_poll_interval_s,
                                )
                            )
                        elif not uses_mock_wave:
                            await self._default_wait_wave_settle_over_cdp(
                                self.endpoint, project_id, wave_submit_end_t
                            )

                        scan_count = max(8, len(entries) + 4)
                        before_ids = before_ids_by_project.get(project_id, [])
                        if self.batch_reconcile_fn is not None:
                            raw_map = await _maybe_await(
                                _call_with_optional_kwargs(
                                    self.batch_reconcile_fn,
                                    self.endpoint,
                                    project_id,
                                    entries,
                                    scan=scan_count,
                                    before_ids=before_ids,
                                )
                            )
                        elif not uses_mock_wave:
                            raw_map = await self._default_batch_reconcile_over_cdp(
                                self.endpoint,
                                project_id,
                                entries,
                                scan_count,
                                before_ids,
                            )
                        else:
                            raw_map = {
                                e["item"].job_id: {**e["submit_manifest"], "result": "PASSED"}
                                for e in entries
                            }
                        reconcile_map = dict(raw_map or {})
                        dl_retry_entries = [
                            e
                            for e in entries
                            if _matches_any_marker(
                                str((reconcile_map.get(e["item"].job_id) or {}).get("result") or ""),
                                RECONCILE_ONLY_RETRY_MARKERS,
                            )
                        ]
                        if (
                            dl_retry_entries
                            and (self.batch_reconcile_fn is not None or not uses_mock_wave)
                            and not halt_reason
                            and not is_halted()
                        ):
                            retry_wait = min(self.wave_poll_interval_s, 15.0)
                            if retry_wait > 0.0:
                                await self.async_sleep_fn(retry_wait)
                            if not halt_reason and not is_halted():
                                try:
                                    if self.batch_reconcile_fn is not None:
                                        dl_raw_map = await _maybe_await(
                                            _call_with_optional_kwargs(
                                                self.batch_reconcile_fn,
                                                self.endpoint,
                                                project_id,
                                                dl_retry_entries,
                                                scan=scan_count,
                                                before_ids=before_ids,
                                            )
                                        )
                                    else:
                                        dl_raw_map = await self._default_batch_reconcile_over_cdp(
                                            self.endpoint,
                                            project_id,
                                            dl_retry_entries,
                                            scan_count,
                                            before_ids,
                                        )
                                    if isinstance(dl_raw_map, Mapping):
                                        reconcile_map.update(dict(dl_raw_map))
                                except Exception as dl_exc:  # noqa: BLE001
                                    dl_err = str(dl_exc) or type(dl_exc).__name__
                                    if _matches_any_marker(dl_err, HALT_RESULT_MARKERS):
                                        raise
                                    for dl_entry in dl_retry_entries:
                                        reconcile_map[dl_entry["item"].job_id] = {
                                            "result": str((reconcile_map.get(dl_entry["item"].job_id) or {}).get("result") or "DOWNLOAD_FAILED"),
                                            "error": dl_err,
                                        }
                    except Exception as exc:  # noqa: BLE001
                        err_text = str(exc) or type(exc).__name__
                        reconcile_map = {
                            e["item"].job_id: {"result": err_text, "error": err_text}
                            for e in entries
                        }
                    finally:
                        for entry in entries:
                            idx = entry["idx"]
                            if idx in held_slots:
                                sid, _ = held_slots.pop(idx)
                                active_renders = max(0, active_renders - 1)
                                self._notify_render_delta(-1)
                                release_inflight_slot(
                                    self.endpoint, sid, state_dir=self.state_dir, now_fn=self.now_fn
                                )

                    for entry in entries:
                        idx = entry["idx"]
                        item = entry["item"]
                        route = entry["route"]
                        submit_manifest = entry["submit_manifest"]
                        rec_manifest = _normalize_attempt_manifest(
                            reconcile_map.get(
                                item.job_id,
                                {"result": "UNBOUND", "error": "MISSING_FROM_BATCH_RECONCILE"},
                            )
                        )
                        merged = {**submit_manifest, **rec_manifest}
                        last_manifest_by_idx[idx] = merged
                        res_code = str(merged.get("result") or "")
                        last_error = str(merged.get("error") or res_code)

                        if res_code == "PASSED" and not halt_reason:
                            refresh_info = record_completed_send_for_refresh(
                                self.endpoint,
                                project_id,
                                reload_every_n=self.reload_every_n_sends,
                                state_dir=self.state_dir,
                                now_fn=self.now_fn,
                            )
                            if int(refresh_info.get("sends_since_reload", 0)) >= self.reload_every_n_sends:
                                pending_reload_projects.add(project_id or "default")
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "PASSED",
                                "result": "PASSED",
                                "attempts": attempts_by_idx[idx],
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": merged,
                                "error": "",
                            }
                        elif _matches_any_marker(res_code, HALT_RESULT_MARKERS) or _matches_any_marker(
                            last_error, HALT_RESULT_MARKERS
                        ) or is_halted():
                            reason = (
                                res_code
                                if _matches_any_marker(res_code, HALT_RESULT_MARKERS)
                                else (
                                    last_error
                                    if _matches_any_marker(last_error, HALT_RESULT_MARKERS)
                                    else f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                                )
                            )
                            trigger_queue_halt(reason)
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "FAILED",
                                "result": res_code or "HALTED",
                                "attempts": attempts_by_idx[idx],
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": merged,
                                "error": reason,
                            }
                        elif (
                            _matches_any_marker(res_code, RETRYABLE_RESULT_MARKERS)
                            and attempts_by_idx[idx] < item.max_attempts
                        ):
                            retry_wave_items.append((idx, item, route, project_id))
                        else:
                            results[idx] = {
                                "job_id": item.job_id,
                                "status": "FAILED",
                                "result": res_code or "FAILED",
                                "attempts": attempts_by_idx[idx],
                                "project_id": project_id,
                                "route": asdict(route),
                                "out_mp4": str(item.out_mp4),
                                "manifest": merged,
                                "error": last_error,
                            }

                    if (project_id or "default") in pending_reload_projects and not halt_reason:
                        await maybe_execute_tab_reload(project_id)
            finally:
                for idx, (sid, _) in list(held_slots.items()):
                    held_slots.pop(idx, None)
                    active_renders = max(0, active_renders - 1)
                    self._notify_render_delta(-1)
                    release_inflight_slot(
                        self.endpoint, sid, state_dir=self.state_dir, now_fn=self.now_fn
                    )

            if retry_wave_items and not halt_reason:
                if self.retry_backoff_s > 0.0:
                    await self.async_sleep_fn(self.retry_backoff_s)
                pending_queue = retry_wave_items + pending_queue

        for proj in list(pending_reload_projects):
            actual_proj = "" if proj == "default" else proj
            await maybe_execute_tab_reload(actual_proj)

        final_results = [r for r in results if r is not None]
        passed_count = sum(1 for r in final_results if r["status"] == "PASSED")
        failed_count = sum(1 for r in final_results if r["status"] == "FAILED")
        aborted_count = sum(1 for r in final_results if r["status"] == "ABORTED")

        if halt_reason:
            overall_status = "HALTED"
        elif failed_count == 0 and aborted_count == 0:
            overall_status = "COMPLETED"
        else:
            overall_status = "PARTIAL_FAILURE"

        return {
            "status": overall_status,
            "halted": bool(halt_reason),
            "halt_reason": halt_reason,
            "reconcile_mode": "shared_wave",
            "waves_executed": waves_executed,
            "total_items": len(final_results),
            "passed": passed_count,
            "failed": failed_count,
            "aborted": aborted_count,
            "total_expected_credits": round(total_expected_credits, 2),
            "max_concurrent_observed": max_concurrent_observed,
            "reloads_triggered": reloads_triggered,
            "results": final_results,
        }

    def run_sync(self, items: Sequence[FlowQueueItem]) -> dict[str, Any]:
        return asyncio.run(self.run(items))


class FlowMultiAccountPool:
    """Distribute Flow batches deterministically across K isolated GPM browser endpoints concurrently."""

    def __init__(
        self,
        accounts: Sequence[FlowAccountEndpoint],
        *,
        min_submit_spacing_s: float = DEFAULT_MIN_SUBMIT_SPACING_S,
        reload_every_n_sends: int = DEFAULT_RELOAD_EVERY_N_SENDS,
        retry_backoff_s: float = 15.0,
        owner_approved_spend: bool = False,
        state_dir: Path | None = None,
        reconcile_mode: str = "shared_wave",
        wave_min_settle_s: float = WAVE_MIN_SETTLE_S,
        wave_poll_interval_s: float = WAVE_POLL_INTERVAL_S,
        wave_timeout_s: float = WAVE_TIMEOUT_S,
        queue_factory: Callable[[FlowAccountEndpoint], FlowStaggeredQueue] | None = None,
        submit_fn: Callable[..., Any] | None = None,
        wait_and_bind_fn: Callable[..., Any] | None = None,
        execute_attempt_fn: Callable[..., Any] | None = None,
        reload_tab_fn: Callable[..., Any] | None = None,
        baseline_scan_fn: Callable[..., Any] | None = None,
        wait_wave_settle_fn: Callable[..., Any] | None = None,
        batch_reconcile_fn: Callable[..., Any] | None = None,
        now_fn: Any = time.time,
        sleep_fn: Any = time.sleep,
        async_sleep_fn: Any = None,
    ) -> None:
        acct_list = list(accounts)
        if not acct_list:
            raise ValueError("FlowMultiAccountPool requires at least 1 FlowAccountEndpoint")
        seen_labels: set[str] = set()
        seen_endpoints: set[str] = set()
        for acct in acct_list:
            if acct.account_label in seen_labels:
                raise ValueError(f"Duplicate account_label={acct.account_label!r} in FlowMultiAccountPool")
            seen_labels.add(acct.account_label)
            norm_ep = acct.endpoint.strip().rstrip("/").lower()
            if norm_ep in seen_endpoints:
                raise ValueError(f"Duplicate endpoint={acct.endpoint!r} in FlowMultiAccountPool")
            seen_endpoints.add(norm_ep)

        self.accounts = tuple(acct_list)
        self.min_submit_spacing_s = max(MIN_SUBMIT_SPACING_FLOOR_S, float(min_submit_spacing_s))
        self.reload_every_n_sends = max(1, int(reload_every_n_sends))
        self.retry_backoff_s = max(0.0, float(retry_backoff_s))
        self.owner_approved_spend = bool(owner_approved_spend)
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.reconcile_mode = reconcile_mode
        self.wave_min_settle_s = max(0.0, float(wave_min_settle_s))
        self.wave_poll_interval_s = max(0.1, float(wave_poll_interval_s))
        self.wave_timeout_s = max(1.0, float(wave_timeout_s))
        self.queue_factory = queue_factory
        self.submit_fn = submit_fn
        self.wait_and_bind_fn = wait_and_bind_fn
        self.execute_attempt_fn = execute_attempt_fn
        self.reload_tab_fn = reload_tab_fn
        self.baseline_scan_fn = baseline_scan_fn
        self.wait_wave_settle_fn = wait_wave_settle_fn
        self.batch_reconcile_fn = batch_reconcile_fn
        self.now_fn = now_fn
        self.sleep_fn = sleep_fn
        self.async_sleep_fn = async_sleep_fn

    def distribute(
        self, items: Sequence[FlowQueueItem]
    ) -> tuple[dict[str, list[tuple[int, FlowQueueItem, UltraRouteDecision]]], float]:
        """Deterministically balance items across accounts by estimated duration / capacity."""
        buckets: dict[str, list[tuple[int, FlowQueueItem, UltraRouteDecision]]] = {
            acct.account_label: [] for acct in self.accounts
        }
        loads = [0.0] * len(self.accounts)
        total_credits = 0.0

        for idx, item in enumerate(items):
            route = route_ultra_job(item)
            canonical_model, _ = resolve_active_flow_model(route.model, strict=True)
            if canonical_model != route.model:
                route = UltraRouteDecision(
                    lane=route.lane,
                    model=canonical_model,
                    priority=route.priority,
                    resolution=route.resolution,
                    duration_s=route.duration_s,
                    outputs=route.outputs,
                    expected_credits=route.expected_credits,
                    upscale_1080p=route.upscale_1080p,
                )
            total_credits += route.expected_credits
            chosen_idx = min(
                range(len(self.accounts)),
                key=lambda i: (loads[i] / self.accounts[i].max_inflight, i),
            )
            acct = self.accounts[chosen_idx]
            buckets[acct.account_label].append((idx, item, route))
            loads[chosen_idx] += float(route.duration_s)
        return (buckets, total_credits)

    def _build_queue(
        self,
        acct: FlowAccountEndpoint,
        render_observer: Callable[[int], None] | None = None,
    ) -> FlowStaggeredQueue:
        if self.queue_factory is not None:
            q = self.queue_factory(acct)
            if render_observer is not None:
                prev_obs = getattr(q, "_render_observer", None)
                if prev_obs is None:
                    q._render_observer = render_observer
                else:
                    def _combined(delta: int) -> None:
                        prev_obs(delta)
                        render_observer(delta)
                    q._render_observer = _combined
            return q
        return FlowStaggeredQueue(
            endpoint=acct.endpoint,
            relaxed_project_id=acct.relaxed_project_id,
            paid_project_ids=acct.paid_project_ids,
            max_inflight=acct.max_inflight,
            min_submit_spacing_s=self.min_submit_spacing_s,
            reload_every_n_sends=self.reload_every_n_sends,
            retry_backoff_s=self.retry_backoff_s,
            owner_approved_spend=self.owner_approved_spend,
            state_dir=self.state_dir,
            submit_fn=self.submit_fn,
            wait_and_bind_fn=self.wait_and_bind_fn,
            execute_attempt_fn=self.execute_attempt_fn,
            reload_tab_fn=self.reload_tab_fn,
            now_fn=self.now_fn,
            sleep_fn=self.sleep_fn,
            async_sleep_fn=self.async_sleep_fn,
            reconcile_mode=self.reconcile_mode,
            wave_min_settle_s=self.wave_min_settle_s,
            wave_poll_interval_s=self.wave_poll_interval_s,
            wave_timeout_s=self.wave_timeout_s,
            baseline_scan_fn=self.baseline_scan_fn,
            wait_wave_settle_fn=self.wait_wave_settle_fn,
            batch_reconcile_fn=self.batch_reconcile_fn,
            _render_observer=render_observer,
        )

    def plan(self, items: Sequence[FlowQueueItem]) -> dict[str, Any]:
        buckets, total_credits = self.distribute(items)
        account_plans: dict[str, Any] = {}
        for acct in self.accounts:
            assigned_items = [item for _, item, _ in buckets[acct.account_label]]
            q = self._build_queue(acct)
            account_plans[acct.account_label] = q.plan(assigned_items)
        return {
            "accounts": [acct.account_label for acct in self.accounts],
            "total_accounts": len(self.accounts),
            "total_items": len(items),
            "total_expected_credits": round(total_credits, 2),
            "owner_approved_spend": self.owner_approved_spend,
            "spend_approval_required": bool(total_credits > 0.0 and not self.owner_approved_spend),
            "per_account": account_plans,
        }

    async def run(self, items: Sequence[FlowQueueItem]) -> dict[str, Any]:
        buckets, total_expected_credits = self.distribute(items)
        if total_expected_credits > 0.0 and not self.owner_approved_spend:
            raise RuntimeError(
                f"FLOW_SPEND_APPROVAL_REQUIRED: batch expects {total_expected_credits:.1f} Flow credits; "
                "set owner_approved_spend=True (--owner-approved-spend) per OWNER_POLICY.md"
            )

        pool_active_renders = 0
        pool_max_concurrent = 0

        def observe_render(delta: int) -> None:
            nonlocal pool_active_renders, pool_max_concurrent
            pool_active_renders = max(0, pool_active_renders + delta)
            if pool_active_renders > pool_max_concurrent:
                pool_max_concurrent = pool_active_renders

        active_pairs: list[tuple[FlowAccountEndpoint, list[tuple[int, FlowQueueItem]]]] = []
        for acct in self.accounts:
            assigned = [(idx, item) for idx, item, _ in buckets[acct.account_label]]
            if assigned:
                active_pairs.append((acct, assigned))

        coros = []
        for acct, assigned in active_pairs:
            q = self._build_queue(acct, render_observer=observe_render)
            coros.append(q.run([item for _, item in assigned]))

        acct_summaries = await asyncio.gather(*coros) if coros else []

        ordered_results: list[dict[str, Any] | None] = [None] * len(items)
        per_account: dict[str, dict[str, Any]] = {
            acct.account_label: {
                "endpoint": acct.endpoint,
                "max_inflight": acct.max_inflight,
                "assigned": 0,
                "passed": 0,
                "failed": 0,
                "aborted": 0,
                "max_concurrent_observed": 0,
                "reloads_triggered": 0,
                "status": "COMPLETED",
                "halted": False,
                "halt_reason": "",
            }
            for acct in self.accounts
        }
        halt_reasons: list[str] = []
        reloads_total = 0

        for (acct, assigned), summary in zip(active_pairs, acct_summaries):
            per_account[acct.account_label] = {
                "endpoint": acct.endpoint,
                "max_inflight": acct.max_inflight,
                "assigned": len(assigned),
                "passed": summary["passed"],
                "failed": summary["failed"],
                "aborted": summary["aborted"],
                "max_concurrent_observed": summary["max_concurrent_observed"],
                "reloads_triggered": summary["reloads_triggered"],
                "status": summary["status"],
                "halted": summary["halted"],
                "halt_reason": summary["halt_reason"],
            }
            reloads_total += int(summary["reloads_triggered"])
            if summary.get("halt_reason"):
                halt_reasons.append(str(summary["halt_reason"]))
            for (orig_idx, _), res in zip(assigned, summary["results"]):
                ordered_results[orig_idx] = {
                    **res,
                    "account_label": acct.account_label,
                    "endpoint": acct.endpoint,
                }

        final_results = [r for r in ordered_results if r is not None]
        passed_count = sum(1 for r in final_results if r["status"] == "PASSED")
        failed_count = sum(1 for r in final_results if r["status"] == "FAILED")
        aborted_count = sum(1 for r in final_results if r["status"] == "ABORTED")
        halted = bool(halt_reasons) or is_halted()
        halt_reason = halt_reasons[0] if halt_reasons else (
            f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}" if is_halted() else ""
        )

        if halted:
            overall_status = "HALTED"
        elif failed_count == 0 and aborted_count == 0:
            overall_status = "COMPLETED"
        else:
            overall_status = "PARTIAL_FAILURE"

        return {
            "status": overall_status,
            "halted": halted,
            "halt_reason": halt_reason,
            "total_accounts": len(self.accounts),
            "active_accounts": len(active_pairs),
            "total_items": len(final_results),
            "passed": passed_count,
            "failed": failed_count,
            "aborted": aborted_count,
            "total_expected_credits": round(total_expected_credits, 2),
            "max_concurrent_observed": pool_max_concurrent,
            "reloads_triggered": reloads_total,
            "per_account": per_account,
            "results": final_results,
        }

    def run_sync(self, items: Sequence[FlowQueueItem]) -> dict[str, Any]:
        return asyncio.run(self.run(items))


def load_queue_spec(spec_path: Path) -> tuple[dict[str, Any], list[FlowQueueItem]]:
    raw = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        meta: dict[str, Any] = {}
        raw_items = raw
    elif isinstance(raw, dict):
        meta = {k: v for k, v in raw.items() if k != "items"}
        raw_items = raw.get("items") or []
    else:
        raise ValueError(f"Invalid Flow queue spec in {spec_path}: expected JSON object or list")

    items: list[FlowQueueItem] = []
    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid item #{idx} in {spec_path}: expected JSON object")
        items.append(
            FlowQueueItem(
                job_id=str(entry.get("job_id") or f"job_{idx + 1:03d}"),
                prompt_file=Path(entry["prompt_file"]),
                out_mp4=Path(entry["out_mp4"]),
                start_file=Path(entry["start_file"]) if entry.get("start_file") else None,
                end_file=Path(entry["end_file"]) if entry.get("end_file") else None,
                start_token=str(entry.get("start_token") or ""),
                end_token=str(entry.get("end_token") or ""),
                duration_s=int(entry.get("duration_s", 8)),
                lane=str(entry.get("lane") or "auto"),
                upscale_1080p=bool(entry.get("upscale_1080p", True)),
                max_attempts=int(entry.get("max_attempts", 2)),
            )
        )
    return (meta, items)


def build_cli_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Deterministic Staggered Dual-Lane Batch Queue Runner for Google Flow"
    )
    ap.add_argument("--spec", required=True, type=Path, help="Path to JSON batch queue specification")
    ap.add_argument("--dry-run", action="store_true", help="Validate & route items without sending")
    ap.add_argument(
        "--owner-approved-spend",
        action="store_true",
        help="Explicit Owner approval for >0 Flow credit spend (OWNER_POLICY.md item 2)",
    )
    ap.add_argument("--max-inflight", type=int, default=DEFAULT_MAX_INFLIGHT)
    ap.add_argument("--min-spacing-s", type=float, default=DEFAULT_MIN_SUBMIT_SPACING_S)
    ap.add_argument("--reload-every", type=int, default=DEFAULT_RELOAD_EVERY_N_SENDS)
    ap.add_argument("--retry-backoff-s", type=float, default=None)
    ap.add_argument("--endpoint", default="", help="Override Flow CDP endpoint (default: http://127.0.0.1:9333)")
    ap.add_argument(
        "--reconcile-mode",
        choices=("", "shared_wave", "per_job"),
        default="",
        help="Batch reconcile strategy ('shared_wave' default or 'per_job')",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_cli_parser()
    args = parser.parse_args(argv)
    meta, items = load_queue_spec(args.spec)

    retry_backoff_s = (
        float(args.retry_backoff_s)
        if args.retry_backoff_s is not None
        else float(meta.get("retry_backoff_s", 15.0))
    )
    reconcile_mode = str(args.reconcile_mode or meta.get("reconcile_mode") or "shared_wave")
    raw_accounts = meta.get("accounts")

    if isinstance(raw_accounts, list) and raw_accounts and not args.endpoint:
        accounts = [
            FlowAccountEndpoint(
                account_label=str(acc.get("account_label") or acc.get("label") or f"acct_{i + 1:02d}"),
                endpoint=str(acc["endpoint"]),
                relaxed_project_id=str(acc.get("relaxed_project_id") or ""),
                paid_project_ids=tuple(acc.get("paid_project_ids") or ()),
                max_inflight=int(acc.get("max_inflight", args.max_inflight)),
            )
            for i, acc in enumerate(raw_accounts)
        ]
        runner: FlowStaggeredQueue | FlowMultiAccountPool = FlowMultiAccountPool(
            accounts,
            min_submit_spacing_s=args.min_spacing_s,
            reload_every_n_sends=args.reload_every,
            retry_backoff_s=retry_backoff_s,
            owner_approved_spend=bool(args.owner_approved_spend),
            reconcile_mode=reconcile_mode,
        )
    else:
        endpoint = str(args.endpoint or meta.get("endpoint") or "http://127.0.0.1:9333")
        relaxed_project_id = str(meta.get("relaxed_project_id") or "")
        paid_project_ids = tuple(meta.get("paid_project_ids") or ())
        runner = FlowStaggeredQueue(
            endpoint=endpoint,
            relaxed_project_id=relaxed_project_id,
            paid_project_ids=paid_project_ids,
            max_inflight=args.max_inflight,
            min_submit_spacing_s=args.min_spacing_s,
            reload_every_n_sends=args.reload_every,
            retry_backoff_s=retry_backoff_s,
            owner_approved_spend=bool(args.owner_approved_spend),
            reconcile_mode=reconcile_mode,
        )

    if args.dry_run:
        plan_doc = runner.plan(items)
        print(json.dumps(plan_doc, ensure_ascii=False, indent=2))
        return 0

    summary = runner.run_sync(items)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["status"] == "COMPLETED" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
