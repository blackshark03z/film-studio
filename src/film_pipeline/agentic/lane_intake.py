"""S2-lite intake (lane contract §7, AFP side): read what a Muse lane left in its job dir (§8) and decide, per child, what
AFP may believe (§10). Synchronous, from the direct CLI; no daemon, no Muse process, no network.

**Custody rule (§0).** A child is RESULT only with exact evidence; NOT_SENT only when the broker committed it
(``lease_children`` final NOT_SENT = fenced: the lane's proof 1 or 2, or an ``api.settle_not_sent`` this intake commits for
proof 3). Everything missing, malformed or contradictory is AMBIGUOUS (the account stays HELD in the broker): never RESULT,
never NOT_SENT, never a permission to resend.

**Per-child RESULT (§10 #7).** All of: the lane reports ``custody: RESULT`` for the slot with the request's exact
``child_key`` and ``request_id``; the broker child is past the pre-Enter check (SUBMITTING or settled, never PREPARING or
NOT_SENT); the film ledger holds exactly one attempt at ``(batch_id, slot_id, request_id)`` whose identity matches the
request, which is not fenced, not ``result_eligible: false`` and not RESULT_CORRUPT; exactly one ``<slot_id>_receipt.json``
carries the exact batch_id + slot_id + request_id (and, if it names one, the shot_id) and a sha256; exactly one
``<slot_id>.mp4`` exists, is not listed in ``integrity_failed.json`` / ``integrity_failed/`` and its sha256 equals the
receipt's in the job dir AND in both staging copies; a ``batch_receipt.json`` entry for the slot, if any, agrees.
FAILED_TERMINAL needs the same identity and an explicit failure status in the slot receipt (and the lane saying so).

**Phases.** A (no lock): read the lane files, copy them into ``<muse film>/.staging/<job_dir>/`` and
``<film>/.staging/<job_dir>/``, verify each copy's sha256, read the ledger and the broker's child rows, call
``settle_not_sent`` where §0 proof 3 applies, decide. B (``film_lock`` -> film ledger lock, short, NO broker call):
re-check the ledger, atomic renames out of staging, take log, ledger updates, then ONE job-DB transaction with every state
change and its event row (F1). C (no lock of ours): AFP halt (exit 4 / ``muse_halt.json`` / ``halt_publication: HALT_PUBLICATION_PENDING | HALT_PENDING_UNWRITTEN``), broker
``settle`` of the RESULT / FAILED_TERMINAL children, then (s7.3) ``qc-audit`` and, only after it succeeded, the UI
projection on the Muse film project, events projection, staging cleanup. A decided job is never re-decided: a second
intake only retries the phase C steps that did not complete (idempotent).

**QC and UI projection (s7.3).** Both run only for a job that registered at least one take, through Muse's own surface
(``python -m muse_studio.cli qc-audit <muse film> --no-ui-sync``, which takes Muse's project ``SessionLock`` itself, and
``muse_studio.cli.sync_project_to_web_ui`` in a child process): never in-process, never under an AFP lock. The job row
holds ``qc_state`` / ``ui_state``: ``''`` (no take registered: nothing to audit), ``PENDING``, ``RUNNING`` (claimed in one
DB transaction, so two intakes never run a step at once; a claim older than ``STEP_CLAIM_TTL_S`` is reclaimable),
``DONE`` (``SKIPPED`` for a projection Muse declined to write) or ``FAILED``. ``qc-audit`` exits 0 even with rejected
shots, so success is: exit 0 AND a fresh, parseable ``qc_audit_report.json``; the verdicts stay in that report (s9). Any
error leaves the step ``FAILED`` and the job ``attention``: the next intake retries just that step, a ``DONE`` step is
never run again, and a decided child is never touched. ``qc_pending`` is kept as ``1`` while either step is open.

Integrity failures are quarantined, never deleted: the job dir is never modified, and staging holds copies only.

Layout assumed under the job dir (the contract names the files, not every path; confirm with the Muse TL): clips and
receipts under ``BATCHES_V2/<batch_id>/`` at any depth, ``integrity_failed.json`` in that dir or the job dir,
``lane_result.json`` / ``render_fingerprints.json`` / ``unconfirmed_*.json`` / ``verified_clips/`` in the job dir.
Stills batches (``kind: stills``, S5) use the same rules with an image in place of the clip: ``<slot_id>.png`` (or
.jpg/.jpeg/.webp) under ``BATCHES_V2/<batch_id>/keyframes/`` and ``kf_receipt.json`` (``keyframes`` /
``failed_keyframes``) in place of ``batch_receipt.json``; the registered take keeps the image's extension.
Not in S2-lite: resuming a pending Muse halt publication (reported, not done).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
import zipfile
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from film_pipeline.agentic import broker_api
from film_pipeline.agentic.broker import SCHEMA_VERSION as BROKER_SCHEMA_VERSION
from film_pipeline.agentic.broker import default_db_path
from film_pipeline.agentic.lane_jobs import (NON_BLOCKING_CHILD_STATES, JobStore, _now, add_event, canonical,
                                             project_events_safely, sha256_file)
from film_pipeline.agentic.lane_ledger import (RESULT_REJECTED, LedgerAbsent, LedgerError, attempt_digest, attempts_of_batch,
                                               film_ledger_lock, read_ledger, update_attempts)
from film_pipeline.agentic.lane_supervisor import stop_all_muse_lanes

_SHA = re.compile(r"^[0-9a-f]{64}$")
OK_STATUSES = {"ok", "completed", "succeeded", "success"}   # D29e: the in-chat agent also writes "succeeded"
FAILED_STATUSES = {"failed", "error", "failed_terminal"}
# ledger statuses under which a RESULT may still be recorded (the lane may or may not have updated its attempt yet)
BROKER_FAILURE_OUTCOMES = {"PROVIDER_FAILED", "REJECTED_POLICY", "NOT_SUBMITTED", "NOT_SENT"}
HALT_PUBLICATION_PENDING = "HALT_PUBLICATION_PENDING"   # lane_result halt_publication: the Muse halt is not yet published
HALT_PENDING_UNWRITTEN = "HALT_PENDING_UNWRITTEN"        # ... and not even its pending marker could be written
HALT_NOT_PUBLISHED = (HALT_PUBLICATION_PENDING, HALT_PENDING_UNWRITTEN)   # PUBLISHED is the third name of the set
RESULT_OK_STATUSES ={"PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE"}
INELIGIBLE_KEY = "ineligible_reason"   # lane mark: the shot was re-designed (DESIGN_CHANGED) or removed (SHOT_REMOVED) while outstanding
LANE_CUSTODY = ("NOT_SENT_PROVEN", "RESULT", "FAILED_TERMINAL", "AMBIGUOUS")
# D29b: the only marks a submitted-batch reconcile settles as spent instead of holding (the take is delivered and paid
# for but its shot was re-designed / removed afterwards, so it is never registered: contract s5, s10).
SPENT_INELIGIBLE_MARKS = ("DESIGN_CHANGED", "SHOT_REMOVED")
# D29c: ``--reconcile-no-result`` closes a send that never returned a result. The Muse ``recover-result`` check that found
# no result (``no_result_check.json``) must itself be at least this old after the batch's prompt_send.
NO_RESULT_ABANDONED = "NO_RESULT_ABANDONED"
# WP ship2-readiness W1: a batch proven NOT delivered (the handoff zip never reached Muse, nothing was rendered) closes
# as NOT_SENT: child NOT_SENT, ledger attempt RESOLVED/NOT_SENT (fenced), broker child settled at 0. Evidence "a" = a VM
# receipt that says the handoff input is missing; evidence "b" (the explicit command only) = the dispatch receipt says
# no attachment card on the user turn AND no result card was ever found; evidence "d" (the explicit command only) = a
# fresh stale check shows the relay message absent from the account's thread, the receipt shows no attachment card
# (false or missing) AND no result card was ever found. Anything else stays held.
NOT_DELIVERED = "NOT_DELIVERED_PROVEN"          # child reason
NOT_DELIVERED_MARK = "not_delivered"            # child evidence key; ``_post_commit`` picks the broker audit by it
NOT_DELIVERED_REOPEN = "NOT_DELIVERED"          # ``_write_decisions`` token
NOT_DELIVERED_OPEN_REASONS = ("LANE_CUSTODY_AMBIGUOUS",)   # what the command re-opens in a job already held
_MISSING_INPUT_CODE = "input_file_not_found"
_MISSING_INPUT_PREFIX = "missing_input:"
_RECEIPT_ONLY_EXTS = (".json", ".txt", ".md", ".log")   # a result zip of an undelivered batch holds nothing else
# ship2-readiness W2: a job on a removed account. The job DB keeps its state set (an older runtime shares it), so a lost
# child is FAILED_TERMINAL / DECLARED_LOST; the film-ledger attempt is RESOLVED / LOST (not a paid render)
DECLARED_LOST = "DECLARED_LOST"                  # child reason
DECLARED_LOST_MARK = "declared_lost"             # child evidence key; ``_post_commit`` picks the broker audit by it
DECLARED_LOST_REOPEN = "DECLARE_LOST"            # ``_write_decisions`` token
DECLARED_LOST_OPEN_REASONS = ("LANE_CUSTODY_AMBIGUOUS", "LANE_RESULT_MISSING")
LEDGER_LOST = "LOST"
LOST_REASON_MAX = 200
ACCOUNT_LIST_TIMEOUT_S = 120.0
# ship2-readiness W3: an exact RESULT whose shot was re-designed after the send is superseded: INELIGIBLE_SPENT (paid,
# kept on disk, never registered), so the new shot version is not blocked by it
SUPERSEDED_MARK = "DESIGN_CHANGED"
SUPERSEDED_HELD_REASON = "SLOT_INELIGIBLE_" + SUPERSEDED_MARK
SUPERSEDE_REOPEN = "SUPERSEDE"                   # ``_write_decisions`` token
_MEDIA_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".gif", ".png", ".jpg", ".jpeg", ".webp")
# Reasons that ``--reconcile-request-held`` can re-open once the delivery evidence agrees.
REQUEST_HELD_REASONS = ("REQUEST_MODIFIED_OR_MISSING", "RECEIPT_IDENTITY_MISMATCH:slot_id",
                        "RECEIPT_STATUS_UNKNOWN", "BATCH_RECEIPT_MALFORMED", "LANE_RECEIPT_DISAGREE")
# A failed sibling is revalidated. Its existing row stays in place, and any open broker child can still be settled.
REQUEST_HELD_SETTLED_SIBLING = ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE")
REQUEST_HELD_REGISTERED_SIBLING = ("REGISTERED", "RESULT_EXACT_EVIDENCE")
NO_RESULT_RECORD_NAME = "no_result_check.json"
NO_RESULT_MIN_AGE_S = 2 * 3600.0
LATE_RESULT_OPEN_REASONS = ("LANE_CUSTODY_AMBIGUOUS", "LANE_RESULT_MISSING")
# WP S: ``--reconcile-stale`` is the operator's audited close for a job whose lease has been stuck for days. It reuses the
# no-result custody (FAILED_TERMINAL / NO_RESULT_ABANDONED, spent) behind its own, separate evidence gate.
STALE_LIVE_CLOSE_ENABLED = False   # a live close releases a lease for good: on only after a review with no High finding
STALE_RECORD_NAME = "stale_check.json"          # Muse ``pool_runner recover-result --stale-check``
STALE_AUDIT_NAME = "stale_close_audit.json"
STALE_MIN_LEASE_AGE_S = 48 * 3600.0
STALE_DEAD_HOLDER_MIN_AGE_S = 2 * 3600.0   # S5 (lane_stability_v1): the holder is a dead process of this host
STALE_RECORD_MAX_AGE_S = 2 * 3600.0            # an older check says nothing about today's Activity list
STALE_COVERAGE_MARGIN_S = 3600.0                # Activity times are the page's local clock, to the minute
STALE_SEND_SLACK_S = 180.0   # Activity times have minute precision: a task this close before the send may be its own
STALE_LEASE_STATES = ("ACTIVE", "QUARANTINED_PENDING_RECONCILE")
STALE_OPEN_REASONS = ("LANE_CUSTODY_AMBIGUOUS", "LANE_RESULT_MISSING")
STALE_REOPEN = "STALE_CLOSE"                    # ``_write_decisions`` token: re-opens children held for either reason
_STALE_OPERATOR = re.compile(r"^[A-Za-z0-9:._-]{1,40}\Z")
_BATCH_LOCK_OFFSET = 1 << 30                    # the byte Muse's SessionLock locks in ``jobs/.<batch>.lock``
# The lane refusal codes that PROVE the lane refused the whole request before it wrote the film ledger or touched a
# provider: every one is raised in ``muse_studio/core/lane_producer.py`` / ``job_dir.py`` strictly before the first
# ``record_before_enter`` (the first film-ledger write) and before ``before_enter`` (the broker pre-Enter check). Only
# under these codes may a missing film ledger resolve NOT_SENT (``LANE_REFUSED_BEFORE_LEDGER``). Producers (line numbers
# of the Round B tree):
#   REQUEST_INVALID / REQUEST_HAS_SECRET / REQUEST_UNREADABLE / FILM_PROJECT_MISSING / MANIFEST_MISSING /
#   MANIFEST_INVALID / MANIFEST_UNREADABLE / SHOT_NOT_IN_MANIFEST / FIRST_FRAME_MISSING / FREEZE_MISMATCH
#       -> ``validate_lane_request`` and its helpers, called from ``run_lane_videos`` (lane_producer.py ~L699-720);
#   JOB_DIR_EXISTS_DIFFERENT -> ``job_dir.py`` (JobDirError), mapped by ``run_lane_videos`` (~L722-726).
# Deliberately NOT listed: RECORD_REFUSED_* (a ledger write was already attempted), BATCH_ALREADY_STARTED,
# STALE_INPUT, HALTED / BLOCKED and any code not named here (a new refusal path is held AMBIGUOUS until reviewed).
LANE_REFUSED_PRE_LEDGER_CODES = frozenset({
    "REQUEST_INVALID", "REQUEST_HAS_SECRET", "REQUEST_UNREADABLE", "FILM_PROJECT_MISSING", "MANIFEST_MISSING",
    "MANIFEST_INVALID", "MANIFEST_UNREADABLE", "SHOT_NOT_IN_MANIFEST", "FIRST_FRAME_MISSING", "FREEZE_MISMATCH",
    "JOB_DIR_EXISTS_DIFFERENT"})
LANE_REFUSED_BEFORE_LEDGER = "LANE_REFUSED_BEFORE_LEDGER"   # the decision reason of the narrow ledger-absent NOT_SENT
EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_ERROR = 0, 1, 2, 3
LANE_EXIT_QUOTA_OUT = 8   # muse_studio.core.lane_producer.EXIT_QUOTA_OUT: Muse reported quota-out, park the account
STEP_OPEN = ("PENDING", "RUNNING", "FAILED")   # qc_state / ui_state values that still owe the step (s7.3)
STEP_CLAIM_TTL_S = 3600.0                       # a RUNNING claim older than this belongs to a dead intake
STEP_TIMEOUT_S = 1800.0
# T4: qc-audit is project-wide and idempotent (cached), so an intake must never fail or block a lane because another
# writer holds Muse's project lock. The child waits at most this long for it; exit QC_LOCK_BUSY_EXIT then DEFERS the step
# (back to PENDING, no ALARM) for the next intake / the runner's end-of-run drain instead of failing it.
QC_INTAKE_LOCK_WAIT_S = 90.0
QC_LOCK_BUSY_EXIT = 3          # muse_studio.cli.cmd_qc_audit: project lock still held after the wait
HALT_RESUME_TIMEOUT_S = 180.0   # intake must not block on the Muse halt publication (Muse's own lock timeout is 60 s)
CLEAR_HALT_TIMEOUT_S = 180.0
UI_PROJECTED, UI_SKIPPED = "UI_PROJECTED", "UI_SKIPPED"
# runs one Muse step (``"qc-audit"`` / ``"ui-projection"`` on the Muse film project, ``"halt-resume"`` on the job dir):
# (exit code, short output tail)
MuseRunner = Callable[[str, Path], "tuple[int, str]"]
# WP-S1 wave-scoped qc-audit: the child's timeout is sized to the work instead of the flat STEP_TIMEOUT_S. Measured
# steady state is 16-107 s for 0-6 evaluated clips (fixed ~16 s + ASR model load ~30 s); a cache-miss re-evaluation runs
# ~4 s per clip on 6 threads. 300 s fixed + 60 s per shot covers several candidates per shot with ~5x headroom, so a stuck
# child no longer holds a 6-shot wave for 30 min (it did with 1800 s).
QC_SCOPED_FIXED_S = 300.0
QC_SCOPED_PER_SHOT_S = 60.0
QC_SCOPES = ("full", "wave")


# SPEED WP S2 qc_parallel_v1: up to this many scoped audits run at once (mirrors lane_runner.QC_WORKERS_DEFAULT) and
# share the CPU (ASR), so each one's wall grows with them (bench: 682 s of 750 s for 6 shots, 895 s under extra load).
QC_PARALLEL_WORKERS = 3


def qc_scoped_timeout(n_shots: int, workers: int = 1) -> float:
    """WP-S1: the scoped qc-audit child's timeout: lock wait + fixed + per shot, never above :data:`STEP_TIMEOUT_S`.
    SPEED WP S2: ``workers`` concurrent audits (qc_parallel_v1 ON) scale it, still capped; ``workers=1`` = unchanged."""
    base = QC_INTAKE_LOCK_WAIT_S + QC_SCOPED_FIXED_S + QC_SCOPED_PER_SHOT_S * max(0, n_shots)
    return min(STEP_TIMEOUT_S, base * max(1, workers))


def qc_parallel_on(project: Path) -> bool:
    """SPEED WP S2: the Muse project's ``story_bible.json`` world_rules.qc_parallel_v1 is JSON ``true`` (the same switch
    as ``muse_studio.cli._qc_parallel_on``); unreadable = off."""
    try:
        bible = json.loads((Path(project) / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get("qc_parallel_v1") is True


def lane_stability_on(project: Path) -> bool:
    """WP LANE_STABILITY_SHIP1: ``story_bible.json`` world_rules.lane_stability_v1 is JSON ``true``; unreadable = off."""
    try:
        bible = json.loads((Path(project) / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get("lane_stability_v1") is True


def _dead_holder_problem(db: Path, lease_key: str, film_root: Path) -> str:
    """S5 (D8/D10/D12): ``""`` when the lease's holder is a process of THIS host that is no longer running and no
    autopilot of the film is live (its OS lock is free), so a killed run's lease may take the shorter stale age gate;
    otherwise why not. Read-only on the broker; every other stale-close check still applies."""
    import socket
    from film_pipeline.agentic.lane_runner import _pid_alive   # lazy: lane_runner imports this module
    from film_pipeline.agentic import lane_autopilot as _ap   # lazy: same
    try:
        with closing(sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=30.0)) as conn:
            row = conn.execute("SELECT holder FROM leases WHERE lease_key = ?", (lease_key,)).fetchone()
    except sqlite3.Error:
        return "the lease holder cannot be read"
    parts = str((row or [""])[0] or "").split(":")
    if len(parts) < 3 or not parts[1].isdigit():
        return "the lease holder is not a host:pid:id of a process"
    if parts[0] != socket.gethostname():
        return "the lease holder is on another host"
    if _pid_alive(int(parts[1])):
        return "the lease holder process is still running"
    fd, refusal = _ap._take_lock(Path(film_root) / "_autopilot" / "autopilot.lock", {}, probe=True)
    _ap._drop_lock(fd)
    if refusal is not None:
        return "an autopilot of the film is running"
    return ""


def _qc_engine_version() -> str:
    """Muse's ``QC_ENGINE_VERSION`` read from its source (no heavy import); '' when it cannot be read."""
    import importlib.util
    import re
    try:
        spec = importlib.util.find_spec("muse_studio.core.film_qc_engine")
        text = Path(spec.origin).read_text(encoding="utf-8") if spec and spec.origin else ""
    except (ImportError, OSError, ValueError):
        return ""
    m = re.search(r'^QC_ENGINE_VERSION = "([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def scoped_audit_possible(project: Path) -> bool:
    """WP-S1: True when Muse's ``qc-audit --shots`` will really scope (it falls back to a full audit when the previous
    report is missing, has another shape or another engine version). Mirrors ``muse_studio.cli._qc_scope``."""
    try:
        prev = json.loads((Path(project) / "qc_audit_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(prev, dict) or not isinstance(prev.get("per_shot_qc"), dict) \
            or not isinstance(prev.get("failed_or_missing"), list):
        return False
    engine = _qc_engine_version()
    return bool(engine) and (prev.get("qc_cache") or {}).get("engine_version") == engine


class WaveScopedRunner:
    """WP-S1 ``qc_scope='wave'``: wraps a :data:`MuseRunner` so the intake's qc-audit step audits only the job's own
    shots (``runner('qc-audit', project, shots=[...])``). Every other op is passed through unchanged. The plain
    ``runner(op, project)`` contract stays as it is for full-scope intakes and existing fakes."""
    qc_wave = True

    def __init__(self, base: MuseRunner) -> None:
        self.base = base

    def __call__(self, op: str, project: Path, **kw: Any) -> "tuple[int, str]":
        return self.base(op, project, **kw)
# stops every running Muse lane (``lane_supervisor.stop_all_muse_lanes``): reason -> {matched, killed, failed, error}
LaneStopper = Callable[[str], "dict[str, Any]"]
# (muse_film, [{slot_id, shot_id, digest}]) -> ({slot_id: DESIGN_CHANGED | SHOT_REMOVED}, problem); problem != "" = unreadable
if TYPE_CHECKING:
    from film_pipeline.agentic.kf_check import KfChecker

DesignChecker = Callable[[Path, "list[dict[str, Any]]"], "tuple[dict[str, str], str]"]
DESIGN_CHECK_TIMEOUT_S = 120.0
DESIGN_RECHECK_TIMEOUT_S = 30.0   # the re-check under the film locks (A6-H1): short, a stuck child must not hold them
_UI_SNIPPET = ("import sys; from muse_studio.cli import sync_project_to_web_ui as f; "
               f"print({UI_PROJECTED!r} if f(sys.argv[1]) else {UI_SKIPPED!r})")


@dataclass
class Decision:
    slot: dict[str, Any]
    state: str                     # REGISTERED | NOT_SENT | FAILED_TERMINAL | INELIGIBLE_SPENT (D29b) | AMBIGUOUS
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)
    clip: Path | None = None       # the verified staged AFP copy (REGISTERED only)
    sha: str = ""
    attempt_key: tuple[str, str, str] | None = None
    attempt_digest: str = ""
    ledger_status: str = ""        # what to write on the attempt (RESOLVED) for a settled child
    ledger_reason: str = ""
    fenced: bool = False
    quarantine: list[tuple[Path, str]] = field(default_factory=list)   # (staged AFP copy, file name)
    alarms: list[tuple[str, str]] = field(default_factory=list)        # (code, detail)
    take_id: str = ""
    pending_settle: str = ""       # reconcile only: the evidence for a broker settle-not-sent made after the all-or-nothing check


@dataclass
class Evidence:
    batch_dir: Path
    clips: dict[str, list[Path]] = field(default_factory=dict)
    slot_receipts: dict[str, list[Path]] = field(default_factory=dict)
    batch_receipts: list[Path] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    failed_names: set[str] = field(default_factory=set)
    failed_problem: str = ""
    result_zips: list[Path] = field(default_factory=list)   # ``<batch>_result.zip`` / ``_kf_result.zip`` (never the handoff input)
    problems: list[str] = field(default_factory=list)
    mapped: dict[str, str] = field(default_factory=dict)   # slot_id -> file name of a clip the VM named by index


TIMINGS_NAME = "timings.jsonl"   # same schema-1 rows as lane_runner._timing / muse_studio stage_timings


def _intake_timing(muse_film: Path | str, stage: str, t0: float, status: str, **fields: Any) -> None:
    """WP-S1: one schema-1 stage row (``intake_<step>``) in the Muse film's ``timings.jsonl`` so the lane wall breakdown
    sees each intake step. Bookkeeping only: never raises, never changes a decision."""
    import time as _time
    t1 = _time.time()
    row = {"schema": 1, "stage": stage, "status": status,
           "start": datetime.fromtimestamp(t0, tz=timezone.utc).isoformat(timespec="seconds"),
           "end": datetime.fromtimestamp(t1, tz=timezone.utc).isoformat(timespec="seconds"),
           "wall_s": round(max(0.0, t1 - t0), 2)}
    row.update({k: v for k, v in fields.items() if v is not None})
    try:
        line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        fd = os.open(str(Path(muse_film) / TIMINGS_NAME), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except (OSError, TypeError, ValueError):
        pass


def _clock() -> float:
    import time as _time
    return _time.time()


# ---- phase A: reading ---------------------------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_lane_result(job_dir: Path, request: dict[str, Any]) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    """``(lane_result or None, problem, children by slot_id)``; a slot named twice maps to ``None`` (duplicate)."""
    path = job_dir / "lane_result.json"
    try:
        data = _read_json(path)
    except FileNotFoundError:
        return None, "LANE_RESULT_MISSING", {}
    except (OSError, ValueError):
        return None, "LANE_RESULT_INVALID", {}
    if not isinstance(data, dict) or not isinstance(data.get("children"), list) \
            or not all(isinstance(c, dict) and isinstance(c.get("slot_id"), (str, type(None))) for c in data["children"]):
        return None, "LANE_RESULT_INVALID", {}
    for key, want in (("batch_id", request["batch_id"]), ("muse_tag", request["muse_tag"])):
        if data.get(key) not in (None, want):
            return None, f"LANE_RESULT_{key.upper()}_MISMATCH", {}
    by_slot: dict[str, Any] = {}
    for child in data["children"]:
        slot_id = child.get("slot_id")
        by_slot[slot_id] = None if slot_id in by_slot else child
    return data, "", by_slot


# the take file per request kind (lane contract §5) and the batch-receipt names / entry groups of both kinds
_OUTPUT_EXTS = {"video": (".mp4",), "stills": (".png", ".jpg", ".jpeg", ".webp")}
# kf_receipt.json is a batch receipt only in a stills batch: in a video batch it stays the receipt of a slot named "kf"
_BATCH_RECEIPT_NAMES = {"video": ("batch_receipt.json",), "stills": ("batch_receipt.json", "kf_receipt.json")}
# send metadata the Muse client writes into the batch dir (muse_studio.core.headless_muse_client.DISPATCH_RECEIPT_NAME:
# account, zip names, submit time, chat URL for late-result recovery). Not take evidence: staged, never an unknown file.
_DISPATCH_RECEIPT_NAME = "dispatch_receipt.json"
_BATCH_GROUPS = ("shots", "failed_shots", "keyframes", "failed_keyframes")
_FAILED_GROUPS = ("failed_shots", "failed_keyframes")


def _slot_maps(request: dict[str, Any]) -> tuple[set[str], dict[str, str]]:
    """``(valid_slot_ids, {request_id: slot_id})`` derived from the frozen request's slots."""
    slots = request.get("slots") or []
    valid_slots = {s["slot_id"] for s in slots if isinstance(s, dict) and isinstance(s.get("slot_id"), str)}
    req_to_slot = {
        s["request_id"]: s["slot_id"]
        for s in slots
        if isinstance(s, dict) and isinstance(s.get("slot_id"), str)
        and isinstance(s.get("request_id"), str) and s["request_id"]
    }
    return valid_slots, req_to_slot


def _normalize_batch_group(
    group: str,
    items: Any,
    *,
    valid_slots: set[str] | None = None,
    req_to_slot: dict[str, str] | None = None,
    seen_failed: set[str] | None = None,
) -> list[dict[str, Any]] | None:
    """Normalize one ``batch_receipt.json`` group list; ``None`` means malformed.

    ``shots`` / ``keyframes`` require dict entries. ``failed_shots`` / ``failed_keyframes`` accept either dicts or
    exact non-empty stripped string slot IDs (which Muse's in-chat agent emits as ``"failed_shots": ["S508"]``,
    normalized to ``{"slot_id": item}``). Every entry in a failed group must resolve to one canonical slot (by
    ``slot_id`` and/or ``request_id``): non-string or blank/padded IDs, unknown ``slot_id`` / ``request_id``,
    conflicting ``(slot_id, request_id)``, entries carrying neither identifier, or duplicate canonical failed slots
    all fail closed as ``None`` (``BATCH_RECEIPT_MALFORMED``).
    """
    if not isinstance(items, list):
        return None
    out: list[dict[str, Any]] = []
    is_failed = group in _FAILED_GROUPS
    seen_sids = seen_failed if seen_failed is not None else set()
    seen_reqs: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            if is_failed:
                sid: str | None = None
                if "slot_id" in item:
                    raw_sid = item["slot_id"]
                    if not (isinstance(raw_sid, str) and raw_sid and raw_sid == raw_sid.strip()):
                        return None
                    if valid_slots is not None and raw_sid not in valid_slots:
                        return None
                    sid = raw_sid
                rid: str | None = None
                rid_sid: str | None = None
                if "request_id" in item:
                    raw_rid = item["request_id"]
                    if not (isinstance(raw_rid, str) and raw_rid and raw_rid == raw_rid.strip()):
                        return None
                    if req_to_slot is not None:
                        rid_sid = req_to_slot.get(raw_rid)
                        if rid_sid is None:
                            return None
                    rid = raw_rid
                if sid is not None and rid_sid is not None and sid != rid_sid:
                    return None
                canonical = sid if sid is not None else rid_sid
                if canonical is None:
                    if rid is None or valid_slots is not None:
                        return None
                    if rid in seen_reqs:
                        return None
                    seen_reqs.add(rid)
                else:
                    if valid_slots is not None and canonical not in valid_slots:
                        return None
                    if canonical in seen_sids:
                        return None
                    seen_sids.add(canonical)
            out.append(item)
        elif is_failed and isinstance(item, str) and item and item == item.strip():
            if valid_slots is not None and item not in valid_slots:
                return None
            if item in seen_sids:
                return None
            seen_sids.add(item)
            out.append({"slot_id": item})
        else:
            return None
    return out


def _output_exts(request: dict[str, Any]) -> tuple[str, ...]:
    return _OUTPUT_EXTS.get(request.get("kind") or "video", _OUTPUT_EXTS["video"])


def _claimed_name(rec: dict[str, Any]) -> str:
    of = rec.get("output_file")
    return Path(of).name if isinstance(of, str) and of else ""


def _slot_accepts_shot_id(slot: dict[str, Any], rec_shot_id: Any, kind: str = "video") -> bool:
    """True when ``rec_shot_id`` matches ``slot['shot_id']`` (or is None), or — in a ``stills`` batch whose
    ``slot['shot_id']`` is ``KF_<stem>`` — matches the underlying shot stem ``<stem>`` (Muse VM agents frequently write
    ``shot_id: "SHOT_006_CH01"`` alongside ``slot_id: "KF_SHOT_006_CH01"``)."""
    want = slot.get("shot_id")
    if rec_shot_id in (None, want):
        return True
    if kind == "stills" and isinstance(want, str) and want.startswith("KF_") and len(want) > 3:
        return rec_shot_id == want[3:]
    return False


def _map_foreign_clips(ev: Evidence, request: dict[str, Any], foreign: list[tuple[str, Path]]) -> set[Path]:
    """Re-derive, from the files alone, which clips the VM named by index (``shot_01.mp4``) belong to which slot. This is
    the same rule the producer applied (``lane_producer.map_foreign_clips``) and it never trusts the lane_result: a clip
    maps to slot X ONLY when exactly one foreign-named per-slot receipt file names it (``output_file``) with this
    batch_id, slot_id X, X's request_id (and shot_id when given) and a sha256 equal to the clip's real one, every
    batch-receipt entry for that file or slot agrees, and X has no clip, no receipt file and no other claimant.
    Fills ``ev.clips`` / ``ev.slot_receipts`` / ``ev.mapped`` for the mapped slots and returns the consumed paths.
    Nothing is renamed or moved; anything unproven stays unknown evidence."""
    clips = [p for k, p in foreign if k == "clip"]
    rec_files = [p for k, p in foreign if k == "receipt"]
    if not clips or not rec_files:
        return set()
    by_slot = {s["slot_id"]: s for s in request["slots"]}
    batch_id = request["batch_id"]
    kind = str(request.get("kind") or "video")
    parsed: list[tuple[Path, dict[str, Any]]] = []
    for path in rec_files + [q for qs in ev.slot_receipts.values() for q in qs]:
        rec, _problem = _parse_receipt(path)
        if rec is not None:
            parsed.append((path, rec))
    valid_slots, req_to_slot = _slot_maps(request)
    batch_items: list[dict[str, Any]] = []
    for path in ev.batch_receipts:
        rec, _problem = _parse_receipt(path)
        if rec is None:
            return set()   # an unreadable batch receipt proves nothing: map nothing
        seen_failed: set[str] = set()
        for group in _BATCH_GROUPS:
            items = _normalize_batch_group(
                group, rec.get(group, []), valid_slots=valid_slots, req_to_slot=req_to_slot, seen_failed=seen_failed,
            )
            if items is None:
                return set()
            batch_items += items
    names_low = [p.name.lower() for p in clips + [q for qs in ev.clips.values() for q in qs]]
    found: dict[str, list[tuple[Path, Path]]] = {}   # slot_id -> [(clip, receipt file)]
    for clip in clips:
        clip_low = clip.name.lower()
        if names_low.count(clip_low) != 1:
            continue
        claimers = [(p, r) for p, r in parsed if _claimed_name(r).lower() == clip_low]
        if len(claimers) != 1 or claimers[0][0] not in rec_files or _claimed_name(claimers[0][1]) != clip.name:
            continue
        rpath, rec = claimers[0]
        sid = rec.get("slot_id")
        slot = by_slot.get(sid) if isinstance(sid, str) else None
        if slot is None or rec.get("batch_id") != batch_id or rec.get("request_id") != slot["request_id"] \
                or not _slot_accepts_shot_id(slot, rec.get("shot_id"), kind):
            continue
        want = rec.get("sha256")
        if not isinstance(want, str) or not _SHA.match(want):
            continue
        try:
            if sha256_file(clip) != want:
                continue
        except OSError:
            continue
        if any(i.get("slot_id") not in (None, sid) or i.get("request_id") not in (None, slot["request_id"])
               or not _slot_accepts_shot_id(slot, i.get("shot_id"), kind)
               or i.get("sha256") not in (None, want)
               for i in batch_items if _claimed_name(i).lower() == clip_low):
            continue
        found.setdefault(sid, []).append((clip, rpath))
    consumed: set[Path] = set()
    for sid, pairs in found.items():
        slot = by_slot[sid]
        if len(pairs) != 1 or ev.clips.get(sid) or ev.slot_receipts.get(sid):
            continue
        clip, rpath = pairs[0]
        if sum(1 for _p, r in parsed if r.get("slot_id") == sid or r.get("request_id") == slot["request_id"]) != 1:
            continue   # another per-slot receipt also claims this slot
        if any(i.get("slot_id") == sid or i.get("request_id") == slot["request_id"]
               for i in batch_items if _claimed_name(i) != clip.name):
            continue   # a batch entry for this slot names another file
        ev.clips[sid], ev.slot_receipts[sid], ev.mapped[sid] = [clip], [rpath], clip.name
        consumed |= {clip, rpath}
    return consumed


def discover(job_dir: Path, request: dict[str, Any]) -> Evidence:
    """The lane's files for this batch. Symlinks are never followed; nothing is read twice or modified."""
    batch_id = request["batch_id"]
    ev = Evidence(batch_dir=job_dir / "BATCHES_V2" / batch_id)
    slots = {s["slot_id"] for s in request["slots"]}
    exts = _output_exts(request)
    batch_names = _BATCH_RECEIPT_NAMES.get(request.get("kind") or "video", _BATCH_RECEIPT_NAMES["video"])
    foreign: list[tuple[str, Path]] = []   # (kind, path) of clips / receipts whose name is not a slot id, in walk order
    if ev.batch_dir.is_dir() and not ev.batch_dir.is_symlink():
        for path in sorted(ev.batch_dir.rglob("*")):
            if path.is_symlink():
                ev.problems.append(f"symlink ignored: {path.name}")
                continue
            if not path.is_file() or "integrity_failed" in path.relative_to(ev.batch_dir).parts[:-1]:
                continue
            name = path.name
            if name.lower().endswith(exts):
                if path.stem in slots:
                    ev.clips.setdefault(path.stem, []).append(path)
                else:
                    foreign.append(("clip", path))
            elif name in batch_names:
                ev.batch_receipts.append(path)
            elif name.lower().endswith("result.zip"):
                ev.result_zips.append(path)   # a delivered result: only the not-sent proofs read it
            elif name == _DISPATCH_RECEIPT_NAME and "dispatch" not in slots:
                continue   # send metadata, staged by ``stage``; never a slot or batch receipt
            elif name.endswith("_receipt.json"):
                slot = name[: -len("_receipt.json")]
                if slot in slots:
                    ev.slot_receipts.setdefault(slot, []).append(path)
                else:
                    foreign.append(("receipt", path))
    consumed = _map_foreign_clips(ev, request, foreign)
    for kind, path in foreign:
        if path not in consumed:
            ev.unknown.append(f"{kind} {path.name}")
    for where in (ev.batch_dir, job_dir):
        listing = where / "integrity_failed.json"
        if listing.is_file():
            try:
                clips = (_read_json(listing) or {}).get("clips")
                if not isinstance(clips, list) or not all(isinstance(c, str) for c in clips):
                    raise ValueError("clips")
                ev.failed_names |= {Path(c).stem for c in clips}
            except (OSError, ValueError, AttributeError):
                ev.failed_problem = f"{listing.name} is unreadable or invalid"
    qdir = ev.batch_dir / "integrity_failed"
    if qdir.is_dir():
        ev.failed_names |= {p.stem for p in qdir.iterdir() if p.is_file()}
    return ev


def _copy_verified(src: Path, dst: Path) -> str:
    """Copy ``src`` to ``dst`` and verify the copy's sha256 against the source's; returns it."""
    want = sha256_file(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    if sha256_file(dst) != want:
        raise OSError(f"{dst}: the copy does not match its source hash")
    return want


def stage(job_dir: Path, ev: Evidence, stage_roots: tuple[Path, Path]) -> dict[str, str]:
    """Step 1 of §7: copy the lane's evidence into both staging dirs (clips of the request's slots, every receipt,
    ``render_fingerprints.json``, ``integrity_failed.json``, ``lane_result.json``, the job-dir ledgers, ``verified_clips/``)
    and verify each copy. Returns ``{relative posix path: sha256}``. Raises OSError on any failure."""
    files: list[Path] = [p for ps in ev.clips.values() for p in ps] + [p for ps in ev.slot_receipts.values() for p in ps] \
        + ev.batch_receipts
    for name in ("lane_result.json", "render_fingerprints.json", "integrity_failed.json", "unconfirmed_submissions.json",
                 "unconfirmed_keyframes.json", "muse_halt.json", _DISPATCH_RECEIPT_NAME):
        for base in (job_dir, ev.batch_dir):
            if (base / name).is_file() and not (base / name).is_symlink() and (base / name) not in files:
                files.append(base / name)
    vc = job_dir / "verified_clips"
    if vc.is_dir() and not vc.is_symlink():
        files += [p for p in sorted(vc.rglob("*")) if p.is_file() and not p.is_symlink()]
    shas: dict[str, str] = {}
    for src in files:
        rel = src.relative_to(job_dir)
        digests = {_copy_verified(src, root / rel) for root in stage_roots}
        if len(digests) != 1:
            raise OSError(f"{rel}: the two staging copies differ")
        shas[rel.as_posix()] = digests.pop()
    return shas


def read_job_marks(job_dir: Path) -> tuple[dict[str, str], str]:
    """``({slot_id: ineligible_reason}, problem)`` from the job-dir ledger (``unconfirmed_submissions.json``): the mark
    that survives a lost ``lane_result.json``. An absent ledger has no marks; one that exists but cannot be read is a
    problem (the marks cannot be ruled out): only true absence is "no marks"; a directory, a symlink (even a dangling one)
    or any other non-regular entry at the path is unreadable."""
    path = job_dir / "unconfirmed_submissions.json"
    if not path.exists() and not path.is_symlink():
        return {}, ""
    if path.is_symlink() or not path.is_file():
        return {}, f"{path.name} is not a regular file"
    try:
        data = _read_json(path)
        entries = data["entries"]
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError("entries")
    except (OSError, ValueError, KeyError, TypeError):
        return {}, f"{path.name} is unreadable or invalid"
    return {e["slot_id"]: str(e[INELIGIBLE_KEY]) for e in entries
            if isinstance(e.get("slot_id"), str) and e.get(INELIGIBLE_KEY)}, ""


def _child_env() -> dict[str, str]:
    """Environment for a Muse child process: the Muse next to this package (a source checkout) and UTF-8 stdio, so
    Vietnamese text in a child's output never crashes it on a cp1252 Windows console."""
    env = dict(os.environ)
    src = Path(__file__).resolve().parents[2]
    if (src / "muse_studio").is_dir():   # a source checkout: the child must import the Muse next to this package
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(src), env.get("PYTHONPATH", "")) if p)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def run_design_check(muse_film: Path, slots: list[dict[str, Any]], *, timeout_s: float = DESIGN_CHECK_TIMEOUT_S
                     ) -> tuple[dict[str, str], str]:
    """The default :data:`DesignChecker`: ``muse_studio.core.design_check`` in a child process (this package never imports
    Muse in-process). ``({slot_id: mark}, "")``, or ``({}, problem)`` when the live design cannot be read or the check
    cannot run: a design that cannot be read proves nothing, so the caller fails closed."""
    env = _child_env()
    try:
        proc = subprocess.run([sys.executable, "-B", "-m", "muse_studio.core.design_check", str(muse_film)],
                              input=json.dumps(slots), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout_s, check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"design check did not run: {type(exc).__name__}"
    try:
        body = json.loads(proc.stdout.strip().splitlines()[-1])
        marks = body["marks"] if proc.returncode == 0 else None
    except (IndexError, ValueError, KeyError, TypeError):
        return {}, f"design check exit {proc.returncode} with unreadable output"
    if not isinstance(marks, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in marks.items()):
        err = body.get("error") if isinstance(body, dict) else None
        return {}, f"design unreadable: {str(err or 'invalid answer')[:150]}"
    return marks, ""


def read_broker_children(db: Path, lease_key: str, child_keys: list[str]) -> dict[str, Any]:
    """``{child_key: row | None}`` read-only from the broker database, or ``{"__error__": text}``. The row: phase,
    outcome, final, amount (the reservation). A broker database that is absent or of another schema is an error."""
    try:
        if not Path(db).is_file():
            return {"__error__": f"broker database {db} does not exist"}
        with closing(sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=30.0)) as conn:
            conn.row_factory = sqlite3.Row
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != BROKER_SCHEMA_VERSION:
                return {"__error__": "broker database has another schema version"}
            out: dict[str, Any] = {}
            for key in child_keys:
                row = conn.execute(
                    "SELECT c.phase, c.outcome, c.final, c.spent, r.amount FROM lease_children c "
                    "JOIN leases l ON l.lease_key = c.lease_key AND l.lease_token = c.lease_token "
                    "LEFT JOIN reservations r ON r.lease_token = c.lease_token AND r.child_key = c.child_key "
                    "WHERE c.lease_key = ? AND c.child_key = ?", (lease_key, key)).fetchall()
                out[key] = dict(row[0]) if len(row) == 1 else ({"__many__": True} if row else None)
                if len(row) == 1:
                    # ``before_enter`` is the only way to SUBMITTING and audits CHECK_GO in the same transaction; a closed
                    # child's phase is DONE whatever happened, so the audit row is the only trace of "passed the check".
                    # Any doubt (audit unreadable) counts as passed: the narrow ledger-absent rule then does not apply.
                    try:
                        out[key]["passed_check"] = conn.execute(
                            "SELECT 1 FROM child_audit WHERE lease_key = ? AND child_key = ? AND action = 'CHECK_GO' "
                            "LIMIT 1", (lease_key, key)).fetchone() is not None
                    except sqlite3.Error:
                        out[key]["passed_check"] = True
            return out
    except (sqlite3.Error, OSError) as exc:
        return {"__error__": f"{type(exc).__name__}: {exc}"[:200]}


def _identity_mismatches(att: dict[str, Any], slot: dict[str, Any], request: dict[str, Any]) -> list[str]:
    want = {"film_id": request["film_id"], "wave_id": request["wave_id"], "batch_id": request["batch_id"],
            "slot_id": slot["slot_id"], "child_key": slot["child_key"], "request_id": slot["request_id"],
            "shot_id": slot["shot_id"], "shot_version": slot["shot_version"], "take_index": slot["take_index"],
            "account_id": request["account_id"], "input_digest": slot["input_digest"]}
    return [k for k, v in want.items() if att.get(k) != v]


def _parse_receipt(path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        data = _read_json(path)
    except (OSError, ValueError):
        return None, "RECEIPT_MALFORMED"
    return (data, "") if isinstance(data, dict) else (None, "RECEIPT_MALFORMED")


def _receipt_problem(rec: dict[str, Any], slot: dict[str, Any], request: dict[str, Any],
                     batch_entries: list[dict[str, Any]] | None = None) -> str:
    kind = str(request.get("kind") or "video")
    for key, want in (("batch_id", request["batch_id"]), ("slot_id", slot["slot_id"]),
                      ("request_id", slot["request_id"])):
        if rec.get(key) != want:
            # D18: a slot receipt that carries NO batch_id is attributable when the batch receipt positively names this
            # batch for the slot (its top-level batch_id, or the entry's own). Another batch_id still mismatches, and
            # a batch receipt that says nothing about the batch proves nothing.
            if key == "batch_id" and rec.get(key) is None and any(
                    e.get("__batch_id") == want and e.get("slot_id") in (None, slot["slot_id"])
                    and e.get("request_id") == slot["request_id"] for e in (batch_entries or [])):
                continue
            # D29d: a slot receipt that carries NO slot_id (the in-chat agent left the key out) is attributable when the
            # file is this slot's own (found by name), its request_id and batch_id are exact (the other two iterations)
            # and it NAMES this slot's shot_id. A different slot_id value, or a missing / different shot_id, still
            # mismatches.
            if key == "slot_id" and rec.get(key) is None and rec.get("shot_id") is not None \
                    and _slot_accepts_shot_id(slot, rec["shot_id"], kind):
                continue
            return f"RECEIPT_IDENTITY_MISMATCH:{key}"
    if "shot_id" in rec and not _slot_accepts_shot_id(slot, rec["shot_id"], kind):
        return "RECEIPT_IDENTITY_MISMATCH:shot_id"
    return ""


IDENTITY_FROM_CONTENT = "content_hashes"
IDENTITY_FROM_SLOT_HANDOFF = "slot_handoff_hashes"


def _handoff_expected(data: bytes, slot: dict[str, Any]) -> tuple[str, str] | None:
    """``(prompt_sha256, first_frame_sha256)`` the dispatched handoff zip holds for this slot's request, recomputed from
    the zip's own prompt and first-frame bytes. None when the zip does not say exactly that."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            hits = []
            for name in archive.namelist():
                if name.startswith("shots/") and name.endswith("/request.json"):
                    doc = json.loads(archive.read(name).decode("utf-8"))
                    if doc.get("request_id") == slot["request_id"]:
                        hits.append((name[:-len("request.json")], doc))
            if len(hits) != 1:
                return None
            folder, doc = hits[0]
            if doc.get("slot_id") != slot["slot_id"] or doc.get("shot_id") != slot["shot_id"]:
                return None
            frame = doc["first_frame"]
            prompt = hashlib.sha256(archive.read(folder + "prompt.txt")).hexdigest()
            image = hashlib.sha256(archive.read(folder + str(frame["path"]))).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
        return None
    return (prompt, image) if (doc.get("prompt_sha256"), frame.get("sha256")) == (prompt, image) else None


def _content_identity(ctx: "Context", slot: dict[str, Any], rec: dict[str, Any],
                      batch_entries: list[dict[str, Any]], clips: list[Path]
                      ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """W8 (ship1 D51), behind lane_stability_v1: receipts with no ``request_id`` anywhere, attributed by content hashes.
    Intake proves it again from the staged receipts and clip and the dispatched handoff zip (the same rule as the
    producer's): the slot receipt and the one batch item name this batch and shot and succeeded; the batch receipt's
    ``input.handoff_sha256`` is that zip's; both carry the prompt and first frame sha256 the zip holds for this slot's
    request; the clip's sha256 is the batch item's. Returns the receipt and batch entries with the slot's identity filled
    in, or None (the normal checks then hold the slot). A ``request_id`` that is present is never overridden."""
    request, ev, sid = ctx.request, ctx.evidence, slot["slot_id"]
    batch_id = request["batch_id"]
    if (rec.get("request_id") is not None or (request.get("kind") or "video") != "video" or sid in ev.mapped
            or len(clips) != 1 or clips[0].name != f"{sid}.mp4" or len(ev.batch_receipts) != 1
            or len(batch_entries) > 1 or any(e["__group"] in _FAILED_GROUPS for e in batch_entries)
            or not lane_stability_on(Path(ctx.job["muse_film"]))):
        return None
    job_dir = Path(ctx.job["job_dir_path"])
    doc, problem = _parse_receipt(ctx.stage_afp / ev.batch_receipts[0].relative_to(job_dir))
    if doc is None or doc.get("batch_id") != batch_id or not isinstance(doc.get("shots"), list):
        return None
    rows = [r for r in doc["shots"] if isinstance(r, dict) and (r.get("slot_id") == sid or (
        r.get("slot_id") is None and Path(str(r.get("output_file") or "")).stem == sid))]
    if len(rows) != 1:
        return None
    row = rows[0]
    if rec.get("batch_id") != batch_id or row.get("batch_id") not in (None, batch_id):
        return None
    for item in (rec, row):
        if (item.get("request_id") is not None
                or item.get("shot_id") != slot["shot_id"] or item.get("slot_id") not in (None, sid)
                or item.get("status") is None or _status_class(item) != "ok"
                or (_claimed_name(item) and _claimed_name(item) != clips[0].name)):
            return None
    sent = doc.get("input")
    handoff = ev.batch_dir / f"{batch_id}_handoff.zip"
    if not isinstance(sent, dict) or (sent.get("handoff_zip") is not None
                                      and Path(str(sent["handoff_zip"])).name != handoff.name):
        return None
    try:
        if handoff.is_symlink():
            return None
        data = handoff.read_bytes()
    except OSError:
        return None
    if sent.get("handoff_sha256") != hashlib.sha256(data).hexdigest():
        return None
    expected = _handoff_expected(data, slot)
    if expected is None or any((i.get("prompt_sha256"), i.get("first_frame_sha256")) != expected for i in (rec, row)):
        return None
    have = ctx.stage_shas.get(clips[0].relative_to(job_dir).as_posix())
    verified = rec.get("verification")
    claimed = [rec.get("sha256"), verified.get("sha256") if isinstance(verified, dict) else None]
    if not have or row.get("sha256") != have or any(c not in (None, have) for c in claimed):
        return None
    filled = {"request_id": slot["request_id"], "slot_id": sid, "sha256": have}
    return {**rec, **filled}, [{**row, **filled, "__group": "shots", "__batch_id": batch_id}]


def _slot_handoff_identity(ctx: "Context", slot: dict[str, Any], rec: dict[str, Any],
                           batch_entries: list[dict[str, Any]], clips: list[Path]
                           ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """D52 (batch 5ad0cc6f52ac): the Muse VM agent omitted ``request_id`` in ``<slot_id>_receipt.json`` and
    ``batch_receipt.json`` while writing ``snapshot_id``, ``prompt_sha256``, ``first_frame_sha256``, and ``sha256``
    into ``<slot_id>_receipt.json`` and matching ``sha256`` in ``batch_receipt.json``."""
    request, ev, sid = ctx.request, ctx.evidence, slot["slot_id"]
    batch_id = request["batch_id"]
    snap = rec.get("snapshot_id")
    if (rec.get("request_id") is not None or not (isinstance(snap, str) and snap.strip())
            or not isinstance(rec.get("sha256"), str)
            or (request.get("kind") or "video") != "video" or sid in ev.mapped
            or len(clips) != 1 or clips[0].name != f"{sid}.mp4" or len(ev.batch_receipts) != 1
            or len(batch_entries) > 1 or any(e["__group"] in _FAILED_GROUPS for e in batch_entries)):
        return None
    job_dir = Path(ctx.job["job_dir_path"])
    doc, _ = _parse_receipt(ctx.stage_afp / ev.batch_receipts[0].relative_to(job_dir))
    if doc is None or doc.get("batch_id") != batch_id or not isinstance(doc.get("shots"), list):
        return None
    rows = [r for r in doc["shots"] if isinstance(r, dict) and (r.get("slot_id") == sid or (
        r.get("slot_id") is None and Path(str(r.get("output_file") or "")).stem == sid))]
    if len(rows) != 1:
        return None
    row = rows[0]
    if rec.get("batch_id") != batch_id or row.get("batch_id") not in (None, batch_id):
        return None
    for item in (rec, row):
        if (item.get("request_id") is not None
                or item.get("shot_id") != slot["shot_id"] or item.get("slot_id") not in (None, sid)
                or item.get("status") is None or _status_class(item) != "ok"
                or (_claimed_name(item) and _claimed_name(item) != clips[0].name)):
            return None
    handoff = ev.batch_dir / f"{batch_id}_handoff.zip"
    try:
        if handoff.is_symlink():
            return None
        data = handoff.read_bytes()
    except OSError:
        return None
    expected = _handoff_expected(data, slot)
    if expected is None or (rec.get("prompt_sha256"), rec.get("first_frame_sha256")) != expected:
        return None
    if row.get("prompt_sha256") not in (None, expected[0]) or row.get("first_frame_sha256") not in (None, expected[1]):
        return None
    have = ctx.stage_shas.get(clips[0].relative_to(job_dir).as_posix())
    verified = rec.get("verification")
    claimed = [rec.get("sha256"), verified.get("sha256") if isinstance(verified, dict) else None]
    if not have or row.get("sha256") != have or rec.get("sha256") != have or any(c not in (None, have) for c in claimed):
        return None
    filled = {"request_id": slot["request_id"], "slot_id": sid, "sha256": have}
    return {**rec, **filled}, [{**row, **filled, "__group": "shots", "__batch_id": batch_id}]


def _status_class(rec: dict[str, Any]) -> str:
    status = rec.get("status")
    if status is None:
        return "ok"
    if isinstance(status, str) and status.lower() in OK_STATUSES:
        return "ok"
    if isinstance(status, str) and status.lower() in FAILED_STATUSES:
        return "failed"
    return "unknown"


def _batch_entries(
    ev: Evidence,
    slot: dict[str, Any],
    *,
    valid_slots: set[str] | None = None,
    req_to_slot: dict[str, str] | None = None,
    job_dir: Path | None = None,
    stage_afp: Path | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """The ``batch_receipt.json`` entries that name this slot (by slot_id or request_id). ``(entries, problem)``.

    When ``stage_afp`` and ``job_dir`` are provided, reads the verified staged copies rather than the live job dir so
    decisions cannot drift from the staged bytes (TOCTOU).
    """
    out: list[dict[str, Any]] = []
    for path in ev.batch_receipts:
        read_path = (stage_afp / path.relative_to(job_dir)) if (stage_afp is not None and job_dir is not None) else path
        rec, problem = _parse_receipt(read_path)
        if rec is None:
            return [], "BATCH_RECEIPT_MALFORMED"
        if rec.get("batch_id") not in (None, ev.batch_dir.name):
            return [], "BATCH_RECEIPT_MALFORMED"   # a batch receipt of another batch proves nothing for this one
        seen_failed: set[str] = set()
        for group in _BATCH_GROUPS:
            items = _normalize_batch_group(
                group, rec.get(group, []), valid_slots=valid_slots, req_to_slot=req_to_slot, seen_failed=seen_failed,
            )
            if items is None:
                return [], "BATCH_RECEIPT_MALFORMED"
            mapped_name = (getattr(ev, "mapped", None) or {}).get(slot["slot_id"], "")
            mapped_low = mapped_name.lower() if mapped_name else ""
            mine = [i for i in items
                    if i.get("slot_id") == slot["slot_id"] or i.get("request_id") == slot["request_id"]
                    or (mapped_low and _claimed_name(i).lower() == mapped_low)]
            if any(i.get("batch_id") not in (None, ev.batch_dir.name) for i in mine):
                return [], "BATCH_RECEIPT_MALFORMED"   # an entry of another batch contradicts this one
            out += [{**i, "__group": group, "__batch_id": i.get("batch_id") or rec.get("batch_id")} for i in mine]
    return out, ""


def _malformed_batch_receipt_reconcile_problem(
    afp_root: Path,
    job_dir: Path,
    job_dir_name: str,
    request: dict[str, Any],
    ev: Evidence,
    *,
    stage_afp: Path | None = None,
    stage_shas: dict[str, str] | None = None,
) -> str:
    """D29f: when re-opening a ``BATCH_RECEIPT_MALFORMED`` hold via ``--reconcile-request-held``, prove the exact
    archived batch receipt set from the original hold matches the staged copies (same relative paths and SHA-256) and
    now parses cleanly against the frozen request's slot set. Missing, replaced, or newly added receipts fail closed."""
    batch_id = str(request["batch_id"])
    valid_slots, req_to_slot = _slot_maps(request)
    batch_names = _BATCH_RECEIPT_NAMES.get(request.get("kind") or "video", _BATCH_RECEIPT_NAMES["video"])
    arch_root = afp_root / "takes" / "jobs" / job_dir_name / "intake"
    arch_batch = arch_root / "BATCHES_V2" / batch_id
    if not arch_batch.is_dir() or arch_batch.is_symlink():
        return "archived batch receipt dir is missing"
    arch_map: dict[str, Path] = {}
    for path in sorted(arch_batch.rglob("*")):
        if path.is_symlink():
            return f"archived receipt symlink ignored: {path.name}"
        if not path.is_file() or "integrity_failed" in path.relative_to(arch_batch).parts[:-1]:
            continue
        if path.name in batch_names:
            arch_map[path.relative_to(arch_root).as_posix()] = path
    if not arch_map:
        return "no archived batch receipt exists from the original hold"
    if not ev.batch_receipts:
        return "live batch receipt is missing (cannot clear BATCH_RECEIPT_MALFORMED without it)"
    live_map = {p.relative_to(job_dir).as_posix(): p for p in ev.batch_receipts}
    if set(live_map) != set(arch_map):
        return "live batch receipt set differs from archived batch receipt set"
    for rel, arch_p in sorted(arch_map.items()):
        check_p = (stage_afp / rel) if stage_afp is not None else live_map[rel]
        if check_p.is_symlink() or not check_p.is_file():
            return f"staged batch receipt is missing: {rel}"
        try:
            check_sha = sha256_file(check_p)
            arch_sha = sha256_file(arch_p)
        except OSError as exc:
            return f"batch receipt unreadable ({type(exc).__name__}): {rel}"
        if stage_shas is not None and stage_shas.get(rel) != check_sha:
            return f"staged batch receipt hash mismatch: {rel}"
        if check_sha != arch_sha:
            return f"batch receipt bytes changed since original hold: {rel}"
        rec, problem = _parse_receipt(check_p)
        if rec is None or rec.get("batch_id") not in (None, batch_id):
            return f"archived batch receipt still malformed ({problem or 'batch_id'}): {rel}"
        seen_failed: set[str] = set()
        for group in _BATCH_GROUPS:
            if _normalize_batch_group(
                group, rec.get(group, []), valid_slots=valid_slots, req_to_slot=req_to_slot, seen_failed=seen_failed,
            ) is None:
                return f"archived batch receipt group {group!r} still malformed: {rel}"
    return ""


# ---- the decision -------------------------------------------------------------------------------------------------
@dataclass
class Context:
    request: dict[str, Any]
    job: dict[str, Any]
    lane: dict[str, Any] | None
    lane_problem: str
    lane_children: dict[str, Any]
    evidence: Evidence
    stage_afp: Path
    stage_shas: dict[str, str]
    ledger: dict[str, Any] | None
    ledger_problem: str
    broker: dict[str, Any]
    broker_db: Path
    settle_not_sent: bool = True
    ledger_absent: bool = False   # the film ledger FILE does not exist (LedgerAbsent); unreadable/invalid stays False
    job_marks: dict[str, str] = field(default_factory=dict)   # slot_id -> ineligible_reason from the job-dir ledger
    job_marks_problem: str = ""                                # the job-dir ledger exists but cannot be read
    design_marks: dict[str, str] = field(default_factory=dict)  # slot_id -> DESIGN_CHANGED / SHOT_REMOVED (live design)
    design_problem: str = ""                                    # the live design could not be read (fail closed)
    reconcile_prepared: bool = False   # backlog R1: register exact RESULTs whose broker child never left PREPARING (D2)
    reconcile_late: bool = False       # L47: register a late RESULT fetched after the lane gave up (SUBMITTED_NO_RESULT)
    reconcile_request_held: bool = False   # D29: register exact RESULTs of a job held REQUEST_MODIFIED_OR_MISSING by the old D26 bug
    reconcile_no_result: bool = False      # D29c: abandon a send that never returned a result (audited, after the age gate)
    no_result_evidence: dict[str, Any] = field(default_factory=dict)   # D29c: the record + age every child cites
    reconcile_stale: bool = False          # WP S: the operator's stale close (sets reconcile_no_result too: same custody)
    stale_operator: str = ""               # WP S: who closes; goes into the audit file and the broker audit rows
    no_result_now: float | None = None     # D29c: the clock the age gate used (a test hook; None = the real clock)
    held_reasons: dict[str, str] = field(default_factory=dict)   # D29/D29d: slot_id -> the reason the child was held for
    reconcile_not_delivered: bool = False   # W1: the explicit close of a batch proven not delivered (re-opens a held job)
    closed_not_delivered: bool = False      # W1: the decisions rest on a not-delivered proof (re-proved under the locks)
    declare_lost: str = ""                  # W2: the operator's reason; set = close the job's children as lost
    supersede_design: bool = False          # W3: an exact RESULT of a re-designed shot closes INELIGIBLE_SPENT
    reconcile_superseded: bool = False      # W3: the command re-opens a job held only for SUPERSEDED_HELD_REASON
    vm_receipt_only: bool = False           # W1: the command takes evidence (a) only (what the autopilot may do)

    @property
    def reconciling(self) -> bool:     # any audited reconcile: all-or-nothing, nothing written unless every child is exact
        return (self.reconcile_prepared or self.reconcile_late or self.reconcile_request_held or self.reconcile_no_result
                or self.reconcile_not_delivered or bool(self.declare_lost) or self.reconcile_superseded)

    @property
    def abandon_mark(self) -> str:   # the child-evidence key of an abandon; ``_post_commit`` picks the audit action by it
        return "reconcile_stale" if self.reconcile_stale else "reconcile_no_result"

    @property
    def submitted_reconcile(self) -> bool:   # the two reconciles of a batch the lane really sent (broker child SUBMITTING)
        return self.reconcile_late or self.reconcile_request_held


class ReconcileRefused(Exception):
    """A reconcile run that is not all-or-nothing clean: raised before anything is written (the job stays held)."""


def _never_acquired_why(job: dict[str, Any], request: dict[str, Any], broker_db: Path, job_dir: Path,
                        muse_film: Path) -> str:
    """Why a QUEUED / ADMITTED / BROKER_CHILD_MISSING job is NOT provably "never started" (``""`` = proven; fail closed).
    No lane can run without a lease token, so: the broker database is readable and has NO child row (and no live lease)
    for this job, the job dir holds nothing but the frozen batch_request.json, the batch dir holds no file,
    no slot has a dispatch receipt or unresolved job-dir ledger entry, and the film ledger (absent, or readable) holds no
    attempt of this batch. The caller has already checked that there is no lane_result.json."""
    try:
        if not Path(broker_db).is_file():
            return f"broker database {broker_db} does not exist"
        with closing(sqlite3.connect(f"file:{Path(broker_db).as_posix()}?mode=ro", uri=True, timeout=30.0)) as conn:
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != BROKER_SCHEMA_VERSION:
                return "broker database has another schema version"
            keys = [str(s["child_key"]) for s in request["slots"]]
            marks = ",".join("?" for _ in keys) or "''"
            rows = conn.execute(f"SELECT final, outcome, note FROM lease_children WHERE lease_key = ? OR child_key IN "
                                f"({marks})", (job["lease_key"], *keys)).fetchall()
            # a replay of this very settlement (the broker committed, the job write did not) is not another history
            if any(not (r[0] and r[1] == "NOT_SENT" and str(r[2]).startswith("SETTLED_NEVER_STARTED")) for r in rows):
                return "the broker has a child row for this job (not 'never started'): use the normal intake"
            lease = conn.execute("SELECT state FROM leases WHERE lease_key = ?", (job["lease_key"],)).fetchone()
            if lease is not None and lease[0] != "RELEASED":
                return f"the broker has a {lease[0]} lease for this job (not 'never acquired'): use the normal intake"
    except (sqlite3.Error, OSError) as exc:
        return f"broker database unreadable: {type(exc).__name__}"
    try:   # the lane writes lane_result.json, BATCHES_V2/, logs and ledgers here: only the frozen request may exist
        extra = [p.name for p in job_dir.iterdir() if p.name != "batch_request.json"] if job_dir.exists() else []
    except OSError as exc:
        return f"job dir unreadable: {type(exc).__name__}"
    if extra:
        return "the job dir holds more than batch_request.json: " + ", ".join(sorted(extra)[:4])
    batch_dir = job_dir / "BATCHES_V2" / request["batch_id"]
    if batch_dir.is_symlink() or (batch_dir.exists() and (not batch_dir.is_dir() or any(batch_dir.rglob("*")))):
        return "the batch dir is not empty"
    for slot in request["slots"]:
        trace = _send_traces(job_dir, batch_dir, request, slot)
        if trace:
            return f"{slot['slot_id']}: {trace}"
    try:
        ledger = read_ledger(muse_film)
    except LedgerAbsent:
        return ""
    except LedgerError as exc:
        return f"film ledger unreadable: {str(exc)[:120]}"
    for slot in request["slots"]:
        if attempts_of_batch(ledger, request["batch_id"], slot["slot_id"]):
            return f"{slot['slot_id']}: the film ledger holds an attempt"
    return ""


def _held_broker_child_missing(store: JobStore, job: dict[str, Any]) -> bool:
    """An AMBIGUOUS job whose children are ALL held for BROKER_CHILD_MISSING (the intake found no broker row)."""
    if job["state"] != "AMBIGUOUS":
        return False
    kids = store.children(job["job_key"])
    return bool(kids) and all(k["state"] == "AMBIGUOUS" and k["reason"] == "BROKER_CHILD_MISSING" and not k["take_id"]
                              for k in kids)


def _never_started_fenced(store: JobStore, job: dict[str, Any], broker_db: Path) -> bool:
    """True when the broker holds exactly the fence ``settle_never_started`` writes for this job: the lease RELEASED and
    one final NOT_SENT row per child, each noted ``SETTLED_NEVER_STARTED``, and nothing else under the lease. That commit
    precedes the job store's close, so after a crash between the two (or a lost job write) this is the proof the job
    never started: the next intake, normal or reconcile, closes it NOT_SENT instead of holding it AMBIGUOUS."""
    kids = store.children(job["job_key"])
    if not kids:
        return False
    keys = {str(k["child_key"]) for k in kids}
    from film_pipeline.production import leases as L
    film_key = L.film_scope(job["film_id"], Path(job["film_root"]))   # the fence of ANOTHER film is not this job's proof
    try:
        if not Path(broker_db).is_file():
            return False
        with closing(sqlite3.connect(f"file:{Path(broker_db).as_posix()}?mode=ro", uri=True, timeout=30.0)) as conn:
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != BROKER_SCHEMA_VERSION:
                return False
            lease = conn.execute("SELECT state, note, film_key FROM leases WHERE lease_key = ?",
                                 (job["lease_key"],)).fetchone()
            if lease is None or lease[0] != "RELEASED" or not str(lease[1] or "").startswith("NEVER_STARTED")                     or (lease[2] or "") != film_key:
                return False
            rows = conn.execute("SELECT child_key, final, outcome, note, film_key FROM lease_children WHERE lease_key = ?",
                                (job["lease_key"],)).fetchall()
    except (sqlite3.Error, OSError):
        return False
    return len(rows) == len(keys) and {str(r[0]) for r in rows} == keys and all(
        r[1] and r[2] == "NOT_SENT" and str(r[3] or "").startswith("SETTLED_NEVER_STARTED")
        and (r[4] or "") == film_key for r in rows)


def _settle_never_started(store: JobStore, job: dict[str, Any], broker_db: Path) -> dict[str, Any] | None:
    """``--reconcile-prepared`` on a job that provably never started (QUEUED with an empty dir, ADMITTED with only its
    frozen batch_request.json, or an AMBIGUOUS BROKER_CHILD_MISSING one): settle every child NOT_SENT (no lease, no spend,
    no file, so the shot version is free again). ``None`` = not proven and the job is an ADMITTED one with a lane
    footprint (the caller carries on with the normal reconcile); a dict = the result (settled, or the refusal)."""
    held = job["state"] == "AMBIGUOUS"
    kids = store.children(job["job_key"])
    job_dir = Path(job["job_dir_path"])
    request = {"batch_id": job["job_dir"], "slots": [
        {"slot_id": k["slot_id"], "child_key": k["child_key"], "shot_id": k["shot_id"], "shot_version": k["shot_version"],
         "take_index": k["take_index"], "request_id": k["request_id"], "input_digest": k["input_digest"]} for k in kids]}
    why = "" if kids else "the job has no children"
    why = why or _never_acquired_why(job, request, broker_db, job_dir, Path(job["muse_film"]))
    if why:
        if held or job["state"] == "QUEUED":
            return {"ok": False, "code": "RECONCILE_REFUSED", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": ("not provably never started: " + why)[:400]}
        return None
    note = (f"{job['state']} job: the broker has no child row or live lease, the job dir holds only its frozen request "
            f"and no ledger attempt exists: the lane never ran and nothing was sent")
    # the fence where the send path looks: one broker transaction (RELEASED lease + final NOT_SENT row per child), BEFORE
    # the job store closes: a later acquire / check of these children is refused, nothing is sendable under them
    fence = broker_api.settle_never_started(
        job["lease_key"], [{"child_key": s["child_key"], "take_id": "", "shot_key": f"{s['shot_id']}:v{s['shot_version']}"}
                           for s in request["slots"]], f"lane intake {job['job_dir']}: {note}"[:280],
        film_id=job["film_id"], film_root=job["film_root"], db=broker_db)
    if not fence.get("ok"):
        return {"ok": False, "code": "RECONCILE_REFUSED", "job_key": job["job_key"], "state": job["state"],
                "changed": False, "reason": f"the broker refused to fence the never-started job: {fence.get('code')}: "
                                            f"{str(fence.get('reason', ''))[:200]}"[:400]}
    decisions = [Decision(slot=s, state="NOT_SENT", reason=ADMITTED_NEVER_ACQUIRED, fenced=True,
                          evidence={"broker": "no child row, no live lease; fenced NOT_SENT in the broker",
                                    "job_dir": "only batch_request.json", "was": job["state"]}) for s in request["slots"]]
    _write_decisions(store, job, decisions, [(ADMITTED_NEVER_ACQUIRED, note)], None, job["lane_exit_code"],
                     reopen=held, reopen_reason="BROKER_CHILD_MISSING")
    fresh = store.find_job(job["job_key"]) or job
    if fresh["state"] != "NOT_SENT":   # decided concurrently (or the write guard refused); the broker fence stands
        return {"ok": False, "code": "RECONCILE_REFUSED", "job_key": job["job_key"], "state": fresh["state"],
                "changed": fence.get("changed", True), "reason": "the job changed while it was being reconciled (the "
                "broker fence is committed: re-run the reconcile)"}
    project_events_safely(store, Path(job["film_root"]), job["film_id"])
    return _result(fresh, store, changed=True, post={}, alarms=[{"code": ADMITTED_NEVER_ACQUIRED, "detail": note}])


def _after_settle(reason: str, settled: list[str]) -> str:
    """A failure after the broker settles committed: the job store is unchanged but the broker is not, say so."""
    if not settled:
        return reason
    return (f"{reason}; ALREADY settled NOT_SENT in the broker: {', '.join(settled)} (the job is unchanged; re-run the "
            f"reconcile)")


def _demote(d: Decision, reason: str, **evidence: Any) -> None:
    """Turn a tentative NOT_SENT decision back into a held AMBIGUOUS one (its broker settle was not made)."""
    d.state, d.reason, d.fenced = "AMBIGUOUS", reason, False
    d.ledger_status = d.ledger_reason = ""
    d.pending_settle = ""
    d.evidence.update(evidence)


def _settle_pending(decisions: list[Decision], lease_key: str, broker_db: Path) -> tuple[list[str], list[str]]:
    """Non-reconcile intake: the broker settle-not-sent of the children the lane proved unsent runs only when the WHOLE
    batch is decided and none of its children is held AMBIGUOUS (a sibling that may have been sent means the batch is
    not proven as a whole: settle nothing, hold those children for the audited reconcile). A refused settle holds that
    child only. Returns ``(settled, demoted)``: the slot ids the broker closed NOT_SENT, and the children it demoted
    (``slot:reason``)."""
    pending = [d for d in decisions if d.pending_settle]
    if not pending:
        return [], []
    if any(d.state == "AMBIGUOUS" for d in decisions):
        for d in pending:
            _demote(d, str(d.evidence.get("demote_reason") or "LANE_NOT_SENT_NOT_SETTLED"),
                    batch="a sibling child is unresolved: nothing is settled before the whole batch is proven")
        return [], [f"{d.slot['slot_id']}:{d.reason}" for d in pending]
    demoted: list[str] = []
    settled: list[str] = []
    for n, d in enumerate(pending):
        out = broker_api.settle_not_sent(d.slot["child_key"], d.pending_settle, lease_key=lease_key, db=broker_db)
        if out.get("ok"):
            d.pending_settle = ""
            settled.append(d.slot["slot_id"])
            continue
        # the batch is no longer proven as a whole: this child AND every one not yet settled is held for the reconcile
        # (children already settled stay NOT_SENT: the broker closed them, that is final)
        _demote(d, "SETTLE_NOT_SENT_REFUSED", code=out.get("code"))
        demoted.append(f"{d.slot['slot_id']}:{d.reason}")
        for rest in pending[n + 1:]:
            _demote(rest, str(rest.evidence.get("demote_reason") or "LANE_NOT_SENT_NOT_SETTLED"),
                    batch=f"a sibling's settle was refused ({out.get('code')}): nothing more is settled")
            demoted.append(f"{rest.slot['slot_id']}:{rest.reason}")
        break
    return settled, demoted


def _reconcile_held(ctx: "Context", decisions: list[Decision]) -> list[str]:
    """The children that stop a reconcile (empty = go ahead). A reconcile is all-or-nothing in one of two shapes: every
    child an exact RESULT (REGISTERED), or - ``--reconcile-prepared`` only - every child proven NOT_SENT (the broker already
    closed it NOT_SENT, or the lane proved it unsent before the Enter). A mix of the two, or any other state, holds.
    ``--reconcile-late-result`` (D27) and ``--reconcile-request-held`` (D29) also accept a FAILED_TERMINAL child proven by
    its own failed receipt, with either no clip or a hash-proven rejected clip. The same two reconciles (D29b) also
    accept an INELIGIBLE_SPENT child: an exact RESULT (full evidence,
    like a REGISTERED one) whose shot was re-designed or removed after the send; it is settled as spent, never registered,
    so it must not keep its REGISTERED siblings held."""
    if ctx.reconcile_prepared and decisions and all(d.state == "NOT_SENT" for d in decisions):
        return []

    if ctx.reconcile_superseded:   # W3: every child an exact RESULT of the old design, nothing else
        return [f"{d.slot['slot_id']}:{d.reason}" + (f" ({str(d.evidence['why'])[:120]})" if d.evidence.get("why") else "")
                for d in decisions if not (d.state == "INELIGIBLE_SPENT" and _superseded(d))]
    if ctx.declare_lost:   # W2: every child closed as lost, nothing else
        return [f"{d.slot['slot_id']}:{d.reason}" + (f" ({str(d.evidence['why'])[:120]})" if d.evidence.get("why") else "")
                for d in decisions
                if not (d.state == "FAILED_TERMINAL" and d.reason == DECLARED_LOST and d.evidence.get(DECLARED_LOST_MARK))]
    if ctx.reconcile_not_delivered:   # W1: every child closed NOT_SENT on a not-delivered proof, nothing else
        return [f"{d.slot['slot_id']}:{d.reason}" + (f" ({str(d.evidence['why'])[:120]})" if d.evidence.get("why") else "")
                for d in decisions if not (d.state == "NOT_SENT" and d.evidence.get(NOT_DELIVERED_MARK))]
    if ctx.reconcile_no_result:   # D29c: every child must be abandoned on the same record, nothing else
        return [f"{d.slot['slot_id']}:{d.reason}" + (f" ({str(d.evidence['why'])[:120]})" if d.evidence.get("why") else "")
                for d in decisions
                if not (d.state == "FAILED_TERMINAL" and d.reason == NO_RESULT_ABANDONED
                        and bool(d.evidence.get(ctx.abandon_mark)))]

    def fine(d: Decision) -> bool:
        return d.state == "REGISTERED" or (ctx.submitted_reconcile and (
            (d.state == "FAILED_TERMINAL" and bool(d.evidence.get("reconcile_late_failed")
                                                   or d.evidence.get("reconcile_request_held_failed")))
            or (d.state == "INELIGIBLE_SPENT" and bool(d.evidence.get("reconcile_ineligible_spent")))))
    return [f"{d.slot['slot_id']}:{d.reason}" + (f" ({str(d.evidence['why'])[:120]})" if d.evidence.get("why") else "")
            for d in decisions if not fine(d)]


def _lane_refused_before_ledger(ctx: Context, lane_entry: dict[str, Any] | None, custody: Any, has_files: bool,
                                bro: dict[str, Any]) -> str:
    """The refusal code when the film ledger is ABSENT because the lane refused the whole request before it ever wrote
    it, else ``""`` (every other case stays AMBIGUOUS). ALL of these must hold (fail closed):
      1. the ledger file does not exist (``ctx.ledger_absent``: structural, not unreadable or invalid);
      2. the lane result exists with top-level status REFUSED, this child's custody is NOT_SENT_PROVEN and its reason
         (and the result's own reason prefix) is a code of ``LANE_REFUSED_PRE_LEDGER_CODES``;
      3. the broker child is final NOT_SENT and never passed the pre-Enter check (no CHECK_GO audit row);
      4. no clip, receipt or batch entry exists for the slot.
    The caller has already checked that the broker child is final NOT_SENT and that identity matches."""
    if not ctx.ledger_absent or ctx.ledger is not None:
        return ""
    lane = ctx.lane
    if not isinstance(lane, dict) or lane.get("status") != "REFUSED" or lane_entry is None \
            or custody != "NOT_SENT_PROVEN":
        return ""
    code = lane_entry.get("reason")
    if not isinstance(code, str) or code not in LANE_REFUSED_PRE_LEDGER_CODES \
            or not str(lane.get("reason", "")).startswith(code + ":"):
        return ""
    if not (bro.get("final") and bro.get("outcome") == "NOT_SENT") or bro.get("passed_check") is not False:
        return ""
    if has_files:
        return ""
    return code


LANE_NOT_SENT_SETTLED = "LANE_NOT_SENT_PROVEN_SETTLED"   # child reason: PREPARING + lane NOT_SENT_PROVEN + no send evidence
# Whole-batch refusals the lane makes BEFORE the film ledger gets a PENDING_SEND (``record_before_enter``) and before any
# job-dir ledger entry, so a missing attempt (or, on a fresh film, a missing ledger file) is expected, not suspicious.
# ``lane reason -> lane status``. ACCOUNT_NOT_ACTIVE: ``parallel_pool_engine`` refuses when Muse's own account registry
# does not hold the leased account ACTIVE. Add a code only after reviewing where its emitter returns; any other refusal
# without an attempt stays held.
LANE_REFUSED_PRE_RECORD = {"ACCOUNT_NOT_ACTIVE": "BLOCKED_NO_ACCOUNTS"}
REFUSAL_PROOF = "pre_record_refusal"   # ``Decision.evidence`` mark of a NOT_SENT proven by that pre-record refusal
ADMITTED_NEVER_ACQUIRED = "ADMITTED_NEVER_ACQUIRED"        # child reason: the job was admitted but no lease was ever taken


def _job_ledger_entries(job_dir: Path) -> tuple[list[dict[str, Any]], str]:
    """``(entries, problem)`` of the job-dir send ledger (``unconfirmed_submissions.json``); an absent ledger has no
    entries, one that cannot be read (or is not a regular file) is a problem (fail closed)."""
    path = job_dir / "unconfirmed_submissions.json"
    if not path.exists() and not path.is_symlink():
        return [], ""
    if path.is_symlink() or not path.is_file():
        return [], f"{path.name} is not a regular file"
    try:
        entries = _read_json(path)["entries"]
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError("entries")
    except (OSError, ValueError, KeyError, TypeError):
        return [], f"{path.name} is unreadable or invalid"
    return entries, ""


def _delivery_evidence(ev: Evidence) -> str:
    """What in the batch dir shows the batch was delivered or tried (``""`` = nothing): a batch receipt, a result zip, a
    foreign / unknown file, or integrity-failed media (listed or quarantined). Clips and slot receipts are the caller's
    ``has_files``. A NOT_SENT proof never stands next to any of it."""
    if ev.batch_receipts:
        return "a batch receipt"
    if ev.result_zips:
        return f"a result zip ({ev.result_zips[0].name})"
    if ev.unknown:
        return f"an unknown file ({ev.unknown[0]})"
    if ev.failed_names or ev.failed_problem:
        return "integrity-failed media or its listing"
    return ""


def _send_traces(job_dir: Path, batch_dir: Path, request: dict[str, Any], slot: dict[str, Any]) -> str:
    """A trace of a possible send for this slot beyond the clips / receipts the evidence already counts (``""`` = none):
    a dispatch receipt (the Muse client writes it once it has a submission to name), or a job-dir ledger entry for this
    slot that is not RESOLVED / NOT_SENT (PENDING_SEND or UNCONFIRMED means the engine got as far as a send)."""
    for base in (batch_dir, job_dir):
        if os.path.lexists(base / _DISPATCH_RECEIPT_NAME):
            return f"{_DISPATCH_RECEIPT_NAME} exists"
    entries, problem = _job_ledger_entries(job_dir)
    if problem:
        return problem
    for e in entries:
        if e.get("batch_id") not in (None, request["batch_id"]) or e.get("slot_id") not in (None, slot["slot_id"]):
            continue
        if not (e.get("status") == "RESOLVED" and e.get("reason") == "NOT_SENT"):
            return f"job-dir ledger entry is {e.get('status')}/{str(e.get('reason', ''))[:40]}, not RESOLVED/NOT_SENT"
    return ""


_PRE_SEND_TIMING_STAGES = frozenset({
    "producer.preflight_pack", "producer.account_check", "producer.record_attempt",
    "producer.handoff_pack", "producer.login_check", "producer.browser_start", "producer.session_check",
})


def _crashed_before_send_why(job_dir: Path, request: dict[str, Any], ev: "Evidence", sidecars: list[Path],
                             *, allow_job_ledger: bool = True) -> str:
    """Why an interrupted PREPARING job WITHOUT ``lane_result.json`` is NOT proven crashed pre-send (``""`` = proven).
    Fail closed: no clips/receipts/media/unknowns, no dispatch receipt, non-simulated ``render_fingerprints.json``,
    ``timings.jsonl`` with only pre-upload/pre-send producer stages, and job-dir ledger only PENDING_SEND +
    ``result_eligible=false``."""
    batch_id = str(request["batch_id"])
    if ev.clips or ev.slot_receipts or ev.batch_receipts or ev.result_zips or ev.unknown or ev.problems \
            or ev.failed_names or ev.failed_problem or _media_problem(ev.batch_dir, []):
        return "batch has delivery or problem files"
    for base in (ev.batch_dir, job_dir):
        if os.path.lexists(base / _DISPATCH_RECEIPT_NAME):
            return f"{_DISPATCH_RECEIPT_NAME} exists"
    found_real_sidecar = False
    for path in sidecars:
        if not path.exists():
            continue
        if path.is_symlink() or not path.is_file():
            return f"{path.name} is not a regular file"
        try:
            side = _read_json(path)
        except (OSError, ValueError):
            return f"{path.name} exists but cannot be read"
        if not isinstance(side, dict) or side.get("simulate") is True:
            return f"{path.name} marks simulated"
        if side.get("batch_id") in (None, batch_id) and side.get("simulate") is False:
            found_real_sidecar = True
    if not found_real_sidecar:
        return "no real render_fingerprints.json sidecar"
    timings = job_dir / "timings.jsonl"
    if timings.is_symlink() or not timings.is_file():
        return "timings.jsonl missing or invalid"
    try:
        rows = [json.loads(ln) for ln in timings.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except (OSError, ValueError):
        return "timings.jsonl unreadable"
    if not rows:
        return "timings.jsonl is empty"
    for r in rows:
        if not isinstance(r, dict) or r.get("job_dir") not in (None, batch_id) \
                or r.get("stage") not in _PRE_SEND_TIMING_STAGES:
            return f"timings.jsonl includes stage {r.get('stage') if isinstance(r, dict) else '?'}"
    entries, problem = _job_ledger_entries(job_dir)
    if problem:
        return problem
    if not allow_job_ledger and entries:
        return "job-dir ledger has entries"
    for e in entries:
        if e.get("batch_id") not in (None, batch_id):
            continue
        if e.get("status") != "PENDING_SEND" or e.get("result_eligible") is not False or e.get("ineligible_reason"):
            return f"job-dir ledger entry {e.get('slot_id')}: {e.get('status')}/{e.get('result_eligible')}"
    return ""


def _gate_shows_no_send(lane: dict[str, Any]) -> bool:
    """The lane's own broker gate report, if any, says the pre-Enter check was not passed and no Enter was issued."""
    gate = lane.get("broker")
    return gate is None or (isinstance(gate, dict) and gate.get("enter_issued") is False
                            and gate.get("check_ok") is False)


def _refused_before_record(ctx: "Context") -> bool:
    """True when the lane result says the WHOLE batch was refused by a ``LANE_REFUSED_PRE_RECORD`` code: top-level status
    and reason, a real run with no halt, no send counted and a clean gate report, and exactly the request's slots, each
    NOT_SENT_PROVEN with that code (no extra, missing, unnamed or duplicate child). It only waives the film-ledger
    attempt; the broker, custody, file, receipt and job-ledger checks are the caller's and stay in force."""
    lane = ctx.lane
    if not isinstance(lane, dict) or lane.get("simulate") is not False:
        return False
    code = lane.get("reason")
    if not isinstance(code, str) or code not in LANE_REFUSED_PRE_RECORD \
            or lane.get("status") != LANE_REFUSED_PRE_RECORD[code]:
        return False
    if lane.get("halted") or lane.get("sends_by_shot") or lane.get("unconfirmed_submissions") \
            or not _gate_shows_no_send(lane):
        return False
    want = {s["slot_id"] for s in ctx.request["slots"]}
    rows = lane.get("children")
    if not isinstance(rows, list) or len(rows) != len(want) or set(ctx.lane_children) != want:
        return False
    return all(isinstance(c, dict) and c.get("custody") == "NOT_SENT_PROVEN" and c.get("reason") == code
               for c in ctx.lane_children.values())


def _prepared_not_sent_why(ctx: "Context", slot: dict[str, Any], custody: Any, has_files: bool, bro: dict[str, Any],
                           attempt: dict[str, Any] | None) -> str:
    """Why a PREPARING broker child is NOT proven unsent (``""`` = proven; fail closed, every line must hold). The
    shape: a quota-out or other refusal BEFORE the Enter, so the lane never took the pre-Enter check (the broker child
    never left PREPARING, no ``CHECK_GO`` audit row) and left no clip, receipt, dispatch receipt, provider trace or
    unresolved ledger entry. Nothing that might have been sent is ever settled here:
      * the broker child is PREPARING, not final, and never passed the pre-Enter check (the only way to SUBMITTING);
      * EVERY slot of the batch is NOT_SENT_PROVEN in the lane result (a batch is sent as one) and no slot carries a
        late result or an ineligible mark;
      * the lane's own gate report (if any) shows the check was not passed and no Enter was issued;
      * no clip / receipt / batch entry / unknown or quarantined file, no dispatch receipt, no unresolved job-dir entry;
      * the film-ledger attempt is the PENDING_SEND the lane published before the Enter (or already RESOLVED/NOT_SENT);
        only a whole-batch refusal the lane makes before it records anything (``_refused_before_record``) has none."""
    if not (bro["phase"] == "PREPARING" and not bro["final"]):
        return "broker child is not PREPARING"
    if bro.get("passed_check") is not False:
        return "broker child passed (or may have passed) the pre-Enter check"
    lane = ctx.lane
    if not isinstance(lane, dict):
        return "no lane result"
    if custody != "NOT_SENT_PROVEN":
        return "lane custody is not NOT_SENT_PROVEN"
    for s in ctx.request["slots"]:
        other = ctx.lane_children.get(s["slot_id"])
        if not isinstance(other, dict) or other.get("custody") != "NOT_SENT_PROVEN":
            return f"slot {s['slot_id']} is not NOT_SENT_PROVEN in the lane result (a batch is sent as one)"
        if other.get(INELIGIBLE_KEY):
            return f"slot {s['slot_id']} carries an ineligible mark"
    if lane.get("late_result") is not None:
        return "the lane result carries a late_result record"
    if not _gate_shows_no_send(lane):
        return "the lane's broker gate report does not show check not passed and no Enter issued"
    ev = ctx.evidence
    if has_files or _delivery_evidence(ev):
        return "a clip, receipt or other evidence file exists for the batch"
    if ctx.job_marks.get(slot["slot_id"]) or ctx.job_marks_problem:
        return "the job-dir ledger carries a mark or cannot be read"
    if attempt is None:
        if not _refused_before_record(ctx):
            return "no film-ledger attempt"
    elif not (attempt.get("status") == "PENDING_SEND"
              or (attempt.get("status") == "RESOLVED" and attempt.get("reason") == "NOT_SENT")):
        return f"film-ledger attempt is {attempt.get('status')}, not PENDING_SEND"
    trace = _send_traces(Path(ctx.job["job_dir_path"]), ev.batch_dir, ctx.request, slot)
    return trace


def _simulation_evidence(lane: Any, sidecars: list[Path]) -> str:
    """Why a run looks simulated (``""`` = no sign): the lane result's ``simulate`` is not exactly False, or a
    ``render_fingerprints.json`` sidecar (written by the engine for every lane send) says ``simulate`` true. An absent
    sidecar is no evidence; one that exists but cannot be read is (fail closed: a reconcile settles real spend)."""
    if not isinstance(lane, dict) or lane.get("simulate") is not False:
        return "lane result is not an explicit real run (simulate is not false)"
    for path in sidecars:
        if not path.exists():
            continue
        try:
            side = _read_json(path)
        except (OSError, ValueError):
            return f"{path.name} exists but cannot be read"
        if isinstance(side, dict) and side.get("simulate"):
            return f"{path.name} marks the batch as simulated"
    return ""


def _late_record(lane: Any) -> dict[str, Any] | None:
    """The record a late reconcile cites: ``late_result`` (Muse ``recover-result``) or, for a run whose own result zip
    was on disk but was misclassified (gpt1min receipt schema drift), the ``reclassified`` record of Muse
    ``pool_runner reclassify`` that names that zip. ``chat_url_source`` says which one."""
    if not isinstance(lane, dict):
        return None
    late = lane.get("late_result")
    if isinstance(late, dict):
        return late
    rec = lane.get("reclassified")
    if isinstance(rec, dict) and rec.get("result_zip"):
        return {**rec, "chat_url_source": "reclassify"}
    return None


def _late_result_problem(lane: Any, batch_dir: Path) -> str:
    """Why the lane result does not carry a usable late result (``""`` = it does): a ``late_result`` (or a zip-citing
    ``reclassified``) record with the result zip name and sha256, the zip in the batch dir (not a symlink) and its bytes
    still hashing to that sha256."""
    late = _late_record(lane)
    if not isinstance(late, dict):
        return ("lane_result.json has no late_result record (run Muse pool_runner recover-result, or reclassify for a "
                "result zip already on disk, first)")
    name, sha = late.get("result_zip"), late.get("result_zip_sha256")
    if not isinstance(name, str) or not name or Path(name).name != name or not isinstance(sha, str) \
            or not _SHA.match(sha):
        return "late_result record has no result zip name or sha256"
    path = batch_dir / name
    if path.is_symlink() or not path.is_file():
        return f"{name} is not in the batch dir"
    if sha256_file(path) != sha:
        return f"{name} sha256 differs from the late_result record"
    return ""


def _epoch_of(value: Any) -> float | None:
    """A positive epoch from a number or an ISO-8601 string (``Z`` or an offset); None when it is neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def _send_epochs(job_dir: Path, batch_dir: Path, lane: Any) -> list[tuple[float, str]]:
    """Every proof of WHEN the batch was sent (epoch, source), D29c: the ``producer.prompt_send`` OK rows of the job's
    ``timings.jsonl`` (their ``end``), the dispatch receipt's ``submitted_epoch`` and the lane result's
    ``unconfirmed_submissions[].submitted_epoch``. The caller ages the abandon from the LATEST of them (a later send can
    only shorten the age, never lengthen it)."""
    found: list[tuple[float, str]] = []
    try:
        for line in (job_dir / "timings.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("stage") == "producer.prompt_send" and row.get("status") == "OK":
                ts = _epoch_of(row.get("end"))
                if ts is not None:
                    found.append((ts, "timings.jsonl:producer.prompt_send"))
    except OSError:
        pass
    try:
        receipt = json.loads((batch_dir / "dispatch_receipt.json").read_text(encoding="utf-8"))
        ts = _epoch_of(receipt.get("submitted_epoch")) if isinstance(receipt, dict) else None
        if ts is not None:
            found.append((ts, "dispatch_receipt.json"))
    except (OSError, ValueError):
        pass
    # LOW-1: ``unconfirmed_submissions`` is stamped when the lane PUBLISHES the pending send (PENDING_SEND), a few minutes
    # BEFORE the real Enter. Used alone (no timings row, no receipt) it overstates the age by that gap; the 2 h margin
    # absorbs it, and it only ever counts when nothing more exact exists (the caller takes the latest proof).
    for sub in (lane.get("unconfirmed_submissions") if isinstance(lane, dict) else None) or []:
        ts = _epoch_of(sub.get("submitted_epoch")) if isinstance(sub, dict) else None
        if ts is not None:
            found.append((ts, "lane_result.unconfirmed_submissions"))
    return found


def _no_result_problem(job_dir: Path, request: dict[str, Any], lane: Any, lane_problem: str,
                       batch_dir: Path, now: float | None = None) -> tuple[str, dict[str, Any]]:
    """D29c job-wide gate of ``--reconcile-no-result``: ``(why not, evidence)``; ``why`` is ``""`` when the send is
    provably abandoned. ALL must hold (fail closed): the lane result is readable, real (the caller already refused a
    simulation), has no ``late_result`` and no RESULT / FAILED_TERMINAL custody for any child; the batch dir (any depth)
    holds no result zip; ``no_result_check.json`` (Muse ``recover-result --discover``) says NO_RESULT for this batch,
    account (present on BOTH sides, equal) and zip name, comes from a CONCLUSIVE discovery (``chat_url_source`` is
    ``discovery``, ``conclusive`` true, at least one Activity task scanned, every ``inconclusive`` flag false: a chat-URL
    check or an unfinished / unread / ambiguous scan proves nothing) and is not from the future; and that check ran at
    least ``NO_RESULT_MIN_AGE_S`` after the batch's last prompt_send. A result that turns up AFTER this close is never
    registered by it: it needs a new job. The caller re-runs this gate under the film locks (``_commit``)."""
    kind = str(request.get("kind") or "video")
    batch_id = str(request["batch_id"])
    zip_name = f"{batch_id}_kf_result.zip" if kind == "stills" else f"{batch_id}_result.zip"
    lane_path = job_dir / "lane_result.json"
    lane_present = lane_path.exists() or lane_path.is_symlink()
    if isinstance(lane, dict):
        if lane.get("late_result"):
            return "the lane result already carries a late_result: use --reconcile-late-result", {}
        for child in lane.get("children") or []:
            if isinstance(child, dict) and child.get("custody") in ("RESULT", "FAILED_TERMINAL"):
                return f"the lane result holds a {child.get('custody')} for {child.get('slot_id')}", {}
        lane_account = lane.get("account_id")
    else:
        if lane_present or lane_problem != "LANE_RESULT_MISSING":
            return "the lane result is missing or unreadable" + (f" ({lane_problem[:120]})" if lane_problem else ""), {}
        try:
            receipt = _read_json(batch_dir / _DISPATCH_RECEIPT_NAME)
        except (OSError, ValueError):
            return "no lane result and no readable dispatch receipt: the send itself is not shown", {}
        if not isinstance(receipt, dict) or not isinstance(receipt.get("account_id"), str) or not receipt.get("account_id"):
            return "the dispatch receipt has no account_id", {}
        if receipt.get("expected_result_zip") not in (None, "", zip_name):
            return "the dispatch receipt names another result zip", {}
        if request.get("account_id") not in (None, receipt.get("account_id")):
            return "the dispatch receipt is for another account than the batch request", {}
        lane_account = receipt.get("account_id")
    try:
        zips = [p.name for p in batch_dir.rglob("*") if p.name.lower().endswith("result.zip")] if batch_dir.is_dir() else []
    except OSError as exc:
        return f"the batch dir cannot be read ({type(exc).__name__})", {}
    if zips:
        return f"the batch dir holds a result zip ({zips[0][:80]})", {}
    try:
        rec = json.loads((job_dir / NO_RESULT_RECORD_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"no readable {NO_RESULT_RECORD_NAME} (run Muse pool_runner recover-result --discover first)", {}
    if not isinstance(rec, dict) or rec.get("status") != "NO_RESULT":
        return f"{NO_RESULT_RECORD_NAME} does not say NO_RESULT", {}
    if rec.get("batch_id") != batch_id or rec.get("result_zip") != zip_name:
        return f"{NO_RESULT_RECORD_NAME} is for another batch or result zip", {}
    rec_account = rec.get("account_id")
    if not (isinstance(lane_account, str) and lane_account and isinstance(rec_account, str) and rec_account):
        return f"the account is missing from the lane result or from {NO_RESULT_RECORD_NAME}", {}
    if rec_account != lane_account:
        return f"{NO_RESULT_RECORD_NAME} is for another account", {}
    flags, scanned = rec.get("inconclusive"), rec.get("scanned")
    if rec.get("chat_url_source") != "discovery" or rec.get("conclusive") is not True:
        return (f"{NO_RESULT_RECORD_NAME} is not from a conclusive Activity discovery "
                "(run Muse pool_runner recover-result --discover)"), {}
    if not (isinstance(flags, dict) and flags and all(v is False for v in flags.values())):
        bad = sorted(k for k, v in flags.items() if v is not False) if isinstance(flags, dict) and flags else []
        return (f"{NO_RESULT_RECORD_NAME}: the discovery was inconclusive" + (f" ({', '.join(bad)[:100]})" if bad else "")), {}
    if not (isinstance(scanned, int) and not isinstance(scanned, bool) and scanned >= 1):
        return f"{NO_RESULT_RECORD_NAME}: the discovery scanned no Activity task", {}
    checked = _epoch_of(rec.get("checked_epoch"))
    now_ts = float(now) if now is not None else datetime.now(timezone.utc).timestamp()
    if checked is None or checked > now_ts + 300:
        return f"{NO_RESULT_RECORD_NAME} has no usable checked_epoch", {}
    sends = _send_epochs(job_dir, batch_dir, lane)
    if not sends:
        return "no send time found (timings.jsonl prompt_send, dispatch receipt, unconfirmed submission)", {}
    sent, source = max(sends)
    age = checked - sent
    ev = {"record": NO_RESULT_RECORD_NAME, "checked_at": str(rec.get("checked_at", ""))[:30], "checked_epoch": checked,
          "send_at": datetime.fromtimestamp(sent, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "send_source": source, "age_s": int(age), "min_age_s": int(NO_RESULT_MIN_AGE_S)}
    if age < NO_RESULT_MIN_AGE_S:
        return (f"the NO_RESULT check ran only {int(age)} s after the send (needs >= {int(NO_RESULT_MIN_AGE_S)} s): "
                "run recover-result again later"), ev
    return "", ev


def _handoff_missing_text(row: dict[str, Any], handoff: str) -> str:
    """Why ONE receipt row says the handoff input is missing (``""`` = it does not). Closed list: ``error``
    ``input_file_not_found`` / ``missing_handoff``, or ``error`` / ``reason`` starting ``missing_input:``; except for
    ``missing_handoff`` the row must also name this batch's handoff zip (a missing reference image is not this)."""
    error = str(row.get("error") or "").strip().lower()
    if error == "missing_handoff":
        return "error=missing_handoff"
    coded = "error=input_file_not_found" if error == _MISSING_INPUT_CODE else ""
    for key in ("error", "reason"):
        if str(row.get(key) or "").strip().lower().startswith(_MISSING_INPUT_PREFIX):
            coded = coded or f"{key}=missing_input"
    if coded and any(handoff.lower() in str(row.get(k) or "").lower() for k in ("error", "reason", "detail")):
        return coded
    return ""


def _render_claim(row: dict[str, Any]) -> str:
    """What in a receipt row says (or may say) something was rendered or attempted (``""`` = nothing)."""
    for key in ("attempted", "video_generated", "output_exists", "file_exists"):
        if row.get(key) not in (None, False):
            return key
    ver = row.get("verification")
    ver = ver if isinstance(ver, dict) else {}
    if ver.get("file_exists") not in (None, False):
        return "verification.file_exists"
    for where in (row, ver):
        for key in ("sha256", "ffprobe", "prompt_used"):
            if where.get(key):
                return key
    return ""


def _row_identity_problem(row: dict[str, Any], by_name: dict[str, dict[str, Any]], batch_id: str) -> tuple[str, str]:
    """``(slot_id, problem)`` of a failed receipt row: it must name exactly one slot of the request (``slot_id``,
    ``shot_id`` or ``shot``), carry no other batch and no other request id (an absent one is fine)."""
    found: set[str] = set()
    for key in ("slot_id", "shot_id", "shot"):
        value = row.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or value not in by_name:
            return "", f"{key} names no slot of this batch"
        found.add(by_name[value]["slot_id"])
    if len(found) != 1:
        return "", "the row names no slot" if not found else "the row names two slots"
    sid = found.pop()
    if row.get("batch_id") not in (None, batch_id):
        return sid, "the row names another batch"
    slot = next(s for s in by_name.values() if s["slot_id"] == sid)
    if row.get("request_id") not in (None, slot["request_id"]):
        return sid, "the row names another request"
    return sid, ""


def _media_problem(batch_dir: Path, result_zips: list[Path]) -> str:
    """Any sign of rendered media in the batch dir or inside a result zip (``""`` = none; unreadable = a problem)."""
    if batch_dir.is_dir():
        for path in batch_dir.rglob("*"):
            if path.is_file() and path.name.lower().endswith(_MEDIA_EXTS):
                return f"a media file is in the batch dir ({path.name[:80]})"
    for zpath in result_zips:
        try:
            if zpath.is_symlink():
                return f"{zpath.name} is a symlink"
            with zipfile.ZipFile(zpath) as archive:
                for name in archive.namelist():
                    if not name.endswith("/") and not name.lower().endswith(_RECEIPT_ONLY_EXTS):
                        return f"result zip {zpath.name} holds more than receipts ({Path(name).name[:80]})"
                    if name.lower().endswith(".json"):   # the zip may say what the loose copies do not
                        claim = _delivery_claim(json.loads(archive.read(name).decode("utf-8-sig")))
                        if claim:
                            return f"result zip {zpath.name}: {Path(name).name[:60]} claims {claim}"
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
            return f"result zip {zpath.name} cannot be read ({type(exc).__name__})"
    return ""


def _delivery_claim(rec: Any) -> str:
    """What in a receipt (any shape) says something was rendered, attempted or succeeded (``""`` = nothing)."""
    if not isinstance(rec, (dict, list)):
        return ""
    for row in _dict_rows(rec):
        claim = _render_claim(row)
        if claim:
            return claim
        for key in ("passed", "succeeded", "total_succeeded", "passed_count"):
            if row.get(key) not in (None, False, 0, []):
                return key
        for group in ("shots", "keyframes"):
            if row.get(group):
                return group
    return ""


def _missing_input_proof(request: dict[str, Any], ev: "Evidence",
                         read: Callable[[Path], Path]) -> tuple[dict[str, str], str]:
    """Evidence (a), the whole batch or nothing: ``({slot_id: why}, "")``, or ``({}, problem)``. Every receipt of the
    batch must be a failure that claims no render, every slot must be covered by a statement that the handoff input is
    missing (its own receipt row, or the batch receipt's ``handoff_found: false`` / ``input.status: not_found``), and
    there is no clip, no media (also inside a result zip) and no unknown file. ``read`` maps a live path to the copy to
    parse (the verified staged copy)."""
    batch_id = request["batch_id"]
    handoff = f"{batch_id}_handoff.zip"
    slots = request["slots"]
    if len({s["shot_id"] for s in slots}) != len(slots):
        return {}, "two slots share a shot id"
    by_name: dict[str, dict[str, Any]] = {}
    for s in slots:
        by_name[s["slot_id"]] = by_name[s["shot_id"]] = s
    if str(request.get("kind") or "video") == "stills":
        for s in slots:
            sh = s.get("shot_id")
            if isinstance(sh, str) and sh.startswith("KF_") and len(sh) > 3 and sh[3:] not in by_name:
                by_name[sh[3:]] = s
    if ev.clips:
        return {}, "a clip is on disk"
    if ev.unknown or ev.problems or ev.failed_names or ev.failed_problem:
        return {}, "unknown, symlinked or integrity-failed files in the batch dir"
    media = _media_problem(ev.batch_dir, ev.result_zips)
    if media:
        return {}, media
    if not ev.slot_receipts and not ev.batch_receipts:
        return {}, "no VM receipt"
    batch_wide = ""
    said: dict[str, str] = {}
    for path in ev.batch_receipts:
        rec, problem = _parse_receipt(read(path))
        if rec is None:
            return {}, f"{path.name}: {problem}"
        if rec.get("batch_id") not in (None, batch_id):
            return {}, f"{path.name} is of another batch"
        claim = _render_claim(rec)
        if claim:
            return {}, f"{path.name} claims {claim}"
        for key in ("passed", "succeeded", "total_succeeded", "passed_count"):
            if rec.get(key) not in (None, 0, []):
                return {}, f"{path.name} reports {key}"
        for group in _BATCH_GROUPS:
            rows = rec.get(group, [])
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                return {}, f"{path.name}: {group} is not a list of rows"
            if rows and group not in _FAILED_GROUPS:
                return {}, f"{path.name} lists {group}"
            for row in rows:
                sid, bad = _row_identity_problem(row, by_name, batch_id)
                bad = bad or _render_claim(row) or ("" if _status_class(row) == "failed" else "not a failure")
                if bad:
                    return {}, f"{path.name}: {group} row: {bad}"
                why = _handoff_missing_text(row, handoff)
                if why:
                    said[sid] = f"{path.name} {why}"
        inp = rec.get("input")
        if rec.get("handoff_found") not in (None, False):
            return {}, f"{path.name} says the handoff was found"
        if rec.get("handoff_found") is False and rec.get("handoff_file", handoff) == handoff:
            batch_wide = f"{path.name} handoff_found=false"
        elif isinstance(inp, dict) and inp.get("status") == "not_found" and inp.get("handoff_zip") == handoff:
            batch_wide = f"{path.name} input.status=not_found"
        why = _handoff_missing_text(rec, handoff)
        batch_wide = batch_wide or (f"{path.name} {why}" if why else "")
    for sid, paths in ev.slot_receipts.items():
        if len(paths) != 1:
            return {}, f"{sid}: {len(paths)} slot receipts"
        rec, problem = _parse_receipt(read(paths[0]))
        if rec is None:
            return {}, f"{paths[0].name}: {problem}"
        named, bad = _row_identity_problem(rec, by_name, batch_id)
        bad = bad or ("" if named == sid else "names another slot") or _render_claim(rec) \
            or ("" if _status_class(rec) == "failed" else "not a failure")
        if bad:
            return {}, f"{paths[0].name}: {bad}"
        why = _handoff_missing_text(rec, handoff)
        if why:
            said[sid] = f"{paths[0].name} {why}"
    out = {s["slot_id"]: said.get(s["slot_id"]) or batch_wide for s in slots}
    bare = sorted(sid for sid, why in out.items() if not why)
    if bare:
        return {}, "no missing-input statement covers " + ", ".join(bare)
    return out, ""


def _has_recovery_record(lane: Any) -> bool:
    """The lane records a recovered result zip: ``late_result`` (any shape) or a zip-citing ``reclassified``."""
    return isinstance(lane, dict) and (lane.get("late_result") is not None or _late_record(lane) is not None)


def _unread_late_result(lane: Any, ev: "Evidence") -> str:
    """Why the lane's ``late_result`` record is not covered by evidence (a) (``""`` = none, or covered): a recovered
    result counts only when its very zip is among the ones read here (and found to hold receipts only)."""
    if not _has_recovery_record(lane):
        return ""
    late = _late_record(lane)
    if isinstance(late, dict):
        for path in ev.result_zips:
            try:
                if path.name == late.get("result_zip") \
                        and hashlib.sha256(path.read_bytes()).hexdigest() == late.get("result_zip_sha256"):
                    return ""
            except OSError:
                break
    return "the lane result records a recovered result whose zip is not the one read here"


def _task_not_failed(job_dir: Path, batch_id: str) -> str:
    """Why a ``stale_check.json`` of this batch speaks against evidence (b) (``""`` = it does not, or there is none):
    it shows a Muse task naming the batch that has not failed, so a result may still come."""
    path = job_dir / STALE_RECORD_NAME
    if not path.exists():
        return ""
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"{STALE_RECORD_NAME} cannot be read"
    if not isinstance(rec, dict) or rec.get("batch_id") != batch_id:
        return ""
    matched, flags = rec.get("matched"), rec.get("inconclusive")
    alive = any(isinstance(m, dict) and m.get("names_batch") and not m.get("failure")
                for m in (matched if isinstance(matched, list) else []))
    if alive or (isinstance(flags, dict) and (flags.get("named_unresolved") or flags.get("unopened_named"))):
        return f"{STALE_RECORD_NAME} shows a Muse task naming this batch that has not failed"
    return ""


def _own_dispatch_receipt(request: dict[str, Any], ev: "Evidence") -> tuple[dict[str, Any] | None, str]:
    path = ev.batch_dir / _DISPATCH_RECEIPT_NAME
    receipt, problem = _parse_receipt(path) if path.is_file() and not path.is_symlink() else (None, "missing")
    if receipt is None:
        return None, f"dispatch receipt {problem}"
    if receipt.get("handoff_zip") != f"{request['batch_id']}_handoff.zip":
        return None, "the dispatch receipt is of another handoff"
    return receipt, ""


def _nothing_came_back(job_dir: Path, lane: Any, ev: "Evidence", now: float | None) -> tuple[str, float]:
    """``(why not, latest send epoch)``: no result card was ever found (no receipt, clip, result zip, late result or
    ``producer.download`` timing row) and the send is at least :data:`NO_RESULT_MIN_AGE_S` old, so a render still
    running is never closed."""
    if ev.clips or ev.slot_receipts or ev.batch_receipts or ev.result_zips or ev.unknown or ev.problems \
            or ev.failed_names or ev.failed_problem:
        return "something came back for this batch", 0.0
    media = _media_problem(ev.batch_dir, [])
    if media:
        return media, 0.0
    if not isinstance(lane, dict):
        return "no lane result", 0.0
    if _has_recovery_record(lane):
        return "the lane result carries a late_result record", 0.0
    try:
        rows = [json.loads(line) for line in (job_dir / "timings.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except (OSError, ValueError) as exc:
        return f"timings.jsonl cannot be read ({type(exc).__name__})", 0.0
    if any(isinstance(r, dict) and r.get("stage") == "producer.download" for r in rows):
        return "a result card was found (a producer.download row)", 0.0
    epochs = _send_epochs(job_dir, ev.batch_dir, lane)
    if not epochs:
        return "the send time is unknown", 0.0
    sent = max(ts for ts, _ in epochs)
    age = (time.time() if now is None else now) - sent
    if age < NO_RESULT_MIN_AGE_S:
        return f"the send is {int(age)} s old; a result may still come (needs {int(NO_RESULT_MIN_AGE_S)} s)", 0.0
    return "", sent


def _no_attachment_proof(job_dir: Path, request: dict[str, Any], lane: Any, ev: "Evidence",
                         now: float | None) -> tuple[dict[str, str], str]:
    """Evidence (b): the dispatch receipt says ``user_attachment_card: false`` (literally; an absent key proves nothing)
    and nothing ever came back (:func:`_nothing_came_back`)."""
    receipt, why = _own_dispatch_receipt(request, ev)
    if receipt is None:
        return {}, why
    if receipt.get("user_attachment_card") is not False:
        return {}, "the dispatch receipt does not say user_attachment_card false"
    why, _sent = _nothing_came_back(job_dir, lane, ev, now)
    why = why or _task_not_failed(job_dir, str(request["batch_id"]))
    if why:
        return {}, why
    return {s["slot_id"]: "dispatch user_attachment_card=false, no result card" for s in request["slots"]}, ""


def _absent_request_problem(rec: Any, batch_id: str, zip_name: str, account: str, chat_url: str, sent: float,
                            now: float) -> str:
    """Why a ``stale_check.json`` does not show that the relay message of ``batch_id`` is absent from the account's
    thread (``""`` = it does). The main chat (and the send's own chat URL, when recorded) loaded and was read to its top
    without a mention; the Activity list had loaded and was read whole, in this machine's time zone; every task opened
    for this send belongs to other batches."""
    if not isinstance(rec, dict) or rec.get("schema") != 1 or rec.get("status") != "STALE_CHECKED":
        return f"no usable {STALE_RECORD_NAME}"
    if (rec.get("batch_id"), rec.get("result_zip"), rec.get("batch_ids_searched")) != (batch_id, zip_name, [batch_id]):
        return f"{STALE_RECORD_NAME} is for another batch"
    if not account or rec.get("account_id") != account:
        return f"{STALE_RECORD_NAME} is for another account than the send"
    checked = _positive_epoch(rec.get("checked_epoch"))
    if checked is None or checked > now + 300 or now - checked > STALE_RECORD_MAX_AGE_S:
        return f"{STALE_RECORD_NAME} is missing its check time or older than 2 h"
    if checked - sent < NO_RESULT_MIN_AGE_S:
        return f"{STALE_RECORD_NAME} was taken too soon after the send"
    thread = rec.get("thread")
    if not isinstance(thread, dict) or thread.get("loaded") is not True or thread.get("top_reached") is not True \
            or thread.get("request_seen") is not False:
        return "the thread was not read to its top without the request (thread)"
    if thread.get("history_seen") is not True:
        return "no other relay message was seen in the main chat, so its history may not have rendered (history_seen)"
    if chat_url and thread.get("receipt_chat_scanned") is not True:
        return "the chat the send recorded was not read (thread.receipt_chat_scanned)"
    page, host = rec.get("page_utc_offset_min"), rec.get("host_utc_offset_min")
    if type(page) is not int or type(host) is not int or page != host:
        return "the page and this machine do not show the same time zone, so the task times prove nothing"
    if not rec.get("send_epochs"):
        return "the check did not know the send time (send_epochs)"
    scan = rec.get("scan")
    if not isinstance(scan, dict) or scan.get("loaded") is not True or scan.get("list_end") is not True \
            or type(scan.get("items")) is not int or scan.get("items") < 1 \
            or any(type(scan.get(k)) is not int or scan.get(k) != 0
                   for k in ("read_errors", "collapsed_remaining", "unparsed", "named_items")):
        return "the Activity list was not loaded and read whole, or names the batch (scan)"
    flags = rec.get("inconclusive")
    if not isinstance(flags, dict) or any(flags.get(k) is not False for k in
                                          ("ambiguous", "unread", "unopened_named", "named_unresolved", "unfinished",
                                           "not_loaded")):
        return "the Activity scan was inconclusive"
    matched = rec.get("matched")
    if not isinstance(matched, list) or rec.get("candidates_total") != len(matched) or rec.get("scanned") != len(matched) \
            or not all(isinstance(m, dict) and m.get("opened") is True and m.get("names_batch") is False
                       and m.get("other_batches") for m in matched):
        return "an Activity task since the send is not shown to belong to another batch (matched)"
    if rec.get("muse_failure") is not None:
        return "the record holds a muse_failure: the request reached Muse"
    return ""


def _absent_request_proof(job_dir: Path, request: dict[str, Any], lane: Any, ev: "Evidence",
                          now: float | None) -> tuple[dict[str, str], str]:
    """Evidence (d): the relay message is absent from the account's thread (Muse ``recover-result --stale-check``),
    together with a dispatch receipt whose ``user_attachment_card`` is false or missing and nothing ever came back."""
    receipt, why = _own_dispatch_receipt(request, ev)
    if receipt is None:
        return {}, why
    if receipt.get("user_attachment_card", False) is not False:
        return {}, "the dispatch receipt shows an attachment card in the request"
    why, sent = _nothing_came_back(job_dir, lane, ev, now)
    if why:
        return {}, why
    path = job_dir / STALE_RECORD_NAME
    try:
        rec = json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not path.is_symlink() else None
    except (OSError, ValueError):
        rec = None
    account = str(receipt.get("account_id") or "")
    if account != str(lane.get("account_id") or account):
        return {}, "the dispatch receipt is for another account than the lane result"
    batch_id = str(request["batch_id"])
    zip_name = f"{batch_id}_kf_result.zip" if str(request.get("kind") or "video") == "stills" \
        else f"{batch_id}_result.zip"
    why = _absent_request_problem(rec, batch_id, zip_name, account, str(receipt.get("chat_url") or ""), sent,
                                  time.time() if now is None else now)
    if why:
        return {}, why
    return {s["slot_id"]: "relay message absent from the thread, no attachment card, no result card"
            for s in request["slots"]}, ""


def _not_delivered_proof(job_dir: Path, request: dict[str, Any], lane: Any, ev: "Evidence",
                         read: Callable[[Path], Path], *, allow_no_card: bool,
                         now: float | None) -> tuple[dict[str, tuple[str, str]], str]:
    """``({slot_id: (kind "a"|"b"|"d", why)}, "")`` when the WHOLE batch is proven not delivered, else ``({}, problem)``.
    A simulated run proves nothing, and a lane child that is a RESULT refuses the batch (never resent)."""
    sim = _simulation_evidence(lane, [ev.batch_dir / "render_fingerprints.json", job_dir / "render_fingerprints.json"])
    if sim:
        return {}, sim
    children = lane.get("children")
    if not isinstance(children, list) or not all(
            isinstance(c, dict) and c.get("custody") in ("AMBIGUOUS", "FAILED_TERMINAL") for c in children):
        return {}, "a lane child is not AMBIGUOUS / FAILED_TERMINAL"
    found, why_a = _missing_input_proof(request, ev, read)
    if found:
        why_a = _unread_late_result(lane, ev)
        if why_a:
            return {}, "(a) " + why_a
        return {sid: ("a", why) for sid, why in found.items()}, ""
    if not allow_no_card:
        return {}, "(a) " + why_a
    found, why_b = _no_attachment_proof(job_dir, request, lane, ev, now)
    if found:
        return {sid: ("b", why) for sid, why in found.items()}, ""
    found, why_d = _absent_request_proof(job_dir, request, lane, ev, now)
    if found:
        return {sid: ("d", why) for sid, why in found.items()}, ""
    return {}, f"(a) {why_a}; (b) {why_b}; (d) {why_d}"


def _decide_not_delivered(slot: dict[str, Any], ctx: "Context", proof: tuple[str, str]) -> "Decision":
    """The books must agree with the proof: an open child past the pre-Enter check (or one already closed at spend 0),
    and the film-ledger attempt the lane published (PENDING_SEND, or already closed NOT_SENT and fenced)."""
    d = Decision(slot=slot, state="AMBIGUOUS", reason="")
    sid, batch_id = slot["slot_id"], ctx.request["batch_id"]

    def held(reason: str, why: str = "") -> Decision:
        d.state, d.reason = "AMBIGUOUS", reason
        if why:
            d.evidence["why"] = why[:200]
        return d

    if ctx.broker.get("__error__"):
        return held("BROKER_UNREADABLE", str(ctx.broker["__error__"]))
    bro = ctx.broker.get(slot["child_key"])
    if bro is None or bro.get("__many__"):
        return held("BROKER_CHILD_MISSING" if bro is None else "BROKER_CHILD_NOT_UNIQUE")
    d.evidence["broker"] = {"phase": bro["phase"], "outcome": bro["outcome"], "final": bool(bro["final"])}
    if bro["final"]:
        spent = bro.get("spent")
        if not (bro["outcome"] in ("NOT_SENT", "SETTLED") and isinstance(spent, (int, float)) and spent == 0):
            return held("NOT_DELIVERED_BROKER_DISAGREES", f"broker child closed {bro['outcome']} with spent {spent}")
    elif bro["phase"] != "SUBMITTING":
        return held("NOT_DELIVERED_BROKER_DISAGREES", f"broker child is {bro['phase']}, not SUBMITTING")
    lane = ctx.lane_children.get(sid, "absent")
    if not isinstance(lane, dict) or lane.get("child_key") not in (None, slot["child_key"]) \
            or lane.get("request_id") not in (None, slot["request_id"]):
        return held("LANE_IDENTITY_MISMATCH")
    if ctx.ledger is None:
        return held("FILM_LEDGER_UNREADABLE_OR_INVALID", ctx.ledger_problem)
    found = attempts_of_batch(ctx.ledger, batch_id, sid)
    if len(found) != 1:
        return held("LEDGER_ATTEMPT_MISSING" if not found else "LEDGER_ATTEMPT_DUPLICATE")
    attempt = found[0]
    bad = _identity_mismatches(attempt, slot, ctx.request)
    if bad:
        return held("LEDGER_IDENTITY_MISMATCH", ", ".join(bad))
    status = attempt.get("status")
    if not (status == "PENDING_SEND" or (status == "RESOLVED" and attempt.get("reason") == "NOT_SENT"
                                         and attempt.get("fenced") is True)):
        return held("LEDGER_STATUS_" + str(status), f"film-ledger attempt is {status}/{attempt.get('reason')}")
    d.attempt_key, d.attempt_digest = (batch_id, sid, slot["request_id"]), attempt_digest(attempt)
    d.state, d.reason, d.fenced = "NOT_SENT", NOT_DELIVERED, True
    d.ledger_status, d.ledger_reason = "RESOLVED", "NOT_SENT"
    d.evidence[NOT_DELIVERED_MARK] = {"kind": proof[0], "why": proof[1][:200], "request_id": slot["request_id"]}
    return d


def _superseded(d: "Decision") -> bool:
    mark = d.evidence.get("reconcile_ineligible_spent")
    return isinstance(mark, dict) and mark.get("ineligible_reason") == SUPERSEDED_MARK


# ---- declared lost (ship2-readiness W2) -----------------------------------------------------------------------------
AccountLister = Callable[[], "tuple[set[str] | None, str]"]


def list_muse_accounts(*, timeout_s: float = ACCOUNT_LIST_TIMEOUT_S) -> tuple[set[str] | None, str]:
    """The account ids in Muse's accounts.json, read by Muse's read-only probe in a child process (this package never
    imports muse_studio). ``(None, why)`` when it cannot be read: that is never proof that an account is gone."""
    argv = [sys.executable, "-m", "muse_studio.lane", "accounts", "--json"]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout_s, check=False, env=_child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    if proc.returncode != 0:
        return None, f"the account probe exited {proc.returncode}"
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return None, "the account probe printed no JSON"
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("account_id"), str) for r in rows):
        return None, "the account probe printed another shape"
    return {r["account_id"] for r in rows}, ""


def _account_gone_problem(account_id: str, broker_db: Path, lister: "AccountLister | None") -> str:
    """Why ``account_id`` is not proven removed (``""`` = proven): it must be absent from Muse's accounts.json AND from
    the broker's lease pool. Anything unreadable, or an empty accounts.json, keeps the job held."""
    if not account_id:
        return "the job names no account"
    ids, why = (lister or list_muse_accounts)()
    if ids is None:
        return "accounts.json cannot be read: " + why
    if not ids:
        return "accounts.json lists no account at all: absence cannot be proven"
    if account_id in ids:
        return "the job's account is still in accounts.json"
    try:
        if not Path(broker_db).is_file():
            return "the lease pool database does not exist"
        with closing(sqlite3.connect(f"file:{Path(broker_db).as_posix()}?mode=ro", uri=True, timeout=30.0)) as conn:
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != BROKER_SCHEMA_VERSION:
                return "the lease pool database has another schema version"
            if conn.execute("SELECT 1 FROM accounts WHERE account_id = ?", (account_id,)).fetchone() is not None:
                return "the job's account is still in the lease pool"
    except (sqlite3.Error, OSError) as exc:
        return f"the lease pool cannot be read ({type(exc).__name__})"
    return ""


def _dict_rows(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
    for child in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _dict_rows(child)


def _lost_problem(job_dir: Path, request: dict[str, Any], lane: Any, ev: "Evidence", read: Callable[[Path], Path], *,
                  holding_batch_lock: bool = False) -> str:
    """Why the batch on disk still holds something a declared-lost close would throw away (``""`` = nothing): a lost
    batch is sent again, so any result card, RESULT child, clip, media or receipt that claims a render refuses."""
    if ev.clips:
        return "a clip is on disk: register it instead (--reconcile-late-result)"
    if ev.unknown or ev.problems:
        return "unknown or unreadable files came back for this batch"
    if ev.failed_names or ev.failed_problem:
        return "a clip came back and failed its integrity check"
    media = _media_problem(ev.batch_dir, ev.result_zips)
    if media:
        return media
    if lane is None and (job_dir / "lane_result.json").exists():
        return "lane_result.json is there but cannot be read"
    if isinstance(lane, dict):
        if _has_recovery_record(lane):
            return "the lane result carries a late_result record"
        if any(isinstance(c, dict) and c.get("custody") == "RESULT" for c in lane.get("children") or []):
            return "a lane child is a RESULT"
    for path in [*ev.batch_receipts, *(p for paths in ev.slot_receipts.values() for p in paths)]:
        rec, problem = _parse_receipt(read(path))
        if rec is None:
            return f"receipt {path.name} {problem}"
        for row in _dict_rows(rec):
            claim = _render_claim(row)
            if claim:
                return f"receipt {path.name} claims a render ({claim})"
    timings = job_dir / "timings.jsonl"
    if timings.exists():
        try:
            rows = [json.loads(line) for line in timings.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, ValueError) as exc:
            return f"timings.jsonl cannot be read ({type(exc).__name__})"
        if any(isinstance(r, dict) and r.get("stage") == "producer.download" for r in rows):
            return "a result card was found (a producer.download row)"
    if not holding_batch_lock and _batch_lock_held(job_dir.parent / f".{request['batch_id']}.lock"):
        return "the batch lock is held (a producer or a recovery may be running)"
    return ""


def _decide_lost(slot: dict[str, Any], ctx: "Context") -> "Decision":
    """The books must still be open, or already closed at spend 0: nothing here takes back a charged render."""
    d = Decision(slot=slot, state="AMBIGUOUS", reason="")
    sid, batch_id = slot["slot_id"], ctx.request["batch_id"]

    def held(reason: str, why: str = "") -> Decision:
        d.state, d.reason = "AMBIGUOUS", reason
        if why:
            d.evidence["why"] = why[:200]
        return d

    if ctx.broker.get("__error__"):
        return held("BROKER_UNREADABLE", str(ctx.broker["__error__"]))
    bro = ctx.broker.get(slot["child_key"])
    if bro is None or bro.get("__many__"):
        return held("BROKER_CHILD_MISSING" if bro is None else "BROKER_CHILD_NOT_UNIQUE")
    d.evidence["broker"] = {"phase": bro["phase"], "outcome": bro["outcome"], "final": bool(bro["final"])}
    if bro["final"]:
        spent = bro.get("spent")
        if not (bro["outcome"] in ("NOT_SENT", "SETTLED") and isinstance(spent, (int, float)) and spent == 0):
            return held("DECLARED_LOST_BROKER_DISAGREES", f"broker child closed {bro['outcome']} with spent {spent}")
    lane = ctx.lane_children.get(sid)
    if isinstance(lane, dict) and (lane.get("child_key") not in (None, slot["child_key"])
                                   or lane.get("request_id") not in (None, slot["request_id"])):
        return held("LANE_IDENTITY_MISMATCH")
    if ctx.ledger is None:
        return held("FILM_LEDGER_UNREADABLE_OR_INVALID", ctx.ledger_problem)
    found = attempts_of_batch(ctx.ledger, batch_id, sid)
    if len(found) != 1:
        return held("LEDGER_ATTEMPT_MISSING" if not found else "LEDGER_ATTEMPT_DUPLICATE")
    attempt = found[0]
    bad = _identity_mismatches(attempt, slot, ctx.request)
    if bad:
        return held("LEDGER_IDENTITY_MISMATCH", ", ".join(bad))
    status = attempt.get("status")
    if not (status in RESULT_OK_STATUSES or (status == "RESOLVED" and attempt.get("fenced") is True
                                             and attempt.get("reason") in ("NOT_SENT", LEDGER_LOST))):
        return held("LEDGER_STATUS_" + str(status), f"film-ledger attempt is {status}/{attempt.get('reason')}")
    d.attempt_key, d.attempt_digest = (batch_id, sid, slot["request_id"]), attempt_digest(attempt)
    d.state, d.reason, d.fenced = "FAILED_TERMINAL", DECLARED_LOST, True
    d.ledger_status, d.ledger_reason = "RESOLVED", LEDGER_LOST
    d.evidence[DECLARED_LOST_MARK] = {"reason": ctx.declare_lost, "request_id": slot["request_id"]}
    return d


def _recheck_lost(job: dict[str, Any], request: dict[str, Any]) -> None:
    """W2, under the film locks and the batch lock: the gate ran without them. Anything that came back refuses."""
    job_dir = Path(job["job_dir_path"])
    lane, _problem, _children = read_lane_result(job_dir, request)
    why = _lost_problem(job_dir, request, lane, discover(job_dir, request), lambda p: p, holding_batch_lock=True)
    if why:
        raise ReconcileRefused("the job can no longer be declared lost: " + why)


def _batch_lock_held(path: Path) -> bool:
    """True when the Muse batch lock (``jobs/.<batch>.lock``, an OS byte lock a live producer holds) is taken. Stdlib only
    (this package never imports muse_studio). A missing file means no holder; any other doubt counts as held. The probe
    never creates the file and lets go at once."""
    try:
        fd = os.open(str(path), os.O_RDWR)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        _os_byte_lock(fd, True)
        _os_byte_lock(fd, False)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


@contextmanager
def _stale_batch_hold(path: Path) -> Iterator[None]:
    """Hold the Muse batch lock while a stale close re-proves its gate and writes its decisions (stale review H6): a
    Muse producer or recovery takes the same OS byte lock, so neither can bring a result in between. Same protocol as
    the Muse ``SessionLock`` (stdlib only). A lock that cannot be taken refuses the close (``ReconcileRefused``)."""
    refused = "the close is refused: the batch lock is held (a producer or a recovery may be running)"
    fd = None
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
        _os_byte_lock(fd, True)
        if not os.path.samestat(os.fstat(fd), os.stat(path)):   # the last holder removed it as we opened it
            raise OSError("the lock file was replaced")
    except OSError as exc:
        if fd is not None:
            os.close(fd)   # closing also drops a lock we did get
        raise ReconcileRefused(refused) from exc
    try:
        owner = json.dumps({"pid": os.getpid(), "session_tag": "afp_stale_close", "os_lock": True}).encode("utf-8")
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, owner)
        except OSError:
            pass   # the owner record is only a message for the other side; the OS lock is what excludes it
        yield
    finally:
        if os.name != "nt":   # POSIX: unlink while still holding it, so a waiter re-opens the new file
            _unlink_quietly(path)
        try:
            _os_byte_lock(fd, False)
        except OSError:
            pass
        os.close(fd)
        if os.name == "nt":   # Windows refuses while another process has it open: that process then owns the file
            _unlink_quietly(path)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _os_byte_lock(fd: int, lock: bool) -> None:
    """Take (non-blocking) or drop the one-byte OS lock of a Muse ``SessionLock``; OSError when it cannot."""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, _BATCH_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if lock else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if lock else fcntl.LOCK_UN)


def _lease_row(db: Path, lease_key: str) -> tuple[str, dict[str, Any]]:
    """``(why not, row)`` of one broker lease, read-only: state, leased_at, account_id. Never the lease token."""
    try:
        if not Path(db).is_file():
            return "the broker database does not exist", {}
        with closing(sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=30.0)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT state, leased_at, account_id FROM leases WHERE lease_key = ?",
                                (lease_key,)).fetchall()
    except sqlite3.Error as exc:
        return f"the broker lease cannot be read ({type(exc).__name__})", {}
    if len(rows) != 1:
        return "the broker lease is missing or not unique", {}
    return "", dict(rows[0])


def _positive_epoch(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _stale_scan_problem(rec: dict[str, Any], batch_id: str, first_send: float) -> tuple[str, str]:
    """``(why not, evidence path)`` for what the Activity read proves about THIS batch. One way only, ``coverage``: the
    whole list was read without an error, in the machine's own time zone, back to an hour before the first send, and the
    account shows NO task made from 3 minutes before that send on (the lease is exclusive, so such a task would be
    unexplained). No opened task is ever interpreted: one that names this batch, errored or not, may stand for a result
    nobody verified, so any candidate or named task refuses. Tasks of other batches are never evidence either way."""
    flags = rec.get("inconclusive")
    needed = ("ambiguous", "unread", "unopened_named", "named_unresolved", "unfinished")
    if not isinstance(flags, dict) or any(k not in flags for k in needed):
        return "the scan flags (inconclusive) are missing", ""
    bad = sorted(k for k, v in flags.items() if v is not False)
    if bad:
        return f"the scan was inconclusive ({', '.join(bad)[:100]})", ""
    matched = rec.get("matched")
    counts = (rec.get("candidates_total"), rec.get("scanned"))
    if not isinstance(matched, list) or any(type(c) is not int or c < 0 for c in counts):
        return "the record does not count its candidate tasks (candidates_total / scanned / matched)", ""
    if matched or any(counts):
        return (f"the page has a candidate task for this send ({max(len(matched), *counts)} candidate(s)): a task "
                "since the send or naming the batch is never read as no result"), ""
    if rec.get("muse_failure") is not None:
        return "the record holds a muse_failure although no task was opened", ""
    page, host = rec.get("page_utc_offset_min"), rec.get("host_utc_offset_min")
    if type(page) is not int or type(host) is not int or page != host:
        return "the page and this machine do not show the same time zone, so the task times prove nothing", ""
    scan = rec.get("scan")
    if not isinstance(scan, dict):
        return "the record has no scan coverage (scan)", ""

    def count(key: str) -> int | None:
        v = scan.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None

    if not count("items"):
        return "the scan saw no Activity item (items)", ""
    if scan.get("list_end") is not True:
        return "the scan did not reach the end of the Activity list (list_end)", ""
    if count("read_errors") != 0:
        return "reading the Activity list failed at least once (read_errors)", ""
    if count("collapsed_remaining") != 0:
        return "the scan left groups collapsed (collapsed_remaining)", ""
    if count("unparsed") != 0:
        return "the scan could not parse some items (unparsed)", ""
    if count("named_items") != 0:
        return "the list shows an item naming this batch that was not resolved (named_items)", ""
    if scan.get("loaded") is not True:
        return "the Activity list had not loaded when it was read (loaded)", ""
    oldest = _positive_epoch(scan.get("oldest_epoch"))
    if oldest is None or oldest > first_send - STALE_COVERAGE_MARGIN_S:
        return ("the oldest item the scan read (oldest_epoch) is not at least 1 h before the first send: "
                "the list does not cover it"), ""
    newest = _positive_epoch(scan.get("newest_epoch"))
    if newest is None or newest >= first_send - STALE_SEND_SLACK_S:
        return "the newest item (newest_epoch) does not show that no task was made since the send", ""
    return "", "coverage"


def _stale_media_problem(job_dir: Path) -> str:
    """Why the job dir shows a delivery (``""`` = none): a result zip or a clip at any depth, or any file under
    ``verified_clips/``. A directory that cannot be listed is a refusal, never an empty one."""
    def unreadable(exc: OSError) -> None:
        raise exc

    verified = job_dir / "verified_clips"
    try:
        for root, _dirs, files in os.walk(job_dir, onerror=unreadable):
            for name in files:
                low = name.lower()
                if low.endswith("result.zip"):
                    return f"the job dir holds a result zip ({name[:80]})"
                if low.endswith(".mp4"):
                    return f"the job dir holds a clip ({name[:80]})"
                here = Path(root)
                if here == verified or verified in here.parents:
                    return f"the job dir holds a file in verified_clips ({name[:80]})"
    except OSError as exc:
        return f"the job dir cannot be read ({type(exc).__name__})"
    return ""


def _stale_problem(job_dir: Path, request: dict[str, Any], lane: Any, batch_dir: Path, *, broker_db: Path,
                   lease_key: str, operator: str, now: float | None = None,
                   holding_batch_lock: bool = False, dead_holder_film: Path | None = None
                   ) -> tuple[str, dict[str, Any]]:
    """WP S job-wide gate of ``--reconcile-stale``: ``(why not, evidence)``; ``why`` is ``""`` when the operator may
    abandon the send. ALL must hold (fail closed): a named operator; the broker lease is still held and at least 48 h old;
    no live producer holds the batch lock; the run is real; nothing was delivered or recovered (no result zip anywhere
    under the job dir, no late_result, no RESULT / failed custody); and ``stale_check.json`` (Muse ``recover-result
    --stale-check``, at most 2 h old, run >= 2 h after the last send) searched exactly this job's batch id on the leased
    account and shows, per ``_stale_scan_problem``, no result for it. A job with no lane result at all must show the send
    itself: its dispatch receipt (same account) and a real-run ``render_fingerprints.json``. The caller re-runs this gate
    under the film locks, holding the batch lock itself (``holding_batch_lock``: no probe, which would see our own)."""
    if not isinstance(operator, str) or not _STALE_OPERATOR.match(operator):
        return "--operator is required (1-40 of letters, digits, : . _ -; never an e-mail address)", {}
    now_ts = float(now) if now is not None else datetime.now(timezone.utc).timestamp()
    why, lease = _lease_row(broker_db, lease_key)
    if why:
        return why, {}
    if lease.get("state") not in STALE_LEASE_STATES:
        return f"the broker lease is {lease.get('state')}, not held: nothing to close", {}
    leased_at = _positive_epoch(lease.get("leased_at"))
    min_age = STALE_MIN_LEASE_AGE_S   # S5: ``dead_holder_film`` (flag on) = a killed run of this host: 2 h
    if dead_holder_film is not None and not _dead_holder_problem(broker_db, lease_key, dead_holder_film):
        min_age = STALE_DEAD_HOLDER_MIN_AGE_S
    if leased_at is None or now_ts - leased_at < min_age:
        age_h = int((now_ts - leased_at) / 3600) if leased_at is not None else -1
        return f"the lease is only {age_h} h old (a stale close needs >= {int(min_age / 3600)} h)", {}
    account = lease.get("account_id")
    if not isinstance(account, str) or not account:
        return "the lease has no account", {}
    batch_id = str(request["batch_id"])
    if not holding_batch_lock and _batch_lock_held(job_dir.parent / f".{batch_id}.lock"):
        return "the batch lock is held (a producer may still be running)", {}
    lane_present = (job_dir / "lane_result.json").exists()
    sidecars = [batch_dir / "render_fingerprints.json", job_dir / "render_fingerprints.json"]
    if isinstance(lane, dict):
        if lane.get("late_result") is not None or _late_record(lane) is not None:
            return "the lane result carries a late result: use --reconcile-late-result", {}
        for child in lane.get("children") or []:
            if isinstance(child, dict) and child.get("custody") in ("RESULT", "FAILED_TERMINAL"):
                return f"the lane result holds a {child.get('custody')} for {str(child.get('slot_id'))[:60]}", {}
        if lane.get("account_id") != account:
            return "the lane result is for another account than the lease", {}
        sim = _simulation_evidence(lane, sidecars)
        if sim:
            return sim, {}
    else:
        if lane_present:
            return "lane_result.json exists but cannot be used (it is not the same as a missing lane result)", {}
        try:
            receipt = _read_json(batch_dir / _DISPATCH_RECEIPT_NAME)
        except (OSError, ValueError):
            return "no lane result and no readable dispatch receipt: the send itself is not shown", {}
        if not isinstance(receipt, dict) or receipt.get("account_id") != account:
            return "the dispatch receipt is for another account than the lease", {}
        try:
            fingerprints = _read_json(sidecars[0])
        except (OSError, ValueError):
            fingerprints = None
        if not isinstance(fingerprints, dict) or fingerprints.get("simulate") is not False:
            return "render_fingerprints.json does not show a real run (it may be simulated)", {}
        sim = _simulation_evidence({"simulate": False}, sidecars)
        if sim:
            return sim, {}
    kind = str(request.get("kind") or "video")
    zip_name = f"{batch_id}_kf_result.zip" if kind == "stills" else f"{batch_id}_result.zip"
    why = _stale_media_problem(job_dir)
    if why:
        return why, {}
    try:
        raw = (job_dir / STALE_RECORD_NAME).read_bytes()
        rec = json.loads(raw)
    except (OSError, ValueError):
        return f"no readable {STALE_RECORD_NAME} (run Muse pool_runner recover-result --stale-check first)", {}
    if not isinstance(rec, dict) or type(rec.get("schema")) is not int or rec.get("schema") != 1:
        return f"{STALE_RECORD_NAME} has an unknown schema", {}
    if rec.get("status") != "STALE_CHECKED":
        return f"{STALE_RECORD_NAME} does not say STALE_CHECKED", {}
    if rec.get("batch_id") != batch_id or rec.get("result_zip") != zip_name:
        return f"{STALE_RECORD_NAME} is for another batch or result zip", {}
    if rec.get("batch_ids_searched") != [batch_id]:
        return f"{STALE_RECORD_NAME}: the batch ids searched are not exactly this job's batch id", {}
    if rec.get("account_id") != account:
        return f"{STALE_RECORD_NAME} is for another account than the lease", {}
    if rec.get("lane_result_present") is not lane_present:
        return f"{STALE_RECORD_NAME} disagrees on whether a lane result exists", {}
    checked = _positive_epoch(rec.get("checked_epoch"))
    if checked is None or checked > now_ts + 300:
        return f"{STALE_RECORD_NAME} has no usable checked_epoch", {}
    sends = _send_epochs(job_dir, batch_dir, lane)
    if not sends:
        return "no send time found (timings.jsonl prompt_send, dispatch receipt, unconfirmed submission)", {}
    sent, source = max(sends)
    age = checked - sent
    if age < NO_RESULT_MIN_AGE_S:
        return f"the stale check ran only {int(age)} s after the send (needs >= {int(NO_RESULT_MIN_AGE_S)} s)", {}
    if now_ts - checked > STALE_RECORD_MAX_AGE_S:
        return f"{STALE_RECORD_NAME} is too old (more than 2 h): run recover-result --stale-check again", {}
    why, path = _stale_scan_problem(rec, batch_id, min(sends)[0])
    if why:
        return why, {}
    return "", {"record": STALE_RECORD_NAME, "record_sha256": hashlib.sha256(raw).hexdigest(), "path": path,
                "checked_at": str(rec.get("checked_at", ""))[:30], "checked_epoch": checked,
                "send_at": datetime.fromtimestamp(sent, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "send_source": source, "age_s": int(age), "operator": operator, "batch_ids_searched": [batch_id],
                "lease": {"account_id": account, "state": lease.get("state"), "age_s": int(now_ts - leased_at)}}


def _write_stale_audit(job_dir: Path, job: dict[str, Any], evidence: dict[str, Any]) -> str:
    """The audit file of a stale close, written BEFORE anything moves or the lease is released (``""`` = written). It
    records the INTENT to close: a later failure can leave the job open, and the next run overwrites it. The broker's
    ``child_audit`` rows (RECONCILE_STALE) are the record of what was actually settled."""
    doc = {"schema": 1, "action": "RECONCILE_STALE", "operator": evidence.get("operator"), "job": job["job_dir"],
           "job_key": job["job_key"], "lease_key": job["lease_key"],
           "batch_ids_searched": evidence.get("batch_ids_searched"), "record": STALE_RECORD_NAME,
           "record_sha256": evidence.get("record_sha256"), "evidence_path": evidence.get("path"),
           "lease": evidence.get("lease"), "send_at": evidence.get("send_at"), "checked_at": evidence.get("checked_at"),
           "written_at": _now()}
    path = job_dir / STALE_AUDIT_NAME
    tmp = path.with_name(STALE_AUDIT_NAME + ".tmp")
    try:
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"[:200]
    return ""


def _delivered_why(ev: "Evidence", bproblem: str) -> str:
    """D29c: why the batch dir shows ANY sign of delivery or of a problem reading it (a batch receipt, an unknown file,
    an integrity-failed name, an unreadable failed list, a symlink or other evidence problem, a malformed batch
    receipt). An abandon needs a batch dir with nothing in it that could be a result."""
    return ("a batch receipt exists" if ev.batch_receipts else
            f"unknown evidence on disk ({ev.unknown[0][:80]})" if ev.unknown else
            "an integrity-failed name is listed" if ev.failed_names else
            f"the integrity list is unreadable ({ev.failed_problem[:80]})" if ev.failed_problem else
            f"an evidence problem was recorded ({ev.problems[0][:80]})" if ev.problems else
            f"the batch receipt is malformed ({bproblem[:80]})" if bproblem else "")


def _decide_no_result(d: "Decision", slot: dict[str, Any], ctx: "Context", bro: dict[str, Any], custody: Any,
                      has_files: bool, attempt: dict[str, Any] | None, bproblem: str = "") -> "Decision":
    """D29c: one child of ``--reconcile-no-result`` (the job-wide gate already passed). FAILED_TERMINAL /
    NO_RESULT_ABANDONED only when the child has nothing on disk, its broker child is open and was really submitted (or
    already hand-settled with a spend > 0, which agrees), and its film-ledger attempt is neither fenced (proven unsent)
    nor already resolved as something else. Any doubt keeps the child AMBIGUOUS and so the whole reconcile refused."""
    final = bool(bro["final"])
    spent_now = bro.get("spent")
    agrees = (final and bro["outcome"] == "SETTLED" and isinstance(spent_now, (int, float))
              and not isinstance(spent_now, bool) and spent_now > 0)
    why = ("broker child is final and disagrees with the decision "
           f"(outcome {bro['outcome']}, spent {spent_now}; an abandoned send is spent) " if final and not agrees else
           "broker child never left PREPARING" if bro["phase"] == "PREPARING" else
           "broker phase is UNKNOWN (a migrated legacy child proves nothing about the send)" if bro["phase"] == "UNKNOWN" else
           "broker child never passed the pre-Enter check" if bro.get("passed_check") is False else
           "the film ledger is unreadable or invalid" if ctx.ledger is None else
           f"lane custody is {custody}, not AMBIGUOUS" if custody != "AMBIGUOUS"
           and not ((ctx.reconcile_stale or (ctx.reconcile_no_result and ctx.lane_problem == "LANE_RESULT_MISSING"))
                    and ctx.lane is None and custody is None) else
           "a clip, receipt or batch receipt exists for this child" if has_files else
           _delivered_why(ctx.evidence, bproblem) if _delivered_why(ctx.evidence, bproblem) else
           "no film-ledger attempt" if attempt is None else
           "the film-ledger attempt is fenced (proven unsent)" if attempt.get("fenced") is True else
           f"the film-ledger attempt is already RESOLVED as {attempt.get('reason')}"
           if attempt.get("status") == "RESOLVED" and attempt.get("reason") != NO_RESULT_ABANDONED else "")
    if why:
        d.state, d.reason = "AMBIGUOUS", "RECONCILE_REFUSED"
        d.evidence["why"] = why.strip()
        return d
    if agrees:
        d.evidence["broker_already_final"] = {"outcome": bro["outcome"], "spent": float(spent_now), "custody": custody}
    d.state, d.reason = "FAILED_TERMINAL", NO_RESULT_ABANDONED
    d.ledger_status, d.ledger_reason = "RESOLVED", NO_RESULT_ABANDONED
    d.evidence[ctx.abandon_mark] = {**ctx.no_result_evidence, "request_id": slot["request_id"]}
    return d


def _late_batch_failed_entry(
    ctx: "Context",
    slot: dict[str, Any],
    lane_entry: dict[str, Any] | None,
    custody: Any,
    clips: list[Path],
    receipts: list[Path],
    batch_entries: list[dict[str, Any]],
    bproblem: str,
) -> dict[str, Any] | None:
    """D27b: during ``--reconcile-late-result``, accept a slot held AMBIGUOUS / ``RECEIPT_MISSING`` ONLY when the staged
    ``batch_receipt.json`` failed group carries an exact failed row (``slot_id``, ``request_id``, ``batch_id``,
    non-empty failure reason, zero render claims) and neither disk nor any result zip contains media/receipt for it."""
    if not ctx.reconcile_late or lane_entry is None or custody != "AMBIGUOUS" \
            or lane_entry.get("reason") != "RECEIPT_MISSING":
        return None
    sid, batch_id = slot["slot_id"], ctx.request["batch_id"]
    if lane_entry.get("child_key") != slot["child_key"] or lane_entry.get("request_id") != slot["request_id"]:
        return None
    ev = ctx.evidence
    if clips or receipts or bproblem or len(ev.batch_receipts) != 1 or sid in ev.mapped or sid in ev.failed_names:
        return None
    if len(batch_entries) != 1:
        return None
    fe = batch_entries[0]
    if (fe.get("__group") not in _FAILED_GROUPS or _status_class(fe) != "failed"
            or fe.get("slot_id") != sid or fe.get("request_id") != slot["request_id"]
            or not _slot_accepts_shot_id(slot, fe.get("shot_id"), str(ctx.request.get("kind") or "video"))
            or fe.get("__batch_id") != batch_id or fe.get("batch_id") not in (None, batch_id)
            or _render_claim(fe) != ""
            or not str(fe.get("reason") or fe.get("error") or "").strip()):
        return None
    want_stems = {sid.casefold(), f"{sid}_receipt".casefold()}
    exts = _output_exts(ctx.request)
    for zpath in ev.result_zips:
        try:
            if zpath.is_symlink() or not zpath.is_file():
                return None
            with zipfile.ZipFile(zpath) as archive:
                for member in archive.infolist():
                    if member.is_dir():
                        continue
                    low = member.filename.lower()
                    if (low.endswith(exts) or low.endswith("_receipt.json")) \
                            and Path(member.filename).stem.casefold() in want_stems:
                        return None
        except (OSError, zipfile.BadZipFile):
            return None
    return fe


def decide_child(slot: dict[str, Any], ctx: Context) -> Decision:
    request = ctx.request
    d = Decision(slot=slot, state="AMBIGUOUS", reason="")
    sid = slot["slot_id"]
    batch_id = request["batch_id"]
    key = (batch_id, sid, slot["request_id"])

    def ambiguous(reason: str, **evidence: Any) -> Decision:
        d.state, d.reason = "AMBIGUOUS", reason
        d.evidence.update(evidence)
        return d

    if ctx.broker.get("__error__"):
        return ambiguous("BROKER_UNREADABLE", detail=ctx.broker["__error__"])
    bro = ctx.broker.get(slot["child_key"])
    if bro is None or bro.get("__many__"):
        return ambiguous("BROKER_CHILD_MISSING" if bro is None else "BROKER_CHILD_NOT_UNIQUE")
    lane = ctx.lane_children.get(sid, "absent")
    if lane is None:
        return ambiguous("LANE_RESULT_DUPLICATE_SLOT")
    lane_entry = lane if isinstance(lane, dict) else None
    custody = lane_entry.get("custody") if lane_entry else None
    if lane_entry is not None:
        d.evidence["lane_custody"], d.evidence["lane_reason"] = custody, str(lane_entry.get("reason", ""))[:200]
        if lane_entry.get("child_key") not in (None, slot["child_key"]) \
                or lane_entry.get("request_id") not in (None, slot["request_id"]):
            return ambiguous("LANE_IDENTITY_MISMATCH")
        if custody not in LANE_CUSTODY:
            return ambiguous("LANE_CUSTODY_INVALID")
    ev = ctx.evidence
    clips, receipts = ev.clips.get(sid, []), ev.slot_receipts.get(sid, [])
    valid_slots, req_to_slot = _slot_maps(request)
    batch_entries, bproblem = _batch_entries(
        ev, slot, valid_slots=valid_slots, req_to_slot=req_to_slot,
        job_dir=Path(ctx.job["job_dir_path"]), stage_afp=ctx.stage_afp,
    )
    has_files = bool(clips or receipts or batch_entries or bproblem)
    batch_failed = _late_batch_failed_entry(
        ctx, slot, lane_entry, custody, clips, receipts, batch_entries, bproblem,
    )
    effective_custody = "FAILED_TERMINAL" if batch_failed is not None else custody
    d.evidence["broker"] = {"phase": bro["phase"], "outcome": bro["outcome"], "final": bool(bro["final"])}

    attempt: dict[str, Any] | None = None
    if ctx.ledger is not None:
        found = attempts_of_batch(ctx.ledger, batch_id, sid)
        if len(found) > 1:
            return ambiguous("LEDGER_ATTEMPT_DUPLICATE")
        if found:
            attempt = found[0]
            bad = _identity_mismatches(attempt, slot, request)
            if bad:
                return ambiguous("LEDGER_IDENTITY_MISMATCH", fields=bad)
            d.attempt_key, d.attempt_digest = key, attempt_digest(attempt)
            d.evidence["ledger"] = {"status": attempt.get("status"), "reason": attempt.get("reason"),
                                    "fenced": attempt.get("fenced")}

    final = bool(bro["final"])
    if ctx.reconcile_no_result:
        return _decide_no_result(d, slot, ctx, bro, custody, has_files, attempt, bproblem)
    if ctx.reconcile_prepared:
        # backlog R1 (a send made before the lane consulted the broker, D2): only a PREPARING child with an exact RESULT,
        # its files and a PENDING_SEND film-ledger attempt may continue into the normal evidence checks below; anything
        # else is refused (never settle-not-sent, never a FAILED_TERMINAL, never a closed or submitting child)
        # The other shape it settles: a PREPARING child the lane proved NOT_SENT (quota-out / refusal before the Enter)
        # that an older intake left held; it needs the full ``_prepared_not_sent_why`` proof and is settled NOT_SENT after
        # the job-wide all-or-nothing check. A child the broker already closed NOT_SENT goes on to the normal branch.
        sim = _simulation_evidence(ctx.lane, [ctx.evidence.batch_dir / "render_fingerprints.json"])
        crashed_pre = (ctx.lane is None and final and bro["outcome"] == "NOT_SENT"
                       and bro.get("passed_check") is False
                       and not _crashed_before_send_why(
                           Path(ctx.job["job_dir_path"]), request, ev,
                           [ev.batch_dir / "render_fingerprints.json", Path(ctx.job["job_dir_path"]) / "render_fingerprints.json"],
                       ))
        if final and bro["outcome"] == "NOT_SENT" and (not sim or crashed_pre):
            why = ""
        elif custody == "NOT_SENT_PROVEN" and bro["phase"] == "PREPARING" and not final:
            why = sim or _prepared_not_sent_why(ctx, slot, custody, has_files, bro, attempt)
        else:
            why = ("broker child is not PREPARING" if not (bro["phase"] == "PREPARING" and not final) else
                   sim if sim else
                   "lane custody is not RESULT" if custody != "RESULT" else
                   "no clip or receipt on disk" if not has_files else
                   "no film-ledger attempt" if attempt is None else
                   "film-ledger attempt is not PENDING_SEND" if attempt.get("status") != "PENDING_SEND" else "")
        if why:
            return ambiguous("RECONCILE_REFUSED", why=why)
        d.evidence["reconcile_prepared"] = True
        if crashed_pre:
            d.evidence["crashed_before_send"] = True
    if ctx.submitted_reconcile:
        # L47: the lane sent the batch (broker child SUBMITTING, passed the pre-Enter check) but gave up waiting; the
        # result zip was fetched later (late_result.recover_job) and the lane result recomputed. Only an open,
        # submitted child with an exact RESULT custody and its files may continue into the normal evidence checks.
        # D29 (``--reconcile-request-held``) has the same shape: the lane finished (COMPLETED) but the old D26 bug held
        # the job REQUEST_MODIFIED_OR_MISSING, so the broker child is still open and SUBMITTING.
        # A child the broker already closed (hand-settled before this reconcile existed) is accepted only when it agrees
        # with the decision. A failure's spend can only be checked after its receipt and any rejected clip are verified.
        spent_now = bro.get("spent")
        agrees = (final and bro["outcome"] == "SETTLED" and isinstance(spent_now, (int, float))
                  and ((effective_custody == "RESULT" and spent_now > 0) or effective_custody == "FAILED_TERMINAL"))
        if agrees:
            d.evidence["broker_already_final"] = {"outcome": bro["outcome"], "spent": float(spent_now), "custody": effective_custody}
        why = ("broker child is final and disagrees with the decision "
               f"(outcome {bro['outcome']}, spent {bro.get('spent')}, custody {effective_custody})" if final and not agrees else
               "broker child never left PREPARING" if bro["phase"] == "PREPARING" else
               "broker child never passed the pre-Enter check" if bro.get("passed_check") is False else
               "lane custody is neither RESULT nor FAILED_TERMINAL" if effective_custody not in ("RESULT", "FAILED_TERMINAL") else
               "no clip or receipt on disk" if not has_files else
               "a FAILED_TERMINAL child has no slot receipt" if effective_custody == "FAILED_TERMINAL" and not receipts and batch_failed is None else "")
        if why:
            return ambiguous("RECONCILE_REFUSED", why=why)
    # -- the broker committed a NOT_SENT (the only proof): contradictions first --------------------------------------
    if final and bro["outcome"] == "NOT_SENT":
        if custody not in (None, "NOT_SENT_PROVEN") or has_files:
            return ambiguous("CONTRADICTION_NOT_SENT_WITH_EVIDENCE")
        shown = _delivery_evidence(ev)   # Codex r2 R1: a result zip / integrity-failed media is delivery, not a refusal
        if shown:
            return ambiguous("CONTRADICTION_NOT_SENT_WITH_EVIDENCE", detail=shown)
        trace = "" if d.evidence.get("crashed_before_send") else _send_traces(
            Path(ctx.job["job_dir_path"]), ev.batch_dir, request, slot,
        )
        if trace:   # Codex r2 R2: a dispatch receipt / unresolved job-dir entry says the engine got as far as a send
            return ambiguous("CONTRADICTION_NOT_SENT_WITH_EVIDENCE", detail=trace)
        pre_record = (attempt is None and custody == "NOT_SENT_PROVEN" and bro.get("passed_check") is False
                      and (ctx.ledger is not None or ctx.ledger_absent) and _refused_before_record(ctx)
                      and not _send_traces(Path(ctx.job["job_dir_path"]), ev.batch_dir, request, slot))
        if pre_record:   # refused before anything was recorded: there is no attempt to find or to write
            d.evidence["lane_refusal"] = str(lane_entry.get("reason"))
            d.evidence[REFUSAL_PROOF] = True
            d.state, d.reason, d.fenced = "NOT_SENT", "BROKER_COMMITTED_NOT_SENT", True
            return d
        if ctx.ledger is None:
            # a missing/invalid ledger never establishes NOT_SENT: held, loud. The ONE exception is a lane that refused the
            # whole request before it ever wrote the ledger (see ``_lane_refused_before_ledger``): the file is then absent
            # by construction, and nothing is written to it.
            refusal = _lane_refused_before_ledger(ctx, lane_entry, custody, has_files, bro)
            if not refusal:
                d.alarms.append(("LEDGER_UNREADABLE_NOT_SENT", ctx.ledger_problem))
                return ambiguous("FILM_LEDGER_UNREADABLE_OR_INVALID", detail=ctx.ledger_problem)
            d.alarms.append(("LEDGER_ABSENT_LANE_REFUSED", f"{sid}: {ctx.ledger_problem}; lane refused ({refusal}) "
                                                          "before writing it; broker child proven never checked"))
            d.evidence["lane_refusal"] = refusal
            d.state, d.reason, d.fenced = "NOT_SENT", LANE_REFUSED_BEFORE_LEDGER, True
            return d
        if attempt is None and lane_entry is not None:
            d.alarms.append(("LEDGER_ATTEMPT_MISSING", sid))
            return ambiguous("LEDGER_ATTEMPT_MISSING")
        elif attempt is not None and not (attempt.get("status") == "PENDING_SEND"
                                          or (attempt.get("status") == "RESOLVED" and attempt.get("reason") == "NOT_SENT")):
            # the lane publishes PENDING_SEND before Enter; any other status (UNCONFIRMED, RESULT_CORRUPT, ...) says it
            # may have been sent, so a broker NOT_SENT contradicts it (section 10: held, never fenced/rebound)
            return ambiguous("LEDGER_CONTRADICTS_NOT_SENT", status=str(attempt.get("status")))
        d.state, d.reason, d.fenced = "NOT_SENT", "BROKER_COMMITTED_NOT_SENT", True
        d.ledger_status, d.ledger_reason = "RESOLVED", "NOT_SENT"
        return d
    unsent_why = None   # None: the PREPARING + NOT_SENT_PROVEN shape does not apply
    if bro["phase"] == "PREPARING" and not final and custody == "NOT_SENT_PROVEN":
        unsent_why = _prepared_not_sent_why(ctx, slot, custody, has_files, bro, attempt)
    # a fresh film refused before ``record_before_enter`` has no ledger FILE at all: only that fully proven shape goes on
    if ctx.ledger is None and not (ctx.ledger_absent and unsent_why == ""):
        return ambiguous("FILM_LEDGER_UNREADABLE_OR_INVALID", detail=ctx.ledger_problem)
    # -- never passed the pre-Enter check ------------------------------------------------------------------------------
    if unsent_why is not None:
        # quota-out / refusal before the Enter: the broker child never left PREPARING and everything agrees that nothing was
        # sent -> settle it NOT_SENT (terminal, fenced, lease released, no cooldown) instead of holding it AMBIGUOUS
        why = unsent_why
        if not why:
            proof = (f"lane intake {batch_id}: lane NOT_SENT_PROVEN ({str(lane_entry.get('reason', ''))[:60]}), broker child "
                     f"PREPARING and never passed the pre-Enter check, no clip/receipt/dispatch/provider trace for {sid}")
            d.evidence["not_sent_proof"] = proof
            if attempt is None:   # proven only through ``_refused_before_record``
                d.evidence[REFUSAL_PROOF] = True

            def not_sent() -> Decision:
                d.state, d.reason, d.fenced = "NOT_SENT", LANE_NOT_SENT_SETTLED, True
                if attempt is not None:
                    d.ledger_status, d.ledger_reason = "RESOLVED", "NOT_SENT"
                return d

            if ctx.reconcile_prepared:   # all-or-nothing first: the broker settle happens once every child agrees
                d.pending_settle = proof
                return not_sent()
            if not ctx.settle_not_sent:
                return ambiguous("LANE_NOT_SENT_NOT_SETTLED")
            d.pending_settle = proof   # settled by ``_settle_pending`` once the whole batch is decided (never per child)
            d.evidence["demote_reason"] = "LANE_NOT_SENT_NOT_SETTLED"
            return not_sent()
        d.evidence["not_sent_unproven"] = why[:200]
    if bro["phase"] == "PREPARING" and not final and not ctx.reconcile_prepared:
        if lane_entry is not None or has_files or ev.batch_receipts or attempt is not None:
            return ambiguous("CHILD_PREPARING_WITH_EVIDENCE", lane=bool(lane_entry),
                             files=bool(has_files or ev.batch_receipts), attempt=attempt is not None)
        if not ctx.settle_not_sent:
            return ambiguous("NO_ATTEMPT_NOT_SETTLED")
        d.pending_settle = (f"lane intake {batch_id}: no film-ledger attempt and no lane or receipt evidence for "
                            f"{sid} (valid ledger read)")
        d.evidence["demote_reason"] = "NO_ATTEMPT_NOT_SETTLED"
        d.state, d.reason, d.fenced = "NOT_SENT", "SETTLE_NOT_SENT_COMMITTED", True
        return d
    # -- possibly sent: only exact evidence can make it a RESULT or a proven failure -------------------------------------
    # a take outstanding while its shot was re-designed or removed is never registered or settled (contract s5, s10). The
    # mark is read from the lane child AND the job-dir ledger, so it holds even when lane_result.json is lost (custody None).
    # D29b: a submitted-batch reconcile (request-held / late-result) may settle an exact RESULT whose shot was re-designed
    # or removed as SPENT: ``spent_ineligible`` keeps the mark while the full evidence checks below still run, and the
    # child ends INELIGIBLE_SPENT instead of REGISTERED. Any other mark, or any other custody, is held as before.
    spent_ineligible: tuple[str, str] | None = None

    def ineligible_hold(mark: Any, source: str) -> Decision | None:
        nonlocal spent_ineligible
        if custody == "RESULT" and ((ctx.submitted_reconcile and str(mark) in SPENT_INELIGIBLE_MARKS)
                                    or (ctx.supersede_design and str(mark) == SUPERSEDED_MARK)):
            spent_ineligible = spent_ineligible or (str(mark), source)
            return None
        return ambiguous("SLOT_INELIGIBLE_" + str(mark)[:40], ineligible_reason=str(mark)[:40], source=source)

    if custody in (None, "RESULT"):
        lane_mark = lane_entry.get(INELIGIBLE_KEY) if lane_entry else None
        job_mark = ctx.job_marks.get(sid)
        for mark, src in ((lane_mark, "lane_result"), (job_mark, "job_ledger")):   # both sources count (D29b review)
            if mark:
                held_now = ineligible_hold(mark, src)
                if held_now is not None:
                    return held_now
        if ctx.job_marks_problem and custody == "RESULT":
            return ambiguous("JOB_LEDGER_UNREADABLE", detail=ctx.job_marks_problem)
    # the design may have moved after the lane finished (A6-H1): a RESULT is re-checked against the CURRENT film design,
    # with the lane's own predicate (design_check.design_mark), right before it could be registered
    if custody == "RESULT":
        if ctx.design_problem:
            return ambiguous("DESIGN_UNREADABLE", detail=ctx.design_problem)
        live = ctx.design_marks.get(sid)
        if live:
            held_now = ineligible_hold(live, "live_design")
            if held_now is not None:
                return held_now
    if lane_entry is None:
        return ambiguous("LANE_RESULT_MISSING" if ctx.lane is None else "NO_RESULT_IN_BATCH",
                         problem=ctx.lane_problem)
    if effective_custody not in ("RESULT", "FAILED_TERMINAL"):
        return ambiguous("LANE_CUSTODY_" + str(custody))
    if lane_entry.get("child_key") != slot["child_key"] or lane_entry.get("request_id") != slot["request_id"]:
        return ambiguous("LANE_IDENTITY_INCOMPLETE")   # a result needs the exact identity, not an absent field
    # the broker's own record must not contradict a result
    if bro["phase"] == "UNKNOWN" or (final and effective_custody == "RESULT" and bro["outcome"] in BROKER_FAILURE_OUTCOMES) \
            or (final and effective_custody == "FAILED_TERMINAL" and bro["outcome"] == "PASSED"):
        return ambiguous("BROKER_STATE_CONTRADICTS_LANE", phase=bro["phase"], outcome=bro["outcome"])
    if attempt is None:
        d.alarms.append(("LEDGER_ATTEMPT_MISSING", sid))
        return ambiguous("LEDGER_ATTEMPT_MISSING")
    status = attempt.get("status")
    if attempt.get("fenced") is True or attempt.get("result_eligible") is False:
        return ambiguous("LEDGER_ATTEMPT_FENCED_OR_INELIGIBLE")
    resolved_as = attempt.get("reason") if status == "RESOLVED" else None
    resolved_failure = resolved_as in ("FAILED_TERMINAL", RESULT_REJECTED)
    if not (status in RESULT_OK_STATUSES or resolved_as == "RESULT_RECEIVED"
            or (resolved_failure and effective_custody == "FAILED_TERMINAL")):
        return ambiguous("LEDGER_STATUS_" + str(status))
    if ev.failed_problem:
        return ambiguous("INTEGRITY_LIST_UNREADABLE", detail=ev.failed_problem)
    if bproblem:
        return ambiguous(bproblem)
    if batch_failed is not None:
        rec = batch_failed
        receipt_rel = ev.batch_receipts[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix()
        receipt_ref = f"{receipt_rel}#{batch_failed['__group']}"
    else:
        if len(receipts) != 1:
            return ambiguous("RECEIPT_MISSING" if not receipts else "RECEIPT_DUPLICATE_SLOT")
        staged_receipt = ctx.stage_afp / receipts[0].relative_to(Path(ctx.job["job_dir_path"]))
        rec, problem = _parse_receipt(staged_receipt)
        if rec is None:
            return ambiguous(problem)
        receipt_ref = receipts[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix()
    if sid in ev.mapped:
        if _claimed_name(rec) != ev.mapped[sid]:
            if custody == "FAILED_TERMINAL" and clips and _status_class(rec) == "failed":
                return ambiguous("LANE_RECEIPT_DISAGREE")
            return ambiguous("MAPPED_CLIP_DISAGREE", lane=str(ev.mapped[sid])[:80], files=_claimed_name(rec)[:80])
        mapped_low = ev.mapped[sid].lower()
        jdir = Path(ctx.job["job_dir_path"])
        for other_sid, other_recs in ev.slot_receipts.items():
            if other_sid == sid:
                continue
            for op in other_recs:
                orec, _ = _parse_receipt(ctx.stage_afp / op.relative_to(jdir))
                if orec is not None and _claimed_name(orec).lower() == mapped_low:
                    return ambiguous("MAPPED_CLIP_DISAGREE", lane=str(ev.mapped[sid])[:80], files=other_sid[:80])
    proven = _content_identity(ctx, slot, rec, batch_entries, clips)
    if proven is not None:
        rec, batch_entries = proven
        d.evidence["identity_from"] = IDENTITY_FROM_CONTENT
    elif rec.get("request_id") is None:
        proven_sh = _slot_handoff_identity(ctx, slot, rec, batch_entries, clips)
        if proven_sh is not None:
            rec, batch_entries = proven_sh
            d.evidence["identity_from"] = IDENTITY_FROM_SLOT_HANDOFF
    problem = _receipt_problem(rec, slot, request, batch_entries)
    if problem:
        return ambiguous(problem)
    cls = _status_class(rec)
    if cls == "unknown":
        return ambiguous("RECEIPT_STATUS_UNKNOWN", status=str(rec.get("status"))[:40])
    sha = rec.get("sha256")
    if cls == "ok" and (not isinstance(sha, str) or not _SHA.match(sha)):
        return ambiguous("RECEIPT_SHA_MISSING")
    rejected = None
    if cls == "failed" and clips:
        if (custody != "FAILED_TERMINAL" or len(clips) != 1 or not isinstance(sha, str) or not _SHA.fullmatch(sha)
                or _claimed_name(rec) not in ("", clips[0].name)
                or any(entry.get("sha256") not in (None, sha) for entry in batch_entries)):
            return ambiguous("LANE_RECEIPT_DISAGREE")
        rel = clips[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix()
        staged = ctx.stage_afp / rel
        if not staged.is_file() or ctx.stage_shas.get(rel) != sha or sha256_file(staged) != sha:
            return ambiguous("LANE_RECEIPT_DISAGREE")
        rejected = staged
    for entry in batch_entries:   # the batch receipt may say more; it may never say something else
        if entry.get("slot_id") not in (None, sid) or entry.get("request_id") not in (None, slot["request_id"]) \
                or not _slot_accepts_shot_id(slot, entry.get("shot_id"), str(request.get("kind") or "video")) \
                or (cls == "ok" and entry.get("sha256") not in (None, sha)) \
                or (sid in ev.mapped and _claimed_name(entry) not in ("", ev.mapped[sid])) \
                or (_claimed_name(rec) and _claimed_name(entry) not in ("", _claimed_name(rec))) \
                or (entry["__group"] in _FAILED_GROUPS) != (cls == "failed") \
                or (entry.get("status") is not None and _status_class(entry) != cls):
            return ambiguous("BATCH_RECEIPT_CONTRADICTS_SLOT_RECEIPT")
    if ((cls == "failed" and resolved_as == "RESULT_RECEIVED") or (cls == "ok" and resolved_failure)
            or (resolved_as == RESULT_REJECTED and rejected is None)):
        return ambiguous("LEDGER_CONTRADICTS_RECEIPT", ledger_reason=str(resolved_as))
    if cls == "failed":
        if effective_custody != "FAILED_TERMINAL":
            return ambiguous("LANE_RECEIPT_DISAGREE")
        if final and (ctx.submitted_reconcile or rejected is not None):
            expected_spend = bro.get("amount") if rejected is not None else 0.0
            if expected_spend is None or bro["outcome"] != "SETTLED" or bro.get("spent") != expected_spend:
                return ambiguous("RECONCILE_REFUSED" if ctx.submitted_reconcile else "BROKER_STATE_CONTRADICTS_LANE",
                                 why=f"broker child is final with spent {bro.get('spent')}, expected {expected_spend}")
        d.state, d.reason = "FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE"
        d.evidence["receipt_status"] = str(rec.get("status"))[:40]
        d.ledger_status = "RESOLVED"
        d.ledger_reason = RESULT_REJECTED if rejected is not None else "FAILED_TERMINAL"
        failed_receipt = {"request_id": slot["request_id"], "receipt_status": d.evidence["receipt_status"],
                          "receipt": receipt_ref}
        if batch_failed is not None:
            failed_receipt["batch_failed_shots_only"] = True
        if rejected is not None:
            d.quarantine.append((rejected, clips[0].name))
            d.evidence["rejected_clip_sha256"] = failed_receipt["rejected_clip_sha256"] = sha.lower()
        d.evidence["failed_receipt"] = failed_receipt
        if ctx.reconcile_late:
            late = _late_record(ctx.lane)
            late = late if isinstance(late, dict) else {}
            d.reason = "RECEIPT_EXPLICIT_FAILURE_LATE"
            d.evidence["reconcile_late_failed"] = {
                **failed_receipt,
                "result_zip_sha256": str(late.get("result_zip_sha256", ""))[:64]}
        if ctx.reconcile_request_held:
            d.reason = "RECEIPT_EXPLICIT_FAILURE_REQUEST_HELD"
            d.evidence["reconcile_request_held_failed"] = dict(failed_receipt)
        return d
    if custody != "RESULT":
        return ambiguous("LANE_RECEIPT_DISAGREE")
    lane_ev = lane_entry.get("evidence")
    lane_from = lane_ev.get("mapped_from") if isinstance(lane_ev, dict) else None
    if lane_from != ev.mapped.get(sid):   # the lane and the files must tell the same story about an index-named clip
        return ambiguous("MAPPED_CLIP_DISAGREE", lane=str(lane_from)[:80], files=str(ev.mapped.get(sid))[:80])
    if sid in ev.mapped:
        d.evidence["mapped_from"] = ev.mapped[sid]
    if sid in ev.failed_names or Path(ev.mapped.get(sid, "")).stem in ev.failed_names:
        d.quarantine += [(ctx.stage_afp / p.relative_to(Path(ctx.job["job_dir_path"])), p.name) for p in clips]
        return ambiguous("INTEGRITY_FAILED", detail="listed in integrity_failed")
    if len(clips) != 1:
        return ambiguous("CLIP_MISSING" if not clips else "CLIP_DUPLICATE_SLOT")
    rel = clips[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix()
    staged = ctx.stage_afp / rel
    actual = ctx.stage_shas.get(rel)
    if actual != sha or not staged.is_file() or sha256_file(staged) != sha:
        d.quarantine.append((staged, clips[0].name))
        d.alarms.append(("INTEGRITY_FAILED", f"{sid}: clip sha256 != receipt sha256"))
        return ambiguous("INTEGRITY_FAILED", detail="clip sha256 does not equal the receipt's", clip_sha=str(actual)[:12],
                         receipt_sha=str(sha)[:12])
    if staged.stat().st_size == 0:
        return ambiguous("CLIP_EMPTY")
    if spent_ineligible is not None:
        # D29b: delivered, paid for, and exact - but the shot moved on, so the take is never registered (s5, s10): no
        # clip is placed, no take id, no clip sha on the child; the broker child settles as spent (audited post-commit)
        mark, source = spent_ineligible
        d.state, d.reason = "INELIGIBLE_SPENT", "INELIGIBLE_SPENT_" + mark[:40]
        d.ledger_status, d.ledger_reason = "RESOLVED", "INELIGIBLE_SPENT"
        d.evidence["reconcile_ineligible_spent"] = {
            "request_id": slot["request_id"], "sha256": sha, "ineligible_reason": mark[:40], "source": source,
            "receipt": receipts[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix()}
        return d
    d.state, d.reason, d.clip, d.sha = "REGISTERED", "RESULT_EXACT_EVIDENCE", staged, sha
    d.ledger_status, d.ledger_reason = "RESOLVED", "RESULT_RECEIVED"
    if ctx.reconcile_prepared:   # what the audited broker settle later cites (post-commit reads it back from the child)
        d.reason = "RESULT_EXACT_EVIDENCE_RECONCILED"
        d.evidence["reconcile"] = {"request_id": slot["request_id"], "sha256": sha,
                                   "receipt": receipts[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix()}
    if ctx.reconcile_late:   # cited by the audited RECONCILE_LATE_RESULT broker settle (post-commit)
        late = _late_record(ctx.lane)
        late = late if isinstance(late, dict) else {}
        d.reason = "RESULT_EXACT_EVIDENCE_LATE"
        d.evidence["reconcile_late"] = {
            "request_id": slot["request_id"], "sha256": sha,
            "receipt": receipts[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix(),
            "result_zip": str(late.get("result_zip", ""))[:120],
            "result_zip_sha256": str(late.get("result_zip_sha256", ""))[:64],
            "chat_url_source": str(late.get("chat_url_source", ""))[:40]}
    if ctx.reconcile_request_held:   # D29: cited by the audited RECONCILE_REQUEST_HELD broker settle (post-commit)
        d.reason = "RESULT_EXACT_EVIDENCE_REQUEST_HELD"
        d.evidence["reconcile_request_held"] = {
            "request_id": slot["request_id"], "sha256": sha,
            "receipt": receipts[0].relative_to(Path(ctx.job["job_dir_path"])).as_posix(),
            "held_for": str(ctx.held_reasons.get(sid, ""))[:60]}
    return d


# ---- phase B: commit helpers ---------------------------------------------------------------------------------------
def merge_move(src_dir: Path, dst_dir: Path, conflict_dir: Path) -> list[str]:
    """Move every file of ``src_dir`` into ``dst_dir``: the whole directory by one atomic rename when ``dst_dir`` does
    not exist, else file by file (same sha256 already there: kept; a different one: the new file goes to ``conflict_dir``,
    nothing is overwritten or deleted). Returns the conflicting relative paths."""
    if not src_dir.is_dir():
        return []
    if not dst_dir.exists():
        dst_dir.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src_dir, dst_dir)
        return []
    conflicts: list[str] = []
    for src in sorted(p for p in src_dir.rglob("*") if p.is_file()):
        rel = src.relative_to(src_dir)
        dst = dst_dir / rel
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
        elif sha256_file(dst) != sha256_file(src):
            alt = conflict_dir / rel
            alt.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, alt)
            conflicts.append(rel.as_posix())
    return conflicts


def _place_file(src: Path, dst: Path) -> bool:
    """Atomically place ``src`` at ``dst``; False (nothing changed) when ``dst`` exists with other bytes."""
    if dst.exists():
        return sha256_file(dst) == sha256_file(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)
    return True


def _take_file_name(slot: dict[str, Any], suffix: str = ".mp4") -> str:
    return f"{slot['shot_id']}_v{slot['shot_version']}_t{slot['take_index']}{suffix.lower()}"


def _aggregate(states: list[str]) -> str:
    if any(s == "AMBIGUOUS" for s in states):
        return "AMBIGUOUS"
    if any(s == "REGISTERED" for s in states):
        return "REGISTERED"
    if any(s in ("FAILED_TERMINAL", "INELIGIBLE_SPENT") for s in states):
        return "FAILED"
    return "NOT_SENT"


def _history(attempt: dict[str, Any], job_dir: str, status: str, reason: str, note: str = "") -> None:
    history = attempt.setdefault("history", [])
    if not isinstance(history, list):
        return
    entry = {"at": _now(), "by": "afp-intake", "job": job_dir, "status": status, "reason": reason}
    if note:
        entry["note"] = note
    if not any(isinstance(h, dict) and all(h.get(k) == entry[k] for k in ("by", "job", "status", "reason"))
               for h in history):
        history.append(entry)


# ---- the intake ---------------------------------------------------------------------------------------------------
def _same_slot_set(slots: Any, kids: list[dict[str, Any]]) -> bool:
    """D26: the request's slots are the job's children as a SET keyed by slot_id. ``JobStore.children`` is ORDER BY
    slot_id while a batch lists its slots in plan order, so an order compare falsely flags every unsorted batch as
    modified. A duplicate slot_id on either side never matches."""
    if not isinstance(slots, list) or any(not isinstance(s, dict) for s in slots):
        return False
    ids = [s.get("slot_id") for s in slots]
    kid_ids = [k["slot_id"] for k in kids]
    return len(set(ids)) == len(ids) and len(set(kid_ids)) == len(kid_ids) and set(ids) == set(kid_ids)


def _result(job: dict[str, Any], store: JobStore, **extra: Any) -> dict[str, Any]:
    kids = store.children(job["job_key"])
    row = store.find_job(job["job_key"]) or job
    states = [c["state"] for c in kids]
    # a qc-audit DEFERRED behind another writer's project lock is queued (qc/ui stay PENDING), not a defect
    deferred = isinstance(extra.get("post"), dict) and extra["post"].get("qc") == "DEFERRED"
    attention = row["state"] in ("AMBIGUOUS", "ADMITTED", "QUEUED") or any(s == "AMBIGUOUS" for s in states) \
        or bool(extra.get("alarms")) or bool(extra.get("error")) \
        or (not deferred and (row.get("qc_state") in STEP_OPEN or row.get("ui_state") in STEP_OPEN))
    return {"ok": not extra.get("error"), "code": extra.pop("code", "OK" if not attention else "ATTENTION"),
            "reason": extra.pop("reason", ""), "job_key": row["job_key"], "job_dir": row["job_dir"],
            "state": row["state"], "qc_state": row.get("qc_state", ""), "ui_state": row.get("ui_state", ""),
            "changed": extra.pop("changed", False),
            "children": [{"slot_id": c["slot_id"], "state": c["state"], "reason": c["reason"], "take_id": c["take_id"]}
                         for c in kids], "attention": attention, **extra}


def intake_job(ref: str, *, store: JobStore | None = None, broker_db: Path | str | None = None,
               lane_exit_code: int | None = None, settle_broker: bool = True,
               settle_unsent: bool = True, run_muse_steps: bool = True,
               muse_runner: MuseRunner | None = None,
               design_checker: DesignChecker | None = None,
               reconcile_prepared: bool = False,
               lane_stopper: LaneStopper | None = None,
               reconcile_late_result: bool = False,
               kf_checker: "KfChecker | None" = None,
               reconcile_request_held: bool = False,
               reconcile_no_result: bool = False,
               now: float | None = None, qc_scope: str = "full",
               defer_muse_steps: bool = False, reconcile_stale: bool = False, stale_operator: str = "",
               dry_run: bool = False, reconcile_not_delivered: bool = False, declare_lost: bool = False,
               lost_reason: str = "", account_lister: "AccountLister | None" = None,
               vm_receipt_only: bool = False) -> dict[str, Any]:
    """Intake one job (``job_key`` or ``job_dir``): see the module docstring. Returns a JSON-serialisable dict
    (``ok``, ``code``, ``state``, ``children``, ``alarms``, ...); never raises for bad lane files. ``run_muse_steps=False``
    leaves qc-audit / UI projection PENDING; ``defer_muse_steps=True`` (THROUGHPUT_WP1 item 2, the lane runner's
    ``qc_async``) skips only qc-audit / UI projection (halt publication, broker settle and kf_check still run) and, when
    the job still owes one of them, reports ``post.qc = "DEFERRED"`` / ``post.qc_deferred_by = "RUNNER_ASYNC"``: the
    runner runs the plain intake for them later, off the account path; ``muse_runner`` replaces the child-process runner (tests, rehearsal);
    ``lane_stopper`` replaces the stop-all of Muse lanes run on ``HALT_PENDING_UNWRITTEN`` (tests).

    ``reconcile_prepared=True`` (backlog R1, ``lane intake --reconcile-prepared``) is the one audited way to release a job
    that was sent before the lane consulted the broker (D2): its children are all PREPARING at the broker although the
    lane sent them. It re-opens a job held AMBIGUOUS only for ``CHILD_PREPARING_WITH_EVIDENCE`` (or an ADMITTED one) and
    proceeds only if EVERY child is an exact RESULT (lane RESULT custody, receipt + sha256 + clip, film-ledger attempt
    PENDING_SEND, no ineligible mark, design unchanged); otherwise nothing is written (``RECONCILE_REFUSED`` /
    ``RECONCILE_NOT_APPLICABLE``) and the job stays held. The broker children are then settled as spent through the
    audited ``RECONCILE_RESULT`` transition (request id, sha256 and receipt path in the audit row).

    ``reconcile_late_result=True`` (L47, ``lane intake --reconcile-late-result``) re-opens a job held AMBIGUOUS only for
    ``LANE_CUSTODY_AMBIGUOUS`` whose lane result now carries a ``late_result`` record (Muse ``pool_runner
    recover-result``: the result zip fetched from the batch's own chat after the lane gave up waiting) and whose result
    zip on disk still has that sha256. Every child must then be an exact RESULT through the normal evidence checks (open,
    submitted broker child; film-ledger attempt; receipt + sha256 + clip; design unchanged) OR (D27) a FAILED_TERMINAL
    proven by its own failed slot receipt. The broker audits settlements with ``RECONCILE_LATE_RESULT`` or
    ``RECONCILE_LATE_FAILED``. A failure with a hash-proven rejected clip spends its reservation. A failure with no clip
    settles at zero. A child with no receipt keeps the whole job held.

    ``reconcile_request_held=True`` (D29, ``lane intake --reconcile-request-held``) re-opens an AMBIGUOUS job with
    at least one child held for ``REQUEST_HELD_REASONS`` with an empty take_id. The frozen request must pass the sha256,
    batch ID and slot-set checks. The same exact-evidence and spend rules as the late reconcile apply, with broker
    audit actions ``RECONCILE_REQUEST_HELD`` and ``RECONCILE_REQUEST_HELD_FAILED``. A previously registered sibling
    keeps its take and ledger attempt. A previously failed sibling keeps its decision after its evidence is revalidated.

    D29b (both ``--reconcile-request-held`` and ``--reconcile-late-result``): a child that is an exact RESULT (full
    receipt + sha256 + clip evidence, lane RESULT custody) whose ONLY failure is that its shot was re-designed
    (``DESIGN_CHANGED``) or removed (``SHOT_REMOVED``) after the send - on every ineligible-mark source and in the live
    design - is settled as spent WITHOUT being registered: job child state ``INELIGIBLE_SPENT`` (empty take_id, no take
    file, film-ledger attempt RESOLVED), broker audit ``RECONCILE_INELIGIBLE_SPENT`` with the normal per-child spend.
    Its siblings register, the job closes and the lease ends RELEASED. Any other failure (no clip, a mixed reason,
    non-RESULT custody, simulation, identity, sha) still refuses the whole reconcile; a plain intake is unchanged.

    ``reconcile_no_result=True`` (D29c, ``lane intake --reconcile-no-result``) is the audited close for a send that
    never returned anything: the job is AMBIGUOUS and EVERY child is AMBIGUOUS / LANE_CUSTODY_AMBIGUOUS with an empty
    take_id, the lane result has no RESULT / failed custody and no clip, the batch dir (any depth) has no result zip
    and no other evidence, Muse's ``recover-result --discover`` left a CONCLUSIVE NO_RESULT record
    (``no_result_check.json``: same batch / account / zip name, ``chat_url_source`` discovery, at least one Activity task
    scanned, every ``inconclusive`` flag false; a chat-URL check writes none) and that check ran at least 2 h after the
    batch's prompt_send (``timings.jsonl`` / dispatch receipt / unconfirmed submission) - otherwise
    ``RECONCILE_NOT_APPLICABLE``, nothing written. The proof is re-run under the film locks right before anything
    moves (a result recovered in between refuses the whole reconcile). Every child becomes FAILED_TERMINAL / NO_RESULT_ABANDONED
    (evidence: the record and its age); the broker children settle as the normal per-child spend (a send that reached
    prompt_send is spent) under the audited ``RECONCILE_NO_RESULT`` and the lease ends RELEASED. A result that shows up
    AFTERWARDS is never auto-registered: the job is closed, so it needs a new job (a fresh request) to be taken in.

    ``reconcile_stale=True`` (WP S, ``lane intake --reconcile-stale --operator ID``) is the operator's audited close for
    a job whose lease has been held for at least 48 h and whose children are ALL held LANE_CUSTODY_AMBIGUOUS or
    LANE_RESULT_MISSING with no take. Its evidence gate is ``_stale_problem`` (Muse ``recover-result --stale-check``;
    only tasks naming this job's batch id count). The custody result is that of the no-result close
    (FAILED_TERMINAL / NO_RESULT_ABANDONED, spent), the broker audit is ``RECONCILE_STALE`` and
    ``stale_close_audit.json`` is written before anything moves. ``dry_run=True`` (stale only) runs every unlocked gate
    and decision and returns ``DRY_RUN`` without changing the job, the ledger, the takes or the broker.

    A stills job's registered keyframes are then checked against their shot rows (V5, ``kf_check.check_keyframes``;
    ``kf_checker`` replaces it in tests): the result carries ``kf_check`` (per-keyframe PASS / FAIL / NOT_RUN and the
    ``resend`` shot ids), also written to ``<film>/takes/jobs/<job_dir>/kf_check.json``. A FAIL never changes custody (the
    take stays registered); it raises a ``KF_CHECK_FAIL`` alarm and puts the shot on the resend list.

    ``reconcile_not_delivered=True`` (ship2-readiness W1, ``lane intake --reconcile-not-delivered``, with ``dry_run`` for
    the plan only) closes a job held AMBIGUOUS / LANE_CUSTODY_AMBIGUOUS whose batch provably never reached Muse: evidence
    (a) VM receipts saying the handoff input is missing, or (b) ``user_attachment_card: false`` and no result card ever
    found (``_not_delivered_proof``). Without it ``RECONCILE_NOT_APPLICABLE``, nothing written. Children become NOT_SENT,
    the attempts RESOLVED/NOT_SENT (fenced), the broker children settle at 0 (``RECONCILE_NOT_DELIVERED``). The plain
    first intake does the same for evidence (a) only, behind ``lane_stability_v1``.

    W3: the same command also takes a job whose children are ALL held ``SLOT_INELIGIBLE_DESIGN_CHANGED``: each must be
    an exact RESULT; it closes INELIGIBLE_SPENT (superseded: paid render, files kept, never registered). The plain first
    intake does that by itself behind ``lane_stability_v1``.

    ``declare_lost=True`` with ``lost_reason`` (ship2-readiness W2, ``lane intake --declare-lost --reason "..."``,
    ``dry_run`` for the plan) closes a job held AMBIGUOUS whose account was removed: it must be absent from Muse's
    accounts.json (``account_lister`` replaces the probe in tests) and from the lease pool, and nothing of a render may
    be on disk (``_lost_problem``). Children become FAILED_TERMINAL / DECLARED_LOST, the attempts RESOLVED/LOST (not a
    paid render), the broker children settle at 0 (``RECONCILE_DECLARED_LOST``).

    ``qc_scope='wave'`` (WP-S1, ``lane intake --qc-scope wave``) runs the qc-audit step on the job's own shots only
    (Muse ``qc-audit --shots``, a timeout sized to the shots) and does not mark siblings' qc as covered; the default
    ``'full'`` is the project-wide audit as before."""
    if qc_scope not in QC_SCOPES:
        raise ValueError(f"qc_scope must be one of {QC_SCOPES}, not {qc_scope!r}")
    if qc_scope == "wave":
        muse_runner = WaveScopedRunner(muse_runner or run_muse_cli)
    if sum(map(bool, (reconcile_prepared, reconcile_late_result, reconcile_request_held, reconcile_no_result,
                      reconcile_stale, reconcile_not_delivered, declare_lost))) > 1:
        return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "changed": False,
                "reason": "--reconcile-prepared, --reconcile-late-result, --reconcile-request-held, "
                          "--reconcile-no-result, --reconcile-stale, --reconcile-not-delivered and --declare-lost "
                          "are exclusive"}
    lost_reason = " ".join(str(lost_reason or "").split())[:LOST_REASON_MAX]
    if declare_lost != bool(lost_reason):
        return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "changed": False,
                "reason": "--declare-lost and a non-empty --reason go together"}
    if reconcile_stale and not dry_run and not STALE_LIVE_CLOSE_ENABLED:
        return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "changed": False,
                "reason": "the live --reconcile-stale close is disabled until its review has no High finding; "
                          "--dry-run is allowed"}
    if dry_run and not (reconcile_stale or reconcile_not_delivered or declare_lost):
        # a silently ignored flag would turn a rehearsal into the real intake
        return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "changed": False,
                "reason": "--dry-run applies to --reconcile-stale, --reconcile-not-delivered and --declare-lost only"}
    reconciling = (reconcile_prepared or reconcile_late_result or reconcile_request_held or reconcile_no_result
                   or reconcile_stale or reconcile_not_delivered or declare_lost)
    store = store or JobStore()
    job = store.find_job(ref)
    if job is None:
        return {"ok": False, "code": "NOT_FOUND", "reason": f"no job {ref!r}"}
    broker_db = Path(broker_db) if broker_db else default_db_path()
    if (reconcile_prepared and (job["state"] in ("QUEUED", "ADMITTED") or _held_broker_child_missing(store, job)))             or (job["state"] == "ADMITTED" and not reconcile_late_result and not reconcile_request_held
                and not reconcile_no_result and not reconcile_stale and not reconcile_not_delivered and not declare_lost
                and _never_started_fenced(store, job, broker_db)):
        out = _settle_never_started(store, job, broker_db)
        if out is not None:
            return out
    if job["state"] == "QUEUED":
        return {"ok": False, "code": "JOB_NOT_ADMITTED", "reason": f"{job['job_key']} has no batch_request.json yet "
                                                                 f"(prepare it again)"}
    job_dir = Path(job["job_dir_path"])
    afp_root, muse_film = Path(job["film_root"]), Path(job["muse_film"])
    if lane_exit_code is None:
        lane_exit_code = job["lane_exit_code"]
    reopen = False
    if reconcile_prepared:
        if job["state"] == "AMBIGUOUS":
            bad = [f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in store.children(job["job_key"])
                   if not (k["state"] == "AMBIGUOUS" and k["reason"] == "CHILD_PREPARING_WITH_EVIDENCE"
                           and not k["take_id"])]
            if bad:
                return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"],
                        "state": job["state"], "changed": False,
                        "reason": "a reconcile re-opens only a job whose children are ALL held for "
                                  "CHILD_PREPARING_WITH_EVIDENCE: " + ", ".join(bad)[:300]}
            reopen = True
        elif job["state"] != "ADMITTED":
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": f"job is {job['state']}: nothing to reconcile"}
    if reconcile_late_result:
        kids_now = store.children(job["job_key"])
        bad = [f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in kids_now
               if not (k["state"] == "AMBIGUOUS" and k["reason"] in LATE_RESULT_OPEN_REASONS and not k["take_id"])]
        if job["state"] != "AMBIGUOUS" or bad or not kids_now:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False,
                    "reason": "a late-result reconcile re-opens only an AMBIGUOUS job whose children are ALL held for "
                              + " / ".join(LATE_RESULT_OPEN_REASONS) + (": " + ", ".join(bad)[:300] if bad else "")}
        reopen = True
    if reconcile_no_result:   # D29c: the same job gate as the late reconcile; the evidence gate runs in phase A
        kids_now = store.children(job["job_key"])
        bad = [f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in kids_now
               if not (k["state"] == "AMBIGUOUS" and k["reason"] in LATE_RESULT_OPEN_REASONS and not k["take_id"])]
        if job["state"] != "AMBIGUOUS" or bad or not kids_now:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False,
                    "reason": "a no-result reconcile closes only an AMBIGUOUS job whose children are ALL held for "
                              + " / ".join(LATE_RESULT_OPEN_REASONS) + (": " + ", ".join(bad)[:300] if bad else "")}
        reopen = True
    superseding = False
    if reconcile_not_delivered:   # W1: a job already held; the evidence gate runs in phase A
        kids_now = store.children(job["job_key"])
        superseding = bool(kids_now) and all(   # W3: the whole job held only because the design moved on
            k["state"] == "AMBIGUOUS" and k["reason"] == SUPERSEDED_HELD_REASON and not k["take_id"] for k in kids_now)
        bad = [] if superseding else [
            f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in kids_now
            if not (k["state"] == "AMBIGUOUS" and k["reason"] in NOT_DELIVERED_OPEN_REASONS and not k["take_id"])]
        if job["state"] != "AMBIGUOUS" or bad or not kids_now:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False,
                    "reason": "a not-delivered reconcile re-opens only an AMBIGUOUS job whose children are ALL held for "
                              + " / ".join(NOT_DELIVERED_OPEN_REASONS) + " (an ADMITTED job: run the plain intake first)"
                              + (": " + ", ".join(bad)[:300] if bad else "")}
        reopen = True
    if declare_lost:   # W2: a job already held; the account and disk gates run below
        kids_now = store.children(job["job_key"])
        bad = [f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in kids_now
               if not (k["state"] == "AMBIGUOUS" and k["reason"] in DECLARED_LOST_OPEN_REASONS and not k["take_id"])]
        if job["state"] != "AMBIGUOUS" or bad or not kids_now:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False,
                    "reason": "--declare-lost closes only an AMBIGUOUS job whose children are ALL held for "
                              + " / ".join(DECLARED_LOST_OPEN_REASONS) + " (an ADMITTED job: run the plain intake first)"
                              + (": " + ", ".join(bad)[:300] if bad else "")}
        why = _account_gone_problem(str(job["account_id"] or ""), broker_db, account_lister)
        if why:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": "--declare-lost needs a removed account: " + why}
        reopen = True
    held_reasons: dict[str, str] = {}
    registered_siblings: set[str] = set()
    if reconcile_request_held:   # D29: the gate; the request itself is re-checked below (phase A) before anything is read
        kids_now = store.children(job["job_key"])
        def held_child(k: dict[str, Any]) -> bool:
            return k["state"] == "AMBIGUOUS" and k["reason"] in REQUEST_HELD_REASONS and not k["take_id"]

        registered_siblings = {k["slot_id"] for k in kids_now
                               if (k["state"], k["reason"]) == REQUEST_HELD_REGISTERED_SIBLING and k["take_id"]}
        bad = [f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in kids_now
               if not (held_child(k) or k["slot_id"] in registered_siblings
                       or ((k["state"], k["reason"]) == REQUEST_HELD_SETTLED_SIBLING and not k["take_id"]))]
        if job["state"] != "AMBIGUOUS" or bad or not any(held_child(k) for k in kids_now):
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False,
                    "reason": "a request-held reconcile needs an AMBIGUOUS job with a child held for "
                              + " / ".join(REQUEST_HELD_REASONS) + " and any other children already decided by exact "
                              "result evidence or explicit failure" + (": " + ", ".join(bad)[:300] if bad else "")}
        held_reasons = {k["slot_id"]: k["reason"] for k in kids_now}
        reopen = True
    if reconcile_stale:   # WP S: before the "already intaken" path, so a decided job is refused, not reported as fine
        kids_now = store.children(job["job_key"])
        bad = [f"{k['slot_id']}:{k['state']}/{k['reason']}" for k in kids_now
               if not (k["state"] == "AMBIGUOUS" and k["reason"] in STALE_OPEN_REASONS and not k["take_id"])]
        if job["state"] != "AMBIGUOUS" or bad or not kids_now:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False,
                    "reason": "a stale close takes only an AMBIGUOUS job whose children are ALL held for "
                              + " / ".join(STALE_OPEN_REASONS) + (": " + ", ".join(bad)[:300] if bad else "")}
        reopen = True
    if job["state"] != "ADMITTED" and not reopen:   # decided: never re-decide, only finish the post-commit steps
        out = _post_commit(job, store, broker_db, lane_exit_code, settle_broker, afp_root, None, [],
                           run_muse_steps=run_muse_steps, muse_runner=muse_runner, lane_stopper=lane_stopper,
                        defer_muse_steps=defer_muse_steps)
        return _result(job, store, changed=False, post=out, alarms=[], note="already intaken")

    # -- A: the frozen request and the lane's files (no lock) ---------------------------------------------------------
    request_path = job_dir / "batch_request.json"
    try:
        raw = request_path.read_bytes()
        request = json.loads(raw)
        request_ok = sha256_text_bytes(raw) == job["request_sha256"]
    except (OSError, ValueError):
        request, request_ok = None, False
    kids = store.children(job["job_key"])
    if not isinstance(request, dict) or not request_ok or request.get("batch_id") != job["job_dir"] \
            or not _same_slot_set(request.get("slots"), kids):
        if reconciling:   # a reconcile never takes the writing REQUEST_MODIFIED_OR_MISSING branch
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": "batch_request.json is missing, unreadable, modified (sha256) or does "
                                                "not match the job's batch and slots: nothing to reconcile"}
        decisions = [Decision(slot={"slot_id": k["slot_id"], "child_key": k["child_key"], "shot_id": k["shot_id"],
                                    "shot_version": k["shot_version"], "take_index": k["take_index"],
                                    "request_id": k["request_id"], "input_digest": k["input_digest"]},
                              state="AMBIGUOUS", reason="REQUEST_MODIFIED_OR_MISSING") for k in kids]
        return _commit_only_ambiguous(job, store, decisions, lane_exit_code, broker_db, afp_root, settle_broker,
                                      run_muse_steps, muse_runner, lane_stopper, defer_muse_steps=defer_muse_steps)
    lane, lane_problem, lane_children = read_lane_result(job_dir, request)
    if reconcile_late_result:
        why = _late_result_problem(lane, job_dir / "BATCHES_V2" / request["batch_id"])
        if why:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": "a late-result reconcile needs a recovered result: " + why}
    if reconciling and not ((reconcile_stale or declare_lost) and lane is None):   # no lane at all: their gate decides
        # never register or settle as spent from a simulated (or unproven) run; everything above was read-only and
        # nothing below (discover, staging) has run yet
        sidecars = [job_dir / "BATCHES_V2" / request["batch_id"] / "render_fingerprints.json",
                    job_dir / "render_fingerprints.json"]
        lane_for_sim = ({"simulate": False}
                        if (reconcile_no_result and lane is None and lane_problem == "LANE_RESULT_MISSING"
                            and not (job_dir / "lane_result.json").is_symlink())
                        else lane)
        sim = _simulation_evidence(lane_for_sim, sidecars)
        if sim and reconcile_prepared and lane is None:
            pre_ev = discover(job_dir, request)
            bro_pre = read_broker_children(broker_db, job["lease_key"], [s["child_key"] for s in request["slots"]])
            if (not bro_pre.get("__error__")
                    and all(isinstance(bro_pre.get(s["child_key"]), dict)
                            and bro_pre[s["child_key"]].get("final")
                            and bro_pre[s["child_key"]].get("outcome") == "NOT_SENT"
                            and bro_pre[s["child_key"]].get("passed_check") is False
                            for s in request["slots"])
                    and not _crashed_before_send_why(job_dir, request, pre_ev, sidecars)):
                sim = ""
        if sim:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": "a reconcile needs a real run: " + (lane_problem or sim)}
    no_result_ev: dict[str, Any] = {}
    if reconcile_no_result:   # D29c: the evidence gate (the Muse NO_RESULT check, its age after the send, nothing delivered)
        why, no_result_ev = _no_result_problem(job_dir, request, lane, lane_problem,
                                               job_dir / "BATCHES_V2" / request["batch_id"], now)
        if why:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": "a no-result reconcile needs proof that nothing came back: " + why}
    if reconcile_stale:   # WP S: its own evidence gate
        why, no_result_ev = _stale_problem(job_dir, request, lane, job_dir / "BATCHES_V2" / request["batch_id"],
                                           broker_db=broker_db, lease_key=job["lease_key"], operator=stale_operator,
                                           now=now, dead_holder_film=(Path(job["film_root"]) if lane_stability_on(
                                               Path(job["muse_film"])) else None))
        if why:
            return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                    "changed": False, "reason": "a stale close is refused: " + why}
    t_stage = _clock()
    ev = discover(job_dir, request)
    stage_tag = f"{job['job_dir']}.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    stage_muse = muse_film / ".staging" / stage_tag
    stage_afp = afp_root / ".staging" / stage_tag
    try:
        shas = stage(job_dir, ev, (stage_muse, stage_afp))
    except OSError as exc:
        for root in (stage_muse, stage_afp):
            shutil.rmtree(root, ignore_errors=True)
        _intake_timing(muse_film, "intake_stage", t_stage, "FAILED", job=job["job_dir"])
        return {"ok": False, "code": "STAGING_FAILED", "reason": f"{type(exc).__name__}: {exc}"[:300],
                "job_key": job["job_key"], "state": job["state"], "changed": False}
    try:
        if reconcile_request_held and "BATCH_RECEIPT_MALFORMED" in held_reasons.values():
            bwhy = _malformed_batch_receipt_reconcile_problem(
                afp_root, job_dir, job["job_dir"], request, ev,
                stage_afp=stage_afp, stage_shas=shas,
            )
            if bwhy:
                return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"], "state": job["state"],
                        "changed": False, "reason": "a request-held reconcile for BATCH_RECEIPT_MALFORMED refused: " + bwhy}
        ledger_absent = False
        try:
            ledger, ledger_problem = read_ledger(muse_film), ""
        except LedgerAbsent as exc:
            ledger, ledger_problem, ledger_absent = None, str(exc), True
        except LedgerError as exc:
            ledger, ledger_problem = None, str(exc)
        broker = read_broker_children(broker_db, job["lease_key"], [s["child_key"] for s in request["slots"]])
        job_marks, job_marks_problem = read_job_marks(job_dir)
        results = [{"slot_id": s["slot_id"], "shot_id": s["shot_id"], "digest": s.get("input_digest")}
                   for s in request["slots"]
                   if s["slot_id"] not in registered_siblings and isinstance(lane_children.get(s["slot_id"]), dict)
                   and lane_children[s["slot_id"]].get("custody") == "RESULT"]
        _intake_timing(muse_film, "intake_stage", t_stage, "OK", job=job["job_dir"], files=len(shas))
        t_design = _clock()
        design_marks, design_problem = (design_checker or run_design_check)(muse_film, results) if results else ({}, "")
        _intake_timing(muse_film, "intake_design_check", t_design, "FAILED" if design_problem else "OK",
                       job=job["job_dir"], results=len(results))
        # the plain first intake closes by itself only behind lane_stability_v1 (W1 evidence (a), W3 superseded results)
        automatic = not reconciling and job["state"] == "ADMITTED" and lane_stability_on(muse_film)
        ctx = Context(request=request, job=job, lane=lane, lane_problem=lane_problem, lane_children=lane_children,
                      supersede_design=automatic or superseding, reconcile_superseded=superseding,
                      evidence=ev, stage_afp=stage_afp, stage_shas=shas, ledger=ledger, ledger_problem=ledger_problem,
                      broker=broker, broker_db=broker_db, settle_not_sent=settle_unsent, ledger_absent=ledger_absent,
                      job_marks=job_marks, job_marks_problem=job_marks_problem,
                      design_marks=design_marks, design_problem=design_problem, reconcile_prepared=reconcile_prepared,
                      reconcile_late=reconcile_late_result, reconcile_request_held=reconcile_request_held,
                      reconcile_no_result=reconcile_no_result or reconcile_stale, no_result_evidence=no_result_ev,
                      no_result_now=now, reconcile_stale=reconcile_stale, stale_operator=stale_operator,
                      held_reasons=held_reasons, reconcile_not_delivered=reconcile_not_delivered and not superseding,
                      declare_lost=lost_reason, vm_receipt_only=vm_receipt_only)
        slots = [{**s, "slot_id": s["slot_id"]} for s in request["slots"]]
        # W1: a whole batch proven not delivered. The explicit command takes evidence (a) or (b); the plain first intake
        # takes (a) only, behind lane_stability_v1, and falls back to the normal decisions on any disagreement.
        decisions: list[Decision] = []
        if ctx.reconcile_not_delivered or automatic:
            proof, why = _not_delivered_proof(job_dir, request, lane, ev, lambda p: stage_afp / p.relative_to(job_dir),
                                              allow_no_card=ctx.reconcile_not_delivered and not ctx.vm_receipt_only,
                                              now=now)
            if proof:
                decisions = [_decide_not_delivered(s, ctx, proof[s["slot_id"]]) for s in slots]
                if automatic and any(d.state != "NOT_SENT" for d in decisions):
                    decisions = []
                ctx.closed_not_delivered = bool(decisions)
            elif ctx.reconcile_not_delivered:
                return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"],
                        "state": job["state"], "changed": False,
                        "reason": ("the batch is not proven undelivered: " + why)[:600]}
        if declare_lost:
            why = _lost_problem(job_dir, request, lane, ev, lambda p: stage_afp / p.relative_to(job_dir))
            if why:
                return {"ok": False, "code": "RECONCILE_NOT_APPLICABLE", "job_key": job["job_key"],
                        "state": job["state"], "changed": False, "reason": ("--declare-lost is refused: " + why)[:600]}
            decisions = [_decide_lost(s, ctx) for s in slots]
        if not decisions:
            decisions = [Decision(s, *REQUEST_HELD_REGISTERED_SIBLING) if s["slot_id"] in registered_siblings
                         else decide_child(s, ctx) for s in slots]
        settled: list[str] = []
        if reconciling:
            held = _reconcile_held(ctx, decisions)
            refused = "a reconcile settles a job only when every child is an exact RESULT (a late reconcile also: or a receipt-proven failure) or every child is proven NOT_SENT; held: " + ", ".join(held)[:300] if held else ""
            if dry_run and not held and superseding:
                return {"ok": True, "code": "DRY_RUN", "would_close": True, "changed": False, "job_key": job["job_key"],
                        "state": job["state"],
                        "plan": [f"{d.slot['slot_id']}: child -> INELIGIBLE_SPENT (superseded, result kept, never "
                                 f"registered), film ledger -> RESOLVED/INELIGIBLE_SPENT, broker child settled at its "
                                 f"normal spend" for d in decisions],
                        "reason": "dry run: the superseded close would apply; nothing was changed"}
            if dry_run and not held and ctx.reconcile_not_delivered:
                return {"ok": True, "code": "DRY_RUN", "would_close": True, "changed": False, "job_key": job["job_key"],
                        "state": job["state"], "evidence": _evidence_used(decisions),
                        "plan": [f"{d.slot['slot_id']}: child -> NOT_SENT, film ledger -> RESOLVED/NOT_SENT (fenced), "
                                 + ("broker child already closed at 0" if ctx.broker[d.slot["child_key"]]["final"]
                                    else "broker child settled at spent 0") for d in decisions],
                        "reason": "dry run: the not-delivered close would apply; nothing was changed"}
            if dry_run and not held and declare_lost:
                return {"ok": True, "code": "DRY_RUN", "would_close": True, "changed": False, "job_key": job["job_key"],
                        "state": job["state"],
                        "plan": [f"{d.slot['slot_id']}: child -> FAILED_TERMINAL/{DECLARED_LOST}, film ledger -> "
                                 f"RESOLVED/{LEDGER_LOST} (fenced), broker child "
                                 + ("already closed at 0" if ctx.broker[d.slot["child_key"]]["final"]
                                    else "settled at spent 0") for d in decisions],
                        "reason": "dry run: the declared-lost close would apply; nothing was changed"}
            if dry_run and not held:   # stop before the first write to the job, the ledger, the takes or the broker
                return {"ok": True, "code": "DRY_RUN", "would_close": True, "changed": False, "job_key": job["job_key"],
                        "state": job["state"], "path": no_result_ev.get("path"),
                        "record_sha256": no_result_ev.get("record_sha256"), "lease": no_result_ev.get("lease"),
                        "children": {d.slot["slot_id"]: d.reason for d in decisions},
                        "reason": "dry run: the stale close would apply; nothing was changed"}
            if not held:   # every child agrees: only now the broker settle of the proven-unsent children (audited, idempotent)
                failed = []
                for d in decisions:
                    if d.pending_settle:
                        out = broker_api.settle_not_sent(d.slot["child_key"], d.pending_settle, lease_key=job["lease_key"],
                                                         db=broker_db)
                        if out.get("ok"):
                            settled.append(d.slot["slot_id"])
                        else:
                            failed.append(f"{d.slot['slot_id']}:{out.get('code')}")
                if failed:
                    refused = "the broker refused to settle NOT_SENT (the child may have moved on): " + ", ".join(failed)
                    if settled:   # a partial run: earlier settles are committed (fenced, final); a re-run is idempotent
                        refused += (f"; ALREADY settled NOT_SENT in the broker: {', '.join(settled)} (the job is unchanged; "
                                    f"re-run the reconcile)")
            if refused:   # all-or-nothing for the job: no file moves, no job write
                return {"ok": False, "code": "RECONCILE_REFUSED", "job_key": job["job_key"], "state": job["state"],
                        "changed": bool(settled), "settled_not_sent": settled, "reason": refused[:400]}
        else:
            settled, _held = _settle_pending(decisions, job["lease_key"], broker_db)
        alarms: list[tuple[str, str]] = [("UNKNOWN_EVIDENCE", u) for u in ev.unknown] + \
            [("EVIDENCE_PROBLEM", p) for p in ev.problems]
        if lane is not None and "lease_token" in json.dumps(lane):
            alarms.append(("TOKEN_FIELD_IN_LANE_RESULT", "lane_result.json carries a lease_token field"))

        # -- B: commit (film_lock -> film ledger lock; no broker call) --------------------------------------------------------
        from film_pipeline.production.runtime import WriterBusy, film_lock
        t_commit, commit_status = _clock(), "FAILED"
        try:
            hold = (_stale_batch_hold(job_dir.parent / f".{request['batch_id']}.lock")
                    if reconcile_stale or declare_lost or ctx.closed_not_delivered else nullcontext())
            with hold, film_lock(afp_root, timeout_s=30.0):
                with film_ledger_lock(muse_film):
                    _commit(job, request, ctx, decisions, ledger, alarms, store, lane, lane_exit_code, afp_root, muse_film,
                            stage_muse, stage_afp, design_checker, reopen=reopen)
            commit_status = "OK"
        except ReconcileRefused as exc:
            return {"ok": False, "code": "RECONCILE_REFUSED", "reason": _after_settle(str(exc), settled)[:400],
                    "job_key": job["job_key"], "state": job["state"], "changed": bool(settled),
                    "settled_not_sent": settled}
        except WriterBusy as exc:
            return {"ok": False, "code": "FILM_BUSY", "reason": _after_settle(str(exc), settled)[:400],
                    "job_key": job["job_key"], "state": job["state"], "changed": bool(settled), "settled_not_sent": settled}
        except TimeoutError as exc:
            return {"ok": False, "code": "LEDGER_LOCK_BUSY", "reason": _after_settle(str(exc), settled)[:400],
                    "job_key": job["job_key"], "state": job["state"], "changed": bool(settled), "settled_not_sent": settled}
        finally:   # wall includes the film / ledger lock waits (WriterBusy / TimeoutError end here as FAILED)
            _intake_timing(muse_film, "intake_commit", t_commit, commit_status, job=job["job_dir"])
        # -- C: post-commit (no lock) -------------------------------------------------------------------------------------
        fresh = store.find_job(job["job_key"]) or job
        post = _post_commit(fresh, store, broker_db, lane_exit_code, settle_broker, afp_root, lane, decisions,
                            run_muse_steps=run_muse_steps, muse_runner=muse_runner, lane_stopper=lane_stopper,
                            defer_muse_steps=defer_muse_steps)
    finally:
        for root in (stage_muse, stage_afp):
            shutil.rmtree(root, ignore_errors=True)
    extra: dict[str, Any] = {}
    if request.get("kind") == "stills" and (not registered_siblings or any(d.take_id for d in decisions)):
        t_kf = _clock()
        extra["kf_check"] = _keyframe_check(job, store, afp_root, muse_film, decisions, kf_checker, registered_siblings)
        _intake_timing(muse_film, "intake_kf_check", t_kf, str(extra["kf_check"].get("status") or ""),
                       job=job["job_dir"], resend=len(extra["kf_check"].get("resend") or []))
        if extra["kf_check"]["resend"]:
            alarms.append(("KF_CHECK_FAIL", "resend " + ", ".join(extra["kf_check"]["resend"])))
    project_events_safely(store, afp_root, job["film_id"])
    # the ONLY release of a re-send on another account: the slots THIS intake proved refused before anything was recorded.
    # Not stored: a later "already intaken" call does not repeat it (the runner then does not re-route: fail closed).
    refused_unsent = [d.slot["slot_id"] for d in decisions if d.state == "NOT_SENT" and d.evidence.get(REFUSAL_PROOF)]
    if refused_unsent:
        extra["refused_unsent"] = refused_unsent
    if _evidence_used(decisions):
        extra["evidence"] = _evidence_used(decisions)
    out = _result(job, store, changed=True, post=post, alarms=[{"code": c, "detail": d} for c, d in alarms] +
                  [{"code": c, "slot_id": d.slot["slot_id"], "detail": x} for d in decisions for c, x in d.alarms],
                  **extra)
    if (reconcile_stale or declare_lost) and post.get("broker_settle_failures"):   # the operator must not read it as done
        what = "; ".join(post["broker_settle_failures"])[:300]
        out.update(ok=False, code="STALE_CLOSE_SETTLE_FAILED" if reconcile_stale else "DECLARE_LOST_SETTLE_FAILED",
                   reason=f"the job is decided but the broker's books do not match the close ({what}): check the lease, "
                          f"then finish with 'lane intake --job {job['job_key']}'")
    return out


