"""Polite Single-Tab Rate-Limit & Unusual-Activity Circuit-Breaker Guard for Google Flow.

Policy & Safety Compliance:
- Zero anti-bot evasion, zero fingerprint spoofing, zero timing randomisation, zero CAPTCHA handling.
- Prevents client-side abuse / burst defects that trigger service rate-limit warnings:
  1. Cross-process exclusive single-flight lock per CDP endpoint (`max_concurrency = 1`).
  2. Strict single-tab check (`MULTI_TAB_FORBIDDEN` if >1 Flow composer tabs are open in the session).
  3. Persistent fixed rate-limit ledger (`min_interval_s = 60.0`, `max_sends_per_hour = 24`).
  4. Immediate fail-closed `set_halt` circuit-breaker if the page displays an unusual-activity,
     verification, or HTTP 429 rate-limit banner.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import time
from typing import Any, Iterator, Mapping, Sequence

from film_pipeline.production.halt import is_halted, read_halt, set_halt

DEFAULT_MIN_INTERVAL_S = 60.0
DEFAULT_MAX_HOURLY_SENDS = 24
MAX_INLINE_COOLDOWN_WAIT_S = 25.0

WARN_BANNER_RE = re.compile(
    r"unusual activity|hoạt động bất thường|verify (?:you are|that you are|it.s you)|"
    r"xác minh bạn là người|recaptcha|too many requests|rate limit exceeded",
    re.I,
)


def _state_dir(override: Path | None = None) -> Path:
    if override is not None:
        d = Path(override)
    else:
        raw = os.environ.get("AFP_FLOW_GUARD_DIR", "").strip()
        d = Path(raw) if raw else (Path.home() / ".afp" / "flow_rate_guard")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _endpoint_slug(endpoint: str) -> str:
    clean = str(endpoint or "default").strip().lower()
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:12]
    port_m = re.search(r":(\d{2,5})", clean)
    port = port_m.group(1) if port_m else "cdp"
    return f"flow_{port}_{digest}"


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
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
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
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        handle.close()


def verify_single_flow_tab(page_urls: Sequence[str]) -> list[str]:
    """Ensure at most ONE Flow composer tab is open in the browser context (`10-tab burst` prevention)."""
    flow_tabs: list[str] = []
    for raw in page_urls:
        u = str(raw or "").strip()
        if "flow.google.com/project/" in u or "labs.google/fx/tools/flow/project/" in u:
            base = u.partition("?")[0].rstrip("/")
            # `/edit/<uuid>` is the detail view inside the single project tab
            flow_tabs.append(base)
    if len(flow_tabs) > 1:
        raise RuntimeError(
            f"MULTI_TAB_FORBIDDEN: found {len(flow_tabs)} open Flow project tabs ({flow_tabs[:4]}); "
            "keep exactly 1 project tab open per profile to avoid concurrent burst rate-limiting"
        )
    return flow_tabs


def check_warning_text_and_halt(visible_text: str, *, source: str = "flow_rate_guard") -> None:
    """Fail closed immediately and set machine-wide halt if Flow displays a warning or verification gate."""
    if is_halted():
        reason = (read_halt() or {}).get("reason", "halted")
        raise RuntimeError(f"PRODUCTION_HALT: {reason}")
    m = WARN_BANNER_RE.search(visible_text or "")
    if m:
        snippet = (visible_text[max(0, m.start() - 24) : m.end() + 64] or m.group(0)).strip()
        snippet = re.sub(r"\s+", " ", snippet)[:160]
        set_halt(f"ACCOUNT_WARNING_OR_CAPTCHA: {snippet}", source=source, evidence=snippet)
        raise RuntimeError(f"ACCOUNT_WARNING_OR_CAPTCHA: {snippet}")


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
    if is_halted():
        reason = (read_halt() or {}).get("reason", "halted")
        raise RuntimeError(f"PRODUCTION_HALT: {reason}")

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
    tmp = ledger_path.with_name(ledger_path.name + ".tmp")
    tmp.write_text(
        json.dumps({"schema": "flow_rate_guard/v1", "sends": recent, "updated_at": now}, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, ledger_path)
    return {"allowed": True, "waited_s": waited_s, "recent_hour_count": len(recent)}
