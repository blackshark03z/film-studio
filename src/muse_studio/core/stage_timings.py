"""Light per-stage timing record: one JSON line per stage run in ``<project>/timings.jsonl``.

Written by the lane producer (keyframes / videos), ``qc-audit`` and ``assemble`` so a film's wall time can be split
into active work, idle gaps and failures without parsing logs. Recording never raises and never changes the
caller's result: a full disk or a locked file only loses the timing row.
"""
from __future__ import annotations

import contextvars
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

TIMINGS_NAME = "timings.jsonl"
SCHEMA = 1
# Fields a row may carry besides the fixed ones; anything else a caller passes is dropped.
_EXTRA = ("batch_id", "account", "kind", "n", "wave_id", "exit_code", "reason", "shots", "job_dir",
          "lock_wait_s", "qc_evaluated", "qc_reused", "qc_full", "asr_device", "qc_scope_shots",
          # qc_parallel_v1 counters (present only when the flag is ON)
          "qc_prefetch_s", "qc_prefetch_error", "qc_prefetch_jobs", "qc_prefetch_evaluated", "qc_prefetch_stored",
          "qc_prefetch_waited", "qc_prefetch_cached", "qc_prefetch_changed", "qc_prefetch_left", "qc_prefetched",
          "qc_eval_locked", "qc_eval_waited", "qc_claim_timeout")
_SECRET_HINTS = ("token", "cookie", "password", "secret")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return value[:300]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:300]


def build_row(stage: str, t0: float, t1: float, status: str, **fields: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {"schema": SCHEMA, "stage": str(stage), "status": str(status),
                           "start": _iso(t0), "end": _iso(t1), "wall_s": round(max(0.0, t1 - t0), 2)}
    for k in _EXTRA:
        if k in fields and fields[k] is not None:
            row[k] = _clean(fields[k])
    if isinstance(row.get("reason"), str) and any(h in row["reason"].lower() for h in _SECRET_HINTS):
        row["reason"] = "<redacted>"
    return row


def append(project_dir: Optional[Path], row: Dict[str, Any]) -> bool:
    """Append one row. Returns False (never raises) when the project is unknown or the write fails."""
    if project_dir is None:
        return False
    try:
        path = Path(project_dir) / TIMINGS_NAME
        line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        # One write call per row in append mode: rows from concurrent processes do not interleave mid-line.
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except (OSError, TypeError, ValueError):
        return False


def record(project_dir: Optional[Path], stage: str, t0: float, t1: float, status: str, **fields: Any) -> bool:
    return append(project_dir, build_row(stage, t0, t1, status, **fields))


class _Span:
    def __init__(self) -> None:
        self.status = "UNKNOWN"
        self.fields: Dict[str, Any] = {}

    def set(self, status: Optional[str] = None, **fields: Any) -> None:
        if status is not None:
            self.status = str(status)
        self.fields.update(fields)


@contextmanager
def timed(project_dir: Optional[Path], stage: str, **fields: Any) -> Iterator[_Span]:
    """``with timed(pdir, "qc_audit") as span: ...; span.set("OK")`` — a row is written on exit, also on error."""
    span = _Span()
    span.fields.update(fields)
    t0 = time.time()
    try:
        yield span
    except BaseException as exc:
        if span.status == "UNKNOWN":
            span.set("ERROR", reason=type(exc).__name__)
        raise
    finally:
        record(project_dir, stage, t0, time.time(), span.status, **span.fields)


# ---- substeps of one lane producer run ------------------------------------------------------------------------------
# The lane producer binds a sink (job dir + fixed fields) once its request validated; code deep in the send path then
# wraps a step in ``with substep("upload"):`` without knowing where the row goes. Unbound (standalone runs, tests,
# refused requests) ``substep`` is a no-op, so it can sit in shared code. Rows are ``stage = "producer.<name>"``.
SUBSTEP_PREFIX = "producer."
_SUBSTEP_SINK: contextvars.ContextVar[Optional[Tuple[Path, Dict[str, Any]]]] = contextvars.ContextVar(
    "stage_timings_substep_sink", default=None)


def bind_substeps(project_dir: Optional[Path], **fields: Any) -> None:
    """Send later ``substep`` rows of this context to ``project_dir`` with ``fields`` (job_dir, kind, account, ...).
    ``None`` unbinds. The binding follows asyncio tasks and ``asyncio.to_thread`` started after it."""
    _SUBSTEP_SINK.set(None if project_dir is None else (Path(project_dir), dict(fields)))


@contextmanager
def substep(name: str, **fields: Any) -> Iterator[_Span]:
    """``with substep("upload") as span:`` writes one ``producer.upload`` row on exit (OK, or ERROR when the block raises;
    ``span.set("STATUS", ...)`` overrides). A no-op when no sink is bound. Never changes the block's outcome."""
    sink = _SUBSTEP_SINK.get()
    if sink is None:
        yield _Span()
        return
    with timed(sink[0], SUBSTEP_PREFIX + name, **{**sink[1], **fields}) as span:
        yield span
        if span.status == "UNKNOWN":
            span.set("OK")


def wrap_substep(name: str, fn: Any) -> Any:
    """``fn`` wrapped so each call is one ``substep(name)``: lets a call site time ``fn(*a)`` without re-indenting it."""
    def run(*args: Any, **kwargs: Any) -> Any:
        with substep(name):
            return fn(*args, **kwargs)
    return run


class Phases:
    """Back-to-back substeps in one long function: ``ph.begin("a")`` ... ``ph.begin("b")`` ... ``ph.end()`` writes one
    row per phase without wrapping the code in ``with`` blocks. ``end("ERROR")`` in a ``finally`` closes a phase that
    an exception left open (a no-op when none is open). No-op rows when no sink is bound."""

    def __init__(self) -> None:
        self._name: Optional[str] = None
        self._t0 = 0.0
        self._sink = _SUBSTEP_SINK.get()

    def begin(self, name: str) -> None:
        self.end("OK")
        self._name, self._t0 = name, time.time()

    def end(self, status: str = "OK") -> None:
        name, self._name = self._name, None
        if name is not None and self._sink is not None:
            try:
                record(self._sink[0], SUBSTEP_PREFIX + name, self._t0, time.time(), status, **self._sink[1])
            except Exception:   # timing never changes the send's outcome
                pass


def read_rows(project_dir: Path) -> List[Dict[str, Any]]:
    """All parseable rows (a torn or foreign line is skipped)."""
    out: List[Dict[str, Any]] = []
    try:
        text = (Path(project_dir) / TIMINGS_NAME).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and "stage" in row:
            out.append(row)
    return out


def status_for_exit(code: Optional[int]) -> str:
    return "OK" if code == 0 else f"EXIT_{code}"