def _keyframe_check(job: dict[str, Any], store: JobStore, afp_root: Path, muse_film: Path,
                    decisions: list[Decision], kf_checker: "KfChecker | None",
                    registered_siblings: set[str]) -> dict[str, Any]:
    """V5: check the registered keyframes of a stills job; record the verdicts and the resend list (``kf_check.json``
    in the job's AFP evidence dir and a ``KF_CHECK`` event). Never raises: a broken check is NOT_RUN."""
    from film_pipeline.agentic.kf_check import NOT_RUN, check_keyframes
    from film_pipeline.production.runtime import atomic_json
    items = [{"slot_id": d.slot["slot_id"], "shot_id": d.slot["shot_id"], "take_id": d.take_id,
              "path": str(afp_root / "takes" / _take_file_name(d.slot, d.clip.suffix))}
             for d in decisions if d.state == "REGISTERED" and d.take_id and d.clip is not None]
    try:
        out = (kf_checker or check_keyframes)(muse_film, items) if items else             {"status": NOT_RUN, "reason": "NO_REGISTERED_KEYFRAME", "results": [], "resend": []}
        out.setdefault("resend", [])
        out.setdefault("corrections", {})
    except Exception as exc:   # noqa: BLE001 - a broken check must not break the intake; it is reported as NOT_RUN
        out = {"status": NOT_RUN, "reason": f"CHECK_ERROR: {type(exc).__name__}: {exc}"[:300], "results": [],
               "resend": [], "corrections": {}}
    out["checked_at"] = _now()
    path = afp_root / "takes" / "jobs" / job["job_dir"] / "kf_check.json"
    if registered_siblings:
        _merge_sibling_keyframes(out, path, registered_siblings - {i["slot_id"] for i in items})
    try:
        atomic_json(path, out)
        out["report_path"] = str(path)
    except OSError as exc:
        out["report_error"] = f"{type(exc).__name__}: {exc}"[:200]
    counts: dict[str, int] = {}
    for r in out.get("results") or []:
        counts[r.get("verdict", NOT_RUN)] = counts.get(r.get("verdict", NOT_RUN), 0) + 1
    _job_event(store, job, "KF_CHECK", state=out["status"], reason=out.get("reason", ""),
               payload={"verdicts": counts, "resend": out["resend"]})
    return out


