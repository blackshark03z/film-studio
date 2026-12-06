"""Polite Rate-Limit, Staggered Concurrency & Circuit-Breaker Guard (v2) for Google Flow.

Policy & Safety Compliance:
- Zero anti-bot evasion, zero fingerprint spoofing, zero timing randomisation, zero CAPTCHA handling.
- All concurrency caps, submit spacing, cooldowns, and retry backoffs are 100% deterministic.
- Prevents client-side burst defects that trigger service rate-limit warnings or account lockouts:
  1. Backward-compatible single-flight endpoint lock (`acquire_endpoint_lock`) & single-tab check
     (`verify_single_flow_tab`) plus v2 controlled multi-tab budget (`verify_flow_tab_budget`, `1..3`, hard `<= 4`).
  2. Model sunset normalizer (`resolve_active_flow_model`) ahead of the 2026-12-05 Veo 3.1 Fast/Quality &
     Omni 1.1 Flash deprecation.
  3. Cross-process in-flight render governor (`DEFAULT_MAX_INFLIGHT = 6`, `HARD_MAX_INFLIGHT = 10`) persisted
     atomically to `<slug>.inflight.json` under `<slug>.state.lock`.
  4. Deterministic staggered submit spacing (`DEFAULT_MIN_SUBMIT_SPACING_S = 5.0`, floor `3.0s`) and 15-minute
     endpoint cooldown on `"Requesting Too Quickly"` rate-limit toasts (`check_page_notices`), distinct from
     machine-wide `set_halt` on unusual-activity / verification / CAPTCHA gates.
  5. Periodic tab cache hygiene tracker (`DEFAULT_RELOAD_EVERY_N_SENDS = 60
DEFAULT_STAGGERED_LOCK_TIMEOUT_S = 90.0`).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, AsyncIterator, Iterator, Mapping, Sequence

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover - POSIX fallback
    import fcntl

from film_pipeline.production.halt import is_halted, read_halt, set_halt

# ---- Legacy v1 constants (preserved for 100% backward compatibility) ----
DEFAULT_MIN_INTERVAL_S = 60.0
DEFAULT_MAX_HOURLY_SENDS = 24
MAX_INLINE_COOLDOWN_WAIT_S = 25.0

# ---- v2 Ultra 25k staggered-concurrency & hygiene constants ----
DEFAULT_MAX_FLOW_TABS = 3
HARD_MAX_FLOW_TABS = 4

DEFAULT_MAX_INFLIGHT = 6
HARD_MAX_INFLIGHT = 10
DEFAULT_INFLIGHT_TTL_S = 900.0

MIN_SUBMIT_SPACING_FLOOR_S = 3.0
DEFAULT_MIN_SUBMIT_SPACING_S = 5.0
DEFAULT_STAGGERED_MAX_HOURLY_SENDS = 360
DEFAULT_STAGGERED_INLINE_WAIT_S = 15.0
DEFAULT_ENDPOINT_COOLDOWN_S = 900.0

DEFAULT_RELOAD_EVERY_N_SENDS = 60
DEFAULT_STAGGERED_LOCK_TIMEOUT_S = 90.0

WARN_BANNER_RE = re.compile(
    r"unusual activity|hoạt động bất thường|verify (?:you are|that you are|it.s you)|"
    r"xác minh bạn là người|recaptcha|too many requests|rate limit exceeded",
    re.I,
)

RATE_LIMIT_TOAST_RE = re.compile(
    r"requesting too quickly|yêu cầu quá nhanh|sending requests too fast",
    re.I,
)

_DEPRECATED_VEO_ALIASES = frozenset(
    {
        "veo 3.1 fast",
        "veo 3.1 - fast",
        "veo 3.1 quality",
        "veo 3.1 - quality",
    }
)
_DEPRECATED_OMNI_ALIASES = frozenset(
    {
        "omni 1.1 flash",
        "omni flash 1.1",
        "omni 1.1 - flash",
    }
)
_ACTIVE_MODEL_CANONICAL_ALIASES: Mapping[str, str] = {
    "veo 3.1 lite": "Veo 3.1 - Lite",
    "veo 3.1 - lite": "Veo 3.1 - Lite",
    "veo 3.1 lite [lower priority]": "Veo 3.1 - Lite [Lower Priority]",
    "veo 3.1 - lite [lower priority]": "Veo 3.1 - Lite [Lower Priority]",
    "omni flash 1.2": "Omni 1.2 Flash",
    "omni 1.2 flash": "Omni 1.2 Flash",
}


def _state_dir(override: Path | None = None) -> Path:
    if override is not None:
        d = Path(override)
    else:
        raw = os.environ.get("AFP_FLOW_GUARD_DIR", "").strip()
        if raw:
            d = Path(raw)
        else:
            afp_state = os.environ.get("AFP_STATE_DIR", "").strip()
            d = (Path(afp_state) / "flow_rate_guard") if afp_state else (Path.home() / ".afp" / "flow_rate_guard")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _endpoint_slug(endpoint: str) -> str:
    clean = str(endpoint or "default").strip().lower()
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:12]
    port_m = re.search(r":(\d{2,5})", clean)
    port = port_m.group(1) if port_m else "cdp"
    return f"flow_{port}_{digest}"


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _lock_fd_nonblocking(fd: int) -> None:
    if os.name == "nt":
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:  # pragma: no cover
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:  # pragma: no cover
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def _acquire_state_lock(
    endpoint: str,
    *,
    state_dir: Path | None = None,
    timeout_s: float = 10.0,
    clock: Any = time.monotonic,
    sleep: Any = time.sleep,
) -> Iterator[Path]:
    """Short-lived cross-process lock (`<slug>.state.lock`) protecting atomic state JSON updates."""
    sdir = _state_dir(state_dir)
    lock_path = sdir / f"{_endpoint_slug(endpoint)}.state.lock"
    handle = lock_path.open("a+b")
    if lock_path.stat().st_size == 0:
        handle.write(b"0")
        handle.flush()
    deadline = clock() + max(0.0, float(timeout_s))
    acquired = False
    try:
        while True:
            try:
                handle.seek(0)
                _lock_fd_nonblocking(handle.fileno())
                acquired = True
                break
            except OSError as exc:
                if clock() >= deadline:
                    raise RuntimeError(
                        f"FLOW_STATE_LOCK_TIMEOUT: timed out acquiring state lock for {endpoint}"
                    ) from exc
                sleep(0.01)
        yield lock_path
    finally:
        if acquired:
            try:
                handle.seek(0)
                _unlock_fd(handle.fileno())
            except OSError:
                pass
        handle.close()


@contextmanager
def acquire_endpoint_lock(
    endpoint: str,
    *,
    state_dir: Path | None = None,
    timeout_s: float = 15.0,
    clock: Any = time.monotonic,
    sleep: Any = time.sleep,
) -> Iterator[Path]:
    """Exclusive cross-process lock ensuring at most ONE active automation caller per Flow CDP endpoint."""
    sdir = _state_dir(state_dir)
    lock_path = sdir / f"{_endpoint_slug(endpoint)}.lock"
    handle = lock_path.open("a+b")
    deadline = clock() + max(0.0, float(timeout_s))
    acquired = False
    try:
        while True:
            try:
                handle.seek(0)
                _lock_fd_nonblocking(handle.fileno())
                acquired = True
                break
            except OSError:
                if clock() >= deadline:
                    raise RuntimeError(
                        f"FLOW_CONCURRENT_SESSION_REFUSED: another process holds Flow endpoint {endpoint}"
                    )
                sleep(0.25)
        yield lock_path
    finally:
        if acquired:
            try:
                handle.seek(0)
                _unlock_fd(handle.fileno())
            except OSError:
                pass
        handle.close()


@asynccontextmanager
async def acquire_endpoint_lock_async(
    endpoint: str,
    *,
    state_dir: Path | None = None,
    timeout_s: float = 15.0,
    clock: Any = time.monotonic,
    async_sleep_fn: Any = asyncio.sleep,
) -> AsyncIterator[Path]:
    """Non-blocking async variant of `acquire_endpoint_lock` so CDP waits never block the event loop."""
    sdir = _state_dir(state_dir)
    lock_path = sdir / f"{_endpoint_slug(endpoint)}.lock"
    handle = lock_path.open("a+b")
    deadline = clock() + max(0.0, float(timeout_s))
    acquired = False
    try:
        while True:
            try:
                handle.seek(0)
                _lock_fd_nonblocking(handle.fileno())
                acquired = True
                break
            except OSError:
                if clock() >= deadline:
                    raise RuntimeError(
                        f"FLOW_CONCURRENT_SESSION_REFUSED: another process holds Flow endpoint {endpoint}"
                    )
                await async_sleep_fn(0.25)
        yield lock_path
    finally:
        if acquired:
            try:
                handle.seek(0)
                _unlock_fd(handle.fileno())
            except OSError:
                pass
        handle.close()


# ---- 1. Model Sunset & Alias Normalizer ----


def resolve_active_flow_model(model: str, *, strict: bool = False) -> tuple[str, str | None]:
    """Normalize active Flow model aliases and auto-upgrade (or reject in strict mode) models sunsetting 2026-12-05."""
    if not isinstance(model, str):
        model = str(model or "")
    stripped = model.strip()
    norm = re.sub(r"\s+", " ", stripped).lower()
    # Normalize dash spacing variations like "veo 3.1-fast" -> "veo 3.1 - fast"
    norm_dashed = re.sub(r"\s*-\s*", " - ", norm)

    for candidate in (norm, norm_dashed):
        if candidate in _DEPRECATED_VEO_ALIASES:
            if strict:
                raise RuntimeError(
                    f"FLOW_MODEL_DEPRECATED: '{stripped}' sunsets on 2026-12-05; migrate to 'Veo 3.1 - Lite'"
                )
            return ("Veo 3.1 - Lite", stripped)
        if candidate in _DEPRECATED_OMNI_ALIASES:
            if strict:
                raise RuntimeError(
                    f"FLOW_MODEL_DEPRECATED: '{stripped}' sunsets on 2026-12-05; migrate to 'Omni 1.2 Flash'"
                )
            return ("Omni 1.2 Flash", stripped)
        canonical = _ACTIVE_MODEL_CANONICAL_ALIASES.get(candidate)
        if canonical is not None:
            return (canonical, None)

    return (model, None)


# ---- 2. Controlled Multi-Tab Budget ----


def _is_flow_composer_tab(url: str) -> tuple[bool, str]:
    """Return `(is_composer_tab, normalized_base_url)`, ignoring `/edit/<uuid>` detail subviews."""
    u = str(url or "").strip()
    if not u:
        return (False, "")
    base = u.partition("?")[0].partition("#")[0].rstrip("/")
    marker = ""
    if "flow.google.com/project/" in base:
        marker = "flow.google.com/project/"
    elif "labs.google/fx/tools/flow/project/" in base:
        marker = "labs.google/fx/tools/flow/project/"
    if not marker:
        return (False, "")

    after_project = base.split(marker, 1)[1].strip("/")
    if not after_project:
        return (False, "")
    parts = [p for p in after_project.split("/") if p]
    # `/project/<id>/edit` or `/project/<id>/edit/<uuid>` is an item detail subview, not an extra composer tab
    if len(parts) >= 2 and parts[1].lower() == "edit":
        return (False, "")
    return (True, base)


def verify_flow_tab_budget(
    page_urls: Sequence[str],
    *,
    max_tabs: int = DEFAULT_MAX_FLOW_TABS,
) -> list[str]:
    """Allow `1..max_tabs` (default 3, clamped `<= 4`) open Flow composer tabs; ignore `/edit/<uuid>` subviews."""
    effective_max = max(1, min(int(max_tabs), HARD_MAX_FLOW_TABS))
    flow_tabs: list[str] = []
    for raw in page_urls:
        is_composer, base = _is_flow_composer_tab(raw)
        if is_composer:
            flow_tabs.append(base)
    if len(flow_tabs) > effective_max:
        if effective_max == 1:
            raise RuntimeError(
                f"MULTI_TAB_FORBIDDEN: found {len(flow_tabs)} open Flow project tabs ({flow_tabs[:4]}); "
                "keep exactly 1 project tab open per profile to avoid concurrent burst rate-limiting"
            )
        raise RuntimeError(
            f"MULTI_TAB_FORBIDDEN: found {len(flow_tabs)} open Flow project tabs ({flow_tabs[:4]}); "
            f"tab budget allows at most {effective_max} composer tabs"
        )
    return flow_tabs


def verify_single_flow_tab(page_urls: Sequence[str]) -> list[str]:
    """Ensure at most ONE Flow composer tab is open in the browser context (`10-tab burst` prevention)."""
    return verify_flow_tab_budget(page_urls, max_tabs=1)


# ---- 3. In-Flight Concurrency Governor ----


def _inflight_path(endpoint: str, state_dir: Path | None = None) -> Path:
    return _state_dir(state_dir) / f"{_endpoint_slug(endpoint)}.inflight.json"


def _load_and_prune_inflight_unlocked(
    inflight_path: Path,
    now: float,
    default_ttl_s: float,
    *,
    override_ttl_s: float | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    doc = _read_json_dict(inflight_path)
    raw_slots = doc.get("slots")
    if not isinstance(raw_slots, dict):
        return ({}, False)

    active: dict[str, dict[str, Any]] = {}
    pruned = False
    for jid, entry in raw_slots.items():
        if not isinstance(entry, dict):
            pruned = True
            continue
        try:
            started_at = float(entry.get("started_at", 0.0))
            entry_ttl = float(entry.get("ttl_s", default_ttl_s))
        except (TypeError, ValueError):
            pruned = True
            continue
        effective_ttl = min(entry_ttl, float(override_ttl_s)) if override_ttl_s is not None else entry_ttl
        if now - started_at > effective_ttl:
            pruned = True
            continue
        active[str(jid)] = {
            "job_id": str(jid),
            "project_id": str(entry.get("project_id") or ""),
            "lane": str(entry.get("lane") or "standard"),
            "started_at": started_at,
            "ttl_s": entry_ttl,
        }
    return (active, pruned)


def _save_inflight_unlocked(inflight_path: Path, active: Mapping[str, Mapping[str, Any]], now: float) -> None:
    _atomic_write_json(
        inflight_path,
        {
            "schema": "flow_rate_guard_inflight/v2",
            "slots": dict(active),
            "updated_at": now,
        },
    )


def _active_inflight_count_unlocked(
    inflight_path: Path,
    now: float,
    *,
    project_id: str = "",
    default_ttl_s: float = DEFAULT_INFLIGHT_TTL_S,
) -> int:
    active, pruned = _load_and_prune_inflight_unlocked(inflight_path, now, default_ttl_s)
    if pruned:
        _save_inflight_unlocked(inflight_path, active, now)
    target_proj = str(project_id or "").strip()
    if not target_proj:
        return len(active)
    return sum(1 for s in active.values() if s.get("project_id") == target_proj)


def reserve_inflight_slot(
    endpoint: str,
    job_id: str,
    *,
    project_id: str = "",
    lane: str = "standard",
    max_inflight: int = DEFAULT_MAX_INFLIGHT,
    ttl_s: float = DEFAULT_INFLIGHT_TTL_S,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> dict[str, Any]:
    """Reserve an in-flight render slot on `endpoint` (clamped `1..HARD_MAX_INFLIGHT=10`), pruning expired TTL slots."""
    clean_job_id = str(job_id or "").strip()
    if not clean_job_id:
        raise ValueError("reserve_inflight_slot requires a non-empty job_id")
    effective_cap = max(1, min(int(max_inflight), HARD_MAX_INFLIGHT))
    effective_ttl = max(1.0, float(ttl_s))

    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        ipath = _inflight_path(endpoint, state_dir)
        active, pruned = _load_and_prune_inflight_unlocked(
            ipath,
            now,
            effective_ttl,
            override_ttl_s=effective_ttl,
        )
        if len(active) >= effective_cap and clean_job_id not in active:
            if pruned:
                _save_inflight_unlocked(ipath, active, now)
            raise RuntimeError(
                f"FLOW_INFLIGHT_CAP_REACHED: {len(active)}/{effective_cap} renders active on {endpoint}"
            )
        slot_record = {
            "job_id": clean_job_id,
            "project_id": str(project_id or "").strip(),
            "lane": str(lane or "standard").strip() or "standard",
            "started_at": now,
            "ttl_s": effective_ttl,
        }
        active[clean_job_id] = slot_record
        _save_inflight_unlocked(ipath, active, now)
        return {
            **slot_record,
            "active_count": len(active),
            "effective_cap": effective_cap,
        }


def release_inflight_slot(
    endpoint: str,
    job_id: str,
    *,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> int:
    """Release `job_id` from `<slug>.inflight.json` and return remaining active in-flight count."""
    clean_job_id = str(job_id or "").strip()
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        ipath = _inflight_path(endpoint, state_dir)
        active, pruned = _load_and_prune_inflight_unlocked(ipath, now, DEFAULT_INFLIGHT_TTL_S)
        removed = active.pop(clean_job_id, None) is not None
        if removed or pruned:
            _save_inflight_unlocked(ipath, active, now)
        return len(active)


def active_inflight_count(
    endpoint: str,
    *,
    project_id: str = "",
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> int:
    """Return active non-expired in-flight render count for `endpoint` (optionally filtered by `project_id`)."""
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        ipath = _inflight_path(endpoint, state_dir)
        return _active_inflight_count_unlocked(ipath, now, project_id=project_id)


# ---- 4. Endpoint Cooldown & Deterministic Staggered Submit Spacing ----


def _cooldown_path(endpoint: str, state_dir: Path | None = None) -> Path:
    return _state_dir(state_dir) / f"{_endpoint_slug(endpoint)}.cooldown.json"


def _ledger_path(endpoint: str, state_dir: Path | None = None) -> Path:
    return _state_dir(state_dir) / f"{_endpoint_slug(endpoint)}.ledger.json"


def set_endpoint_cooldown(
    endpoint: str,
    *,
    duration_s: float = DEFAULT_ENDPOINT_COOLDOWN_S,
    reason: str = "FLOW_RATE_LIMITED",
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> dict[str, Any]:
    """Set a deterministic cooldown window on `endpoint` (default 15m / 900s) before account lockout escalates."""
    dur = max(0.0, float(duration_s))
    clean_reason = re.sub(r"\s+", " ", str(reason or "FLOW_RATE_LIMITED")).strip()[:160] or "FLOW_RATE_LIMITED"
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        until = now + dur
        rec = {
            "schema": "flow_rate_guard_cooldown/v2",
            "endpoint": str(endpoint),
            "reason": clean_reason,
            "set_at": now,
            "duration_s": dur,
            "until": until,
        }
        _atomic_write_json(_cooldown_path(endpoint, state_dir), rec)
        return rec


def _check_endpoint_cooldown_unlocked(cpath: Path, endpoint: str, now: float) -> None:
    doc = _read_json_dict(cpath)
    if not doc:
        return
    try:
        until = float(doc.get("until", 0.0))
    except (TypeError, ValueError):
        return
    if now < until:
        remaining = round(max(0.1, until - now), 1)
        reason = str(doc.get("reason") or "FLOW_RATE_LIMITED")
        raise RuntimeError(
            f"FLOW_RATE_LIMITED_COOLDOWN: {remaining}s remaining on {endpoint} ({reason})"
        )


def check_endpoint_cooldown(
    endpoint: str,
    *,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> None:
    """Raise `RuntimeError('FLOW_RATE_LIMITED_COOLDOWN: ...')` if `endpoint` is currently in cooldown."""
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        _check_endpoint_cooldown_unlocked(_cooldown_path(endpoint, state_dir), endpoint, now)


def clear_endpoint_cooldown(
    endpoint: str,
    *,
    state_dir: Path | None = None,
) -> bool:
    """Remove `<slug>.cooldown.json` after cooldown completion or explicit reset; return True if removed."""
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        cpath = _cooldown_path(endpoint, state_dir)
        if not cpath.exists():
            return False
        try:
            cpath.unlink()
            return True
        except OSError:
            return False


def _check_halt_or_raise() -> None:
    if is_halted():
        reason = (read_halt() or {}).get("reason", "halted")
        raise RuntimeError(f"PRODUCTION_HALT: {reason}")


def _check_staggered_spacing_pre_sleep(
    endpoint: str,
    *,
    effective_spacing: float,
    max_hourly_sends: int,
    max_inline_wait_s: float,
    state_dir: Path | None,
    now_fn: Any,
) -> float:
    """Under `<slug>.state.lock`, check cooldown/hourly cap and return required deterministic wait `>= 0.0`."""
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        _check_endpoint_cooldown_unlocked(_cooldown_path(endpoint, state_dir), endpoint, now)
        lpath = _ledger_path(endpoint, state_dir)
        doc = _read_json_dict(lpath)
        history = [float(t) for t in (doc.get("sends") or []) if isinstance(t, (int, float))]
        recent = sorted(t for t in history if now - t < 3600.0)

        if max_hourly_sends > 0 and len(recent) >= int(max_hourly_sends):
            oldest = recent[0]
            retry_in = round(max(1.0, 3600.0 - (now - oldest)), 1)
            raise RuntimeError(
                f"FLOW_HOURLY_CAP_REACHED: {len(recent)} sends in the last hour (cap={max_hourly_sends}); "
                f"wait {retry_in}s"
            )

        if recent and effective_spacing > 0:
            elapsed = now - recent[-1]
            remaining = effective_spacing - elapsed
            if remaining > float(max_inline_wait_s):
                raise RuntimeError(
                    f"FLOW_COOLDOWN_ACTIVE: {round(remaining, 1)}s remaining "
                    f"(min_spacing_s={effective_spacing})"
                )
            if remaining > 0:
                return remaining
        return 0.0


def _commit_staggered_spacing_send(
    endpoint: str,
    *,
    max_hourly_sends: int,
    state_dir: Path | None,
    now_fn: Any,
) -> int:
    """Under `<slug>.state.lock`, re-verify cooldown/hourly cap after any wait and record the send timestamp."""
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        _check_endpoint_cooldown_unlocked(_cooldown_path(endpoint, state_dir), endpoint, now)
        lpath = _ledger_path(endpoint, state_dir)
        doc = _read_json_dict(lpath)
        history = [float(t) for t in (doc.get("sends") or []) if isinstance(t, (int, float))]
        recent = sorted(t for t in history if now - t < 3600.0)
        if max_hourly_sends > 0 and len(recent) >= int(max_hourly_sends):
            oldest = recent[0]
            retry_in = round(max(1.0, 3600.0 - (now - oldest)), 1)
            raise RuntimeError(
                f"FLOW_HOURLY_CAP_REACHED: {len(recent)} sends in the last hour (cap={max_hourly_sends}); "
                f"wait {retry_in}s"
            )
        recent.append(now)
        _atomic_write_json(
            lpath,
            {"schema": "flow_rate_guard/v2", "sends": recent, "updated_at": now},
        )
        return len(recent)


def enforce_staggered_submit_spacing(
    endpoint: str,
    *,
    min_spacing_s: float = DEFAULT_MIN_SUBMIT_SPACING_S,
    max_hourly_sends: int = DEFAULT_STAGGERED_MAX_HOURLY_SENDS,
    max_inline_wait_s: float = DEFAULT_STAGGERED_INLINE_WAIT_S,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
    sleep_fn: Any = time.sleep,
) -> Mapping[str, Any]:
    """Deterministic staggered submit spacing (`>= 3.0s`, default `5.0s`, zero jitter) across all lanes on `endpoint`."""
    _check_halt_or_raise()
    effective_spacing = max(MIN_SUBMIT_SPACING_FLOOR_S, float(min_spacing_s))
    remaining = _check_staggered_spacing_pre_sleep(
        endpoint,
        effective_spacing=effective_spacing,
        max_hourly_sends=max_hourly_sends,
        max_inline_wait_s=max_inline_wait_s,
        state_dir=state_dir,
        now_fn=now_fn,
    )
    waited_s = 0.0
    if remaining > 0:
        sleep_fn(remaining)
        waited_s = round(remaining, 2)
        _check_halt_or_raise()
    count = _commit_staggered_spacing_send(
        endpoint,
        max_hourly_sends=max_hourly_sends,
        state_dir=state_dir,
        now_fn=now_fn,
    )
    return {
        "allowed": True,
        "waited_s": waited_s,
        "effective_spacing_s": effective_spacing,
        "recent_hour_count": count,
    }


async def wait_staggered_submit_spacing_async(
    endpoint: str,
    *,
    min_spacing_s: float = DEFAULT_MIN_SUBMIT_SPACING_S,
    max_hourly_sends: int = DEFAULT_STAGGERED_MAX_HOURLY_SENDS,
    max_inline_wait_s: float = DEFAULT_STAGGERED_INLINE_WAIT_S,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
    async_sleep_fn: Any = asyncio.sleep,
) -> Mapping[str, Any]:
    """Wait until staggered submit spacing & rate-limit windows allow starting a UI send, without recording yet."""
    _check_halt_or_raise()
    effective_spacing = max(MIN_SUBMIT_SPACING_FLOOR_S, float(min_spacing_s))
    remaining = _check_staggered_spacing_pre_sleep(
        endpoint,
        effective_spacing=effective_spacing,
        max_hourly_sends=max_hourly_sends,
        max_inline_wait_s=max_inline_wait_s,
        state_dir=state_dir,
        now_fn=now_fn,
    )
    waited_s = 0.0
    if remaining > 0:
        await async_sleep_fn(remaining)
        waited_s = round(remaining, 2)
        _check_halt_or_raise()
    return {
        "allowed": True,
        "waited_s": waited_s,
        "effective_spacing_s": effective_spacing,
    }


def commit_staggered_submit_spacing(
    endpoint: str,
    *,
    max_hourly_sends: int = DEFAULT_STAGGERED_MAX_HOURLY_SENDS,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> int:
    """Record the actual Flow submit completion timestamp (`now_fn()`) right at submit confirmation."""
    return _commit_staggered_spacing_send(
        endpoint,
        max_hourly_sends=max_hourly_sends,
        state_dir=state_dir,
        now_fn=now_fn,
    )


async def enforce_staggered_submit_spacing_async(
    endpoint: str,
    *,
    min_spacing_s: float = DEFAULT_MIN_SUBMIT_SPACING_S,
    max_hourly_sends: int = DEFAULT_STAGGERED_MAX_HOURLY_SENDS,
    max_inline_wait_s: float = DEFAULT_STAGGERED_INLINE_WAIT_S,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
    async_sleep_fn: Any = asyncio.sleep,
) -> Mapping[str, Any]:
    """Async variant of `enforce_staggered_submit_spacing` so concurrent render waits never block on the event loop."""
    _check_halt_or_raise()
    effective_spacing = max(MIN_SUBMIT_SPACING_FLOOR_S, float(min_spacing_s))
    remaining = _check_staggered_spacing_pre_sleep(
        endpoint,
        effective_spacing=effective_spacing,
        max_hourly_sends=max_hourly_sends,
        max_inline_wait_s=max_inline_wait_s,
        state_dir=state_dir,
        now_fn=now_fn,
    )
    waited_s = 0.0
    if remaining > 0:
        await async_sleep_fn(remaining)
        waited_s = round(remaining, 2)
        _check_halt_or_raise()
    count = _commit_staggered_spacing_send(
        endpoint,
        max_hourly_sends=max_hourly_sends,
        state_dir=state_dir,
        now_fn=now_fn,
    )
    return {
        "allowed": True,
        "waited_s": waited_s,
        "effective_spacing_s": effective_spacing,
        "recent_hour_count": count,
    }


# ---- 5. Rate-Limit Toast vs Warning/CAPTCHA Circuit Breaker ----


def check_warning_text_and_halt(visible_text: str, *, source: str = "flow_rate_guard") -> None:
    """Fail closed immediately and set machine-wide halt if Flow displays a warning or verification gate."""
    _check_halt_or_raise()
    m = WARN_BANNER_RE.search(visible_text or "")
    if m:
        snippet = (visible_text[max(0, m.start() - 24) : m.end() + 64] or m.group(0)).strip()
        snippet = re.sub(r"\s+", " ", snippet)[:160]
        set_halt(f"ACCOUNT_WARNING_OR_CAPTCHA: {snippet}", source=source, evidence=snippet)
        raise RuntimeError(f"ACCOUNT_WARNING_OR_CAPTCHA: {snippet}")


def check_page_notices(
    visible_text: str,
    endpoint: str,
    *,
    cooldown_s: float = DEFAULT_ENDPOINT_COOLDOWN_S,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
    source: str = "flow_rate_guard",
) -> None:
    """Distinguish hard warning/CAPTCHA gates (machine-wide halt) from `'Requesting Too Quickly'` toasts (15m cooldown)."""
    check_warning_text_and_halt(visible_text, source=source)
    m = RATE_LIMIT_TOAST_RE.search(visible_text or "")
    if m:
        snippet = (visible_text[max(0, m.start() - 24) : m.end() + 64] or m.group(0)).strip()
        snippet = re.sub(r"\s+", " ", snippet)[:160]
        set_endpoint_cooldown(
            endpoint,
            duration_s=cooldown_s,
            reason=snippet,
            state_dir=state_dir,
            now_fn=now_fn,
        )
        raise RuntimeError(f"FLOW_RATE_LIMITED: {snippet}")


# ---- 6. Periodic Session / Tab Cache Hygiene Tracker ----


def _refresh_path(endpoint: str, state_dir: Path | None = None) -> Path:
    return _state_dir(state_dir) / f"{_endpoint_slug(endpoint)}.refresh.json"


def _normalize_project_key(project_id: str) -> str:
    return str(project_id or "").strip() or "default"


def record_completed_send_for_refresh(
    endpoint: str,
    project_id: str,
    *,
    reload_every_n: int = DEFAULT_RELOAD_EVERY_N_SENDS,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> dict[str, Any]:
    """Increment `sends_since_reload` for `(endpoint, project_id)` and report `needs_reload` when idle."""
    proj_key = _normalize_project_key(project_id)
    threshold = max(1, int(reload_every_n))

    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        rpath = _refresh_path(endpoint, state_dir)
        doc = _read_json_dict(rpath)
        projects = doc.get("projects")
        if not isinstance(projects, dict):
            projects = {}
        entry = projects.get(proj_key)
        if not isinstance(entry, dict):
            entry = {}
        count = int(entry.get("sends_since_reload", 0)) + 1
        entry["sends_since_reload"] = count
        entry["updated_at"] = now
        projects[proj_key] = entry
        _atomic_write_json(
            rpath,
            {
                "schema": "flow_rate_guard_refresh/v2",
                "projects": projects,
                "updated_at": now,
            },
        )
        inflight = _active_inflight_count_unlocked(
            _inflight_path(endpoint, state_dir),
            now,
            project_id=str(project_id or "").strip(),
        )
        return {
            "sends_since_reload": count,
            "needs_reload": bool(count >= threshold and inflight == 0),
        }


def mark_tab_refreshed(
    endpoint: str,
    project_id: str,
    *,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> None:
    """Reset `sends_since_reload = 0` after the Flow project tab has been reloaded."""
    proj_key = _normalize_project_key(project_id)
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        rpath = _refresh_path(endpoint, state_dir)
        doc = _read_json_dict(rpath)
        projects = doc.get("projects")
        if not isinstance(projects, dict):
            projects = {}
        entry = projects.get(proj_key)
        if not isinstance(entry, dict):
            entry = {}
        entry["sends_since_reload"] = 0
        entry["last_refreshed_at"] = now
        entry["updated_at"] = now
        projects[proj_key] = entry
        _atomic_write_json(
            rpath,
            {
                "schema": "flow_rate_guard_refresh/v2",
                "projects": projects,
                "updated_at": now,
            },
        )


# ---- 7. SHA-256 Upload-Once Reference Frame Token Cache ----


def _uploaded_frames_path(endpoint: str, state_dir: Path | None = None) -> Path:
    return _state_dir(state_dir) / f"{_endpoint_slug(endpoint)}.uploaded_frames.json"


_FLOW_SHA256_CACHE: dict[tuple[str, int, int, str], str] = {}
_FLOW_SHA256_CACHE_MAX = 1024


def _flow_head_tail_sig(p: Path, size: int) -> str:
    b = hashlib.blake2b(digest_size=8)
    with p.open("rb") as fh:
        b.update(fh.read(4096))
        if size > 4096:
            fh.seek(max(0, size - 4096))
            b.update(fh.read(4096))
    return b.hexdigest()


def _sha256_file_bytes(file_path: Path | str | None) -> str:
    if file_path is None or str(file_path).strip() == "":
        return ""
    p = Path(file_path)
    ck: tuple[str, int, int, str] | None = None
    try:
        st = p.stat()
        ck = (
            os.path.normcase(os.path.abspath(p)),
            int(st.st_size),
            int(st.st_mtime_ns),
            _flow_head_tail_sig(p, int(st.st_size)),
        )
        if ck in _FLOW_SHA256_CACHE:
            return _FLOW_SHA256_CACHE[ck]
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        if len(_FLOW_SHA256_CACHE) >= _FLOW_SHA256_CACHE_MAX:
            _FLOW_SHA256_CACHE.clear()
        _FLOW_SHA256_CACHE[ck] = digest
        return digest
    except OSError:
        return ""


def _normalize_frame_token(token: str | None) -> str:
    clean = str(token or "").strip()
    if not clean or "<" in clean or ">" in clean:
        return ""
    tail = clean[4:].strip() if clean.startswith("tok:") else clean
    if not tail:
        return ""
    return f"tok:{tail}"


def lookup_uploaded_frame_token(
    endpoint: str,
    project_id: str,
    file_path: Path | str,
    *,
    state_dir: Path | None = None,
) -> str:
    """Return cached `tok:<tail>` for `sha256(file_path)` on `(endpoint, project_id)`, or `''`."""
    digest = _sha256_file_bytes(file_path)
    if not digest:
        return ""
    proj_key = _normalize_project_key(project_id)
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        doc = _read_json_dict(_uploaded_frames_path(endpoint, state_dir))
        projects = doc.get("projects")
        if not isinstance(projects, Mapping):
            return ""
        proj_map = projects.get(proj_key)
        if not isinstance(proj_map, Mapping):
            return ""
        entry = proj_map.get(digest)
        if not isinstance(entry, Mapping):
            return ""
        return _normalize_frame_token(str(entry.get("token") or ""))


def record_uploaded_frame_token(
    endpoint: str,
    project_id: str,
    file_path: Path | str,
    token: str,
    *,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> str:
    """Persist `tok:<tail>` for `sha256(file_path)` on `(endpoint, project_id)` to avoid duplicate uploads."""
    norm_tok = _normalize_frame_token(token)
    if not norm_tok:
        return ""
    digest = _sha256_file_bytes(file_path)
    if not digest:
        return ""
    proj_key = _normalize_project_key(project_id)
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        now = float(now_fn())
        fpath = _uploaded_frames_path(endpoint, state_dir)
        doc = _read_json_dict(fpath)
        projects = doc.get("projects")
        if not isinstance(projects, dict):
            projects = {}
        proj_map = projects.get(proj_key)
        if not isinstance(proj_map, dict):
            proj_map = {}
        proj_map[digest] = {"token": norm_tok, "updated_at": now}
        projects[proj_key] = proj_map
        _atomic_write_json(
            fpath,
            {
                "schema": "flow_rate_guard_uploaded_frames/v2",
                "projects": projects,
                "updated_at": now,
            },
        )
        return norm_tok


def evict_uploaded_frame_token(
    endpoint: str,
    project_id: str,
    file_path: Path | str,
    *,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
) -> bool:
    """Evict a stale cached frame token when Flow gallery no longer holds it; return True if removed."""
    digest = _sha256_file_bytes(file_path)
    if not digest:
        return False
    proj_key = _normalize_project_key(project_id)
    with _acquire_state_lock(endpoint, state_dir=state_dir):
        fpath = _uploaded_frames_path(endpoint, state_dir)
        doc = _read_json_dict(fpath)
        projects = doc.get("projects")
        if not isinstance(projects, dict):
            return False
        proj_map = projects.get(proj_key)
        if not isinstance(proj_map, dict) or digest not in proj_map:
            return False
        proj_map.pop(digest, None)
        projects[proj_key] = proj_map
        _atomic_write_json(
            fpath,
            {
                "schema": "flow_rate_guard_uploaded_frames/v2",
                "projects": projects,
                "updated_at": float(now_fn()),
            },
        )
        return True


# ---- Legacy v1 single-tab rate-limiter (preserved 100% intact) ----


def enforce_send_rate_limit(
    endpoint: str,
    *,
    min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
    max_hourly_sends: int = DEFAULT_MAX_HOURLY_SENDS,
    max_inline_wait_s: float = MAX_INLINE_COOLDOWN_WAIT_S,
    state_dir: Path | None = None,
    now_fn: Any = time.time,
    sleep_fn: Any = time.sleep,
) -> Mapping[str, Any]:
    """Fixed deterministic rate-limit check & ledger update before a Flow submission (no randomisation)."""
    _check_halt_or_raise()

    sdir = _state_dir(state_dir)
    ledger_path = sdir / f"{_endpoint_slug(endpoint)}.ledger.json"
    now = float(now_fn())
    history: list[float] = []
    if ledger_path.is_file():
        try:
            doc = json.loads(ledger_path.read_text(encoding="utf-8"))
            history = [float(t) for t in (doc.get("sends") or []) if isinstance(t, (int, float))]
        except (OSError, ValueError):
            history = []

    # Prune timestamps older than 3600s
    recent = sorted(t for t in history if now - t < 3600.0)
    if max_hourly_sends > 0 and len(recent) >= int(max_hourly_sends):
        oldest = recent[0]
        retry_in = round(max(1.0, 3600.0 - (now - oldest)), 1)
        raise RuntimeError(
            f"FLOW_HOURLY_CAP_REACHED: {len(recent)} sends in the last hour (cap={max_hourly_sends}); "
            f"wait {retry_in}s"
        )

    waited_s = 0.0
    if recent and min_interval_s > 0:
        elapsed = now - recent[-1]
        remaining = float(min_interval_s) - elapsed
        if remaining > float(max_inline_wait_s):
            raise RuntimeError(
                f"FLOW_COOLDOWN_ACTIVE: {round(remaining, 1)}s remaining (min_interval_s={min_interval_s})"
            )
        if remaining > 0:
            sleep_fn(remaining)
            waited_s = round(remaining, 2)
            now = float(now_fn())

    recent.append(now)
    _atomic_write_json(
        ledger_path,
        {"schema": "flow_rate_guard/v1", "sends": recent, "updated_at": now},
    )
    return {"allowed": True, "waited_s": waited_s, "recent_hour_count": len(recent)}