def _merge_sibling_keyframes(out: dict[str, Any], path: Path, slots: set[str]) -> None:
    """Carry forward verdicts for siblings already registered by this job."""
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(previous, dict) or not isinstance(previous.get("results"), list):
        return
    rows = [r for r in previous["results"] if isinstance(r, dict) and isinstance(r.get("slot_id"), str)
            and r["slot_id"] in slots]
    if not rows:
        return
    out["results"] = rows + (out.get("results") or [])
    shots = {r["shot_id"] for r in rows if isinstance(r.get("shot_id"), str)}
    resend = previous.get("resend")
    if isinstance(resend, list):
        out["resend"] = sorted(set(out["resend"]) | {s for s in resend if isinstance(s, str) and s in shots})
    corrections = previous.get("corrections")
    if isinstance(corrections, dict):
        out["corrections"] = {**{s: c for s, c in corrections.items() if s in shots}, **out["corrections"]}
    from studio_face import kf_drift, kf_text
    for field, summary in (("drift_gate", kf_drift.summary), ("blank_sign", kf_text.summary)):
        if field in out or field in previous:
            out[field] = summary(out["results"])


def sha256_text_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _commit(job: dict[str, Any], request: dict[str, Any], ctx: Context, decisions: list[Decision],
            ledger: dict[str, Any] | None, alarms: list[tuple[str, str]], store: JobStore, lane: dict[str, Any] | None,
            lane_exit_code: int | None, afp_root: Path, muse_film: Path, stage_muse: Path, stage_afp: Path,
            design_checker: DesignChecker | None = None, reopen: bool = False) -> None:
    from film_pipeline.production.takes import register_take
    batch_id, job_dir_name = request["batch_id"], job["job_dir"]
    # 1. the ledger as it is now (the lane cannot write it: we hold its lock): a changed attempt is a contradiction
    if ledger is not None:
        try:
            now_ledger = read_ledger(muse_film)
        except LedgerError as exc:
            now_ledger = None
            alarms.append(("LEDGER_BECAME_UNREADABLE", str(exc)))
        for d in decisions:
            if d.state == "AMBIGUOUS" or d.attempt_key is None:
                continue
            found = [] if now_ledger is None else \
                [a for a in attempts_of_batch(now_ledger, batch_id, d.slot["slot_id"])
                 if a.get("request_id") == d.slot["request_id"]]
            if len(found) != 1 or attempt_digest(found[0]) != d.attempt_digest:
                d.state, d.reason, d.clip = "AMBIGUOUS", "LEDGER_CHANGED_DURING_INTAKE", None
    else:
        # a NOT_SENT that relied on an ABSENT ledger holds only while it is still absent under the locks
        relied = [d for d in decisions if d.state == "NOT_SENT" and d.reason == LANE_REFUSED_BEFORE_LEDGER]
        if relied:
            try:
                read_ledger(muse_film)
                still_absent = False
            except LedgerAbsent:
                still_absent = True
            except LedgerError:
                still_absent = False
            if not still_absent:
                for d in relied:
                    d.state, d.reason, d.fenced = "AMBIGUOUS", "LEDGER_APPEARED_DURING_INTAKE", False
    # 1a. WP S (Codex r1 H3): a refusal proof rests on there being NO attempt at all, so the digest check above cannot
    # cover it: look again under the locks. Held, never re-sent, if one appeared or the ledger can no longer be read.
    refused = [d for d in decisions if d.state == "NOT_SENT" and d.evidence.get(REFUSAL_PROOF)]
    if refused:
        try:
            fresh_ledger = read_ledger(muse_film)
            changed = [d for d in refused if attempts_of_batch(fresh_ledger, batch_id, d.slot["slot_id"])]
        except LedgerAbsent:
            changed = [] if ledger is None else refused
        except LedgerError:
            changed = refused
        for d in changed:
            d.state, d.reason, d.fenced, d.clip = "AMBIGUOUS", "LEDGER_CHANGED_DURING_INTAKE", False, None
            d.evidence.pop(REFUSAL_PROOF, None)
    # 1b. the design as it is now (A6-H1): the check before the locks may be stale by the time they are ours
    _recheck_design(decisions, muse_film, design_checker)
    if ctx.reconcile_no_result:   # D29c: phase A ran without a lock and recover-result takes none: re-prove it now
        _recheck_no_result(job, request, ctx)
    if ctx.closed_not_delivered:
        _recheck_not_delivered(job, request, ctx, decisions)
    if ctx.declare_lost:
        _recheck_lost(job, request)
    if ctx.reconciling:   # the locked re-reads may have downgraded a slot: a reconcile is all-or-nothing
        held = _reconcile_held(ctx, decisions)
        if held:
            raise ReconcileRefused("every child must be an exact RESULT, a late-reconcile receipt-proven failure, or all proven NOT_SENT; held under the locks: "
                                   + ", ".join(held))
        # placement may not downgrade a child either: preflight every take destination before anything moves
        clash = [d.slot["slot_id"] for d in decisions if d.clip is not None
                 and (dst := afp_root / "takes" / _take_file_name(d.slot, d.clip.suffix)).exists()
                 and sha256_file(dst) != sha256_file(d.clip)]
        if clash:
            raise ReconcileRefused("take file already exists with other bytes: " + ", ".join(clash))
    if ctx.reconcile_stale:   # WP S: the audit file comes first; without it nothing moves and the lease stays held
        problem = _write_stale_audit(Path(job["job_dir_path"]), job, ctx.no_result_evidence)
        if problem:
            raise ReconcileRefused("the stale-close audit file cannot be written: " + problem)
    # 2. files: the Muse side (BATCHES_V2/<batch>, verified_clips), the AFP side (takes, quarantine, evidence)
    conflict_root = afp_root / "takes" / "jobs" / job_dir_name / "intake_conflicts"
    for d in decisions:
        if d.state == "FAILED_TERMINAL" and d.evidence.get("rejected_clip_sha256"):
            for staged, _ in d.quarantine:
                (stage_muse / staged.relative_to(stage_afp)).unlink(missing_ok=True)
    for rel, dst_root in (("BATCHES_V2/" + batch_id, muse_film / "BATCHES_V2" / batch_id),):
        for c in merge_move(stage_muse / rel, dst_root, muse_film / ".staging" / "conflicts" / job_dir_name / rel):
            alarms.append(("MUSE_FILE_CONFLICT", c))
    for d in decisions:
        slot = d.slot
        for staged, name in d.quarantine:
            if staged.is_file():
                dst = afp_root / "takes" / "quarantine" / job_dir_name / name
                if not _place_file(staged, dst):
                    shutil.copyfile(staged, dst.with_name(f"{dst.stem}.{sha256_file(staged)[:12]}{dst.suffix}"))
        if d.state == "REGISTERED" and d.clip is not None:
            dst = afp_root / "takes" / _take_file_name(slot, d.clip.suffix)
            if not _place_file(d.clip, dst):
                d.state, d.reason, d.clip = "AMBIGUOUS", "TAKE_FILE_CONFLICT", None
                continue
            prompt_file = afp_root / "takes" / "jobs" / job_dir_name / slot["slot_id"] / "prompt.txt"
            try:
                prompt = prompt_file.read_text(encoding="utf-8")
                entry, _created = register_take(
                    afp_root, job["film_id"], slot["shot_id"], dst, prompt_text=prompt, route=f"muse:{request['kind']}",
                    model=f"muse@{request['muse_tag']}", credits=0.0, shot_version=slot["shot_version"],
                    provider="muse", provider_job_id=f"{batch_id}:{slot['slot_id']}:{slot['request_id']}",
                    cost_unit="muse_requests", cost_amount=_amount(ctx, slot) or 1.0)
                d.take_id = entry.take_id
            except (OSError, ValueError) as exc:
                d.state, d.reason = "AMBIGUOUS", "TAKE_REGISTER_REFUSED"
                d.evidence["detail"] = f"{type(exc).__name__}: {exc}"[:200]
    # verified_clips/<sid>.mp4 become canonical on the Muse side only for a shot whose slot was registered; the rest stays
    # as evidence copies in the film package (a held slot is never promoted)
    vc_src = stage_muse / "verified_clips"
    if vc_src.is_dir():
        ok_shas: dict[str, set[str]] = {}   # shot_id -> receipt-verified sha256 of its registered clip(s)
        for d in decisions:
            if d.state == "REGISTERED" and d.sha:
                ok_shas.setdefault(d.slot["shot_id"], set()).add(d.sha)
        for p in sorted(vc_src.rglob("*")):
            if not p.is_file() or p.stem not in ok_shas:
                continue
            if sha256_file(p) not in ok_shas[p.stem]:   # a canonical clip must be the receipt-verified bytes (s7.1, s10 #7)
                alarms.append(("VERIFIED_CLIP_SHA_MISMATCH", p.name))
                continue
            if not _place_file(p, muse_film / "verified_clips" / p.relative_to(vc_src)):
                alarms.append(("VERIFIED_CLIP_CONFLICT", p.name))
    for c in merge_move(stage_afp, afp_root / "takes" / "jobs" / job_dir_name / "intake", conflict_root):
        alarms.append(("AFP_EVIDENCE_CONFLICT", c))
    if ctx.reconciling:   # a register refusal after placement: no ledger update, no settlement (the job stays held;
        # a re-run is idempotent: same bytes place again, register_take finds its own provider_job_id)
        held = _reconcile_held(ctx, decisions)
        if held:
            raise ReconcileRefused("a child was downgraded while placing files: " + ", ".join(held))
    # 3. the ledger: update the attempts the lane published (never create one)
    if ledger is not None:
        patches: dict[tuple[str, str, str], Any] = {}
        for d in decisions:
            if d.attempt_key is None:
                continue
            patches[d.attempt_key] = _patch_for(d, job_dir_name)
        try:
            res = update_attempts(muse_film, patches)
            for key in res["missing"] + res["changed"]:
                alarms.append(("LEDGER_UPDATE_SKIPPED", f"{key[1]}"))
        except LedgerError as exc:
            alarms.append(("LEDGER_UPDATE_FAILED", str(exc)))
    # 4. ONE job-DB transaction: the children, the job, their events (F1)
    _write_decisions(store, job, decisions, alarms, lane, lane_exit_code, reopen=reopen,
                     reopen_reason=(DECLARED_LOST_REOPEN if ctx.declare_lost else
                                NOT_DELIVERED_REOPEN if ctx.reconcile_not_delivered else
                                SUPERSEDE_REOPEN if ctx.reconcile_superseded else
                                    STALE_REOPEN if ctx.reconcile_stale else
                                    "LANE_CUSTODY_AMBIGUOUS" if ctx.reconcile_late or ctx.reconcile_no_result else
                                    "REQUEST_MODIFIED_OR_MISSING" if ctx.reconcile_request_held else
                                    "CHILD_PREPARING_WITH_EVIDENCE"))


def _recheck_no_result(job: dict[str, Any], request: dict[str, Any], ctx: Context) -> None:
    """D29c, under the film locks and before anything moves: ``--reconcile-no-result`` decided in phase A with no lock, and
    Muse ``recover-result`` takes none, so a result may have been recovered (or the Muse record rewritten by a later,
    inconclusive check) in between. Re-read the lane result, the record and the batch dir; any change refuses the whole
    reconcile (``ReconcileRefused``: no file, ledger, job or broker write has happened yet)."""
    job_dir = Path(job["job_dir_path"])
    batch_dir = job_dir / "BATCHES_V2" / request["batch_id"]
    lane, lane_problem, _children = read_lane_result(job_dir, request)
    if ctx.reconcile_stale:   # WP S: the same re-proof with the stale gate (lease, lock, record bytes, nothing delivered)
        why, fresh_ev = _stale_problem(job_dir, request, lane, batch_dir, broker_db=ctx.broker_db,
                                       lease_key=job["lease_key"], operator=ctx.stale_operator, now=ctx.no_result_now,
                                       holding_batch_lock=True, dead_holder_film=(Path(job["film_root"]) if
                                           lane_stability_on(Path(job["muse_film"])) else None))
        if not why and fresh_ev.get("record_sha256") != ctx.no_result_evidence.get("record_sha256"):
            why = f"{STALE_RECORD_NAME} changed during the intake"
    else:
        if (ctx.lane is None) != (lane is None):
            why = "lane_result.json changed during the intake"
        else:
            why, fresh_ev = _no_result_problem(job_dir, request, lane, lane_problem, batch_dir, ctx.no_result_now)
            if not why and fresh_ev.get("checked_epoch") != ctx.no_result_evidence.get("checked_epoch"):
                why = f"{NO_RESULT_RECORD_NAME} changed during the intake"
    if not why:
        fresh = discover(job_dir, request)
        if fresh.clips or fresh.slot_receipts:
            why = "a clip or receipt appeared in the batch dir"
        else:
            why = _delivered_why(fresh, "")
    if why:
        raise ReconcileRefused("the no-result proof no longer holds under the locks: " + why)


def _evidence_used(decisions: list[Decision]) -> dict[str, str]:
    """W1: per slot, which not-delivered evidence closed it (``"a: ..."`` / ``"b: ..."``)."""
    return {d.slot["slot_id"]: f"{m['kind']}: {m['why']}" for d in decisions
            if isinstance(m := d.evidence.get(NOT_DELIVERED_MARK), dict)}


def _recheck_not_delivered(job: dict[str, Any], request: dict[str, Any], ctx: Context,
                           decisions: list[Decision]) -> None:
    """W1, under the film locks and before anything moves: the proof was read with no lock and a late result may have
    arrived since. A changed proof holds every child (the explicit reconcile then refuses as a whole)."""
    job_dir = Path(job["job_dir_path"])
    lane, _problem, _children = read_lane_result(job_dir, request)
    why = "lane_result.json is gone"
    if lane is not None:
        proof, why = _not_delivered_proof(job_dir, request, lane, discover(job_dir, request), lambda p: p,
                                          allow_no_card=ctx.reconcile_not_delivered and not ctx.vm_receipt_only,
                                          now=ctx.no_result_now)
        if proof:
            return
    if ctx.reconcile_not_delivered:
        raise ReconcileRefused("the not-delivered proof no longer holds under the locks: " + why)
    for d in decisions:
        d.state, d.reason, d.fenced = "AMBIGUOUS", "LANE_CUSTODY_AMBIGUOUS", False
        d.evidence.pop(NOT_DELIVERED_MARK, None)


def _recheck_design(decisions: list[Decision], muse_film: Path, design_checker: DesignChecker | None) -> None:
    """Under the film locks, right before register_take: every slot about to be REGISTERED is checked once more against
    the live design with the same predicate as the pre-lock check. A moved or unreadable design downgrades the slot to
    AMBIGUOUS (no take, no settle); the other slots are untouched."""
    pending = [d for d in decisions if d.state == "REGISTERED" and d.clip is not None]
    if not pending:
        return
    checker = design_checker or (lambda film, slots: run_design_check(film, slots, timeout_s=DESIGN_RECHECK_TIMEOUT_S))
    marks, problem = checker(muse_film, [{"slot_id": d.slot["slot_id"], "shot_id": d.slot["shot_id"],
                                          "digest": d.slot.get("input_digest")} for d in pending])
    for d in pending:
        live = marks.get(d.slot["slot_id"])
        if problem:
            d.state, d.reason, d.clip = "AMBIGUOUS", "DESIGN_UNREADABLE", None
            d.evidence["detail"] = problem
        elif live:
            d.state, d.reason, d.clip = "AMBIGUOUS", "SLOT_INELIGIBLE_" + str(live)[:40], None
            d.evidence.update(ineligible_reason=str(live)[:40], source="live_design")


def _amount(ctx: Context, slot: dict[str, Any]) -> float | None:
    row = ctx.broker.get(slot["child_key"])
    if isinstance(row, dict) and row.get("amount") is not None:
        return float(row["amount"])
    return None


def _patch_for(d: Decision, job_dir: str):
    def patch(attempt: dict[str, Any]) -> None:
        if d.state in ("REGISTERED", "FAILED_TERMINAL", "NOT_SENT", "INELIGIBLE_SPENT"):
            attempt["status"], attempt["reason"] = d.ledger_status, d.ledger_reason
            lost = d.evidence.get(DECLARED_LOST_MARK)
            if d.state == "NOT_SENT" or lost:
                attempt["fenced"] = True
            mark = d.evidence.get(NOT_DELIVERED_MARK)
            note = f"not delivered, evidence {mark['kind']}: {mark['why']}" if mark else ""
            if lost:
                note = f"declared lost: {lost['reason']}"
            if d.state == "INELIGIBLE_SPENT" and _superseded(d):
                note = "superseded: the design changed after the send; the result is kept and never registered"
            _history(attempt, job_dir, d.ledger_status, d.ledger_reason, note=note[:300])
        else:
            _history(attempt, job_dir, "AMBIGUOUS", d.reason, note="held by AFP intake; status unchanged")
    return patch


def _write_decisions(store: JobStore, job: dict[str, Any], decisions: list[Decision], alarms: list[tuple[str, str]],
                     lane: dict[str, Any] | None, lane_exit_code: int | None, *, reopen: bool = False,
                     reopen_reason: str = "CHILD_PREPARING_WITH_EVIDENCE") -> None:
    """``reopen`` (the audited reconcile): the job may be AMBIGUOUS and its children AMBIGUOUS-held for
    ``reopen_reason`` (CHILD_PREPARING_WITH_EVIDENCE, LANE_CUSTODY_AMBIGUOUS for a late result, or - D29, only
    ``--reconcile-request-held`` - REQUEST_MODIFIED_OR_MISSING) instead of ADMITTED/PENDING; ``broker_settled`` is reset
    so the post-commit settle runs."""
    strict = reopen_reason in (STALE_REOPEN, NOT_DELIVERED_REOPEN, DECLARED_LOST_REOPEN,
                               SUPERSEDE_REOPEN)   # every child row must change, or nothing does
    if reopen_reason not in ("CHILD_PREPARING_WITH_EVIDENCE", "LANE_CUSTODY_AMBIGUOUS", "BROKER_CHILD_MISSING",
                             "REQUEST_MODIFIED_OR_MISSING", STALE_REOPEN, NOT_DELIVERED_REOPEN, DECLARED_LOST_REOPEN,
                             SUPERSEDE_REOPEN):
        raise ValueError(f"unknown reopen reason {reopen_reason!r}")
    states = [d.state for d in decisions]
    new_state = _aggregate(states)
    with store.transaction() as conn:
        cur = conn.execute("SELECT state FROM jobs WHERE job_key = ?", (job["job_key"],)).fetchone()
        if cur is None or cur["state"] not in (("AMBIGUOUS",) if reopen else ("ADMITTED", "QUEUED")):   # decided concurrently
            if strict:   # the post-commit settle would release the lease: refuse instead
                raise ReconcileRefused("the job changed during the intake")
            return
        at = _now()
        # D29d: ``--reconcile-request-held`` re-opens children held for ANY of REQUEST_HELD_REASONS (constants, no input)
        held_for = (REQUEST_HELD_REASONS if reopen_reason == "REQUEST_MODIFIED_OR_MISSING" else
                    LATE_RESULT_OPEN_REASONS if reopen_reason == "LANE_CUSTODY_AMBIGUOUS" else
                    STALE_OPEN_REASONS if reopen_reason == STALE_REOPEN else
                    NOT_DELIVERED_OPEN_REASONS if reopen_reason == NOT_DELIVERED_REOPEN else
                    DECLARED_LOST_OPEN_REASONS if reopen_reason == DECLARED_LOST_REOPEN else
                    (SUPERSEDED_HELD_REASON,) if reopen_reason == SUPERSEDE_REOPEN else (reopen_reason,))
        child_guard = (f"state = 'AMBIGUOUS' AND reason IN ({', '.join(repr(r) for r in held_for)}) AND take_id = ''"
                       if reopen else "state = 'PENDING'")
        for d in decisions:
            written = conn.execute("UPDATE children SET state = ?, reason = ?, evidence = ?, take_id = ?, clip_sha256 = ?, "
                                   f"updated_at = ? WHERE job_key = ? AND slot_id = ? AND {child_guard}",
                                   (d.state, d.reason, canonical(d.evidence), d.take_id, d.sha, at, job["job_key"],
                                    d.slot["slot_id"])).rowcount
            if reopen and not written:
                if strict:   # never close the job around a child row that did not change
                    raise ReconcileRefused(f"child {d.slot['slot_id']} changed during the intake")
                # Request-held siblings already decided by normal intake keep their existing rows and events.
                continue
            if reopen:
                add_event(conn, film_id=job["film_id"], job_key=job["job_key"], slot_id=d.slot["slot_id"],
                          kind="RECONCILE_REOPEN", state=d.state, reason=d.reason,
                          payload={"child_key": d.slot["child_key"]})
            add_event(conn, film_id=job["film_id"], job_key=job["job_key"], slot_id=d.slot["slot_id"],
                      kind={"REGISTERED": "CHILD_REGISTERED", "NOT_SENT": "CHILD_NOT_SENT",
                            "FAILED_TERMINAL": "CHILD_FAILED_TERMINAL", "INELIGIBLE_SPENT": "CHILD_INELIGIBLE_SPENT",
                            "AMBIGUOUS": "CHILD_AMBIGUOUS"}[d.state],
                      state=d.state, reason=d.reason,
                      payload={"take_id": d.take_id, "clip_sha256": d.sha, "child_key": d.slot["child_key"]})
            for code, detail in d.alarms:
                add_event(conn, film_id=job["film_id"], job_key=job["job_key"], slot_id=d.slot["slot_id"], kind="ALARM",
                          state=code, reason=detail)
        for code, detail in alarms:
            add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="ALARM", state=code, reason=detail)
        conn.execute("UPDATE jobs SET state = ?, intake_at = ?, updated_at = ?, lane_exit_code = ? WHERE job_key = ?",
                     (new_state, at, at, lane_exit_code, job["job_key"]))
        keep_qc = reopen_reason == "REQUEST_MODIFIED_OR_MISSING" and "REGISTERED" in states \
            and all(d.clip is None for d in decisions)
        if not keep_qc:
            owed = "PENDING" if "REGISTERED" in states else ""   # s7.3: qc-audit then the UI projection, for new takes only
            conn.execute("UPDATE jobs SET qc_pending = ?, qc_state = ?, ui_state = ? WHERE job_key = ?",
                         (1 if owed else 0, owed, owed, job["job_key"]))
        if reopen:
            conn.execute("UPDATE jobs SET broker_settled = 0 WHERE job_key = ?", (job["job_key"],))
        add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="JOB_" + new_state, state=new_state,
                  payload={"children": {d.slot["slot_id"]: d.state for d in decisions},
                           "lane_status": _safe_status(lane)})


def _safe_status(lane: dict[str, Any] | None) -> str | None:
    """The lane's status word for the event payload: a short plain word only (the lane file is untrusted; a structured
    value could carry a token)."""
    status = (lane or {}).get("status")
    return status[:40] if isinstance(status, str) and status.replace("_", "").isalnum() else None


def _commit_only_ambiguous(job: dict[str, Any], store: JobStore, decisions: list[Decision], lane_exit_code: int | None,
                           broker_db: Path, afp_root: Path, settle_broker: bool = True, run_muse_steps: bool = True,
                           muse_runner: MuseRunner | None = None,
                           lane_stopper: LaneStopper | None = None, *,
                           defer_muse_steps: bool = False) -> dict[str, Any]:
    _write_decisions(store, job, decisions, [("REQUEST_MODIFIED_OR_MISSING", job["job_key"])], None, lane_exit_code)
    fresh = store.find_job(job["job_key"]) or job
    # the halt signals (lane exit 4, muse_halt.json, HALT_PUBLICATION_PENDING / HALT_PENDING_UNWRITTEN) apply even when the request is unusable (s7.4)
    post = _post_commit(fresh, store, broker_db, lane_exit_code, settle_broker, afp_root, None, decisions,
                        run_muse_steps=run_muse_steps, muse_runner=muse_runner, lane_stopper=lane_stopper,
                        defer_muse_steps=defer_muse_steps)
    project_events_safely(store, afp_root, job["film_id"])
    return _result(job, store, changed=True, post=post,
                   alarms=[{"code": "REQUEST_MODIFIED_OR_MISSING", "detail": job["job_key"]}])


# ---- phase C: qc-audit and the UI projection (s7.3) -------------------------------------------------------------------
def run_muse_cli(op: str, project: Path, *, timeout_s: float = STEP_TIMEOUT_S,
                 shots: "list[str] | None" = None) -> tuple[int, str]:
    """The default :data:`MuseRunner`: Muse's CLI / API in a child process (the environment, incl. ``MUSE_DATA_DIR``, is
    inherited). Returns ``(exit code, last line of output)``; a start failure or timeout is exit code -1. ``shots``
    (qc-audit only, WP-S1) scopes the audit to those shot ids with a timeout sized to them (:func:`qc_scoped_timeout`);
    ``None`` = the project-wide audit as before."""
    if op == "qc-audit":
        argv = [sys.executable, "-m", "muse_studio.cli", "qc-audit", str(project), "--no-ui-sync",
                "--lock-wait-s", f"{QC_INTAKE_LOCK_WAIT_S:.0f}"]
        if shots is not None:
            argv += ["--shots", ",".join(shots)]
            if scoped_audit_possible(project):   # a full fallback keeps the full timeout (a re-evaluation is long)
                workers = QC_PARALLEL_WORKERS if qc_parallel_on(project) else 1
                timeout_s = min(timeout_s, qc_scoped_timeout(len(shots), workers))
    elif op == "halt-resume":   # ``project`` is the lane's job dir for this op; bounded: intake must not block
        argv = [sys.executable, "-m", "muse_studio.cli", "halt-resume", "--job-dir", str(project)]
        timeout_s = min(timeout_s, HALT_RESUME_TIMEOUT_S)
    elif op == "ui-projection":
        argv = [sys.executable, "-c", _UI_SNIPPET, str(project)]
    else:
        raise ValueError(f"unknown Muse step {op!r}")
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout_s, check=False, env=_child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, f"{type(exc).__name__}: {exc}"[:200]
    tail = [ln for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
    return proc.returncode, (tail[-1] if tail else "")[:200]


def run_muse_clear_halt(*, timeout_s: float = CLEAR_HALT_TIMEOUT_S) -> tuple[bool, str]:
    """AFP ``halt clear`` -> Muse's own ``clear-halt`` in a child process (contract s11 'Clearing'; the Muse writer lock is
    taken by Muse code, never here). ``(ok, detail)``: ok only for exit 0 and ``{"cleared": ...}``; any start failure,
    timeout or other exit is not ok (the Muse halt is then reported as still set)."""
    argv = [sys.executable, "-m", "muse_studio.cli", "clear-halt"]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout_s, check=False, env=_child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"[:200]
    tail = [ln for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
    last = (tail[-1] if tail else "")[:200]
    if proc.returncode != 0:
        return False, f"muse clear-halt exit {proc.returncode}: {last}"[:240]
    try:
        body = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, f"muse clear-halt printed no result: {last}"[:240]
    return (True, "") if isinstance(body, dict) and "cleared" in body else (False, f"muse clear-halt: {last}"[:240])


def _claim_step(store: JobStore, job_key: str, col: str, at_col: str) -> str | None:
    """Atomically move ``col`` PENDING/FAILED (or a stale RUNNING) -> RUNNING. Returns the claim stamp (the fencing
    token: ``_finish_step`` only completes the claim that still owns it); None = done, or another intake runs it."""
    stale = (datetime.now(timezone.utc) - timedelta(seconds=STEP_CLAIM_TTL_S)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    stamp = _now()
    with store.transaction() as conn:
        won = conn.execute(
            f"UPDATE jobs SET {col} = 'RUNNING', {at_col} = ? WHERE job_key = ? AND ({col} IN ('PENDING', 'FAILED') "
            f"OR ({col} = 'RUNNING' AND {at_col} < ?))", (stamp, job_key, stale)).rowcount
    return stamp if won else None


def _finish_step(store: JobStore, job: dict[str, Any], col: str, at_col: str, stamp: str, state: str, kind: str,
                 detail: str, payload: dict[str, Any] | None = None) -> bool:
    """Record the outcome of the claim ``stamp``; False (nothing written) = the claim was taken over after it expired."""
    with store.transaction() as conn:
        if not conn.execute(f"UPDATE jobs SET {col} = ?, updated_at = ? WHERE job_key = ? AND {col} = 'RUNNING' "
                            f"AND {at_col} = ?", (state, _now(), job["job_key"], stamp)).rowcount:
            return False
        conn.execute("UPDATE jobs SET qc_pending = CASE WHEN qc_state IN ('PENDING', 'RUNNING', 'FAILED') "
                     "OR ui_state IN ('PENDING', 'RUNNING', 'FAILED') THEN 1 ELSE 0 END WHERE job_key = ?",
                     (job["job_key"],))
        if state == "FAILED":
            add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="ALARM", state=kind, reason=detail)
        else:
            add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind=kind, state=state, reason=detail,
                      payload=payload or {})
    return True


def _defer_step(store: JobStore, job: dict[str, Any], col: str, at_col: str, stamp: str, detail: str) -> bool:
    """Give a claimed step back (RUNNING -> PENDING, the claim stamp is kept as the 'queued at' time) because Muse's
    project lock is held by another writer. Not a failure: no ALARM, the step is retried by the next intake of the job,
    by a sibling's project-wide audit (:func:`_cover_sibling_qc`) or by the runner's end-of-run drain. False = the claim
    was taken over."""
    with store.transaction() as conn:
        if not conn.execute(f"UPDATE jobs SET {col} = 'PENDING', updated_at = ? WHERE job_key = ? AND {col} = 'RUNNING' "
                            f"AND {at_col} = ?", (_now(), job["job_key"], stamp)).rowcount:
            return False
        add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="QC_AUDIT_DEFERRED", state="PENDING",
                  reason=detail)
    return True


def _cover_sibling_qc(store: JobStore, job: dict[str, Any], started: str) -> int:
    """After this job's project-wide qc-audit succeeded: another job of the same Muse film whose qc was DEFERRED (claimed
    at ``qc_at`` < ``started``, i.e. its takes were registered before this audit began) is covered by this audit's report
    (it audits every clip of the project): mark it DONE. A PENDING step never claimed (``qc_at`` empty), a FAILED one and
    a later one are left alone. Returns the number of jobs closed."""
    n = 0
    for row in store.read("SELECT job_key FROM jobs WHERE muse_film = ? AND job_key != ? AND qc_state = 'PENDING' "
                          "AND qc_at != '' AND qc_at < ?", (job["muse_film"], job["job_key"], started)):
        sib = store.find_job(row["job_key"])
        if not sib or sib.get("qc_state") != "PENDING" or not sib.get("qc_at") or sib["qc_at"] >= started:
            continue
        stamp = _claim_step(store, sib["job_key"], "qc_state", "qc_at")
        if stamp is None:
            continue
        if _finish_step(store, sib, "qc_state", "qc_at", stamp, "DONE", "QC_AUDIT_DONE",
                        f"covered by the project-wide qc-audit run for {job['job_key']}"):
            n += 1
    return n


def _report_identity(muse_film: Path) -> tuple[int, int] | None:
    try:
        st = (muse_film / "qc_audit_report.json").stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _audit_report(muse_film: Path, before: tuple[int, int] | None) -> tuple[dict[str, Any] | None, str]:
    """The parseable ``qc_audit_report.json`` (s8) this qc-audit run rewrote (its identity differs from ``before``):
    exit 0 alone proves nothing, and a report left by an earlier run proves nothing either."""
    path = muse_film / "qc_audit_report.json"
    try:
        if _report_identity(muse_film) == before:
            return None, "qc_audit_report.json was not rewritten"
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "qc_audit_report.json missing or unreadable"
    if not isinstance(report, dict) or not isinstance(report.get("per_shot_qc"), dict):
        return None, "qc_audit_report.json has no per_shot_qc"
    return report, ""


def _muse_steps(job: dict[str, Any], store: JobStore, runner: MuseRunner) -> dict[str, Any]:
    """``qc-audit`` then, only once it is DONE, the UI projection (s7.3). Each step is claimed, run with NO AFP lock, and
    recorded; a failure is a FAILED step plus an ALARM, never an exception, and the next intake retries only that step."""
    out: dict[str, Any] = {}
    muse_film = Path(job["muse_film"])
    key = job["job_key"]
    wave = bool(getattr(runner, "qc_wave", False))   # WP-S1 qc_scope='wave'
    for step, col, at_col, op in (("qc", "qc_state", "qc_at", "qc-audit"),
                                  ("ui", "ui_state", "ui_at", "ui-projection")):
        try:
            if step == "ui" and (store.find_job(key) or {}).get("qc_state") != "DONE":
                break
            stamp = _claim_step(store, key, col, at_col)
            if stamp is None:
                state = (store.find_job(key) or {}).get(col, "")
                out[step] = state if state in ("DONE", "SKIPPED", "") else "BUSY"   # BUSY: another intake runs it
                if out[step] == "BUSY":
                    break
                continue
            before = _report_identity(muse_film)
            started = _now()
            t_step = _clock()
            scope = sorted({str(c["shot_id"]) for c in store.children(key)}) if wave and step == "qc" else None
            try:
                code, tail = runner(op, muse_film) if scope is None else runner(op, muse_film, shots=scope)
            except Exception as exc:   # a runner bug is a failed step, not a crashed intake
                code, tail = -1, f"{type(exc).__name__}: {exc}"[:200]
            _intake_timing(muse_film, "intake_" + step, t_step, "OK" if code == 0 else f"EXIT_{code}",
                           job=job.get("job_dir"), qc_scope_shots=None if scope is None else len(scope),
                           wait_reason="QC_LOCK_BUSY" if step == "qc" and code == QC_LOCK_BUSY_EXIT else None)
            if step == "qc" and code == QC_LOCK_BUSY_EXIT:   # another writer holds the project lock: queue, never fail
                out[step] = "DEFERRED" if _defer_step(store, job, col, at_col, stamp,
                                                      f"qc-audit: project lock busy after {QC_INTAKE_LOCK_WAIT_S:.0f} s: "
                                                      f"{tail}") else "FENCED"
                break
            if step == "qc":
                report, why = _audit_report(muse_film, before) if code == 0 else (None, "")
                if report is None:
                    out[step] = "FAILED"
                    if not _finish_step(store, job, col, at_col, stamp, "FAILED", "QC_AUDIT_FAILED",
                                        f"qc-audit exit {code}: {tail}" if code != 0 else why):
                        out[step] = "FENCED"
                    break
                if not _finish_step(store, job, col, at_col, stamp, "DONE", "QC_AUDIT_DONE", "qc-audit ran",
                                    {"passed_clips": len(report.get("passed_clips") or {}),
                                     "failed_or_missing": len(report.get("failed_or_missing") or [])}):
                    out[step] = "FENCED"   # the claim expired and another intake owns the step now
                    break
                out[step] = "DONE"
                if scope is not None:   # a scoped audit did not look at siblings' shots: they run their own
                    continue
                try:
                    covered = _cover_sibling_qc(store, job, started)
                except Exception:   # noqa: BLE001 - bookkeeping only; each sibling is retried by its own intake
                    covered = 0
                if covered:
                    out["qc_covered_siblings"] = covered
            else:
                if code != 0 or tail not in (UI_PROJECTED, UI_SKIPPED):
                    out[step] = "FAILED"
                    if not _finish_step(store, job, col, at_col, stamp, "FAILED", "UI_PROJECTION_FAILED",
                                        f"projection exit {code}: {tail}"):
                        out[step] = "FENCED"
                    break
                state = "DONE" if tail == UI_PROJECTED else "SKIPPED"
                out[step] = state if _finish_step(store, job, col, at_col, stamp, state, "UI_PROJECTION_" + state,
                                                  tail) else "FENCED"
        except Exception as exc:   # the job DB itself failed: the step stays claimed/open and resumable, report loudly
            out[step] = "ERROR"
            out["muse_steps_error"] = f"{type(exc).__name__}: {exc}"[:200]
            break
    return out


# ---- phase C: after the commit ---------------------------------------------------------------------------------------
def _job_event(store: JobStore, job: dict[str, Any], kind: str, state: str = "", reason: str = "",
               payload: dict[str, Any] | None = None) -> bool:
    """One event row for the job in its own transaction; False (never raises) when the job DB failed."""
    try:
        with store.transaction() as conn:
            add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind=kind, state=state, reason=reason,
                      payload=payload or {})
        return True
    except Exception:   # noqa: BLE001 - the step is reported in the result and retried by the next intake
        return False


def _stop_lanes(job: dict[str, Any], store: JobStore, stopper: LaneStopper | None) -> Any:
    """Stop every running Muse lane once per job (``LANES_TERMINATED`` is the record; a failure is an ALARM and the next
    intake tries again). Runs with no AFP lock held."""
    key = job["job_key"]
    try:
        if any(e["kind"] == "LANES_TERMINATED" for e in store.events(job_key=key)):
            return "ALREADY_TERMINATED"
    except Exception as exc:   # noqa: BLE001
        return {"error": f"events unreadable: {type(exc).__name__}: {exc}"[:200]}
    reason = f"HALT_PENDING_UNWRITTEN on {job['account_id']} (job {job['job_dir']})"
    try:
        res = (stopper or stop_all_muse_lanes)(reason)
    except Exception as exc:   # noqa: BLE001 - a stopper bug is a failed stop, not a crashed intake
        res = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    res = res if isinstance(res, dict) else {"error": "lane stopper returned no result"}
    matched, killed = list(res.get("matched") or []), list(res.get("killed") or [])
    failed, error = list(res.get("failed") or []), str(res.get("error") or "")
    summary = {"matched": len(matched), "killed": len(killed), "failed": failed[:10], "error": error[:200]}
    if failed or error:
        _job_event(store, job, "ALARM", "LANE_STOP_FAILED",
                   f"stop-all of Muse lanes: matched {len(matched)}, killed {len(killed)}, failed {len(failed)}"
                   + (f", error {error}" if error else ""), summary)
    elif not _job_event(store, job, "LANES_TERMINATED", "", f"Muse lanes stopped ({len(killed)} of {len(matched)})",
                        summary):
        summary["error"] = "LANES_TERMINATED event not recorded"
    return summary


def _resume_muse_halt(job: dict[str, Any], store: JobStore, runner: MuseRunner) -> str:
    """Publish the Muse halt the lane could not (Muse's ``halt-resume`` in a child process; no lock is held here).
    Idempotent: a Muse halt file that exists already is left alone. Failure is an ALARM, never an exception."""
    from film_pipeline.production.halt import muse_halt_path, read_muse_halt
    try:
        configured = muse_halt_path() is not None
    except Exception:   # noqa: BLE001 - a path that cannot be resolved is as good as not configured
        configured = False
    if not configured:
        _job_event(store, job, "ALARM", "HALT_RESUME_FAILED", "MUSE_HALT_FILE is not configured: the Muse halt cannot "
                   "be resumed from here; the Owner publishes it")
        return "NOT_CONFIGURED"
    if read_muse_halt() is not None:
        return "ALREADY_HALTED"
    try:
        code, tail = runner("halt-resume", Path(job["job_dir_path"]))
    except Exception as exc:   # noqa: BLE001 - a runner bug is a failed resume, not a crashed intake
        code, tail = -1, f"{type(exc).__name__}: {exc}"[:200]
    if code == 0:
        try:
            state = str(json.loads(tail).get("halt_publication") or tail)
        except (ValueError, AttributeError):
            state = tail
        state = state[:40]
        _job_event(store, job, "HALT_PUBLICATION_RESUMED", state, "Muse halt published by intake")
        return state
    _job_event(store, job, "ALARM", "HALT_RESUME_FAILED", f"halt-resume exit {code}: {tail}")
    return "FAILED"


def _halt_signals(job: dict[str, Any], lane: dict[str, Any] | None, lane_exit_code: int | None) -> list[str]:
    why: list[str] = []
    if lane_exit_code == 4:
        why.append("lane exit code 4 (HALTED)")
    if (Path(job["job_dir_path"]) / "muse_halt.json").is_file():
        why.append("muse_halt.json in the job dir")
    if (lane or {}).get("halt_publication") in HALT_NOT_PUBLISHED:
        why.append(f"lane_result halt_publication {lane['halt_publication']}")
    return why


def _stale_books_problem(child: dict[str, Any], row: dict[str, Any]) -> str:
    """A child the operator's stale close abandoned must stand in the broker as SETTLED with its reservation spent; a
    child somebody else closed first (e.g. at spent 0, which reads as "nothing was sent") is reported, not skipped."""
    try:
        marked = isinstance(json.loads(child.get("evidence") or "{}").get("reconcile_stale"), dict)
    except (ValueError, AttributeError):
        return ""
    if not marked or child.get("state") != "FAILED_TERMINAL":
        return ""
    try:
        spent, amount = float(row.get("spent")), float(row.get("amount"))
    except (TypeError, ValueError):
        spent, amount = -1.0, -1.0
    if row.get("outcome") == "SETTLED" and spent > 0 and abs(spent - amount) < 1e-9:
        return ""
    return (f"the broker child is already closed as {str(row.get('outcome'))[:20]} with spent {row.get('spent')}, not "
            f"the stale close's spend {row.get('amount')}")


def _lost_mark(child: dict[str, Any]) -> dict[str, Any] | None:
    """W2: the declared-lost evidence of a child closed FAILED_TERMINAL / DECLARED_LOST."""
    if child.get("state") != "FAILED_TERMINAL" or child.get("reason") != DECLARED_LOST:
        return None
    try:
        mark = json.loads(child.get("evidence") or "{}").get(DECLARED_LOST_MARK)
    except (ValueError, AttributeError):
        return None
    return mark if isinstance(mark, dict) else None


def _not_delivered_mark(child: dict[str, Any]) -> dict[str, Any] | None:
    """The not-delivered evidence of a job child closed NOT_SENT by W1 (None for any other child)."""
    if child.get("state") != "NOT_SENT" or child.get("reason") != NOT_DELIVERED:
        return None
    try:
        mark = json.loads(child.get("evidence") or "{}").get(NOT_DELIVERED_MARK)
    except (ValueError, AttributeError):
        return None
    return mark if isinstance(mark, dict) else None


def _post_commit(job: dict[str, Any], store: JobStore, broker_db: Path, lane_exit_code: int | None, settle_broker: bool,
                 afp_root: Path, lane: dict[str, Any] | None, decisions: list[Decision], *, run_muse_steps: bool = True,
                 muse_runner: MuseRunner | None = None, lane_stopper: LaneStopper | None = None,
                 defer_muse_steps: bool = False) -> dict[str, Any]:
    """The steps after the job DB commit; each is retried by a later intake until it is recorded done.
    ``defer_muse_steps`` skips only ``_muse_steps`` (the qc/ui columns stay as they are, so any later intake runs them)."""
    post: dict[str, Any] = {}
    if lane is None:
        try:
            lane = json.loads((Path(job["job_dir_path"]) / "lane_result.json").read_text(encoding="utf-8"))
            lane = lane if isinstance(lane, dict) else None
        except (OSError, ValueError):
            lane = None
    why = _halt_signals(job, lane, lane_exit_code)
    if why and not job["halt_set"]:
        from film_pipeline.production.halt import set_halt
        try:
            set_halt(f"Muse lane {job['job_dir']} on {job['account_id']} stopped: {'; '.join(why)}",
                     source="lane-intake:muse", account=job["account_id"], film_id=job["film_id"],
                     evidence=job["job_dir"], db=broker_db)
            with store.transaction() as conn:
                conn.execute("UPDATE jobs SET halt_set = 1 WHERE job_key = ?", (job["job_key"],))
                add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="HALT_SET", reason="; ".join(why))
                if (lane or {}).get("halt_publication") in HALT_NOT_PUBLISHED:
                    add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="ALARM",
                              state=f"MUSE_{lane['halt_publication']}",
                              reason="the lane could not publish the Muse halt; intake resumes the publication; "
                                     "the Owner reviews the pending halt")
            post["halt_set"] = True
        except Exception as exc:   # a halt that could not be set is loud, and retried by the next intake
            post["halt_set"] = False
            post["halt_error"] = f"{type(exc).__name__}: {exc}"[:200]
    elif why:
        post["halt_set"] = True
    if lane_exit_code == LANE_EXIT_QUOTA_OUT and job["account_id"]:
        # Muse itself reported quota-out (not a block): park only this account for a backoff (2 h, growing; the limit is a
        # rolling 24 h window); no halt. Post-Enter VM video quota-out parks only video, leaving stills eligible.
        q_tag = " (pre_enter_session_limit)" if job["state"] == "NOT_SENT" else ""
        q_scope = "video" if (job["kind"] == "video" and job["state"] != "NOT_SENT") else "all"
        out = broker_api.quota_out(
            job["account_id"],
            f"Muse lane {job['job_dir']} ended with quota-out{q_tag}",
            scope=q_scope,
            db=broker_db,
        )
        post["quota_out_parked"] = bool(out.get("ok"))
        post["quota_out_scope"] = out.get("scope", q_scope)
        if not out.get("ok"):
            post["quota_out_error"] = f"{out.get('code')}: {str(out.get('reason'))[:160]}"
    pub = (lane or {}).get("halt_publication")
    if pub == HALT_PENDING_UNWRITTEN:
        # supervisor stop-all (s11 'Accepted residual'): the AFP halt above refuses new lane starts; stop the running ones
        post["lanes_stopped"] = _stop_lanes(job, store, lane_stopper)
    if pub in HALT_NOT_PUBLISHED and run_muse_steps:
        # s7.4 / s11 step 4: Muse code publishes the halt in a child process, with no AFP lock held here
        post["halt_resume"] = _resume_muse_halt(job, store, muse_runner or run_muse_cli)
    if settle_broker and not job["broker_settled"] and job["state"] != "ADMITTED":
        children = store.children(job["job_key"])
        has_ambiguous = any(c["state"] == "AMBIGUOUS" for c in children)
        kids = [c for c in children
                if c["state"] in ("REGISTERED", "FAILED_TERMINAL", "INELIGIBLE_SPENT") or _not_delivered_mark(c)]
        info = read_broker_children(broker_db, job["lease_key"], [c["child_key"] for c in kids])
        failures = []
        for c in kids:
            row = info.get(c["child_key"])
            if info.get("__error__") or not isinstance(row, dict):
                failures.append(f"{c['slot_id']}: broker child unreadable")
                continue
            nd, lost = _not_delivered_mark(c), _lost_mark(c)
            try:
                marks = json.loads(c["evidence"] or "{}")
            except ValueError:
                marks = {}
            if not isinstance(marks, dict):
                marks = {}
            if row.get("final"):   # the broker already closed this child (e.g. a committed PROVIDER_FAILED)
                if (nd or lost) and row.get("spent") != 0:
                    failures.append(f"{c['slot_id']}: broker child closed with spent {row.get('spent')}, not 0")
                    continue
                why = _stale_books_problem(c, row)
                if why:
                    failures.append(f"{c['slot_id']}: {why}")
                if c["state"] == "FAILED_TERMINAL" and marks.get("rejected_clip_sha256") and (
                        row.get("outcome") != "SETTLED" or row.get("amount") is None or row.get("spent") != row["amount"]):
                    failures.append(f"{c['slot_id']}: broker child disagrees with rejected clip spend {row.get('amount')}")
                continue
            if nd:   # W1: nothing reached Muse: settle at 0, audited
                out = broker_api.settle(job["lease_key"], spent=0.0, child_key=c["child_key"],
                                        note=f"lane intake {job['job_dir']}: {NOT_DELIVERED}",
                                        audit_action="RECONCILE_NOT_DELIVERED",
                                        evidence=f"request_id={c['request_id']} evidence={str(nd.get('kind'))[:1]} "
                                                 f"{str(nd.get('why', ''))[:180]}", db=broker_db)
                if not out.get("ok"):
                    failures.append(f"{c['slot_id']}: {out.get('code')}")
                continue
            if lost:   # W2: the account is gone: settle at 0, audited with the operator's reason
                out = broker_api.settle(job["lease_key"], spent=0.0, child_key=c["child_key"],
                                        note=f"lane intake {job['job_dir']}: {DECLARED_LOST}",
                                        audit_action="RECONCILE_DECLARED_LOST",
                                        evidence=f"request_id={c['request_id']} reason={lost.get('reason')}"[:300],
                                        db=broker_db)
                if not out.get("ok"):
                    failures.append(f"{c['slot_id']}: {out.get('code')}")
                continue
            amount = float(row["amount"]) if row.get("amount") is not None else None
            if amount is None:
                failures.append(f"{c['slot_id']}: no reservation amount")
                continue
            audit_action, evidence, spent = "", "", amount
            late, late_failed = marks.get("reconcile_late"), marks.get("reconcile_late_failed")
            held, held_failed = marks.get("reconcile_request_held"), marks.get("reconcile_request_held_failed")
            failed_rec = marks.get("failed_receipt")
            inelig = marks.get("reconcile_ineligible_spent")
            no_res = marks.get("reconcile_no_result")
            stale = marks.get("reconcile_stale")
            if isinstance(inelig, dict) and c["state"] == "INELIGIBLE_SPENT" and not c["clip_sha256"] \
                    and not c["take_id"] and row.get("phase") != "PREPARING":
                # D29b: delivered and paid for, never registered: the normal per-child spend, audited
                audit_action = "RECONCILE_INELIGIBLE_SPENT"
                evidence = (f"request_id={c['request_id']} sha256={str(inelig.get('sha256', ''))[:64]} "
                            f"ineligible={str(inelig.get('ineligible_reason', ''))[:40]} "
                            f"source={str(inelig.get('source', ''))[:20]} receipt={str(inelig.get('receipt', ''))[:120]}")
            elif c["state"] == "INELIGIBLE_SPENT":   # never an unaudited close: no (readable) evidence -> leave it open
                failures.append(f"{c['slot_id']}: INELIGIBLE_SPENT without audit evidence")
                continue
            elif isinstance(no_res, dict) and c["state"] == "FAILED_TERMINAL" and not c["clip_sha256"] \
                    and not c["take_id"] and row.get("phase") != "PREPARING":
                # D29c: a send that reached prompt_send and never returned anything: the normal per-child spend, audited
                audit_action = "RECONCILE_NO_RESULT"
                evidence = (f"request_id={c['request_id']} record={str(no_res.get('record', ''))[:60]} "
                            f"checked_at={str(no_res.get('checked_at', ''))[:40]} "
                            f"send_at={str(no_res.get('send_at', ''))[:40]} age_s={no_res.get('age_s')}")
            elif isinstance(stale, dict) and c["state"] == "FAILED_TERMINAL" and not c["clip_sha256"]                     and not c["take_id"] and row.get("phase") != "PREPARING":
                # WP S: the operator's stale close, spent like any abandoned send (the broker keeps 300 chars of this)
                audit_action = "RECONCILE_STALE"
                evidence = (f"operator={str(stale.get('operator', ''))[:40]} "
                            f"record_sha256={str(stale.get('record_sha256', ''))[:64]} "
                            f"path={str(stale.get('path', ''))[:12]} request_id={str(c['request_id'])[:80]} "
                            f"send_at={str(stale.get('send_at', ''))[:25]} age_s={stale.get('age_s')}")
            elif isinstance(held_failed, dict) and c["state"] == "FAILED_TERMINAL" and not c["clip_sha256"] \
                    and row.get("phase") != "PREPARING":
                audit_action = "RECONCILE_REQUEST_HELD_FAILED"
                spent = amount if held_failed.get("rejected_clip_sha256") else 0.0
                evidence = (f"request_id={c['request_id']} status={str(held_failed.get('receipt_status', ''))[:40]} "
                            f"receipt={str(held_failed.get('receipt', ''))[:120]}")
            elif isinstance(held, dict) and c["state"] == "REGISTERED" and c["clip_sha256"] \
                    and row.get("phase") != "PREPARING":
                audit_action = "RECONCILE_REQUEST_HELD"
                evidence = (f"request_id={c['request_id']} sha256={c['clip_sha256']} "
                            f"receipt={str(held.get('receipt', ''))[:120]}")
            elif isinstance(late_failed, dict) and c["state"] == "FAILED_TERMINAL" and row.get("phase") != "PREPARING":
                audit_action = "RECONCILE_LATE_FAILED"
                spent = amount if late_failed.get("rejected_clip_sha256") else 0.0
                evidence = (f"request_id={c['request_id']} status={str(late_failed.get('receipt_status', ''))[:40]} "
                            f"receipt={str(late_failed.get('receipt', ''))[:120]} "
                            f"result_zip_sha256={str(late_failed.get('result_zip_sha256', ''))[:64]}")
            elif isinstance(failed_rec, dict) and c["state"] == "FAILED_TERMINAL" and not c["clip_sha256"] \
                    and row.get("phase") != "PREPARING":
                spent = amount if failed_rec.get("rejected_clip_sha256") else 0.0
            elif isinstance(late, dict) and c["state"] == "REGISTERED" and c["clip_sha256"] \
                    and row.get("phase") != "PREPARING":
                audit_action = "RECONCILE_LATE_RESULT"
                evidence = (f"request_id={c['request_id']} sha256={c['clip_sha256']} "
                            f"receipt={str(late.get('receipt', ''))[:120]} "
                            f"result_zip_sha256={str(late.get('result_zip_sha256', ''))[:64]} "
                            f"source={str(late.get('chat_url_source', ''))[:40]}")
            elif row.get("phase") == "PREPARING":   # only the audited reconcile may close a child that never left PREPARING
                try:
                    rec = json.loads(c["evidence"] or "{}").get("reconcile")
                except ValueError:
                    rec = None
                if c["state"] != "REGISTERED" or not isinstance(rec, dict) or not c["clip_sha256"]:
                    failures.append(f"{c['slot_id']}: broker child PREPARING without reconcile evidence")
                    continue
                audit_action = "RECONCILE_RESULT"
                evidence = (f"request_id={c['request_id']} sha256={c['clip_sha256']} "
                            f"receipt={str(rec.get('receipt', ''))[:120]}")
            out = broker_api.settle(job["lease_key"], spent=spent, child_key=c["child_key"],
                                    note=f"lane intake {job['job_dir']}: {c['state']}", audit_action=audit_action,
                                    evidence=evidence, db=broker_db)
            if not out.get("ok"):
                failures.append(f"{c['slot_id']}: {out.get('code')}")
        with store.transaction() as conn:
            if failures:
                add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="ALARM",
                          state="BROKER_SETTLE_FAILED", reason="; ".join(failures))
            elif not has_ambiguous:
                won = conn.execute("UPDATE jobs SET broker_settled = 1 WHERE job_key = ? AND broker_settled = 0 "
                                   "AND NOT EXISTS (SELECT 1 FROM children WHERE job_key = jobs.job_key AND state = 'AMBIGUOUS')",
                                   (job["job_key"],)).rowcount
                if won:   # two concurrent intakes: the broker settle is idempotent, the event is recorded once
                    add_event(conn, film_id=job["film_id"], job_key=job["job_key"], kind="BROKER_SETTLED",
                              payload={"children": [c["child_key"] for c in kids]})
        post["broker_settled"] = not failures and not has_ambiguous
        if failures:
            post["broker_settle_failures"] = failures
    if run_muse_steps and defer_muse_steps:   # THROUGHPUT_WP1 item 2: the runner's QC thread runs them later
        row = store.find_job(job["job_key"]) or job
        if row.get("qc_state") in STEP_OPEN or row.get("ui_state") in STEP_OPEN:
            post["qc"], post["qc_deferred_by"] = "DEFERRED", "RUNNER_ASYNC"
    elif run_muse_steps:
        post.update(_muse_steps(job, store, muse_runner or run_muse_cli))
    project_events_safely(store, afp_root, job["film_id"])
    return post
