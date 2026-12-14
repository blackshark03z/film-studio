"""Multi-account lane runner: every free Muse account pulls the next ready wave from one shared queue.

Replaces the hand-run per-account chains (one fixed account per chain, 45 s acquire retries, prepare before
acquire). Per wave, on the account that picked it:

    spec (muse lane-design, pure) -> broker ACQUIRE -> lane PREPARE -> producer (pool_runner, token on stdin) -> intake

Acquire comes before prepare, so an account refusal leaves no prepared job behind (the old order left ADMITTED
jobs with PENDING children that blocked the shot version: SHOT_VERSION_BUSY). A prepare failure releases the lease
at once. An account refusal puts the wave back on the queue for another account (work stealing); the refused
account waits (cooldown, busy) or retires (quarantine, non-ACTIVE, daily cap/quota). A halt stops all new acquires;
a running producer is never interrupted. ``after`` dependencies let chapter N's videos start while chapter N+1's
keyframes still run (pipelining instead of stage barriers); an optional per-wave ``pre`` command (review/promote
gate) runs before the spec.

The lease token stays in memory: it is piped to the producer and to ``broker release`` on stdin and scrubbed from
every log this module writes. Sends happen only in the producer; this module never touches a browser.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

# (argv, cwd, env, stdin_text, err_path) -> (exit code, stdout text)
Runner = Callable[[Sequence[str], Optional[str], Mapping[str, str], Optional[str], Optional[Path]], Tuple[int, str]]

SUBCOMMAND = {"video": "videos", "stills": "keyframes"}
STEP_OPEN = ("PENDING", "RUNNING", "FAILED")   # mirrors lane_intake.STEP_OPEN: qc_state / ui_state that still owe a step
RUNNER_ASYNC = "RUNNER_ASYNC"   # lane_intake post.qc_deferred_by of an intake run with --defer-muse-steps (qc_async)
KF_OPEN_JOB_STATES = ("AMBIGUOUS", "ADMITTED", "QUEUED")   # the job states lane_intake counts as attention
STOP_CODES = frozenset({"PRODUCTION_HALT", "HALT_PENDING", "STALE_EPOCH", "PROVIDER_DAILY_EXCEEDED"})
# a budget cap refusal is deterministic for this wave (the same total against the same cap): retrying it only burns
# acquire rounds (gpt1min: 6 retries), so it fails the wave at once; a smaller wave later in the queue may still fit
WAVE_FATAL_CODES = frozenset({"BATCH_INVALID", "NO_PRICE", "SHOT_VERSION_UNRESOLVED", "TAKE_REUSED", "CHILD_FENCED",
                              "USAGE", "BUDGET_EXCEEDED", "BUDGET_DAILY_EXCEEDED"})
# interim review R2: a cap refusal while a sibling wave of this run is RUNNING may be transient (the sibling's live
# reservation counts until it settles, possibly at 0): such a wave waits backoff_s and retries (max_wave_attempts);
# with no sibling running it fails at once
BUDGET_CAP_CODES = frozenset({"BUDGET_EXCEEDED", "BUDGET_DAILY_EXCEEDED"})
NEW_KEY_CODES = frozenset({"LEASE_EXISTS", "LEASE_HELD"})
SKIPPED_PLAN = "SKIPPED_PLAN"   # qc_full status: plan qc_full_audit=false, the caller owns the project-wide audit
EXIT_HALTED = 4   # muse_studio.core.lane_producer.EXIT_HALTED
EXIT_QUOTA_OUT = 8   # muse_studio.core.lane_producer.EXIT_QUOTA_OUT: Muse reported quota-out; intake parks the account
TERMINAL = ("DONE", "FAILED", "SKIPPED", "NOT_RUN")
# Muse video outage (HTTP 502/503, overloaded) in a failed receipt's reason/error text; quota/limit/policy text is not one
OUTAGE_TEXT = ("upstream unavailable", "upstream_unavailable", "overloaded", "http 502", "http 503", "502/503",
               "upstream_failure", "generation did not complete")
NOT_OUTAGE_TEXT = ("429", "quota", "limit", "captcha", "blocked", "policy", "verification", "unusual activity", "robot",
                    "turnstile", "out of credit", "insufficient credit", "no credits remaining", "out of usage",
                    "hết lượt", "verify you are human")
# a failed receipt with this text is a block on the account (quota, CAPTCHA, verification): D14 never resends a wave
# whose job carries one, even for its other (outage-text) shots
# (Muse's own QUOTA_MARKERS + CAPTCHA_MARKERS, headless_muse_client.py; a test pins that every one is matched here)
BLOCK_TEXT = ("429", "quota", "captcha", "verification", "unusual activity", "robot", "turnstile", "verify you are human",
              "limit reached", "daily limit", "video limit", "daily budget", "out of credit", "insufficient credit",
              "no credits remaining", "out of usage", "hết lượt")
OUTAGE_FIELDS = ("reason", "error", "error_kind", "upstream_kind", "upstream_status")
# WP LANE_STABILITY_SHIP1 S6: Muse refuses video for the region / account ("Video generation isn't available in your
# country or region (403 video_not_available)"): no render, no outage resend; with the plan key video_unavailable_hold
# the runner drops its pending video waves (NOT_RUN) instead of sending each into the same 403
VIDEO_UNAVAILABLE_TEXT = "video_not_available"
# intake child states that prove a send did NOT deliver: only these may be resent (D14). AMBIGUOUS / PENDING /
# REGISTERED / a missing child are never resent.
RESEND_SAFE_STATES = frozenset({"FAILED", "FAILED_TERMINAL", "NOT_SENT"})
# Custody journal (never the token): what a runner owes if it dies. One file PER RUNNER PROCESS, so two runners that
# share a logs_dir never overwrite each other; a dead runner's file is taken over (and removed) by the next run.
CUSTODY_GLOB = "runner_custody.*.json"


def custody_file(logs: Path, pid: int) -> Path:
    return Path(logs) / f"runner_custody.{pid}.json"


MIN_FREE_GB_ENV, DEFAULT_MIN_FREE_GB = "AFP_MIN_FREE_GB", 5.0   # mirrors lane_jobs (LOW_DISK floor of lane prepare)
TIMINGS_NAME = "timings.jsonl"   # same rows as muse_studio.core.stage_timings (schema 1); no import across packages


class PlanError(ValueError):
    pass


@dataclass
class Wave:
    wave_id: str
    kind: str
    ids: List[str]
    spec_args: List[str] = field(default_factory=list)
    after: List[str] = field(default_factory=list)
    accounts: Optional[List[str]] = None
    pre: Optional[List[str]] = None
    state: str = "PENDING"
    account: str = ""
    attempts: int = 0
    excluded: set = field(default_factory=set)
    detail: Dict[str, Any] = field(default_factory=dict)
    resend_of: str = ""      # the first wave of a keyframe-resend chain ("" for a planned wave)
    cap_wait_acct: str = ""  # interim R2a: the account that sits out a transient cap refusal of this wave ...
    cap_wait_until: float = 0.0   # ... and the clock time before which no OTHER account may take the wave
    resend_round: int = 0    # 0 for a planned wave, n for the nth automatic keyframe resend
    backoff_s: float = 0.0   # D14: an outage resend waits this long (once) before its first attempt


@dataclass
class Account:
    account_id: str
    retired: str = ""
    retired_kind: str = ""   # RETIRE_KINDS: why the flag is set (only QUOTA_OUT means the account is out of quota)
    waits: int = 0
    busy_s: float = 0.0
    idle_s: float = 0.0
    waves: List[str] = field(default_factory=list)
    probed_at: float = 0.0   # runner clock of the last re-probe this runner did (0 = unknown: the broker decides)
    reprobes: int = 0        # consecutive refusal-driven re-probes without an admitted wave
    busy_streak: int = 0     # consecutive "busy" refusals (another ACTIVE lease): drives the short-then-growing backoff


def _classify_account_refusal(reason: str) -> Tuple[str, float]:
    """(action, seconds) for a NO_ACCOUNT_LEASE reason of a pinned account:
    WAIT n | PARK n (broker quota-out park, n s left) | RETIRE | WAVE_SKIP | BACKOFF | BUSY | REPROBE (stale or
    never-probed quota probe)."""
    r = reason or ""
    if "QUARANTINED_PENDING_RECONCILE" in r:
        return "RETIRE", 0.0
    if re.search(r"is busy \(lease \S+ ACTIVE\)", r):
        return "BUSY", 0.0
    m = re.search(r"cools down for (\d+(?:\.\d+)?) s", r)
    if m:
        return "WAIT", float(m.group(1))
    if "is out of quota until" in r:
        # a broker quota-out park (rolling window, backoff): the account is usable again when it ends. The broker
        # appends "[retry in N s]"; a refusal without it cannot be timed, so it retires like a hard quota signal.
        m = re.search(r"\[retry in (\d+) s\]", r)
        return ("PARK", float(m.group(1))) if m else ("RETIRE", 0.0)
    if re.search(r"daily video cap|daily quota|weekly quota|; needs \d", r):
        return "RETIRE", 0.0
    # after the RETIRE rule: "weekly quota X% is below the reserve ...; re-probe requested" is a quota signal, not a stale probe
    if "re-probe requested" in r:
        return "REPROBE", 0.0
    if "slot(s); the batch has" in r:
        return "WAVE_SKIP", 0.0
    if re.search(r"is [A-Z_]+ \(", r) or "is not registered" in r:
        return "RETIRE", 0.0
    return "BACKOFF", 0.0


RETIRE_KINDS = ("QUOTA_OUT", "QUARANTINED", "CUSTODY_HELD", "REPROBE_FAILED", "WAITS", "ACCOUNT_STATE", "OTHER")


def retire_kind(why: str) -> str:
    """Why a runner stopped using an account. D20: a held lease / unsettled custody / failed re-probe is NOT a quota-out;
    callers that drop an account from a rotation must do so on ``QUOTA_OUT`` only."""
    r = (why or "").strip()
    # custody first: the runner's own custody reasons embed lease keys / job dirs that carry the wave id, and a wave
    # may be called "quota-out"; a provider quota text never contains these phrases
    if re.search(r"broker settlement|custody held|not released|acquire outcome unknown|did not prove|uncollected|^collect |"
                 r"reconcile refused|\(lease held\)|startup custody", r):
        return "CUSTODY_HELD"
    if r.startswith(("re-probe", "broker probe", "still refused as stale")):
        return "REPROBE_FAILED"
    if "QUARANTINED_PENDING_RECONCILE" in r:
        return "QUARANTINED"
    if re.search(r"out of quota|quota-out|daily video cap|daily quota|weekly quota|; needs \d", r):
        return "QUOTA_OUT"
    if r.startswith("waited "):
        return "WAITS"
    if re.search(r"is [A-Z_]+ \(|is not registered", r):
        return "ACCOUNT_STATE"
    return "OTHER"


PACE_HALT_POLL_S = 2.0   # WP SO4: how often a waiting worker looks at the machine-wide halt (flag on only)
QC_WORKERS_DEFAULT = 3   # SPEED WP S2: lane-qc threads when qc_parallel_v1 is on


def _qc_parallel_on(plan: Mapping[str, Any]) -> bool:
    """SPEED WP S2 flag of a loaded plan (load_plan sets world_rules.qc_parallel_v1 only when on)."""
    return (plan.get("world_rules") or {}).get("qc_parallel_v1") is True


def _qc_parallel_raw(raw: Mapping[str, Any]) -> bool:
    """qc_parallel_v1 for a raw plan: the Muse project's story_bible.json world_rules only (muse_film resolved against
    the plan cwd, as the subprocesses resolve it), the same source qc-audit reads, so runner and audit never disagree.
    The plan's own world_rules do not turn it on. Unreadable bible = off."""
    try:
        film = Path(str(raw["muse_film"]))
        if not film.is_absolute():
            film = Path(str(raw.get("cwd") or os.getcwd())) / film
        doc = json.loads((film / "story_bible.json").read_text(encoding="utf-8"))
        wr = doc.get("world_rules") if isinstance(doc, dict) else None
        return isinstance(wr, dict) and wr.get("qc_parallel_v1") is True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def load_plan(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate a plan dict; returns a normalized copy. Raises PlanError."""
    if not isinstance(raw, Mapping):
        raise PlanError("the plan must be a JSON object")
    need = ("film_root", "muse_film", "muse_tag", "python", "logs_dir", "accounts", "waves")
    miss = [k for k in need if not raw.get(k)]
    if miss:
        raise PlanError("the plan needs " + ", ".join(miss))
    accounts = [str(a) for a in raw["accounts"]]
    if len(set(accounts)) != len(accounts):
        raise PlanError("accounts repeat")
    waves: List[Wave] = []
    seen: set = set()
    for w in raw["waves"]:
        wid = str(w.get("wave_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", wid):
            raise PlanError(f"wave_id {wid!r}: 1-40 of [A-Za-z0-9_.-]")
        if wid in seen:
            raise PlanError(f"wave_id {wid} repeats")
        if w.get("kind") not in SUBCOMMAND:
            raise PlanError(f"{wid}: kind must be one of {sorted(SUBCOMMAND)}")
        ids = [str(i) for i in (w.get("ids") or [])]
        if not ids:
            raise PlanError(f"{wid}: ids is empty")
        allowed = [str(a) for a in w["accounts"]] if w.get("accounts") else None
        if allowed and not set(allowed) <= set(accounts):
            raise PlanError(f"{wid}: accounts outside the plan's accounts")
        pre = [str(x) for x in w["pre"]] if w.get("pre") else None
        waves.append(Wave(wid, w["kind"], ids, [str(x) for x in (w.get("spec_args") or [])],
                          [str(x) for x in (w.get("after") or [])], allowed, pre))
        seen.add(wid)
    qc_scope = raw.get("qc_scope", "full")   # WP-S1: "wave" = scoped intake qc-audit + one full audit at the end
    if qc_scope not in ("full", "wave"):
        raise PlanError("qc_scope is 'full' or 'wave'")
    kf_resend_max = raw.get("kf_resend_max", 1)
    if isinstance(kf_resend_max, bool) or not isinstance(kf_resend_max, int) or kf_resend_max < 0:
        raise PlanError("kf_resend_max is an integer >= 0")
    outage_resend_max = raw.get("outage_resend_max", 2)   # D14: at most 2 resends of one child
    if isinstance(outage_resend_max, bool) or not isinstance(outage_resend_max, int) or outage_resend_max < 0:
        raise PlanError("outage_resend_max is an integer >= 0")
    outage_backoff = raw.get("outage_resend_backoff_s", 120)   # round n waits n * this (120 s, 240 s)
    if isinstance(outage_backoff, bool) or not isinstance(outage_backoff, (int, float)) or outage_backoff < 0:
        raise PlanError("outage_resend_backoff_s is a number >= 0")
    qc_async = raw.get("qc_async", False)   # THROUGHPUT_WP1 item 2: qc-audit / UI projection off the account path
    if not isinstance(qc_async, bool):
        raise PlanError("qc_async is true or false")
    qc_async_retries = raw.get("qc_async_retries", 2)
    if isinstance(qc_async_retries, bool) or not isinstance(qc_async_retries, int) or qc_async_retries < 0:
        raise PlanError("qc_async_retries is an integer >= 0")
    spec_prune = raw.get("spec_prune", False)   # THROUGHPUT_WP1 item 5b: re-run a spec without the ids it names
    if not isinstance(spec_prune, bool):
        raise PlanError("spec_prune is true or false")
    rules = raw.get("world_rules") or {}
    speed_t = isinstance(rules, Mapping) and rules.get("speed_t_v1") is True
    qc_full_audit = raw.get("qc_full_audit", True) if speed_t else True
    if not isinstance(qc_full_audit, bool):
        raise PlanError("qc_full_audit is true or false")
    producer_timeout = raw.get("producer_timeout_s", 0) if speed_t else 0
    if (isinstance(producer_timeout, bool) or not isinstance(producer_timeout, (int, float))
            or not math.isfinite(producer_timeout) or producer_timeout < 0):
        raise PlanError("producer_timeout_s is a finite number >= 0")
    qc_parallel = _qc_parallel_raw(raw)
    qc_workers = raw.get("qc_workers", QC_WORKERS_DEFAULT) if qc_parallel else QC_WORKERS_DEFAULT
    if isinstance(qc_workers, bool) or not isinstance(qc_workers, int) or not 1 <= qc_workers <= 8:
        raise PlanError("qc_workers is an integer 1..8")
    canary_max_fail = raw.get("canary_max_fail", 10)
    if isinstance(canary_max_fail, bool) or not isinstance(canary_max_fail, int) or canary_max_fail < 1:
        raise PlanError("canary_max_fail is an integer >= 1")
    for w in waves:
        bad = [d for d in w.after if d not in seen]
        if bad:
            raise PlanError(f"{w.wave_id}: after names unknown waves {bad}")
    _check_acyclic(waves)
    policy = raw.get("dep_policy", "done")
    if policy not in ("done", "finished"):
        raise PlanError("dep_policy is 'done' or 'finished'")
    out = {
        "film_root": str(raw["film_root"]), "muse_film": str(raw["muse_film"]), "muse_tag": str(raw["muse_tag"]),
        "python": str(raw["python"]), "cwd": str(raw["cwd"]) if raw.get("cwd") else None,
        "logs_dir": str(raw["logs_dir"]), "accounts": accounts, "waves": waves,
        "env": {str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        "producer_env": {str(k): str(v) for k, v in (raw.get("producer_env") or {}).items()},
        "epoch": int(raw.get("epoch", 1)), "holder": str(raw.get("holder") or "agent:lane-runner"),
        "lease_prefix": str(raw.get("lease_prefix") or "L-run"), "dep_policy": policy,
        "backoff_s": float(raw.get("backoff_s", 60)), "max_wait_s": float(raw.get("max_wait_s", 600)),
        # T4: a "busy" refusal (the account's lease is still ACTIVE) is retried after busy_backoff_first_s, doubling up to
        # backoff_s; the counter resets on any admitted wave. Cooldown / quota / outage waits are NOT shortened.
        "busy_backoff_first_s": max(1.0, float(raw.get("busy_backoff_first_s", 12))),
        "max_account_waits": int(raw.get("max_account_waits", 60)),   # consecutive waits without a granted lease
        "max_park_s": float(raw.get("max_park_s", 86400)),   # longest broker quota park a lane sits out (else retire)
        "max_wave_attempts": int(raw.get("max_wave_attempts", 6)),
        "intake_retries": max(0, int(raw.get("intake_retries", 2))),
        "async_collect": bool(raw.get("async_collect", False)),
        "submit_wait_s": float(raw.get("submit_wait_s", 90)),
        "collect_interval_s": float(raw.get("collect_interval_s", 180)),
        # T4: sleeps before the 2nd and 3rd collect poll (Muse jobs take ~4-8 min, a poll is read-only and cheap);
        # every later poll waits collect_interval_s. Each is capped at collect_interval_s.
        "collect_early_s": [max(1.0, float(x)) for x in raw.get("collect_early_s", (30, 60))],
        "collect_deadline_s": float(raw.get("collect_deadline_s", 3600)),
        "collect_wait_s": float(raw.get("collect_wait_s", 45)),
        "kf_resend_max": kf_resend_max,
        "qc_scope": qc_scope,
        **({"world_rules": {"speed_t_v1": True}, "qc_full_audit": qc_full_audit,
            "producer_timeout_s": float(producer_timeout)} if speed_t else {}),
        **({"qc_workers": qc_workers} if qc_parallel else {}),
        "qc_async": qc_async, "qc_async_retries": qc_async_retries, "spec_prune": spec_prune,
        # Muse video outage: one 1-shot canary wave at a time while it lasts, resend the outage-failed shots
        "outage_canary": bool(raw.get("outage_canary", True)), "outage_resend_max": outage_resend_max,
        # S6 (lane_stability_v1): only when set, so a plan without it parses byte-identical to main
        **({"video_unavailable_hold": True} if raw.get("video_unavailable_hold") is True else {}),
        "outage_resend_backoff_s": float(outage_backoff),
        "canary_max_fail": canary_max_fail,
        # L63: re-probe an idle account before the broker's probe_max_age_s (6 h) runs out; 0 = only on a refusal
        "reprobe_after_s": max(0.0, float(raw.get("reprobe_after_s", 18000))),
        "max_reprobes": max(1, int(raw.get("max_reprobes", 3))),
        # D21: refuse a wave (before any lease) when a working drive has less than this free; None = AFP_MIN_FREE_GB / 5
        "min_free_gb": None if raw.get("min_free_gb") is None else _gb(raw["min_free_gb"], "min_free_gb"),
        "disk_warn_gb": None if raw.get("disk_warn_gb") is None else _gb(raw["disk_warn_gb"], "disk_warn_gb"),
        # D13: skip waves a crashed run of this plan already finished (same wave fingerprint, state DONE)
        "resume": bool(raw.get("resume", False)),
    }
    if qc_parallel:   # SPEED WP S2: OFF leaves the plan dict as before
        out["world_rules"] = {**out.get("world_rules", {}), "qc_parallel_v1": True}
    from film_pipeline.agentic import send_pacing   # WP SO4: each key is added only when its flag is on
    pace = {**({"halt_poll": True} if send_pacing.cooldown_enabled() or
               send_pacing.cooldown_enabled({str(k): str(v) for k, v in (raw.get("env") or {}).items()}) else {}),
            **({"reprobe_parallel": True} if send_pacing.reprobe_parallel(raw.get("reprobe_parallel"), raw.get("env"))
               else {})}
    if pace:
        out["world_rules"] = {**out.get("world_rules", {}), "send_pacing_v1": pace}
    return out


DEFAULT_REPROBE_MAX_WORKERS = 3


def _reprobe_max_workers(env: Optional[Mapping[str, Any]], count: int, parallel: bool) -> int:
    if not parallel or count <= 1:
        return 1
    raw = (env or {}).get("AFP_REPROBE_MAX_WORKERS")
    if raw is None:
        raw = os.environ.get("AFP_REPROBE_MAX_WORKERS")
    try:
        cap = int(str(raw).strip()) if raw is not None and str(raw).strip() else DEFAULT_REPROBE_MAX_WORKERS
    except ValueError:
        cap = DEFAULT_REPROBE_MAX_WORKERS
    return max(1, min(max(1, cap), count))


def reprobe_accounts_parallel(reprobe: Callable[[str], str], accts: Sequence[str], *, stop_event: threading.Event,
                              max_workers: int, halt_check: Optional[Callable[[], bool]] = None) -> Dict[str, str]:
    """Run ``reprobe(account) -> 'ok' | 'retire:<why>' | 'halt'`` for each account on up to ``max_workers`` threads
    (WP SO4c). Results come back in input order. A ``halt`` sets ``stop_event``; an account not yet started when it is
    set returns ``skipped:halt`` (never ``ok``); one in flight finishes. ``halt_check()`` (machine-wide halt) is asked
    before each account starts and, when true, stops them all. An exception is ``retire:... crashed``."""
    accts = list(dict.fromkeys(accts))
    results: Dict[str, str] = {}
    lock, queue = threading.Lock(), list(accts)

    def work() -> None:
        while True:
            with lock:
                if not queue:
                    return
                a = queue.pop(0)
                if not stop_event.is_set() and halt_check is not None:
                    try:
                        if halt_check():
                            stop_event.set()
                    except Exception:
                        pass
                if stop_event.is_set():
                    results[a] = "skipped:halt"
                    continue
            try:
                r = reprobe(a)
            except Exception as exc:
                r = f"retire:re-probe of {a} crashed: {type(exc).__name__}: {str(exc)[:120]}"
            if r == "halt":
                stop_event.set()
            with lock:
                results[a] = r

    threads = [threading.Thread(target=work, name=f"reprobe-{i}", daemon=True)
               for i in range(max(1, min(int(max_workers), len(accts))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {a: results[a] for a in accts}


def _gb(v: Any, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        raise PlanError(f"{name} is a number >= 0")
    return float(v)


def named_ids(reason: str, ids: Sequence[str]) -> Set[str]:
    """Wave ids a spec refusal names as ``<id>:`` (word-bounded, so ``S610:`` never matches ``S610__dp_x:``)."""
    return {i for i in ids if re.search(r"(?<![\w])" + re.escape(str(i)) + r":", str(reason or ""))}


def wave_fingerprint(w: "Wave") -> str:
    """Identity of a planned wave across runs: what it sends, not where it ran."""
    import hashlib
    body = json.dumps([w.wave_id, w.kind, w.ids, w.spec_args], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _check_acyclic(waves: List[Wave]) -> None:
    deps = {w.wave_id: list(w.after) for w in waves}
    state: Dict[str, int] = {}

    def visit(n: str, path: List[str]) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            raise PlanError("after forms a cycle: " + " -> ".join(path + [n]))
        state[n] = 1
        for d in deps[n]:
            visit(d, path + [n])
        state[n] = 2

    for n in deps:
        visit(n, [])


# D27: only DLL initialization failure identifies loader startup failure. Memory/commit errors may occur after sends.
EXIT_SPAWN_FAILED = 125   # default_runner could not even create the process (OSError from Popen) after its retries
SPAWN_INIT_FAILURE_RCS = frozenset({0xC0000142})
SPAWN_RETRIES = 3         # default_runner re-spawns a command that died in loader init, 2 s, 4 s, 8 s apart
SPAWN_BACKOFF_S = 2.0
SPAWN_GAP_S = 0.15        # minimum spacing between two process creations in this runner (caps a spawn burst)
SPAWN_INIT_MAX_RUN_S = 10.0   # a command that ran longer than this did run: its exit code is its own
_SPAWN_LOCK = threading.Lock()


# ship2-readiness W6 (D23): a fault of the run itself (runtime tree, interpreter, browsers). Every command of the run
# would fail alike, so the run stops once and nothing is charged to the wave that met it.
RUNTIME_FAULT = "RUNTIME_FAULT"
_RUNTIME_FAULT_LINE = re.compile(
    r"^\s*(RUNTIME_(?:MANIFEST_MISMATCH|LANE_NO_MANIFEST|DATA_NOT_MIGRATED|LANE_ENTRY_REFUSED|LANE_RUN_POOL_REFUSED)\b.*"
    r"|ModuleNotFoundError: No module named .*"
    r"|.*Executable doesn't exist at .*)$", re.M)


def runtime_fault(rc: int, *texts: str) -> str:
    """The run-level fault a failed command reports ("" = none): a runtime refusal line, a missing Python module or
    browser on its output, or the JSON code ``RUNTIME_UNAVAILABLE``."""
    if rc == 0:
        return ""
    for text in texts:
        found = _RUNTIME_FAULT_LINE.search(text or "")
        if found:
            return found.group(1).strip()[:200]
        doc = _json(text or "")
        if doc.get("code") == "RUNTIME_UNAVAILABLE":
            return f"RUNTIME_UNAVAILABLE: {str(doc.get('reason') or '')[:160]}"
    return ""


def _tail_text(path: Path, size: int = 4000) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - size))
            return fh.read().decode("utf-8", errors="replace").replace("\r\n", "\n")
    except OSError:
        return ""


def is_spawn_failure(rc: int) -> bool:
    """True for an exit code that means "the process could not be started", not "the command failed"."""
    return rc == EXIT_SPAWN_FAILED or (rc & 0xFFFFFFFF) in SPAWN_INIT_FAILURE_RCS


PRODUCER_WAIT_MARGIN_S = 300.0   # left to the producer to collect, write lane_result and exit after its wait is capped


def producer_wait_cap_s(producer_timeout_s: float) -> int:
    """Seconds the producer may wait for a result so that it exits on its own before ``producer_timeout_s`` kills it:
    the timeout minus a margin, never below 1. The wait clock starts only after setup, upload and Enter (probe: uploads
    41-67 s), so the margin is 10 % but at least 120 s (half the timeout when it is under 240 s), at most
    ``PRODUCER_WAIT_MARGIN_S``. The cap bounds the wait, not the whole producer: a slower setup still ends in the kill."""
    t = float(producer_timeout_s)
    margin = min(PRODUCER_WAIT_MARGIN_S, max(0.1 * t, min(120.0, 0.5 * t)))
    return max(1, int(t - margin))


EXIT_PRODUCER_TIMEOUT = 124
PRODUCER_EXIT_WAIT_S = 20.0   # runner error with a live producer: how long to wait for it to exit before holding custody
PRODUCER_EXIT_POLL_S = 1.0   # default_runner killed a command that outlived its ``timeout_s`` (plan producer_timeout_s)


class ProducerNotStopped(RuntimeError):
    """The producer_timeout_s kill could not be confirmed (root alive, or the tree kill failed): a descendant may still
    be sending. The caller must keep custody (no intake, no release, no resend)."""


class _WindowsProducerJob:
    """Own descendants before the suspended producer runs, including orphaned grandchildren."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                       wintypes.DWORD, ctypes.c_void_p]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def start(self, p: Any) -> None:
        import ctypes
        from ctypes import wintypes
        if not self.api.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(p._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = [wintypes.HANDLE]
        resume.restype = ctypes.c_long
        if resume(wintypes.HANDLE(int(p._handle))) < 0:
            raise OSError("could not resume suspended producer")

    def stop(self) -> bool:
        from ctypes import wintypes
        ctypes = self.ctypes

        class Accounting(ctypes.Structure):
            _fields_ = [("times", ctypes.c_longlong * 4), ("faults", wintypes.DWORD),
                        ("total", wintypes.DWORD), ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]

        if not self.api.TerminateJobObject(self.handle, EXIT_PRODUCER_TIMEOUT):
            return False
        end = time.monotonic() + 30
        while time.monotonic() < end:
            info = Accounting()
            if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                return False
            if info.active == 0:
                return True
            time.sleep(0.01)
        return False

    def close(self) -> None:
        self.api.CloseHandle(self.handle)


def _producer_concluded(entry: Mapping[str, Any], alive: Callable[[int], bool], jobs_db: Optional[Path] = None) -> bool:
    """True when the journalled producer finished its run by itself: its recorded pid is gone, nothing holds its batch
    lock (the Muse producer holds it from before the send until after its last write) and its ``lane_result.json`` for
    THIS batch is on disk. Nothing of that run can send after that. Anything missing or unreadable: False.
    ship1 D60: a producer killed before it wrote ``lane_result.json`` can never prove that; the same dead pid and free
    lock then count when the job was CLOSED by an official command (:func:`_officially_closed`)."""
    pid, jd_path = entry.get("producer_pid"), str(entry.get("jd_path") or "")
    if type(pid) is not int or pid <= 0 or not jd_path or alive(pid):
        return False
    from film_pipeline.agentic import lane_intake as LI
    job = Path(jd_path)
    try:
        with LI._stale_batch_hold(job.parent / f".{job.name}.lock"):
            try:
                result = json.loads((job / "lane_result.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result = None
            if isinstance(result, dict) and result.get("batch_id") == job.name:
                return True
            return result is None and _officially_closed(job, jobs_db)
    except (LI.ReconcileRefused, OSError, ValueError):
        return False


def _officially_closed(job: Path, jobs_db: Optional[Path] = None) -> bool:
    """ship1 D60: the AFP job of this job dir is closed for good by an operator's official command: job state FAILED
    (W2) or NOT_SENT (W1, every child NOT_SENT), broker settled, and EVERY child carries a W2 declared-lost (FAILED_TERMINAL / DECLARED_LOST) or a W1
    not-delivered (NOT_SENT / NOT_DELIVERED) mark. Both closes refuse while the batch lock is held and need the
    account gone or proof the batch never reached Muse. Read-only; anything missing or unreadable: False."""
    import sqlite3
    from film_pipeline.agentic import lane_intake as LI, lane_jobs
    try:
        db = Path(jobs_db) if jobs_db else lane_jobs.default_jobs_db()
        if not db.is_file():
            return False
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT job_key, job_dir_path, state, broker_settled FROM jobs WHERE job_dir = ?",
                              (job.name,)).fetchone()
            if row is None:
                return False
            children = [dict(c) for c in con.execute("SELECT state, reason, evidence FROM children WHERE job_key = ?",
                                                     (row["job_key"],))]
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return False
    try:
        same_dir = os.path.normcase(os.path.abspath(str(row["job_dir_path"]))) == os.path.normcase(os.path.abspath(job))
    except (TypeError, ValueError):
        return False
    if not same_dir or row["state"] not in ("FAILED", "NOT_SENT") or row["broker_settled"] != 1 or not children:
        return False
    return all(LI._lost_mark(c) is not None or LI._not_delivered_mark(c) is not None for c in children)


def producer_tree_held(entry: Mapping[str, Any], marker: Path, alive: Callable[[int], bool],
                       jobs_db: Optional[Path] = None) -> bool:
    """Whether a speed_t custody entry still holds because a descendant of its producer may be sending. A kill the
    runner SAW fail (``kill_unconfirmed`` or its marker file) always holds. A bare ``tree_unconfirmed`` is only the
    mark written before the producer starts, left behind when the runner died first (Codex r2 R3): it holds until the
    producer is proven to have finished (:func:`_producer_concluded`)."""
    if entry.get("kill_unconfirmed") or marker.exists():
        return True
    return bool(entry.get("tree_unconfirmed")) and not _producer_concluded(entry, alive, jobs_db)


def _kill_tree(pid: int) -> bool:
    """Kill ``pid`` and its children (a producer may start a headless browser). Never raises; the caller still calls
    Popen.kill() on the root. True only when ``taskkill /T /F`` itself reports success (rc 0). Fail closed: taskkill
    also fails (rc 255) when the launcher exits as its child dies, so some real kills count as unconfirmed. The Windows
    timeout path uses a Job Object instead; this fallback never confirms a tree on an unsupported platform."""
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=30, check=False)
            return r.returncode == 0
    except Exception:   # noqa: BLE001
        return False
    return False


def default_runner(argv: Sequence[str], cwd: Optional[str], env: Mapping[str, str], stdin_text: Optional[str],
                   err_path: Optional[Path], on_start: Optional[Callable[[int], None]] = None,
                   timeout_s: Optional[float] = None, speed_t_v1: bool = False) -> Tuple[int, str]:
    """Run one command. ``on_start(pid)`` is called right after the process exists (D13: the runner journals the producer
    pid, because on Windows the producer survives the runner's death). ``timeout_s`` (None = wait forever, today's
    behaviour): a command still running after that many seconds is killed (with its children) and returns
    :data:`EXIT_PRODUCER_TIMEOUT`, so the caller's own failed-command path (intake with that exit code, custody rules)
    takes over instead of a hung process holding its lease for ever."""
    err = open(err_path, "wb") if err_path else subprocess.DEVNULL
    if not speed_t_v1:
        try:
            p = subprocess.Popen(list(argv), cwd=cwd, env=dict(env), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=err)
            if on_start is not None:
                try:
                    on_start(p.pid)
                except Exception:
                    pass
            stdout, _ = p.communicate((stdin_text or "").encode("utf-8"))
        finally:
            if err_path:
                err.close()
        return p.returncode, stdout.decode("utf-8", errors="replace")
    timed_out = False
    job = None
    try:
        for attempt in range(SPAWN_RETRIES + 1):
            timed_out = False
            t_run = time.monotonic()
            try:
                if timeout_s is not None and os.name == "nt":
                    job = _WindowsProducerJob()
                with _SPAWN_LOCK:   # one process creation at a time, spaced: a burst of spawns exhausts desktop heap
                    p = subprocess.Popen(list(argv), cwd=cwd, env=dict(env), stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=err,
                                         **({"creationflags": 0x00000004} if job else {}))  # CREATE_SUSPENDED
                    if job:
                        try:
                            job.start(p)
                        except OSError:
                            p.kill()   # still suspended: no provider code ran
                            p.communicate(timeout=30)
                            raise
                    time.sleep(SPAWN_GAP_S)
            except OSError:   # could not create the process at all (resources): nothing ran
                if job:
                    job.close()
                    job = None
                if attempt < SPAWN_RETRIES:
                    time.sleep(SPAWN_BACKOFF_S * (2 ** attempt))
                    continue
                return EXIT_SPAWN_FAILED, ""
            if on_start is not None:
                try:
                    on_start(p.pid)
                except Exception:   # a journal problem must not orphan the process we just started
                    pass
            try:
                try:
                    stdout, _ = p.communicate((stdin_text or "").encode("utf-8"), timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    tree_ok = job.stop() if job else _kill_tree(p.pid)
                    p.kill()
                    try:
                        stdout, _ = p.communicate(timeout=30)
                    except Exception:   # noqa: BLE001 - a pipe held open by a grandchild must not hang the runner either
                        stdout = b""
                    if p.poll() is None:   # Codex H1: the root is still alive: do not report a stopped producer
                        raise ProducerNotStopped(f"producer pid {p.pid} did not die after producer_timeout_s kill; "
                                                 f"custody held")
                    if not tree_ok:   # Codex M2: the launcher died but its children may still be sending
                        raise ProducerNotStopped(f"producer pid {p.pid} was killed but its process tree could not be "
                                                 f"confirmed stopped (taskkill failed); custody held")
                    if err_path:
                        err.write(b"\n[lane_runner] killed by producer_timeout_s after %d s\n" % int(timeout_s or 0))
            except ProducerNotStopped:
                raise
            except Exception as exc:   # noqa: BLE001 - Codex r4 H3: waiting or killing failed, the producer may run on
                if on_start is None:   # Codex r5 M: only the producer (the one command with on_start) holds custody
                    raise
                raise ProducerNotStopped(f"producer pid {p.pid}: {type(exc).__name__} while waiting for it; its "
                                         f"process tree is not confirmed stopped; custody held") from exc
            if (on_start is None and not timed_out and is_spawn_failure(p.returncode) and attempt < SPAWN_RETRIES
                    and time.monotonic() - t_run < SPAWN_INIT_MAX_RUN_S and not stdout):
                if job:
                    job.close()
                    job = None
                time.sleep(SPAWN_BACKOFF_S * (2 ** attempt))   # loader init failed before main(): safe to run again
                continue
            break
    finally:
        if job:
            job.close()
        if err_path:
            err.close()
    return (EXIT_PRODUCER_TIMEOUT if timed_out else p.returncode), stdout.decode("utf-8", errors="replace")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _json(text: str) -> Dict[str, Any]:
    try:
        out = json.loads(text)
    except ValueError:
        # a tool may print a banner before its JSON object: take the last top-level object
        i = text.find("{")
        try:
            out = json.loads(text[i:]) if i >= 0 else {}
        except ValueError:
            out = {}
    return out if isinstance(out, dict) else {}


ERROR_INVALID_PARAMETER = 87   # OpenProcess on a pid that does not exist


def _open_error_alive(err: int) -> bool:
    """OpenProcess failed with ``err``: dead only for "no such pid" (87). Access denied (5), resource errors (1450)
    and anything else may hide a live process, so they count as alive (fail closed: custody is held, never dropped)."""
    return err != ERROR_INVALID_PARAMETER


def _pid_alive(pid: int) -> bool:
    """True when a process with this pid is running (never signals it: on Windows os.kill would terminate it)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)   # type: ignore[attr-defined]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return _open_error_alive(ctypes.get_last_error())
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == 259   # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _free_bytes(path: Path) -> int:
    """Free bytes on the drive holding ``path`` (its nearest existing ancestor; the dir may not exist yet)."""
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


class LaneRunner:
    def __init__(self, plan: Dict[str, Any], *, runner: Runner = default_runner,
                 sleep: Optional[Callable[[float], None]] = None, clock: Callable[[], float] = time.time,
                 base_env: Optional[Mapping[str, str]] = None,
                 disk_probe: Optional[Callable[[Path], int]] = None,
                 feed: Optional[Callable[[Wave, str, Dict[str, Any]], Tuple[List[Wave], str]]] = None,
                 pull: Optional[Callable[[List[str]], Tuple[List[Wave], str]]] = None) -> None:
        self.plan = plan
        self.speed_t = (plan.get("world_rules") or {}).get("speed_t_v1") is True
        self._resuming = False
        # speed-t custody table (see _custody_job): jobs a live or unresolved producer may still send for, and jobs the
        # start-up intake settled. Keyed by the shot ids the job itself recorded, never by the current plan.
        self._custody_jobs: List[Dict[str, Any]] = []
        # WP G5 (High A): while start-up restores the previous run's rows no save may run (half-restored state on disk)
        self._save_hold = False
        self.state_write_error = ""   # last failed runner_state.json write ('' = the file is current): never silent
        # WP-S1 part 3: feed(wave, state, detail) -> (new waves, stop reason) is called OUTSIDE the lock, after a wave was
        # saved DONE/FAILED. Not a plan key; None (the default) is today's behaviour on every path.
        self.feed = feed
        self._feed_due: List[str] = []     # settled waves whose feed has not started
        self._feeding: Set[str] = set()    # settled waves whose feed is running
        self._fed_seen: Set[str] = set()   # a wave is fed once
        # THROUGHPUT_WP1 item 5b: pull(idle accounts) -> (new waves, stop) builds follow-ups when an account is idle,
        # instead of each feed pushing its own. Only with a feed; None (the default) is today's behaviour. A pull runs
        # once per state change (_pull_gen is bumped when a feed completes), one at a time, outside the lock.
        self.pull = pull if feed is not None else None
        self._pulling = False
        self._pull_gen, self._pulled_gen = 1, 0
        self.disk_probe = disk_probe or _free_bytes   # path -> free bytes of its drive (injectable for fakes)
        self.disk: Dict[str, Any] = {}                # last disk check (D21), shown in the summary
        self.resumed: Dict[str, Any] = {}             # what the start-up resume found and did (D13)
        self._journal: Dict[str, Dict[str, Any]] = {}  # lease_key -> custody entry on disk (never the token)
        self._journal_lock = threading.Lock()
        self.run_cmd = runner
        try:   # a runner that takes ``on_start`` reports its process pid (journalled for the producer, D13)
            params = inspect.signature(runner).parameters
            self._runner_reports_pid = "on_start" in params
            self._runner_takes_timeout = ("timeout_s" in params or any(
                x.kind is inspect.Parameter.VAR_KEYWORD for x in params.values()))   # producer_timeout_s needs it
        except (TypeError, ValueError):
            self._runner_reports_pid = False
            self._runner_takes_timeout = False
        self.clock = clock
        self.stop_event = threading.Event()
        self._sleep = sleep or self._idle_sleep
        self.waves: Dict[str, Wave] = {w.wave_id: w for w in plan["waves"]}
        # per-account custody of the attempt in flight: lease key, token (until the producer starts), job dir, whether
        # the producer step began. Read only by _runner_error, when an exception leaves a lease behind.
        self._custody: Dict[str, Dict[str, Any]] = {}
        self._qc_deferred: Dict[str, int] = {}   # T4: job dir -> drain attempts; its qc-audit was queued behind a lock
        self._qc_full: Optional[Dict[str, Any]] = None   # WP-S1 qc_scope='wave': the end-of-run full audit
        self._qc_issues: Dict[str, str] = {}     # T4: job dir -> a Muse step (qc / UI projection) that failed in the drain
        # THROUGHPUT_WP1 item 2 (qc_async): the QC thread's FIFO ({"wid", "jd", "bg"}; wave items first), the private
        # context of each QC_PENDING wave (its custody intake, producer exit, outage resend) and the thread's stop flag
        self._qc_queue: List[Dict[str, Any]] = []
        self._qc_ctx: Dict[str, Dict[str, Any]] = {}
        self._qc_closing = False
        # SPEED WP S2 (story_bible world_rules.qc_parallel_v1; OFF = one lane-qc thread, nothing below changes): N QC
        # workers; never two at once on one job dir; runner_state.json writes serialized (one shared tmp path)
        self.qc_parallel = _qc_parallel_on(plan)
        self._qc_inflight: Set[str] = set()
        self._save_lock = threading.Lock()
        self._save_seq = self._saved_seq = 0
        self.order = [w.wave_id for w in plan["waves"]]
        self.accounts: Dict[str, Account] = {a: Account(a) for a in plan["accounts"]}
        self.cond = threading.Condition()
        self._take_reserved: set = set()   # (kind, id, take) picked by a resend that is not a wave yet (see _free_take_index)
        self._reroute_ids: set = set()   # ids picked by a reroute; its wave joins self.waves only in _finish
        self._timing_lock = threading.Lock()
        self.stop_reason = ""
        self.logs = Path(plan["logs_dir"])
        self.env = {**(dict(base_env) if base_env is not None else dict(os.environ)), **plan["env"]}
        self.t_start = 0.0
        self.video_unavailable = False   # S6: a 403 video_not_available was seen (only with video_unavailable_hold)
        self.outage = False         # Muse video outage suspected: only a 1-shot canary video wave goes out (cond held)
        self.canary_inflight = ""   # wave id of the canary in flight
        self.canary_fails = 0       # consecutive canaries that failed on the outage

    # ---- bookkeeping -------------------------------------------------------------------------------------------
    def _timing(self, stage: str, t0: float, t1: float, status: str, **fields: Any) -> None:
        row = {"schema": 1, "stage": stage, "status": status, "start": _iso(t0), "end": _iso(t1),
               "wall_s": round(max(0.0, t1 - t0), 2)}
        row.update({k: v for k, v in fields.items() if v is not None})
        try:
            line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            with self._timing_lock:   # worker threads share one file: no interleaved rows
                fd = os.open(str(Path(self.plan["muse_film"]) / TIMINGS_NAME),
                             os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
                try:
                    os.write(fd, line.encode("utf-8"))
                finally:
                    os.close(fd)
        except (OSError, TypeError, ValueError):
            pass

    def _save_state(self) -> bool:
        """Save the summary atomically. False = the write failed. While ``_save_hold`` (speed-t start-up restore) nothing
        is written: the file on disk still holds the previous run's rows."""
        if self._save_hold:
            return True
        if self.qc_parallel:
            return self._save_state_serialized()
        # Account workers finish concurrently even with parallel QC off. Keep
        # snapshot and replace together: all writers share one temporary path.
        with self.cond:
            return self._save_state_locked()

    def _save_state_locked(self) -> bool:
        try:
            doc = self.summary()
            tmp = self.logs / "runner_state.json.tmp"
            tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.logs / "runner_state.json")
            self.state_write_error = ""
            return True
        except OSError as exc:
            # disk full / permission: the file on disk is stale. Keep the cause so the summary and the exit code say so
            # (a run whose state never reached disk must not look like a clean one).
            self.state_write_error = f"{type(exc).__name__}: {exc}"[:200]
            return False

    def _save_state_serialized(self) -> bool:
        """qc_parallel_v1 (N QC threads save too): the snapshot is taken under ``cond`` (a wave's state and detail
        change together under it, so no half-made transition is saved) and numbered; writes go one at a time (one tmp
        path) and an older snapshot never replaces a newer one. Writing needs no ``cond``: callers may hold it."""
        with self.cond:
            self._save_seq += 1
            seq = self._save_seq
            text = json.dumps(self.summary(), indent=2, ensure_ascii=False) + "\n"
        with self._save_lock:
            if seq < self._saved_seq:
                return True
            try:
                tmp = self.logs / "runner_state.json.tmp"
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, self.logs / "runner_state.json")
                self._saved_seq = seq
                self.state_write_error = ""
                return True
            except OSError as exc:
                self.state_write_error = f"{type(exc).__name__}: {exc}"[:200]
                return False

    def summary(self) -> Dict[str, Any]:
        wall = (self.clock() - self.t_start) if self.t_start else 0.0
        return {
            "stop_reason": self.stop_reason,
            "wall_s": round(wall, 1),
            "waves": {wid: {"state": w.state, "account": w.account, "attempts": w.attempts, **w.detail}
                      for wid, w in ((i, self.waves[i]) for i in self.order)},
            "accounts": {a.account_id: {"retired": a.retired, "retired_kind": a.retired_kind,
                                        "quota_out": a.retired_kind == "QUOTA_OUT", "waves": a.waves,
                                        "busy_s": round(a.busy_s, 1), "idle_s": round(a.idle_s, 1)}
                         for a in self.accounts.values()},
            "fingerprints": {wid: wave_fingerprint(w) for wid, w in self.waves.items() if not w.resend_of},
            "disk": dict(self.disk), "resumed": dict(self.resumed),
            **({"state_write_error": self.state_write_error} if self.state_write_error else {}),
            "qc_deferred": sorted(jd for jd, n in list(self._qc_deferred.items()) if n >= 0),   # qc-audit still owed
            "qc_drain_issues": dict(list(self._qc_issues.items())),   # a Muse step that failed in the end-of-run drain
            # speed-t: settled custody facts a held job still stands beside (absent with the flag off: summary unchanged)
            **({"custody_settled": self._settled_facts()} if self.speed_t else {}),
            **({"qc_full": self._qc_full} if self.plan.get("qc_scope") == "wave" else {}),
            "counts": {s: sum(1 for w in self.waves.values() if w.state == s)
                       for s in ("DONE", "FAILED", "SKIPPED", "NOT_RUN", "PENDING", "RUNNING", "SUBMITTED",
                                 "QC_PENDING")},
            "outage": {"active": self.outage, "canary_inflight": self.canary_inflight,
                       "canary_fails": self.canary_fails},
        }

    # ---- scheduling (call with self.cond held) -------------------------------------------------------------------
    def _live_for(self, w: Wave) -> List[str]:
        allowed = w.accounts or list(self.accounts)
        return [a for a in allowed if not self.accounts[a].retired and a not in w.excluded]

    def _sweep(self) -> None:
        """Settle PENDING waves that can never run: a dependency that will not be DONE, or no live account."""
        if self.speed_t and self._resuming:
            return   # restore prior terminal evidence before retiring accounts sweeps the queue
        if self.speed_t:
            for w in self.waves.values():
                row = self._held_row(w) if w.state == "PENDING" else None
                if row:
                    w.state = "FAILED"
                    w.detail.update(row)
                    if self.feed is not None and w.wave_id not in self._fed_seen:
                        self._fed_seen.add(w.wave_id)
                        self._feed_due.append(w.wave_id)
        changed = True
        while changed:
            changed = False
            for wid in self.order:
                w = self.waves[wid]
                if w.state != "PENDING":
                    continue
                dead = [d for d in w.after if self.waves[d].state in ("SKIPPED", "NOT_RUN")
                        or (self.plan["dep_policy"] == "done" and self.waves[d].state == "FAILED")]
                if dead:
                    w.state, w.detail["reason"] = "SKIPPED", f"dependency not done: {dead}"
                    changed = True
                elif self.stop_event.is_set():
                    w.state, w.detail["reason"] = "NOT_RUN", f"stopped: {self.stop_reason}"
                    changed = True
                elif not self._live_for(w):
                    w.state, w.detail["reason"] = "NOT_RUN", "no live account may take this wave"
                    changed = True

    def _ready(self, w: Wave, acct: str) -> bool:
        if w.state != "PENDING" or acct not in self._live_for(w):
            return False
        if w.cap_wait_acct and acct != w.cap_wait_acct and self.clock() < w.cap_wait_until:
            return False   # R2a: the cap backoff belongs to the wave, not only to the refused worker
        want = ("DONE",) if self.plan["dep_policy"] == "done" else ("DONE", "FAILED")
        # A settled dependency can still stop the lane in its feed callback.
        # _next holds cond while moving that callback from due to running.
        return all(self.waves[d].state in want and d not in self._feeding and d not in self._feed_due
                   for d in w.after)

    def _idle_sleep(self, secs: float) -> None:
        """Sleep ``secs`` s; end early on a stop or once no wave is left to run (so a lane waiting out a long quota park
        does not hold the run open after the other lanes finished everything)."""
        end = time.monotonic() + secs
        with self.cond:
            while not self.stop_event.is_set() and not self._none_left():
                left = end - time.monotonic()
                if left <= 0:
                    return
                self.cond.wait(timeout=min(left, PACE_HALT_POLL_S if self._pace_halt_on() else 5.0))
                if self._pace_halt_poll():   # WP SO4: a halt raised by another process ends every wait, not only ours
                    return

    def _pace_halt_on(self) -> bool:
        return (self.plan.get("world_rules") or {}).get("send_pacing_v1", {}).get("halt_poll") is True

    def _pace_halt_poll(self) -> bool:
        """WP SO4 (flag ``send_pacing_v1.halt_poll``, default off): True after stopping the run on a machine-wide stop
        signal (CAPTCHA / unusual activity / challenge halt, or a pending halt marker). ``_stop`` wakes every worker
        waiting on ``cond``, so none of them reaches its next acquire. A checker error is not a stop."""
        if not self._pace_halt_on():
            return False
        try:
            from film_pipeline.production.halt import stop_signals
            code, why = stop_signals()
        except Exception:
            return False
        if not code:
            return False
        self._stop(f"{code}: {why}"[:300])
        return True

    def _none_left(self) -> bool:
        # QC_PENDING (qc_async): its finish may still add a resend wave or feed new ones
        if self.feed is None:
            return not any(w.state in ("PENDING", "RUNNING", "QC_PENDING") for w in self.waves.values())
        # feed on: a SUBMITTED wave and a settled wave whose feed is due or running may still add waves
        return not (any(w.state in ("PENDING", "RUNNING", "SUBMITTED", "QC_PENDING") for w in self.waves.values())
                    or self._feed_due or self._feeding or self._pull_owed())

    def _pull_owed(self) -> bool:
        """A pull is running, or the state changed since the last one (item 5b; cond held)."""
        return self.pull is not None and (self._pulling or self._pull_gen != self._pulled_gen)

    def _idle_accounts(self) -> List[str]:
        """Accounts that could take a wave now: not retired, no wave running / submitted on them (cond held)."""
        busy = {w.account for w in self.waves.values() if w.state in ("RUNNING", "SUBMITTED") and w.account}
        idle = [a for a in self.accounts if not self.accounts[a].retired and a not in busy]
        queued = sum(1 for w in self.waves.values() if w.state == "PENDING")   # already owed an account
        return idle[:max(0, len(idle) - queued)]

    def _next(self, acct: str) -> Any:
        """Block until a wave is ready for ``acct``; None when this account has nothing left to do. With a feed it may
        return ``("FEED", wave_id)``: the worker must run that wave's feed."""
        with self.cond:
            while True:
                self._sweep()
                if self.stop_event.is_set() or self.accounts[acct].retired:
                    self.cond.notify_all()
                    return None
                if self.feed is not None and self._feed_due:
                    fed_wid = self._feed_due.pop(0)
                    self._feeding.add(fed_wid)
                    return ("FEED", fed_wid)
                gate = self.plan["outage_canary"] and self.outage
                for wid in self.order:
                    w = self.waves[wid]
                    if self.video_unavailable and w.kind == "video" and w.state == "PENDING":
                        w.state, w.detail["reason"] = "NOT_RUN", "VIDEO_UNAVAILABLE: 403 video_not_available earlier"
                        continue   # S6 (plan key video_unavailable_hold): a later video wave is not sent either
                    if self._ready(w, acct):
                        if gate and w.kind == "video":   # outage: one 1-shot canary at a time, the rest of the video waits
                            if self.canary_inflight:
                                continue
                            w = self._split_canary(w)
                            self.canary_inflight = w.wave_id
                            now = self.clock()
                            self._timing("lane_canary", now, now, "SENT", wave_id=w.wave_id, account=acct,
                                         shot=w.ids[0])
                        w.state, w.account = "RUNNING", acct
                        return w
                if self.pull is not None and not self._pulling and not self._feed_due and not self._feeding \
                        and self._pull_gen != self._pulled_gen:
                    self._pulling, self._pulled_gen = True, self._pull_gen
                    return ("PULL", self._idle_accounts())
                # anything that might still become ready for this account? (feed on: wait until nothing is left at all)
                if (self._none_left() if self.feed is not None else
                        not any(w.state in ("PENDING", "RUNNING", "QC_PENDING")
                                and acct in (w.accounts or list(self.accounts))
                                and acct not in w.excluded for w in self.waves.values())):
                    self.cond.notify_all()
                    return None
                self.cond.wait(timeout=PACE_HALT_POLL_S if self._pace_halt_on() else 5.0)
                self._pace_halt_poll()   # WP SO4: a halt from another process stops this wait too (flag off: no-op)

    def _add_resend_wave(self, w: Wave, new: Wave) -> None:
        """Queue ``new`` right after ``w`` and make every PENDING dependent of ``w`` wait for it too (cond held)."""
        self.waves[new.wave_id] = new
        self.order.insert(self.order.index(w.wave_id) + 1, new.wave_id)
        for other in self.waves.values():
            if other is not new and other.state == "PENDING" and w.wave_id in other.after \
                    and new.wave_id not in other.after:
                other.after.append(new.wave_id)

    def _split_canary(self, w: Wave) -> Wave:
        """The canary for ready video wave ``w``: ``w`` itself when it has one shot, else a new 1-shot wave that takes
        ``w``'s first id and runs before it; ``w`` stays PENDING with the rest (cond held)."""
        if len(w.ids) <= 1:
            return w
        n = 0
        while True:
            n += 1
            tag = f"_c{n}"
            cid = w.wave_id[:40 - len(tag)] + tag
            if cid not in self.waves:
                break
        c = Wave(cid, w.kind, [w.ids[0]], list(w.spec_args), list(w.after), w.accounts, None,
                 resend_of=w.resend_of, resend_round=w.resend_round, backoff_s=w.backoff_s)
        w.backoff_s = 0.0   # D14: the canary waits out the backoff; the rest of the wave goes after it
        c.detail.update(canary_of=w.wave_id)
        if w.resend_of:
            c.detail.update(resend_of=w.resend_of, resend_round=w.resend_round)
        self.waves[cid] = c
        self.order.insert(self.order.index(w.wave_id), cid)
        for other in self.waves.values():
            if other is not c and other.state == "PENDING" and w.wave_id in other.after and cid not in other.after:
                other.after.append(cid)
        del w.ids[0]
        return c

    def _video_unavailable(self, w: Wave) -> None:
        """S6: drop every pending video wave (NOT_RUN, nothing sent); later video waves are dropped by ``_next``."""
        with self.cond:
            if not self.video_unavailable:
                self.video_unavailable = True
                now = self.clock()
                self._timing("lane_video_unavailable", now, now, "ENTER", wave_id=w.wave_id)
            for x in self.waves.values():
                if x.state == "PENDING" and x.kind == "video":
                    x.state, x.detail["reason"] = "NOT_RUN", f"VIDEO_UNAVAILABLE: 403 video_not_available ({w.wave_id})"
            self.cond.notify_all()

    def _apply_outage(self, w: Wave, was_canary: bool, n_ok: int, outage: Sequence[str]) -> None:
        """Outage-mode bookkeeping for one classified video wave (cond held)."""
        now, p = self.clock(), self.plan
        if n_ok > 0:   # a video was produced: the service is alive
            if was_canary:
                self._timing("lane_canary", now, now, "OK", wave_id=w.wave_id)
            if self.outage:
                self.outage, self.canary_fails = False, 0
                self._timing("lane_outage", now, now, "EXIT", wave_id=w.wave_id)
        elif outage:
            if not self.outage:
                self.outage = True
                self._timing("lane_outage", now, now, "ENTER", wave_id=w.wave_id, n=len(outage))
            if was_canary:
                self.canary_fails += 1
                self._timing("lane_canary", now, now, "FAIL", wave_id=w.wave_id, n=self.canary_fails)
        if self.canary_fails >= p["canary_max_fail"]:
            gave = [x for x in self.waves.values() if x.state == "PENDING" and x.kind == "video"]
            for x in gave:
                x.state, x.detail["reason"] = "NOT_RUN", f"MUSE_VIDEO_OUTAGE: {self.canary_fails} canaries failed"
            if gave:
                self._timing("lane_outage", now, now, "GAVE_UP", wave_id=w.wave_id, n=len(gave))

    def _finish(self, w: Wave, state: str, add_wave: Optional[Wave] = None,
                verdict: Optional[Tuple[int, Sequence[str]]] = None, **detail: Any) -> None:
        """Settle ``w``. ``verdict`` = (videos produced, outage-failed ids) of a classified video wave."""
        with self.cond:
            if add_wave is not None:   # same locked section that settles ``w``: no worker sees one without the other
                self._add_resend_wave(w, add_wave)
            was_canary = w.wave_id == self.canary_inflight
            if was_canary:   # whatever the result, the next canary may go
                self.canary_inflight = ""
            if verdict is not None:
                self._apply_outage(w, was_canary, *verdict)
            w.state = state
            w.detail.update(detail)
            self._sweep()
            if self.feed is not None and state in ("DONE", "FAILED") and w.wave_id not in self._fed_seen:
                self._fed_seen.add(w.wave_id)   # saved settled first; the feed runs after, outside the lock
                self._feed_due.append(w.wave_id)
            self.cond.notify_all()
        self._save_state()

    def _run_feed(self, wid: str) -> None:
        """Run the feed of settled wave ``wid`` (never under ``cond``) and queue the waves it returns right after ``wid``.
        An exception or an invalid answer adds nothing and stops the run (in-flight waves finish)."""
        w = self.waves[wid]
        try:
            fed, stop = self.feed(w, w.state, dict(w.detail))   # type: ignore[misc]
            fed, stop = list(fed or []), str(stop or "")
        except Exception as exc:   # noqa: BLE001 - a feed bug must stop the run, not hang it
            fed, stop = [], f"FEED_ERROR: {type(exc).__name__}: {exc}"[:200]
        self._add_fed(fed, stop, wid)

    def _run_pull(self, idle: List[str]) -> None:
        """Run the pull (never under ``cond``) and queue the waves it returns at the end (item 5b). An exception or an
        invalid answer adds nothing and stops the run, like a feed."""
        try:
            fed, stop = self.pull(list(idle))   # type: ignore[misc]
            fed, stop = list(fed or []), str(stop or "")
        except Exception as exc:   # noqa: BLE001 - a pull bug must stop the run, not hang it
            fed, stop = [], f"PULL_ERROR: {type(exc).__name__}: {exc}"[:200]
        self._add_fed(fed, stop, "")

    def _add_fed(self, fed: List[Wave], stop: str, wid: str) -> None:
        """Validate and queue fed / pulled waves (after ``wid``, or at the end when ``wid`` is "")."""
        with self.cond:
            ids = [n.wave_id for n in fed]
            bad = ""
            if len(set(ids)) != len(ids):
                bad = "a fed wave id repeats"
            elif any(i in self.waves for i in ids):
                bad = "a fed wave id already exists"
            else:
                for n in fed:
                    unknown = [d for d in n.after if d not in self.waves and d not in ids]
                    if unknown:
                        bad = f"{n.wave_id}: after names unknown waves {unknown}"
                        break
            if bad:
                fed, stop = [], f"{'FEED' if wid else 'PULL'}_INVALID: {bad}"[:200]
            pos = self.order.index(wid) + 1 if wid else len(self.order)
            for n in fed:
                self.waves[n.wave_id] = n
                self.order.insert(pos, n.wave_id)
                pos += 1
            if stop and not self.stop_event.is_set():   # F7: set under cond before any worker wakes to take a wave
                self.stop_reason = stop
                self.stop_event.set()
            self._sweep()   # a stop settles the new waves at once
            if wid:
                self._feeding.discard(wid)
                self._pull_gen += 1   # the state changed: one more pull may find work
            else:
                self._pulling = False
            self.cond.notify_all()
        self._save_state()

    def _requeue(self, w: Wave, exclude: bool = False) -> None:
        with self.cond:
            if exclude:
                w.excluded.add(w.account)
            if w.wave_id == self.canary_inflight:   # an unclassified canary must not stall the queue
                self.canary_inflight = ""
            w.state, w.account = "PENDING", ""
            self._sweep()
            self.cond.notify_all()

    def _stop(self, reason: str) -> None:
        with self.cond:
            if not self.stop_event.is_set():
                self.stop_reason = reason
                self.stop_event.set()
            self._sweep()
            self.cond.notify_all()

    def _retire(self, acct: str, why: str, kind: str = "") -> None:
        with self.cond:
            self.accounts[acct].retired = why[:200]
            self.accounts[acct].retired_kind = kind or retire_kind(why)
            if not (self.speed_t and self._resuming):
                self._sweep()
            self.cond.notify_all()

    # ---- custody journal (D13) -----------------------------------------------------------------------------------
    def _journal_path(self) -> Path:
        return custody_file(self.logs, os.getpid())

    def _journal_write(self) -> bool:
        """Persist this process's journal atomically (call with ``_journal_lock`` held). The lease token is never
        written. Nothing owed -> no file. Returns False when the write failed (the caller decides what that means)."""
        path = self._journal_path()
        try:
            self.logs.mkdir(parents=True, exist_ok=True)
            if not self._journal:
                if path.exists():
                    path.unlink()
                return True
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps({"schema": 2, "owner_pid": os.getpid(), "entries": list(self._journal.values())},
                                      indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def _journal_put(self, lease_key: str, **fields: Any) -> bool:
        with self._journal_lock:
            self._journal.setdefault(lease_key, {"lease_key": lease_key}).update(fields)
            return self._journal_write()

    def _jobs_db(self) -> Optional[Path]:
        """ship1 D60 (Codex r1 #2): the jobs DB the intake subprocesses of this runner write (``AFP_STATE_DIR`` of
        ``self.env``); None = the default of this process."""
        sd = str(self.env.get("AFP_STATE_DIR") or "").strip()
        if not sd:
            return None
        from film_pipeline.agentic import lane_jobs
        return Path(sd) / lane_jobs.JOBS_DB_FILENAME

    def _unconfirmed_marker(self, lease_key: str) -> Path:
        """Fallback for a ``tree_unconfirmed`` flag the journal could not persist: an empty file a restart also reads."""
        return self.logs / f"tree_unconfirmed-{hashlib.sha1(lease_key.encode('utf-8')).hexdigest()[:16]}.flag"

    def _journal_drop(self, lease_key: str) -> bool:
        try:   # settled or released: a stale marker must not hold a later lease with the same key
            if self.speed_t:
                self._unconfirmed_marker(lease_key).unlink()
        except OSError:
            pass
        with self._journal_lock:
            if self._journal.pop(lease_key, None) is None:
                return True
            return self._journal_write()

    @staticmethod
    def _read_journal_file(path: Path) -> Optional[Tuple[int, List[Dict[str, Any]]]]:
        """(owner pid, entries) of one journal file, or None when it exists but cannot be read or understood."""
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        entries = doc.get("entries") if isinstance(doc, dict) else None
        owner = doc.get("owner_pid") if isinstance(doc, dict) else None
        if not isinstance(entries, list) or isinstance(owner, bool) or not isinstance(owner, int):
            return None
        good = [e for e in entries if isinstance(e, dict) and e.get("lease_key")]
        return (owner, good) if len(good) == len(entries) else None

    def _read_prior_state(self) -> Dict[str, Any]:
        try:
            doc = json.loads((self.logs / "runner_state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return doc if isinstance(doc, dict) else {}

    def _hold_account(self, acct: str, why: str) -> None:
        if acct in self.accounts:
            self._retire(acct, why, "CUSTODY_HELD")

    @staticmethod
    def _proven_settled(intake: Mapping[str, Any]) -> bool:
        """An intake result that PROVES the job is settled: it ran (ok true, code OK or ATTENTION), the job is no longer
        QUEUED/ADMITTED/AMBIGUOUS, no child is AMBIGUOUS or PENDING and no broker hold is reported. An ERROR, FILM_BUSY,
        a lock, a refusal, an unparseable answer or a job that may still hold a sent child proves nothing."""
        if intake.get("ok") is not True or intake.get("code") not in ("OK", "ATTENTION"):
            return False
        if intake.get("state") in ("QUEUED", "ADMITTED", "AMBIGUOUS"):
            return False
        kids = intake.get("children") or []
        if not isinstance(kids, list) or any(not isinstance(k, Mapping) or k.get("state") in ("AMBIGUOUS", "PENDING")
                                             for k in kids):
            return False
        return not LaneRunner._unsettled(intake)

    def _resume(self) -> None:
        """D13: a runner that died mid-wave left custody entries behind. Before any new wave, run the idempotent
        ``lane intake`` of every job that was prepared (it settles a result, a failure or a proven-unsent batch and the
        broker rows; it never resends), keep what is not PROVEN settled in the journal and retire its account for this
        run. A journal that cannot be read stops the run (custody is unknown). A journal of a runner that is still alive
        is left alone. With ``resume`` in the plan, planned waves the previous run finished (same fingerprint) are not
        run again."""
        report: Dict[str, Any] = {"intake": [], "held": [], "waves_skipped": []}
        self._resuming = True
        self.resumed = report
        prior = self._read_prior_state() if self.plan["resume"] else {}
        if self.plan.get("video_unavailable_hold") and any(   # S6: a resumed round keeps the 403 hold
                isinstance(v, Mapping) and (v.get("video_unavailable") is True
                                            or str(v.get("reason") or "").startswith("VIDEO_UNAVAILABLE"))
                for v in (prior.get("waves") or {}).values()):
            self.video_unavailable = True
        if self.speed_t:
            # WP G5 (High A, r2-H1): restore BEFORE any step that can save the state (journal take-over, a start-up
            # intake's qc-deferred save, the publish save below): every save of this start-up then carries the previous
            # run's settled facts (all of them: they live for the whole round) and its DONE / QC_PENDING / FAILED
            # (qc_unverified) rows. While the rows are being restored nothing is saved (a half-restored file).
            self._restore_settled_facts(self._read_prior_state().get("custody_settled"))
            if self.plan["resume"]:
                self._save_hold = True
                try:
                    self._credit_prior_waves(prior, report)
                finally:
                    self._save_hold = False
        # T4: qc-audits the previous run left queued stay owed (the job DB keeps the truth; this is only the pointer)
        carried = self._read_prior_state().get("qc_deferred")
        for jd in carried if isinstance(carried, list) else []:
            if isinstance(jd, str) and jd:
                self._qc_deferred.setdefault(jd, 0)
        # a qc/UI step that failed in the previous run's drain is an outstanding obligation too: it stays on the report
        # and is re-run (idempotent intake) until an intake proves it done
        issues = self._read_prior_state().get("qc_drain_issues")
        for jd, why in (issues.items() if isinstance(issues, dict) else []):
            if isinstance(jd, str) and jd:
                self._qc_issues.setdefault(jd, str(why))
                self._qc_deferred.setdefault(jd, 0)
        if self._qc_deferred:
            report["qc_deferred_restored"] = sorted(self._qc_deferred)
        entries: List[Dict[str, Any]] = []
        credits: List[Tuple[Mapping[str, Any], Dict[str, Any]]] = []   # speed-t: settled entries, credited after all
        published: List[str] = []   # speed-t: lease keys whose settled fact is saved; dropped after save point B
        unwritable = ""
        taken: List[Path] = []
        unreadable: List[str] = []
        mine = self._journal_path()
        for path in sorted(p for p in self.logs.glob(CUSTODY_GLOB) if p.is_file()):
            got = self._read_journal_file(path)
            if got is None:   # custody unknown: never overwrite it, never guess it
                unreadable.append(path.name)
                report["held"].append({"file": path.name, "why": "custody journal unreadable",
                                       "reconcile_with": f"inspect {path} by hand; fix or remove it, then rerun"})
                continue
            owner, ents = got
            if owner != os.getpid() and _pid_alive(owner):   # another runner still owns it: not ours to touch
                for e in ents:
                    report["held"].append({"lease_key": e["lease_key"], "account": e.get("account"),
                                           "why": f"runner pid {owner} is still running",
                                           "reconcile_with": "wait for that runner (or stop it) and rerun"})
                    if self.speed_t:
                        self._custody_jobs.append(self._custody_job(e, str(e["lease_key"]), str(e.get("jd") or ""),
                                                                    f"runner pid {owner} still running"))
                continue
            entries.extend(ents)
            if path != mine:
                taken.append(path)
        if unreadable:
            self._stop("CUSTODY_JOURNAL_UNREADABLE: " + ", ".join(unreadable) + " in " + str(self.logs)
                       + "; its custody is unknown, so nothing was started")
            return
        if entries:   # take every entry over in ONE write (a crash mid-way loses none), then retire the old files
            with self._journal_lock:
                for e in entries:
                    self._journal[str(e["lease_key"])] = dict(e)
                ok = self._journal_write()
            if not ok:
                self._stop(f"CUSTODY_JOURNAL_UNWRITABLE: cannot write {mine}; nothing was started")
                return
            for path in taken:
                try:
                    path.unlink()
                except OSError:
                    pass
        for n, e in enumerate(entries):
            lk, acct, jd = str(e["lease_key"]), str(e.get("account") or ""), str(e.get("jd") or "")
            w = Wave(str(e.get("wave_id") or "resume"), str(e.get("kind") or "video"), [])
            if not jd:   # the crash came between acquire and prepare: no job to intake, the lease may be held
                report["held"].append({"lease_key": lk, "account": acct, "why": "acquire outcome unknown",
                                       "reconcile_with": f"inspect broker lease {lk}; release it if nothing was sent"})
                self._hold_account(acct, f"startup custody: lease {lk} may be held (no job dir)")
                continue
            ppid = e.get("producer_pid")
            if isinstance(ppid, int) and not isinstance(ppid, bool) and ppid > 0 and _pid_alive(ppid):
                # D13: the runner died but its producer is still sending/collecting. Intake now would call the job
                # AMBIGUOUS (no result yet) and nothing re-decides it: custody stays held until the producer exits.
                report["held"].append({"lease_key": lk, "account": acct, "job": jd,
                                       "why": f"producer pid {ppid} is still running",
                                       "reconcile_with": f"wait for pid {ppid} to exit (or stop it), then rerun: the "
                                                         f"idempotent lane intake --job {jd} decides"})
                self._hold_account(acct, f"startup custody: producer pid {ppid} of {jd} still running ({lk})")
                self._custody_jobs.append(self._custody_job(e, lk, jd, f"producer pid {ppid} still running"))
                continue
            if self.speed_t and producer_tree_held(e, self._unconfirmed_marker(lk), _pid_alive, self._jobs_db()):
                # the previous run could not confirm its producer's process tree stopped: a descendant may still be
                # sending although the journalled root pid is gone. Held until someone checks and clears the entry.
                report["held"].append({"lease_key": lk, "account": acct, "job": jd,
                                       "why": "producer process tree kill was not confirmed",
                                       "reconcile_with": f"verify no producer process for {jd} is running (stop it), then "
                                                         f"lane intake --job {jd} (idempotent), clear the journal entry "
                                                         f"and delete {self._unconfirmed_marker(lk).name} if present"})
                self._hold_account(acct, f"startup custody: producer tree of {jd} not confirmed stopped ({lk})")
                self._custody_jobs.append(self._custody_job(e, lk, jd, "producer tree not confirmed stopped"))
                continue
            argv = self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd, "--lane-exit-code",
                             str(e.get("rc", 1)), *self._qc_scope_args())
            stem = f"resume-{lk}"[:80]
            _, out = self._step("intake", argv, stem, w, acct)
            res, why = self._settled_intake(w, acct, stem, argv, _json(out))
            settled = not why and self._proven_settled(res)
            report["intake"].append({"lease_key": lk, "job": jd, "code": res.get("code"), "state": res.get("state"),
                                     "settled": settled,
                                     "children": [(c.get("slot_id"), c.get("state")) for c in res.get("children") or []]})
            if settled and self.speed_t:
                # WP G5: publish before drop. The settled fact reaches runner_state BEFORE the journal entry goes: a
                # crash in between leaves the entry (idempotent re-intake) or the fact, never neither. A failed save
                # keeps this entry and every one not visited yet, and stops the run.
                # Review r1 H1: the wave is NOT credited here. A credited DONE row on disk before the held jobs of
                # this start-up are known and marked (``_block_held_waves``) would be replayed by the autopilot as a
                # plain DONE; credits and held rows reach disk in one save, and only then are the entries dropped.
                credits.append((e, res))
                self._custody_jobs[:] = [j for j in self._custody_jobs
                                         if not (j["settled"] and (j["lease_key"], j["job_dir"]) == (lk, jd))]
                self._custody_jobs.append(self._custody_job(e, lk, jd, "settled at start-up", settled=True, res=res))
                if not self._save_state():
                    self._hold_unvisited(entries[n + 1:], report)
                    unwritable = (f"CUSTODY_STATE_UNWRITABLE: cannot save the settled fact of {jd} ({lk}) to "
                                  f"{self.logs / 'runner_state.json'}; its journal entry is kept, nothing was started")
                    break
                published.append(lk)
            elif settled:
                self._journal_drop(lk)
                self._resume_wave(e, res, prior, report)
                # High 2: what this job sent is settled, not unsent: a held wave mate is decided from this job
                self._custody_jobs.append(self._custody_job(e, lk, jd, "settled at start-up", settled=True, res=res))
            else:
                report["held"].append({"lease_key": lk, "account": acct, "job": jd,
                                       "why": ("; ".join(why) or f"intake {res.get('code') or 'gave no result'}")[:200],
                                       "reconcile_with": f"lane intake --job {jd} (idempotent; never resend)"})
                self._hold_account(acct, f"startup custody: {jd} not settled ({lk})")
                self._custody_jobs.append(self._custody_job(e, lk, jd, "startup intake not proven settled", res=res))
        if self.plan["resume"] and not self.speed_t:   # speed-t restored these first (above)
            self._credit_prior_waves(prior, report)
        for e, res in credits:   # speed-t only (see above): credited in journal order, nothing saved yet
            self._resume_wave(e, res, prior, report)
        if unwritable:
            self._stop(unwritable)
        self._resuming = False
        if self.speed_t:
            self._block_held_waves()
            self._sweep()
            # save point B: credited rows and their held / reconcile rows together; then the published entries go
            if not self._save_state():
                if published:
                    self._stop(f"CUSTODY_STATE_UNWRITABLE: cannot save the start-up rows to "
                               f"{self.logs / 'runner_state.json'}; the settled journal entries are kept, nothing was "
                               f"started")
            elif not unwritable:
                for lk in published:
                    self._journal_drop(lk)
        if entries:
            self._timing("lane_resume", self.t_start, self.clock(), "HELD" if report["held"] else "OK",
                         n=len(entries), held=len(report["held"]))

    def _hold_unvisited(self, rest: Sequence[Mapping[str, Any]], report: Dict[str, Any]) -> None:
        """WP G5: start-up stopped before these journal entries were taken in (the state file cannot be written). Each
        stays in the journal and is held for this run: its job may have sent, so its shots are never refunded."""
        for e in rest:
            lk, acct, jd = str(e["lease_key"]), str(e.get("account") or ""), str(e.get("jd") or "")
            report["held"].append({"lease_key": lk, "account": acct, "job": jd,
                                   "why": "start-up stopped before its intake (runner_state.json unwritable)",
                                   "reconcile_with": f"make {self.logs} writable and rerun (idempotent intake)"})
            self._hold_account(acct, f"startup custody: {jd or lk} not taken in ({lk})")
            self._custody_jobs.append(self._custody_job(e, lk, jd, "start-up stopped before its intake"))

    def _credit_prior_waves(self, prior: Mapping[str, Any], report: Dict[str, Any]) -> None:
        """``resume``: planned waves the previous run finished (same fingerprint) are not run again."""
        done_before = {wid: wv for wid, wv in (prior.get("waves") or {}).items() if isinstance(wv, Mapping)}
        for wid, w in self.waves.items():
            fp = (prior.get("fingerprints") or {}).get(wid)
            if w.state == "PENDING" and fp and fp == wave_fingerprint(w) \
                    and done_before.get(wid, {}).get("state") == "DONE":
                w.state = "DONE"
                # F2: keep the previous run's evidence (job_dir, children, intake code ...): a caller must not
                # read a resumed DONE wave as "nothing was sent"
                prev = {k: v for k, v in done_before[wid].items()
                        if k not in ("state", "account", "attempts", "resumed", "reason")}
                w.detail.update(prev, resumed=True, reason="finished by the previous run (same fingerprint)")
                report["waves_skipped"].append(wid)
            elif w.state == "PENDING" and fp and fp == wave_fingerprint(w) \
                    and done_before.get(wid, {}).get("state") == "QC_PENDING":
                self._resume_qc_pending(w, done_before[wid], report)
            elif w.state == "PENDING" and fp and fp == wave_fingerprint(w) \
                    and done_before.get(wid, {}).get("state") == "FAILED" \
                    and done_before[wid].get("qc_unverified") is True:
                # Codex final r3 H: the take is registered and only its QC is unproven; re-attempting it would
                # lose that evidence (the broker refuses the take as reused) and the caller would resend the shot
                w.state = "FAILED"
                prev = {k: v for k, v in done_before[wid].items() if k not in ("state", "account", "attempts")}
                w.detail.update(prev, resumed=True)
                report["waves_skipped"].append(wid)

    def _block_held_waves(self) -> None:
        """Codex r5 H: while a producer may still be sending (live pid, unconfirmed tree kill), no planned wave may send
        its shots again (another account would take it). Each is settled FAILED with the held row the autopilot reads
        (job_dir, broker_hold). Codex r6 H: a wave an earlier sweep (retired account, dependency) already set NOT_RUN or
        SKIPPED needs that row too. Waves fed or queued later meet the same table in ``_sweep``.
        Recovery r1 H2: a wave start-up credited DONE (settled journal job or the previous run's fingerprint) is held as
        well when a held job covers one of its shots: a DONE row with no verdict yet would let the shot be picked while
        that producer may still send it. The job that finished it becomes a settled fact, so its take decides."""
        for w in self.waves.values():
            if not (w.state == "DONE" and w.detail.get("resumed")) or not any(
                    not j["settled"] and self._covers(j, w.kind, i) for j in self._custody_jobs for i in w.ids):
                continue
            jd = str(w.detail.get("job_dir") or "")
            if jd and any(j["settled"] and j["job_dir"] == jd for j in self._custody_jobs):
                continue   # the start-up intake of that job already recorded what it sent
            dropped = {str(i) for i in w.detail.get("spec_dropped") or []}
            self._custody_jobs.append({"kind": w.kind, "ids": set(w.ids) - dropped, "dropped": dropped,
                                       "dropped_reason": str(w.detail.get("spec_dropped_reason") or ""),
                                       "job_dir": jd, "lease_key": str(w.detail.get("lease_key") or ""),
                                       "why": f"wave {w.wave_id} finished before the restart", "settled": True,
                                       "wave_id": w.wave_id})
        # WP G5 (r2-H1, High B): a wave that has not run is reconciled from settled evidence too (a settled fact, a
        # resumed row of this round), never sent again; a resumed DONE wave is only ever taken back by a HELD job
        hit = [(w, self._held_row(w, reconcile=w.state != "DONE")) for w in self.waves.values()
               if w.state in ("PENDING", "NOT_RUN", "SKIPPED") or (w.state == "DONE" and w.detail.get("resumed"))]
        hit = [(w, row) for w, row in hit if row]
        for w, _ in hit:   # settle all before the first dependency sweep
            w.state = "FAILED"
        # review r1 H1: no save between two rows (a FAILED wave without its custody row); the caller saves them all
        self._save_hold = True
        try:
            for w, row in hit:
                self._finish(w, "FAILED", **row)
        finally:
            self._save_hold = False

    @staticmethod
    def _batch_request_ids(entry: Mapping[str, Any], lease_key: str) -> Optional[Set[str]]:
        """Slot ids of the job's frozen ``batch_request.json`` (what its producer sends), or None when the file is
        missing, unreadable or not this lease's request. Lane prepare writes it before the producer may start."""
        jp = str(entry.get("jd_path") or "")
        if not jp:
            return None
        try:
            doc = json.loads((Path(jp) / "batch_request.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict) or str((doc.get("lease") or {}).get("lease_key") or "") != lease_key:
            return None
        slots = doc.get("slots")
        if not isinstance(slots, list) or not slots:
            return None
        ids = {str(sl.get("slot_id")) for sl in slots if isinstance(sl, Mapping) and sl.get("slot_id")}
        return ids if len(ids) == len(slots) else None

    def _custody_job(self, entry: Mapping[str, Any], lease_key: str, jd: str, why: str, *, settled: bool = False,
                     res: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """speed-t custody design (closes the rebuild-from-plan class of rounds 5-8). A journalled job is a custody fact
        keyed by the shot ids the JOB recorded, never by today's plan:
          * ids = the entry's ``ids`` (written before acquire) minus what its spec dropped; an entry without ``ids``
            (older journal) takes the slots of its own frozen batch_request.json; the children an intake reported are
            added (a settled intake proves them).
          * unknown ids (old entry, no readable request) = ``None``: the job covers EVERY shot of its kind (fail closed).
          * ``settled`` jobs (start-up intake proved them settled) sent their ids: a held wave mate is decided from that
            job's result, never refunded as unsent (Codex finish H2).
        A held job (live/unresolved producer) blocks its ids for the whole run: ``_held_row`` is applied at start-up and
        by every ``_sweep``, i.e. wherever a wave can be taken. Only the idempotent intake of a later run releases it."""
        dropped = {str(i) for i in entry.get("spec_dropped") or []}
        ids: Optional[Set[str]]
        if isinstance(entry.get("ids"), list):
            ids = {str(i) for i in entry["ids"]} - dropped
        else:
            ids = self._batch_request_ids(entry, lease_key)
        kids = {str(c.get("slot_id")) for c in ((res or {}).get("children") or [])
                if isinstance(c, Mapping) and c.get("slot_id")}
        if kids and (ids is not None or settled):
            ids = (ids or set()) | kids
        return {"kind": str(entry.get("kind") or ""), "ids": ids, "dropped": dropped,
                "dropped_reason": str(entry.get("spec_dropped_reason") or ""), "job_dir": jd, "lease_key": lease_key,
                "why": why, "settled": settled, "wave_id": str(entry.get("wave_id") or "")}

    def _settled_facts(self) -> List[Dict[str, Any]]:
        """Recovery r1 H1: the settled custody facts, saved in runner_state with the lease keys of the jobs still held
        beside them. Their journal entries are gone; without this a second restart before the autopilot read the held row
        would call their shots unsent and refund them."""
        jobs = list(self._custody_jobs)
        held = sorted({str(j["lease_key"]) for j in jobs if not j["settled"]})
        # WP G5 (r2-H1): every settled fact is kept for the whole round (this logs_dir), not only while a held sibling
        # stands beside it: the next start-up may settle that sibling, and its wave must be reconciled, not resent
        out: List[Dict[str, Any]] = []
        seen: Set[Tuple[str, str]] = set()
        for j in jobs:
            key = (str(j["lease_key"]), str(j["job_dir"]))
            if not j["settled"] or key in seen:
                continue
            seen.add(key)
            out.append({**{k: v for k, v in j.items() if k not in ("ids", "dropped", "while")},
                        "ids": None if j["ids"] is None else sorted(j["ids"]), "dropped": sorted(j["dropped"]),
                        "while": held})
        return out

    def _restore_settled_facts(self, facts: Any) -> None:
        """Take back every settled fact of the previous run (WP G5: they live for the whole round; an older fact scoped
        by ``while`` is taken back too, fail closed). Malformed ids fail closed (``None`` = the whole kind, decided from
        that job's evidence)."""
        known = {(str(j["lease_key"]), str(j["job_dir"])) for j in self._custody_jobs}
        for f in facts if isinstance(facts, list) else []:
            if not isinstance(f, Mapping):
                continue
            key = (str(f.get("lease_key") or ""), str(f.get("job_dir") or ""))
            if key in known:
                continue
            known.add(key)
            ids = f.get("ids")
            self._custody_jobs.append({
                "kind": str(f.get("kind") or ""), "ids": {str(i) for i in ids} if isinstance(ids, list) else None,
                "dropped": {str(i) for i in (f.get("dropped") or [])}, "dropped_reason": str(f.get("dropped_reason") or ""),
                "job_dir": key[1], "lease_key": key[0], "why": str(f.get("why") or "settled before the restart"),
                "settled": True, "wave_id": str(f.get("wave_id") or "")})

    @staticmethod
    def _covers(j: Mapping[str, Any], kind: str, i: str) -> bool:
        if j["kind"] and j["kind"] != kind:
            return False
        return i not in j["dropped"] and (j["ids"] is None or i in j["ids"])

    def _sent_for(self, j: Mapping[str, Any], w: Wave) -> bool:
        """Review r1 M2: settled evidence opens a reconcile row only for the wave its job was sent for. A job of another
        wave of today's plan (w1 QC-rejected, its retry w2 with a new shot version) is that wave's evidence; a job of a
        wave the plan does not name (or with no recorded wave) may be any of them, fail closed."""
        wid = str(j.get("wave_id") or "")
        return not wid or wid == w.wave_id or wid not in self.waves

    def _resumed_evidence(self) -> List[Dict[str, Any]]:
        """WP G5 (High B): the jobs of this round's resumed DONE / FAILED / QC_PENDING rows (previous run's fingerprint,
        or a start-up intake) as settled custody evidence, so a wave of the same shot is reconciled beside them instead of
        being decided from another job alone. A row that is itself a custody row, or whose job is already a custody job,
        adds nothing."""
        known = {str(j["job_dir"]) for j in self._custody_jobs}
        out: List[Dict[str, Any]] = []
        for w in self.waves.values():
            jd = str(w.detail.get("job_dir") or "")
            if not (w.detail.get("resumed") and w.state in ("DONE", "FAILED", "QC_PENDING") and jd) \
                    or w.detail.get("custody_jobs") or jd in known:
                continue
            known.add(jd)
            gone = {str(i) for i in (w.detail.get("spec_dropped") or [])} \
                | {str(i) for i in (w.detail.get("custody_unsent") or [])}
            out.append({"kind": w.kind, "ids": set(w.ids) - gone, "dropped": set(), "dropped_reason": "",
                        "job_dir": jd, "lease_key": str(w.detail.get("lease_key") or ""),
                        "why": f"wave {w.wave_id} {w.state} in this round", "settled": True, "wave_id": w.wave_id})
        return out

    def _held_row(self, w: Wave, reconcile: bool = False) -> Optional[Dict[str, Any]]:
        """The FAILED custody row of ``w`` when a held job covers any of its ids, else None. Every id of ``w`` is held
        under a job (custody_jobs) and/or sent by a settled job (custody_jobs, ``settled``; recovery r1 H3: listed beside
        a held job of the same shot, so the autopilot decides from both takes), or dropped by a spec (spec_dropped), or
        covered by no journalled job (custody_unsent: the autopilot refunds it).
        WP G5: ``reconcile`` (start-up, a wave that has not run) also returns the row when only settled evidence covers
        an id (reason CUSTODY_RECONCILE, custody_held false). Settled evidence includes this round's resumed rows."""
        def covers(j: Mapping[str, Any], i: str) -> bool:
            return self._covers(j, w.kind, i)

        jobs = list(self._custody_jobs) + self._resumed_evidence()
        held: List[Dict[str, Any]] = []
        for j in jobs:
            ids = [i for i in w.ids if not j["settled"] and covers(j, i)]
            if ids:
                held.append({"job_dir": j["job_dir"], "ids": ids, "lease_key": j["lease_key"], "why": j["why"]})
        if not held and not reconcile:
            return None
        if not held and not any(j["settled"] and self._sent_for(j, w) and any(covers(j, i) for i in w.ids)
                                for j in jobs):
            return None   # review r1 M2: only other waves' jobs cover these shots (a new version): w may run
        covered = {i for j in held for i in j["ids"]}
        sent: List[Dict[str, Any]] = []
        # jobs with known ids first: a job of unknown ids (legacy, fail closed) only takes what nothing else explains
        for j in sorted((j for j in jobs if j["settled"]), key=lambda j: j["ids"] is None):
            ids = [i for i in w.ids if covers(j, i) and (j["ids"] is not None or i not in covered)]
            if ids:
                sent.append({"job_dir": j["job_dir"], "ids": ids, "lease_key": j["lease_key"], "why": j["why"],
                             "settled": True})
                covered.update(ids)
        if not held and not sent:
            return None
        dropped: Set[str] = set()
        dropped_reason = ""
        for j in self._custody_jobs:
            if (not j["kind"] or j["kind"] == w.kind) and j["dropped"] & set(w.ids):
                dropped.update(j["dropped"] & set(w.ids))
                dropped_reason = j["dropped_reason"] or dropped_reason
        dropped -= covered   # a sibling job may actually have sent an id another spec dropped
        first = (held + sent)[0]
        row = dict(reason=f"{'CUSTODY_HELD' if held else 'CUSTODY_RECONCILE'}: {first['why']} ({first['job_dir']})",
                   resumed=True, producer_started=True, custody_held=bool(held), lease_key=first["lease_key"],
                   job_dir=first["job_dir"], custody_jobs=held + sent,
                   broker_hold=[f"{j['why']} ({j['lease_key']}; {j['job_dir']})" for j in held],
                   custody_unsent=[i for i in w.ids if i not in covered and i not in dropped])
        if dropped:
            row.update(spec_dropped=[i for i in w.ids if i in dropped], spec_dropped_reason=dropped_reason)
        return row

    def _resume_qc_pending(self, w: Wave, prev_row: Mapping[str, Any], report: Dict[str, Any]) -> None:
        """qc_async (M4, I8): a wave the previous run left QC_PENDING had its custody settled and its journal entry
        dropped; it is re-queued for QC (whatever ``qc_async`` says now), never re-sent. Without its saved custody
        intake it is finished QC_UNVERIFIED. No outage resend wave is derived on resume."""
        prev = {k: v for k, v in prev_row.items() if k not in ("state", "account", "attempts", "resumed", "reason")}
        jd = str(prev.get("job_dir") or "")
        custody: Dict[str, Any] = {}
        try:
            got = json.loads(Path(str(prev.get("custody_intake") or "")).read_text(encoding="utf-8"))
            custody = dict(got) if isinstance(got, Mapping) else {}
        except (OSError, ValueError, TypeError):
            custody = {}
        w.detail.update(prev, resumed=True)
        report.setdefault("qc_pending_restored", []).append(w.wave_id)
        rc_prod = prev.get("producer_rc")
        if not jd or not custody or not self._runner_deferred(custody) or not isinstance(rc_prod, int):
            self._finish(w, "FAILED", reason="QC_UNVERIFIED: QC_PENDING in the previous run, its custody intake is "
                                             "missing or unreadable", qc_unverified=True)
            return
        with self.cond:
            w.state = "QC_PENDING"
            self._qc_ctx[w.wave_id] = {"custody": custody, "rc_prod": rc_prod, "jd": jd, "out_detail": {},
                                       "out_wave": None}
            self._qc_queue.append({"wid": w.wave_id, "jd": jd, "bg": False})
            self._qc_deferred.setdefault(jd, 0)

    def _resume_wave(self, entry: Mapping[str, Any], res: Mapping[str, Any], prior: Mapping[str, Any],
                     report: Dict[str, Any]) -> None:
        """A wave in flight when the runner died is DONE only when the plan opted in (``resume``), the previous run's
        fingerprint of that wave is on record and equal to today's, and the intake is OK with exactly the wave's ids,
        every one REGISTERED."""
        wid = str(entry.get("wave_id") or "")
        w = self.waves.get(wid)
        kids = [c for c in res.get("children") or [] if isinstance(c, Mapping)]
        if not (self.plan["resume"] and w is not None and w.state == "PENDING" and res.get("code") == "OK" and kids
                and all(c.get("state") == "REGISTERED" for c in kids)):
            return
        # item 5b spec prune: the custody journal entry holds the dropped ids (written before acquire); the prior row
        # is only a fallback for an entry written before that field existed
        prev = (prior.get("waves") or {}).get(wid) or {}
        src = entry if entry.get("spec_dropped") else prev
        dropped = set(src.get("spec_dropped") or [])
        if sorted(str(c.get("slot_id")) for c in kids) != sorted(i for i in w.ids if i not in dropped):
            return   # not the shots this wave asked for
        fp = (prior.get("fingerprints") or {}).get(wid)
        if not fp or fp != wave_fingerprint(w):
            return   # no record of this wave, or the plan changed since: do not credit it
        w.state = "DONE"
        w.detail.update(resumed=True, job_dir=entry.get("jd"), reason="settled at start-up from the custody journal",
                        children=[(c.get("slot_id"), c.get("state")) for c in kids])
        if dropped:   # the autopilot settles the dropped ids from the row (item 5b)
            w.detail.update(spec_dropped=[i for i in w.ids if i in dropped],
                            spec_dropped_reason=str(src.get("spec_dropped_reason") or "SPEC_FAILED: pruned"))
        report["waves_skipped"].append(wid)

    # ---- disk headroom (D21) -------------------------------------------------------------------------------------
    def _disk_floor_gb(self) -> float:
        v = self.plan["min_free_gb"]
        if v is not None:
            return float(v)
        raw = str(self.env.get(MIN_FREE_GB_ENV, "")).strip()
        try:
            return max(0.0, float(raw)) if raw else DEFAULT_MIN_FREE_GB
        except ValueError:
            return DEFAULT_MIN_FREE_GB

    def _disk_gate(self, w: Wave, acct: str) -> str:
        """Before any lease or send: '' when there is room, else the refusal text. Warns (timing row + summary) when
        the headroom is under ``disk_warn_gb`` (default twice the floor). A floor of 0 disables the gate."""
        floor = self._disk_floor_gb()
        if floor <= 0:
            return ""
        warn = self.plan["disk_warn_gb"]
        warn = floor * 2 if warn is None else max(float(warn), floor)
        worst_gb, worst_path = None, ""
        base = Path(self.plan["cwd"]) if self.plan.get("cwd") else None   # the subprocesses run (and resolve paths) there
        unreadable: List[str] = []
        for path in (self.plan["film_root"], self.plan["muse_film"], str(self.logs)):
            p = Path(path)
            if base is not None and not p.is_absolute():
                p = base / p
            try:
                gb = self.disk_probe(p) / 1024 ** 3
            except OSError:
                unreadable.append(str(p))
                continue
            if worst_gb is None or gb < worst_gb:
                worst_gb, worst_path = gb, str(p)
        if unreadable or worst_gb is None:   # headroom unknown on any root: fail closed, before any lease
            return (f"LOW_DISK: cannot read the free space of {', '.join(unreadable)}; set {MIN_FREE_GB_ENV}=0 or "
                    f"min_free_gb 0 to run without the gate. No lease was taken and nothing was sent")
        status = "REFUSED" if worst_gb < floor else ("WARN" if worst_gb < warn else "OK")
        self.disk = {"free_gb": round(worst_gb, 2), "floor_gb": floor, "warn_gb": warn, "status": status,
                     "path": worst_path}
        if status != "OK":
            now = self.clock()
            self._timing("lane_disk", now, now, status, wave_id=w.wave_id, account=acct, free_gb=round(worst_gb, 2),
                         floor_gb=floor, path=worst_path)
        if status == "REFUSED":
            return (f"LOW_DISK: {worst_path} has {worst_gb:.1f} GB free, below the {floor:g} GB floor "
                    f"({MIN_FREE_GB_ENV}); free space and rerun. No lease was taken and nothing was sent")
        return ""

    # ---- one wave on one account ---------------------------------------------------------------------------------
    def _cmd(self, *module_args: str) -> List[str]:
        return [self.plan["python"], "-m", *module_args]

    def _qc_scope_args(self) -> List[str]:
        """WP-S1: extra ``lane intake`` args for the per-wave intakes; none with the default plan (today's argv)."""
        return ["--qc-scope", "wave"] if self.plan.get("qc_scope") == "wave" else []

    def _qc_full_audit(self) -> None:
        """WP-S1 ``qc_scope='wave'``: per-wave intakes audited only their own shots, so once every lane has stopped (and
        after the deferred-qc drain) one project-wide ``qc-audit`` refreshes the whole report and prunes the cache, off
        the per-wave critical path. Not run after a halt. A failure or a busy lock is reported in ``qc_full`` and makes
        ``run_plan`` return QC_DEFERRED, never a plain OK."""
        if "halt" in (self.stop_reason or "").lower():
            self._qc_full = {"status": "SKIPPED_HALTED"}
            return
        if not self.plan.get("qc_full_audit", True):   # the caller runs the one project-wide audit itself (autopilot)
            self._qc_full = {"status": SKIPPED_PLAN}
            return
        t0 = self.clock()
        argv = self._cmd("muse_studio.cli", "qc-audit", self.plan["muse_film"], "--no-ui-sync", "--lock-wait-s", "90")
        try:
            rc, _ = self.run_cmd(argv, self.plan["cwd"], self.env, None, self.logs / "qc_full.err")
        except Exception as exc:   # noqa: BLE001 - reported, never fatal: the audit is idempotent and can be rerun
            rc = -1
            self._qc_full = {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"[:200]}
        status = "OK" if rc == 0 else ("LOCK_BUSY" if rc == 3 else f"EXIT_{rc}")
        self._qc_full = {**(self._qc_full or {}), "status": status, "rc": rc}
        self._timing("lane_qc_full", t0, self.clock(), status)

    def _step(self, stage: str, argv: List[str], stem: str, w: Wave, acct: str, *, stdin: Optional[str] = None,
              env: Optional[Mapping[str, str]] = None, scrub: Sequence[str] = (),
              on_start: Optional[Callable[[int], None]] = None) -> Tuple[int, str]:
        t0 = self.clock()
        extra = {"on_start": on_start} if on_start is not None and self._runner_reports_pid else {}
        if self.speed_t and self.run_cmd is default_runner:
            extra["speed_t_v1"] = True
        if stage == "producer" and self.plan.get("producer_timeout_s", 0) > 0 and self._runner_takes_timeout:
            extra["timeout_s"] = self.plan["producer_timeout_s"]   # off (no kwarg at all) unless the plan sets it
        rc, out = self.run_cmd(argv, self.plan["cwd"], env or self.env, stdin, self.logs / f"{stem}.{stage}.err",
                               **extra)
        for s in scrub:
            if s:
                out = out.replace(s, "<redacted>")
        try:
            (self.logs / f"{stem}.{stage}.out").write_text(out, encoding="utf-8")
        except OSError:
            pass
        self._timing(f"lane_{stage}", t0, self.clock(), "OK" if rc == 0 else f"EXIT_{rc}", wave_id=w.wave_id,
                     account=acct, kind=w.kind, n=len(w.ids), exit_code=rc)
        if rc != 0:
            fault = runtime_fault(rc, out, _tail_text(self.logs / f"{stem}.{stage}.err"))
            if fault:
                self._stop(f"{RUNTIME_FAULT}: {stage}: {fault}")
        if stage.startswith(("intake", "reconcile")):
            self._note_qc_deferred(argv, out)
        return rc, out

    def _note_qc_deferred(self, argv: Sequence[str], out: str) -> None:
        """T4: an intake that queued its qc-audit behind another writer's project lock (post.qc == DEFERRED) is
        remembered; ``_drain_qc`` re-runs that (idempotent) intake once the lanes are done."""
        try:
            jd = argv[list(argv).index("--job") + 1]
        except (ValueError, IndexError):
            return
        post = _json(out).get("post")
        if isinstance(post, Mapping) and post.get("qc") == "DEFERRED":
            with self.cond:
                self._qc_deferred.setdefault(str(jd), 0)
            self._save_state()   # the queue survives a crash: a resumed run drains it (see _resume)

    def _drain_qc(self, rounds: int = 3) -> None:
        """T4 single drainer: after every lane has stopped (so none of our own waves holds Muse's project lock) re-run the
        idempotent ``lane intake --job`` of each job whose qc-audit was DEFERRED, up to ``rounds`` times, until it is no
        longer deferred. The audit is project-wide and every job of a run shares the plan's muse_film, so the first job that
        succeeds closes its deferred siblings' qc (``_cover_sibling_qc``; their intakes then only run the UI step). A job
        that is still deferred means the project lock is still held: the round stops there (at most ``rounds`` x one
        lock wait in total). Sends nothing, settles nothing new."""
        for _ in range(max(0, rounds)):
            with self.cond:
                todo = [jd for jd in self._qc_deferred if self._qc_deferred[jd] >= 0]
            if not todo:
                return
            for jd in todo:
                t0 = self.clock()
                stem = "qc_drain_" + re.sub(r"[^A-Za-z0-9_.-]", "_", Path(jd).name)[:60]
                try:
                    rc, out = self.run_cmd(self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd),
                                           self.plan["cwd"], self.env, None, self.logs / f"{stem}.err")
                except Exception as exc:   # noqa: BLE001 - the job stays queued; reported, never fatal
                    rc, out = -1, f"{type(exc).__name__}: {exc}"[:200]
                res = _json(out)
                deferred, qc_done, ui_bad, ui_state = self._qc_outcome(res, rc)
                self._timing("lane_qc_drain", t0, self.clock(),
                             "STILL_DEFERRED" if deferred else ("OK" if qc_done and not ui_bad else "OPEN"), job_dir=jd)
                with self.cond:
                    if qc_done:   # qc is recorded whatever the UI projection did: leave the qc queue, report the UI apart
                        self._qc_deferred[jd] = -1
                        if ui_bad:
                            self._qc_issues[jd] = f"UI projection not done after qc-audit (ui {ui_state}, intake exit {rc})"
                        else:
                            self._qc_issues.pop(jd, None)
                    else:
                        self._qc_deferred[jd] += 1
                        if not deferred:
                            self._qc_issues[jd] = f"qc-audit not done (intake exit {rc}, code {res.get('code')})"
                if deferred:
                    break   # the project lock is still busy: the other jobs would wait the same lock out
        self._save_state()

    @staticmethod
    def _qc_outcome(res: Mapping[str, Any], rc: int) -> Tuple[bool, bool, bool, Any]:
        """(still deferred, qc recorded DONE, UI projection not proven finished, ui state) of a plain intake answer."""
        post = res.get("post") if isinstance(res.get("post"), Mapping) else {}
        deferred = post.get("qc") == "DEFERRED"
        qc_done = not deferred and (res.get("qc_state") == "DONE" or post.get("qc") == "DONE")
        ui_state = post.get("ui") or res.get("ui_state")   # None: the output carries no UI state (rc decides)
        # qc recorded but the UI projection is not proven finished (FAILED / RUNNING / BUSY / exit != 0): still owed
        ui_bad = qc_done and (rc != 0 or (ui_state is not None and ui_state not in ("DONE", "SKIPPED")))
        return deferred, qc_done, ui_bad, ui_state

    # ---- qc_async (THROUGHPUT_WP1 item 2): qc-audit / UI projection off the account path ---------------------------
    @staticmethod
    def _runner_deferred(intake: Mapping[str, Any]) -> bool:
        """The intake ran with ``--defer-muse-steps`` and the job still owes qc-audit / the UI projection."""
        post = intake.get("post")
        return isinstance(post, Mapping) and post.get("qc") == "DEFERRED" and post.get("qc_deferred_by") == RUNNER_ASYNC

    def _custody_intake_path(self, wid: str) -> Path:
        return self.logs / f"{wid}.custody_intake.json"

    def _keep_custody(self, w: Wave, intake: Mapping[str, Any]) -> str:
        """Keep the custody intake as written (Codex pre-1 M3: a later intake must not erase its alarms); '' when it
        could not be written (a QC_PENDING wave without it is finished QC_UNVERIFIED on resume)."""
        path = self._custody_intake_path(w.wave_id)
        try:
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(dict(intake), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            return ""
        return str(path)

    def _qc_attempts(self, w: Wave, acct: str, jd: str) -> Optional[Dict[str, Any]]:
        """Run the plain idempotent ``lane intake --job jd`` (custody is settled: it only runs the owed Muse steps; it
        sends nothing, settles nothing new) up to 1 + ``qc_async_retries`` times. Returns the intake answer once it is
        ``code == OK`` with qc and UI done, else None (QC not proven). Keeps the ``qc_deferred`` bookkeeping."""
        argv = self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd, *self._qc_scope_args())
        got: Optional[Dict[str, Any]] = None
        for n in range(1 + int(self.plan["qc_async_retries"])):
            if n:
                self._sleep(self.plan["backoff_s"])
            try:
                rc, out = self._step("qc_async", argv, f"{w.wave_id}-qc-{n + 1}", w, acct or "qc")
            except Exception:   # noqa: BLE001 - a failed QC run proves nothing; retried, then QC_UNVERIFIED
                continue
            res = _json(out)
            deferred, qc_done, ui_bad, ui_state = self._qc_outcome(res, rc)
            with self.cond:
                if qc_done:   # the same bookkeeping as _drain_qc: the end drain re-runs only what is still owed
                    self._qc_deferred[jd] = -1
                    if ui_bad:
                        self._qc_issues[jd] = f"UI projection not done after qc-audit (ui {ui_state}, intake exit {rc})"
                    else:
                        self._qc_issues.pop(jd, None)
                else:
                    self._qc_deferred.setdefault(jd, 0)
            if rc == 0 and qc_done and not ui_bad and res.get("code") == "OK" and res.get("ok") is not False:
                got = res
                break
        self._save_state()
        return got

    def _qc_enqueue(self, wid: str, jd: str, *, bg: bool) -> None:
        with self.cond:
            self._qc_queue.append({"wid": wid, "jd": jd, "bg": bg})
            self.cond.notify_all()

    def _to_qc_pending(self, w: Wave, verdict: Optional[Tuple[int, Sequence[str]]], base: Mapping[str, Any],
                       ctx: Dict[str, Any], **detail: Any) -> None:
        """A clean video wave whose QC is owed: QC_PENDING, queued for the QC thread. Its outage verdict (custody
        children) is applied NOW, once, before the account takes another wave (Codex pre-2 H); the finish after QC
        passes no verdict."""
        with self.cond:
            was_canary = w.wave_id == self.canary_inflight
            if was_canary:
                self.canary_inflight = ""
            if verdict is not None:
                self._apply_outage(w, was_canary, *verdict)
            w.state = "QC_PENDING"
            w.detail.update(base, qc_async=True, **detail)
            self._qc_ctx[w.wave_id] = ctx
            self._qc_queue.append({"wid": w.wave_id, "jd": str(ctx.get("jd") or ""), "bg": False})
            self._sweep()
            self.cond.notify_all()
        self._save_state()

    def _qc_finish_wave(self, w: Wave, qc: Optional[Mapping[str, Any]]) -> None:
        """Finish a QC_PENDING wave: ok needs the custody intake AND the QC intake OK (Codex pre-1 M3). QC not proven
        (``qc`` None): FAILED ``QC_UNVERIFIED`` with no resend wave (Codex pre-1 H1)."""
        with self.cond:
            ctx = self._qc_ctx.pop(w.wave_id, None) or {}
        custody = ctx.get("custody") if isinstance(ctx.get("custody"), Mapping) else {}
        if qc is None or not custody:
            self._finish(w, "FAILED", reason="QC_UNVERIFIED: the deferred qc-audit / UI projection was not proven done",
                         qc_unverified=True)
            return
        ok = ctx.get("rc_prod") == 0 and custody.get("code") == "OK" and qc.get("code") == "OK"
        self._finish(w, "DONE" if ok else "FAILED", ctx.get("out_wave"), None,
                     **{**dict(ctx.get("out_detail") or {}), "qc_intake_code": qc.get("code")})

    def _qc_pick(self) -> Optional[Dict[str, Any]]:
        """qc_parallel_v1: the next QC item (wave items before background items, FIFO) whose job dir no other worker is
        running, taken off the queue and marked in flight; None when every queued item's job is in flight. Under cond."""
        free = [i for i in self._qc_queue if not (i["jd"] and i["jd"] in self._qc_inflight)]
        if not free:
            return None
        item = next((i for i in free if not i["bg"]), free[0])
        self._qc_queue.remove(item)
        if item["jd"]:
            self._qc_inflight.add(item["jd"])
        return item

    def _qc_worker(self) -> None:
        """The one QC thread (qc_parallel_v1: one of N): wave items (QC_PENDING video waves) before background items
        (stills). Drains its queue after a stop; exits once told to close and the queue is empty. Never touches a lease,
        the journal or custody."""
        if self.qc_parallel:
            while True:
                with self.cond:
                    item = None
                    while True:
                        item = self._qc_pick()
                        if item is not None or (self._qc_closing and not self._qc_queue):
                            break
                        self.cond.wait(timeout=5.0)
                    if item is None:
                        return
                try:
                    self._qc_item(item)
                finally:
                    with self.cond:
                        self._qc_inflight.discard(item["jd"])
                        self.cond.notify_all()
        while True:
            with self.cond:
                while not self._qc_queue and not self._qc_closing:
                    self.cond.wait(timeout=5.0)
                if not self._qc_queue:
                    return
                item = next((i for i in self._qc_queue if not i["bg"]), self._qc_queue[0])
                self._qc_queue.remove(item)
            self._qc_item(item)

    def _qc_item(self, item: Mapping[str, Any]) -> None:
        """Run one QC item: the job's plain intake, then (a QC_PENDING wave) its finish."""
        w = self.waves.get(item["wid"])
        if w is None:
            return
        got: Optional[Dict[str, Any]] = None
        try:
            got = self._qc_attempts(w, "", item["jd"])
        except Exception:   # noqa: BLE001 - a QC bug must not strand a QC_PENDING wave: QC_UNVERIFIED below
            got = None
        if item["bg"] or w.state != "QC_PENDING":
            return
        try:
            self._qc_finish_wave(w, got)
        except Exception as exc:   # noqa: BLE001 - never leave the wave QC_PENDING (workers would wait forever)
            with self.cond:
                w.state = "FAILED"
                w.detail.update(reason=f"QC_UNVERIFIED: {type(exc).__name__}: {exc}"[:200], qc_unverified=True)
                self._sweep()
                self.cond.notify_all()
            self._save_state()

    def _attempt(self, w: Wave, acct: str) -> str:
        """Run one attempt. Returns 'done' | 'requeue' | 'requeue_exclude' | 'wait:<s>' | 'busy' | 'retire:<why>'."""
        p = self.plan
        low = self._disk_gate(w, acct)
        if low:   # D21: before the attempt counts, before any lease: the wave goes back, the run stops with the reason
            self._requeue(w)
            self._stop(low)
            return "stopped"
        if w.backoff_s > 0:   # D14: space an outage resend out; no lease is held yet, only this wave waits
            wait, w.backoff_s = w.backoff_s, 0.0
            t0 = self.clock()
            self._sleep(wait)
            self._timing("lane_outage_backoff", t0, self.clock(), "WAITED", wave_id=w.wave_id, kind=w.kind,
                         n=len(w.ids), wait_s=round(wait, 1))
            if self.stop_event.is_set():   # the run stopped while this wave slept: nothing is sent
                self._requeue(w)
                return "stopped"
            low = self._disk_gate(w, acct)   # the headroom may have shrunk during the wait
            if low:
                self._requeue(w)
                self._stop(low)
                return "stopped"
        w.attempts += 1
        stem = f"{w.wave_id}-{acct}-{w.attempts}"
        lease_key = f"{p['lease_prefix']}-{w.wave_id}-{w.kind}-{acct}-{w.attempts}"
        if w.pre:
            rc, _ = self._step("pre", list(w.pre), stem, w, acct)
            if rc != 0:
                self._finish(w, "FAILED", reason=f"PRE_FAILED rc={rc}")
                return "done"
        w.detail.pop("spec_dropped", None)   # item 5b: each attempt runs the spec on the whole wave again
        w.detail.pop("spec_dropped_reason", None)

        def spec(ids: Sequence[str], sfx: str) -> Tuple[int, Dict[str, Any], List[Any], str]:
            spec_paths.append(self.logs / f"{stem}{sfx}.spec.json")
            spec_path = spec_paths[-1]
            rc, out = self._step("spec", self._cmd(
                "muse_studio.cli", "lane-design", p["muse_film"], "spec", "--kind", w.kind, "--ids", ",".join(ids),
                "--film-root", p["film_root"], "--wave-id", w.wave_id, "--account-id", acct, "--lease-key", lease_key,
                "--epoch", str(p["epoch"]), "--muse-tag", p["muse_tag"],
                *self._spec_args_for_ids(w.spec_args, ids, self.logs / f"{stem}{sfx}.corrections.json"),
                "--out", str(spec_path)),
                stem + sfx, w, acct)
            so = _json(out)
            return rc, so, so.get("broker_children") or [], (f"SPEC_FAILED {so.get('code') or rc}: "
                                                            f"{str(so.get('reason') or '')[:200]}")

        spec_paths: List[Path] = []   # the last spec run is the one prepared
        rc, spec_out, children, why = spec(w.ids, "")
        spawn_hit = is_spawn_failure(rc)
        if (rc != 0 or not spec_out.get("ok") or not children) and p["spec_prune"]:
            # THROUGHPUT_WP1 item 5b: one shot's refusal (e.g. KF_LEAD_FACE_WEAK: S402: ...) failed the whole wave with
            # 0 children. Still before any journal entry or lease: run the spec once more without the named ids. The
            # wave's ids and fingerprint stay as planned; the dropped ids are reported in the detail.
            named = named_ids(str(spec_out.get("reason") or ""), w.ids)
            keep = [i for i in w.ids if i not in named]
            if named and keep:
                rc2, spec_out, children, why2 = spec(keep, "-p")
                spawn_hit = spawn_hit or is_spawn_failure(rc2)
                if rc2 != 0 or not spec_out.get("ok") or not children:
                    why = f"{why} | {why2}"[:420]
                else:
                    rc = rc2
                    w.detail.update(spec_dropped=[i for i in w.ids if i in named], spec_dropped_reason=why)
                    self._timing("lane_spec_prune", self.clock(), self.clock(), "PRUNED", wave_id=w.wave_id,
                                 account=acct, kind=w.kind, dropped=sorted(named), n=len(keep))
        if self.stop_reason.startswith(RUNTIME_FAULT) and (rc != 0 or not spec_out.get("ok") or not children):
            w.attempts -= 1   # W6: a fault of the run, not of this wave: nothing was sent and nothing is charged
            self._requeue(w)
            return "stopped"
        if self.speed_t and spawn_hit and (rc != 0 or not spec_out.get("ok") or not children):
            # D27: the spec process could not even start (0xC0000142 / no memory): that says nothing about the wave. No
            # lease and no journal entry exist yet, so the wave goes back, its attempt is not spent, and the worker waits
            # a little (bounded by max_account_waits) instead of marking the still SPEC_FAILED.
            w.attempts -= 1
            n = int(w.detail.get("spawn_retries", 0)) + 1
            w.detail["spawn_retries"] = n
            self._requeue(w)
            self._timing("lane_spec_spawn_retry", self.clock(), self.clock(), "TRANSIENT", wave_id=w.wave_id,
                         account=acct, kind=w.kind, n=n)
            return f"wait:{min(60, 5 * n)}"
        if rc != 0 or not spec_out.get("ok") or not children:
            self._finish(w, "FAILED", reason=why)
            return "done"
        spec_path = spec_paths[-1]
        kid_args: List[str] = []
        for c in children:
            kid_args += ["--child", str(c)]
        # from here an exception may leave a lease behind (acquire may even have succeeded without us seeing the token)
        # item 5b (Codex pre-5 H1): a pruned wave's dropped ids are custody facts: they go into the SAME checked write
        # before acquire, so a crash before the runner state is saved still resumes with the ids actually sent
        pruned = ({"spec_dropped": list(w.detail["spec_dropped"]),
                   "spec_dropped_reason": str(w.detail.get("spec_dropped_reason") or "")}
                  if w.detail.get("spec_dropped") else {})
        if not self._journal_put(lease_key, account=acct, wave_id=w.wave_id, kind=w.kind,
                                 **({"ids": list(w.ids)} if self.speed_t else {}), jd="",
                                 jd_path="", producer=False, rc=1, pid=os.getpid(), started_at=_iso(self.clock()),
                                 **pruned):
            # no durable record of the custody we are about to create: take no lease, send nothing
            self._journal_drop(lease_key)
            w.attempts -= 1
            self._requeue(w)
            self._stop(f"CUSTODY_JOURNAL_UNWRITABLE: cannot write {self._journal_path()}; no lease was taken")
            return "stopped"
        cust = self._custody[acct] = {"lease_key": lease_key, "token": "", "producer": False, "jd": "", "jd_path": "",
                                      "rc": 1}
        rc, out = self._step("acquire", self._cmd(
            "film_pipeline.cli", "broker", "acquire", "--film", p["film_root"], "--job-kind", w.kind,
            "--unit", "muse_requests", "--provider", "muse", "--account", acct, "--lease-key", lease_key,
            "--holder", p["holder"], "--epoch", str(p["epoch"]), *kid_args), stem, w, acct,
            scrub=[])  # placeholder: the token is scrubbed below once parsed
        acq = _json(out)
        token = str((acq.get("lease") or {}).get("lease_token") or "")
        if token:  # rewrite the log without the token
            try:
                (self.logs / f"{stem}.acquire.out").write_text(out.replace(token, "<redacted>"), encoding="utf-8")
            except OSError:
                pass
        code = str(acq.get("code") or "")
        if not token and (not code or code == "OK"):
            # no refusal was reported and no token came back (empty output, a crash after the broker granted the lease):
            # the lease may exist, so the journal entry stays and the account is held until it is reconciled
            self._custody.pop(acct, None)
            self._requeue(w, exclude=True)
            return f"retire:acquire outcome unknown ({lease_key})"
        if code != "OK":
            self._custody.pop(acct, None)   # the broker refused: no lease exists
            self._journal_drop(lease_key)
            return self._on_refusal(w, acct, code, str(acq.get("reason") or ""))
        cust["token"] = token
        # Reset only after the broker grants a lease. A wave may also finish
        # without a lease (failed spec, fatal refusal), which is no progress here.
        self.accounts[acct].waits = 0
        tok_line = json.dumps({"lease_token": token}) + "\n"
        rc, out = self._step("prepare", self._cmd("film_pipeline.cli", "lane", "prepare", "--spec", str(spec_path)),
                             stem, w, acct, scrub=[token])
        prep = _json(out)
        if rc != 0 or not prep.get("ok") or not prep.get("job_dir_path"):
            rrc, rout = self._step("release", self._cmd("film_pipeline.cli", "broker", "release", "--lease-key",
                                                        lease_key, "--token-stdin"), stem, w, acct, stdin=tok_line,
                                   scrub=[token])
            released = _json(rout).get("code") == "OK"
            if released:
                self._journal_drop(lease_key)
            if released and self.stop_reason.startswith(RUNTIME_FAULT):   # W6: as for the spec step
                self._custody.pop(acct, None)
                w.attempts -= 1
                self._requeue(w)
                return "stopped"
            self._finish(w, "FAILED", reason=f"PREPARE_FAILED {prep.get('code') or rc}: "
                                             f"{str(prep.get('reason') or '')[:200]}",
                         lease_released=released, lease_key=lease_key)
            return "done"
        jd, jd_path = str(prep.get("job_dir") or ""), str(prep["job_dir_path"])
        cust.update(jd=jd, jd_path=jd_path)
        # the job dir and the "producer may send" mark go to disk in ONE write, before the producer starts
        if not self._journal_put(lease_key, jd=jd, jd_path=jd_path, producer=True,
                                 **({"tree_unconfirmed": True} if self.speed_t else {})):
            rrc, rout = self._step("release", self._cmd("film_pipeline.cli", "broker", "release", "--lease-key",
                                                        lease_key, "--token-stdin"), stem, w, acct, stdin=tok_line,
                                   scrub=[token])
            released = _json(rout).get("code") == "OK"
            if released:
                self._journal_drop(lease_key)
            self._custody.pop(acct, None)
            self._finish(w, "FAILED", reason="CUSTODY_JOURNAL_UNWRITABLE: nothing was sent",
                         lease_released=released, lease_key=lease_key)
            self._stop(f"CUSTODY_JOURNAL_UNWRITABLE: cannot write {self._journal_path()}; nothing was sent")
            return "done" if released else f"retire:lease {lease_key} not released (journal unwritable)"
        br = str(prep.get("batch_request") or (Path(jd_path) / "batch_request.json"))
        penv = {**self.env, **p["producer_env"], "STUDIO_LANE_MODE": "1"}
        if p["async_collect"]:   # submit only: the producer gives up waiting early, the result is collected later
            penv["MUSE_VIDEO_TIMEOUT_S"] = penv["MUSE_KF_TIMEOUT_S"] = str(max(1, int(p["submit_wait_s"])))
        if p.get("producer_timeout_s", 0) > 0 and "MUSE_WAIT_CAP_S" not in penv:   # the submit-only wait too
            # WP S (iii): the producer must give up waiting (and write its own FAILED / SUBMITTED_NO_RESULT lane_result,
            # which recover-result and --reconcile-late-result need) BEFORE the producer_timeout_s kill; a kill leaves no
            # lane_result and the held job could never be reconciled. The kill stays the backstop for a real hang.
            penv["MUSE_WAIT_CAP_S"] = str(producer_wait_cap_s(p["producer_timeout_s"]))
        cust["producer"] = True   # from here the batch may have been sent: custody stays until intake decides
        rc_prod, _ = self._step("producer", self._cmd(
            "muse_studio.pool_runner", SUBCOMMAND[w.kind], jd_path, "--batch-request", br, "--film-project",
            p["muse_film"], "--account", acct), stem, w, acct, stdin=tok_line, env=penv, scrub=[token],
            on_start=lambda pid: self._journal_put(lease_key, producer_pid=int(pid)))
        token = tok_line = cust["token"] = ""  # noqa: F841 - drop the secret as soon as the producer is done
        cust["rc"] = rc_prod
        self._journal_put(lease_key, rc=rc_prod, producer_pid=0,
                          **({"tree_unconfirmed": False} if self.speed_t else {}))
        # THROUGHPUT_WP1 item 2: with qc_async the account's intake defers qc-audit / UI projection (the async-collect
        # path keeps today's intake)
        defer = p["qc_async"] and not p["async_collect"]
        intake_argv = self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd, "--lane-exit-code", str(rc_prod),
                                *self._qc_scope_args(), *(["--defer-muse-steps"] if defer else []))
        rc, out = self._step("intake", intake_argv, stem, w, acct)
        intake = _json(out)
        if p["async_collect"] and rc_prod not in (0, EXIT_HALTED) and self._submitted_no_result(jd_path):
            return self._collect(w, acct, jd, jd_path, lease_key, stem, rc_prod, intake)
        intake, unsettled = self._settled_intake(w, acct, stem, intake_argv, intake)
        proven = not unsettled and self._proven_settled(intake)
        # mode: "" = today (qc ran in the intake) | "video_async" | "stills_bg" | "inline" | "unverified"; ``qc`` = the
        # intake that ran the Muse steps. The custody intake (``intake``) alone feeds the gates, custody and journal.
        mode, qc = "", intake
        custody_path = ""
        if defer and self._runner_deferred(intake):
            custody_path = self._keep_custody(w, intake)
            clean = proven and rc_prod != EXIT_HALTED and intake.get("code") == "OK" and not self.stop_event.is_set()
            if clean:
                mode = "video_async" if w.kind == "video" else "stills_bg"
            elif proven:   # a hard case: run the deferred Muse steps now, on the account path (today's cost)
                got = self._qc_attempts(w, acct, jd)
                mode, qc = ("inline", got) if got is not None else ("unverified", {})
            else:   # custody not proven: held as today; the qc stays owed in qc_deferred for the end drain
                mode, qc = "unverified", {}
        ok = rc_prod == 0 and intake.get("code") == "OK" and qc.get("code") == "OK" and not unsettled
        kf_detail: Dict[str, Any] = {}
        kf_wave: Optional[Wave] = None
        if not ok:
            ok, kf_detail, kf_wave = self._kf_gate(w, intake, rc_prod == 0 and not unsettled)
        verdict, out_detail, out_wave = self._outage_gate(w, intake, jd_path,
                                                          self._resend_block(rc_prod, intake))
        refused = proven and self._account_refusal(w, intake, jd_path)   # WP S (i): refused before any send
        if refused:   # the autopilot keys its refund / account exclusion on this marker, not on a bare NOT_SENT
            out_detail = {**out_detail, "lane_refused": "ACCOUNT_NOT_ACTIVE"}
            if w.kind == "video" and out_wave is None and not self._resend_block(rc_prod, intake):
                out_wave, reroute = self._reroute_wave(w, acct, intake)
                out_detail = {**out_detail, **reroute}
        self._custody.pop(acct, None)
        if proven:   # intake PROVED the job settled: nothing is owed any more (anything else stays journalled)
            self._journal_drop(lease_key)
        base = {"job_dir": jd, "lease_key": lease_key, "producer_rc": rc_prod, "intake_code": intake.get("code"),
                "intake_state": intake.get("state"),
                "children": [(c.get("slot_id"), c.get("state")) for c in intake.get("children") or []]}
        if mode == "video_async":   # settled custody, QC owed: the account goes on, the QC thread finishes the wave
            self._to_qc_pending(w, verdict, base, {"custody": intake, "rc_prod": rc_prod, "jd": jd,
                                                   "out_detail": out_detail, "out_wave": out_wave},
                                jd_path=jd_path, custody_intake=custody_path)
        else:
            extra: Dict[str, Any] = {}
            if mode == "inline":
                extra["qc_intake_code"] = qc.get("code")
            if mode == "unverified" and w.kind == "video":   # Codex pre-1 H1: never MISSING -> retry for this wave
                extra.update(qc_unverified=True, reason="QC_UNVERIFIED: the deferred qc-audit / UI projection did "
                                                        "not run or was not proven done")
                if proven and out_wave is not None:   # QC not proven: no automatic resend (design 4)
                    out_detail = {k: v for k, v in out_detail.items() if k != "outage_resend"}
                    out_detail["outage_resend_dropped"] = "QC_UNVERIFIED"
                    out_wave = None
            self._finish(w, "DONE" if ok else "FAILED", kf_wave or out_wave, verdict,
                         **{**base, **self._hold_detail(jd, unsettled), **kf_detail, **out_detail, **extra})
            if mode == "stills_bg":   # the stills feed reads kf_check (custody): QC runs in the background
                self._qc_enqueue(w.wave_id, jd, bg=True)
        if rc_prod == EXIT_HALTED or intake.get("code") in STOP_CODES:
            self._stop(f"halted after {w.wave_id} on {acct}")
        if unsettled:   # the lease is not settled at the broker: this account must not take another batch
            return f"retire:broker settlement of {jd} not verified ({lease_key})"
        if not proven:   # an intake error / lock / refusal: the job may still hold its lease
            return f"retire:intake did not prove {jd} settled, custody held ({lease_key})"
        if refused:   # Muse does not hold this account ACTIVE: no later wave may lease it in this run either
            return f"retire:{acct} is NOT_ACTIVE (the lane refused before any send: ACCOUNT_NOT_ACTIVE)"
        if rc_prod == EXIT_QUOTA_OUT:   # Muse's own quota-out: intake parked the account for a backoff
            return f"retire:Muse reported quota-out on {acct} (parked with a backoff by intake, retried after it)"
        return "done"

    # ---- ACCOUNT_NOT_ACTIVE re-route (WP S item i + stills parity) --------------------------------------------------
    def _account_refusal(self, w: Wave, intake: Mapping[str, Any], jd_path: str) -> bool:
        """True when the lane refused the WHOLE video or stills batch with ACCOUNT_NOT_ACTIVE (the leased account is not
        ACTIVE in Muse's own registry; the engine returns before it records or sends anything) AND intake proved every
        child NOT_SENT through THAT refusal (``refused_unsent`` names each of them; NOT_SENT by any other route, or from
        an earlier intake call, does not count). Both must hold: the lane result alone never proves it (D14: only
        intake's proof may release a resend)."""
        if w.kind not in ("video", "stills"):
            return False
        kids = intake.get("children")
        if not isinstance(kids, list) or not kids or any(not isinstance(k, Mapping) or k.get("state") != "NOT_SENT"
                                                          for k in kids):
            return False
        proven = intake.get("refused_unsent")
        if not isinstance(proven, list) or sorted(map(str, proven)) != sorted(str(k.get("slot_id")) for k in kids):
            return False
        try:
            doc = json.loads((Path(jd_path) / "lane_result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (isinstance(doc, dict) and (doc.get("status"), doc.get("reason")) == ("BLOCKED_NO_ACCOUNTS",
                                                                                   "ACCOUNT_NOT_ACTIVE")
                and doc.get("simulate") is False and not doc.get("halted") and not doc.get("sends_by_shot")
                and not doc.get("unconfirmed_submissions"))

    def _reroute_wave(self, w: Wave, acct: str, intake: Mapping[str, Any]) -> Tuple[Optional[Wave], Dict[str, Any]]:
        """The proven-unsent shots of ``w`` as a new wave for another account (next take index: a take whose attempt was
        closed NOT_SENT is not rebound). None when the plan turned resends off, or no other account can take it (the
        shots then stay unsent in the summary, as before)."""
        if self.plan["outage_resend_max"] <= 0:
            return None, {}
        ids = [str(k.get("slot_id")) for k in intake.get("children") or [] if isinstance(k, Mapping)]
        with self.cond:
            others = [a for a in (w.accounts or list(self.accounts)) if a != acct and a not in w.excluded
                      and not self.accounts[a].retired]
            if not others or not ids:
                return None, {"reroute_unsent": ids, "reroute_dropped": "NO_OTHER_ACCOUNT"}
            root, n = w.resend_of or w.wave_id, 0
            new_id = root[:37] + "_r1"
            while new_id in self.waves or new_id in self._reroute_ids:
                n += 1
                new_id = f"{root[:34 - len(str(n))]}-{n}_r1"
            self._reroute_ids.add(new_id)
        new = Wave(new_id, "video", ids,
                   self._spec_args_for_resend(w.spec_args, self._free_take_index(w, ids), self._corrections_of(w.spec_args)),
                   list(w.after), w.accounts, None, resend_of=root, resend_round=w.resend_round)
        new.excluded.add(acct)
        new.detail.update(resend_of=root, rerouted_from=acct)
        return new, {"reroute": {"wave_id": new_id, "ids": ids, "from": acct}}

    # ---- keyframe resend (V5) --------------------------------------------------------------------------------------
    @staticmethod
    def _kf_attention_only(intake: Mapping[str, Any]) -> bool:
        """True when the intake's only reason for ATTENTION is KF_CHECK_FAIL alarms: the job is registered and settled,
        a failed keyframe is a quality verdict, not a custody problem."""
        alarms = intake.get("alarms")
        if intake.get("code") != "ATTENTION" or intake.get("error") or intake.get("ok") is False:
            return False
        if not isinstance(alarms, list) or not alarms:
            return False
        if not all(isinstance(a, Mapping) and a.get("code") == "KF_CHECK_FAIL" for a in alarms):
            return False
        if intake.get("state") in KF_OPEN_JOB_STATES:
            return False
        if any(isinstance(c, Mapping) and c.get("state") == "AMBIGUOUS" for c in intake.get("children") or []):
            return False
        if LaneRunner._runner_deferred(intake):   # qc_async (Codex pre-1 M2): exactly the deferred steps are open
            return True
        return intake.get("qc_state") not in STEP_OPEN and intake.get("ui_state") not in STEP_OPEN

    @staticmethod
    def _spec_args_for_resend(spec_args: Sequence[str], take_index: int, corrections: str = "") -> List[str]:
        out: List[str] = []
        skip = False
        for a in spec_args:
            if skip:
                skip = False
            elif a in ("--take-index", "--corrections"):
                skip = True
            elif not a.startswith(("--take-index=", "--corrections=")):
                out.append(a)
        return out + ["--take-index", str(take_index)] + (["--corrections", corrections] if corrections else [])

    @staticmethod
    def _corrections_of(spec_args: Sequence[str]) -> str:
        """The ``--corrections`` file of a wave's spec args ("" without one)."""
        args = list(spec_args)
        for i, a in enumerate(args):
            if a == "--corrections" and i + 1 < len(args):
                return args[i + 1]
            if a.startswith("--corrections="):
                return a.split("=", 1)[1]
        return ""

    def _spec_args_for_ids(self, spec_args: Sequence[str], ids: Sequence[str], out_path: Path) -> List[str]:
        """``spec_args`` for a spec over ``ids``. A ``--corrections`` file naming other ids too (a pruned wave, a
        resend of some of its shots) is cut to ``ids``: ``spec`` refuses a correction for an unlisted id. An unreadable
        file is passed on as it is, so ``spec`` refuses it (a correction is never dropped silently)."""
        args = list(spec_args)
        path = self._corrections_of(args)
        if not path:
            return args
        try:
            rows = json.loads(Path(path).read_text(encoding="utf-8"))
            kept = {k: v for k, v in rows.items() if k in set(ids)}
            if len(kept) == len(rows):
                return args
            if kept:
                out_path.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except (OSError, ValueError, TypeError, AttributeError):
            return args
        return self._spec_args_for_resend(args, self._take_index_of(args), str(out_path) if kept else "")

    @staticmethod
    def _take_index_of(spec_args: Sequence[str]) -> int:
        args = list(spec_args)
        for i, a in enumerate(args):
            if a == "--take-index" and i + 1 < len(args):
                raw = args[i + 1]
            elif a.startswith("--take-index="):
                raw = a.split("=", 1)[1]
            else:
                continue
            try:
                return int(raw)
            except ValueError:
                return 1
        return 1

    def _free_take_index(self, w: Wave, ids: Sequence[str]) -> int:
        """The smallest take index above ``w``'s own that no other wave of the plan uses for any of ``ids`` (D25 parallel
        siblings own their take indexes; a resend on ``+1`` would collide and fail the sibling's wave TAKE_REUSED)."""
        want = {str(i) for i in ids}
        with self.cond:
            used = {self._take_index_of(o.spec_args) for o in self.waves.values()
                    if o is not w and o.kind == w.kind and want & {str(i) for i in o.ids}}
            # a sibling's resend is only added as a wave later (in _finish): its pick is reserved here, in the same
            # critical section as the choice, so two siblings that both hit an outage never choose the same index
            used |= {t for k, i, t in self._take_reserved if k == w.kind and i in want}
            t = self._take_index_of(w.spec_args) + 1
            while t in used:
                t += 1
            self._take_reserved.update((w.kind, i, t) for i in want)
        return t

    def _kf_gate(self, w: Wave, intake: Mapping[str, Any], base_ok: bool
                 ) -> Tuple[bool, Dict[str, Any], Optional[Wave]]:
        """A stills wave whose intake is ATTENTION only because of failed keyframes counts as DONE. Failed ids go into a
        new resend wave (corrected prompt, next take index) while ``kf_resend_max`` rounds remain; otherwise they are
        reported as ``kf_unresolved``. Returns (ok, extra wave detail, resend wave to add or None)."""
        p = self.plan
        if w.kind != "stills" or p["kf_resend_max"] <= 0 or not base_ok or not self._kf_attention_only(intake):
            return False, {}, None
        kf = intake.get("kf_check") if isinstance(intake.get("kf_check"), Mapping) else {}
        resend = [str(i) for i in (kf.get("resend") or [])]
        detail: Dict[str, Any] = {"kf_attention_only": True}
        if not resend:
            return True, detail, None
        now = self.clock()
        if w.resend_round >= p["kf_resend_max"]:
            detail["kf_unresolved"] = resend
            self._timing("lane_kf_resend", now, now, "UNRESOLVED", wave_id=w.wave_id, kind=w.kind, n=len(resend),
                         shots=",".join(resend))
            return True, detail, None
        root = w.resend_of or w.wave_id
        suffix = f"_r{w.resend_round + 1}"
        new_id, n = root[:40 - len(suffix)] + suffix, 0
        with self.cond:
            while new_id in self.waves:
                n += 1
                tag = f"-{n}"
                new_id = root[:40 - len(suffix) - len(tag)] + tag + suffix
        texts = kf.get("corrections") if isinstance(kf.get("corrections"), Mapping) else {}
        corr_path = self.logs / f"{new_id}.corrections.json"
        try:
            corr_path.write_text(json.dumps({i: str(texts[i]) for i in resend if texts.get(i)}, indent=2,
                                            ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError as exc:
            detail["kf_unresolved"] = resend
            detail["kf_resend_error"] = f"{type(exc).__name__}: {exc}"[:200]
            return True, detail, None
        new = Wave(new_id, "stills", list(resend),
                   self._spec_args_for_resend(w.spec_args, self._take_index_of(w.spec_args) + 1, str(corr_path)),
                   list(w.after), w.accounts, None, resend_of=root, resend_round=w.resend_round + 1)
        new.detail.update(resend_of=root, resend_round=new.resend_round)
        detail["kf_resend"] = {"wave_id": new_id, "ids": list(resend)}
        self._timing("lane_kf_resend", now, now, "QUEUED", wave_id=w.wave_id, kind=w.kind, n=len(resend),
                     shots=",".join(resend))
        return True, detail, new

    # ---- Muse video outage (canary + resend) -----------------------------------------------------------------------
    @staticmethod
    def _failed_texts(jd_path: str) -> List[Tuple[str, str]]:
        """(slot id, lower-cased failure text) of every failed shot receipt below ``jd_path``. Read-only; unreadable or
        malformed files are ignored."""
        out: List[Tuple[str, str]] = []
        try:
            files = sorted(Path(jd_path).rglob("*receipt*.json"))
        except (OSError, ValueError):
            return out
        for f in files:
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, Mapping):
                continue
            entries = [doc] if doc.get("status") == "failed" else []
            failed = doc.get("failed_shots")
            entries += [e for e in failed if isinstance(e, Mapping)] if isinstance(failed, list) else []
            for e in entries:
                out.append((str(e.get("slot_id") or e.get("shot_id") or ""),
                            " ".join(str(e.get(k) or "") for k in OUTAGE_FIELDS).lower()))
        return out

    @staticmethod
    def _outage_ids(jd_path: str) -> List[str]:
        """Slot ids of the failed shot receipts below ``jd_path`` whose failure text is an upstream outage (502/503,
        overloaded), not a quota / policy / block. Read-only; unreadable or malformed files are ignored."""
        out: List[str] = []
        for sid, text in LaneRunner._failed_texts(jd_path):
            if sid and sid not in out and any(t in text for t in OUTAGE_TEXT) \
                    and not any(t in text for t in NOT_OUTAGE_TEXT):
                out.append(sid)
        return out

    def _resend_block(self, rc_prod: int, intake: Mapping[str, Any]) -> str:
        """D14: why NO outage resend may follow this wave ('' = none): Muse's own quota-out, a halt (producer exit 4 or an
        intake STOP code) or a run that is already stopping. The receipts' own block markers are read by ``_block_text``."""
        if rc_prod == EXIT_QUOTA_OUT:
            return "QUOTA_OUT"
        if rc_prod == EXIT_HALTED:
            return "HALTED"
        if intake.get("code") in STOP_CODES:
            return f"STOP_{intake.get('code')}"
        return "RUN_STOPPING" if self.stop_event.is_set() else ""

    @staticmethod
    def _block_text(jd_path: str) -> str:
        """The first quota / CAPTCHA / verification marker in a failed receipt below ``jd_path`` ('' when none)."""
        for _sid, text in LaneRunner._failed_texts(jd_path):
            for t in BLOCK_TEXT:
                if t in text:
                    return t
        return ""

    def _outage_gate(self, w: Wave, intake: Mapping[str, Any], jd_path: str, blocked: str = ""
                     ) -> Tuple[Optional[Tuple[int, List[str]]], Dict[str, Any], Optional[Wave]]:
        """Classify a finished video wave. Returns (verdict (n videos produced, outage-failed ids) or None when there is
        nothing to classify, extra wave detail, resend wave for the outage-failed shots or None). The resend uses the
        next take index (the broker refuses a reused take) and the corrections the wave already had."""
        kids = intake.get("children")
        kids = [c for c in kids if isinstance(c, Mapping)] if isinstance(kids, list) else []
        if w.kind != "video" or not kids:
            return None, {}, None
        done = {str(c.get("slot_id")) for c in kids if c.get("state") == "REGISTERED"}
        n_ok = sum(1 for c in kids if c.get("state") == "REGISTERED")
        if self.plan.get("video_unavailable_hold") and any(
                VIDEO_UNAVAILABLE_TEXT in t for _s, t in self._failed_texts(jd_path)):
            self._video_unavailable(w)   # S6: never an outage resend into a region / account block
            return (n_ok, []), {"video_unavailable": True}, None
        outage_all = [i for i in self._outage_ids(jd_path) if i not in done]
        if not outage_all:
            return (n_ok, outage_all), {}, None
        # D14: only a child intake PROVED undelivered (failed / never sent) may be resent. A child that is AMBIGUOUS,
        # still PENDING or has no child row may have been sent: it is held for the reconcile, never resent. The outage
        # verdict (canary bookkeeping) still counts every outage-text failure.
        safe = {str(c.get("slot_id")) for c in kids if c.get("state") in RESEND_SAFE_STATES}
        outage = [i for i in outage_all if i in safe]
        now, detail = self.clock(), {}
        held = [i for i in outage_all if i not in safe]
        if held:
            detail["outage_held"] = held
            self._timing("lane_outage_resend", now, now, "HELD", wave_id=w.wave_id, kind=w.kind, n=len(held),
                         shots=",".join(held))
        if not outage:
            return (n_ok, outage_all), detail, None
        block = blocked or self._block_text(jd_path)
        if block:   # D14: a quota-out / CAPTCHA / verification block is not an outage; never resend into it
            detail["outage_resend_blocked"] = block
            self._timing("lane_outage_resend", now, now, "BLOCKED", wave_id=w.wave_id, kind=w.kind, n=len(outage),
                         shots=",".join(outage), reason=block)
            return (n_ok, outage_all), detail, None
        if w.resend_round >= self.plan["outage_resend_max"]:
            detail["outage_unresolved"] = outage
            self._timing("lane_outage_resend", now, now, "UNRESOLVED", wave_id=w.wave_id, kind=w.kind, n=len(outage),
                         shots=",".join(outage))
            return (n_ok, outage_all), detail, None
        root = w.resend_of or w.wave_id
        suffix = f"_o{w.resend_round + 1}"
        new_id, n = root[:40 - len(suffix)] + suffix, 0
        with self.cond:
            while new_id in self.waves:
                n += 1
                tag = f"-{n}"
                new_id = root[:40 - len(suffix) - len(tag)] + tag + suffix
        new = Wave(new_id, "video", list(outage),
                   self._spec_args_for_resend(w.spec_args, self._free_take_index(w, outage),
                                              self._corrections_of(w.spec_args)),   # an outage keeps the correction
                   list(w.after), w.accounts, None, resend_of=root, resend_round=w.resend_round + 1,
                   backoff_s=self.plan["outage_resend_backoff_s"] * (w.resend_round + 1))
        new.detail.update(resend_of=root, resend_round=new.resend_round)
        detail["outage_resend"] = {"wave_id": new_id, "ids": list(outage)}
        self._timing("lane_outage_resend", now, now, "QUEUED", wave_id=w.wave_id, kind=w.kind, n=len(outage),
                     shots=",".join(outage))
        return (n_ok, outage_all), detail, new

    # ---- broker settlement ---------------------------------------------------------------------------------------
    @staticmethod
    def _unsettled(intake: Mapping[str, Any]) -> List[str]:
        """Why an intake result is not a verified broker settlement ([] = settled, or nothing to settle)."""
        post = intake.get("post")
        if not isinstance(post, Mapping):
            return []
        if post.get("broker_settle_failures"):
            return [str(f)[:120] for f in list(post["broker_settle_failures"])[:5]]
        if post.get("broker_settled") is False:
            return ["broker_settled=false"]
        return []

    @staticmethod
    def _positively_settled(intake: Mapping[str, Any]) -> bool:
        """A retry counts as settled only on positive evidence: post.broker_settled true and no settle failures. An
        ERROR (e.g. SQLite locked) or a missing ``post`` proves nothing."""
        post = intake.get("post")
        return isinstance(post, Mapping) and post.get("broker_settled") is True and not post.get("broker_settle_failures")

    def _settled_intake(self, w: Wave, acct: str, stem: str, argv: List[str], intake: Dict[str, Any],
                        retry_argv: Optional[List[str]] = None) -> Tuple[Dict[str, Any], List[str]]:
        """Retry the idempotent intake of the same job (``retry_argv``, default ``argv``) while the broker settlement is
        not verified. Once a hold is known it is kept until a retry returns a positive settlement. The producer is
        never touched, so nothing is resent."""
        why = self._unsettled(intake)
        for n in range(1, int(self.plan["intake_retries"]) + 1):
            if not why:
                break
            self._sleep(self.plan["backoff_s"])
            _, out = self._step(f"intake_retry{n}", list(retry_argv or argv), stem, w, acct)
            res = _json(out)
            if self._positively_settled(res):
                intake, why = res, []
            elif isinstance(res.get("post"), Mapping):   # a settle attempt that failed again: the newest reasons
                intake, why = res, self._unsettled(res) or why
            else:   # ERROR / unparseable: no evidence either way, the last known hold stands
                why = (why + [f"intake_retry{n}: {res.get('code') or 'no result'}"])[:5]
        return intake, why

    @staticmethod
    def _hold_detail(jd: str, unsettled: Sequence[str]) -> Dict[str, Any]:
        if not unsettled:
            return {}
        return {"reason": "BROKER_UNSETTLED: " + "; ".join(unsettled)[:200], "broker_hold": list(unsettled),
                "reconcile_with": f"lane intake --job {jd} (idempotent; never resend the batch)"}

    def _producer_survives(self, pid: int) -> bool:
        """True when ``pid`` is still alive after a bounded wait (PRODUCER_EXIT_WAIT_S). Fail closed: alive = hold."""
        waited = 0.0
        while _pid_alive(pid):
            if waited >= PRODUCER_EXIT_WAIT_S:
                return True
            self._sleep(PRODUCER_EXIT_POLL_S)
            waited += PRODUCER_EXIT_POLL_S
        return False

    def _runner_error(self, w: Wave, acct: str, exc: Exception) -> str:
        """An exception escaped an attempt. If it happened while a lease was held, the lease must not be orphaned.
        Producer step never began (proven unsent): release the lease. Otherwise keep custody, run intake where
        possible and retire the account with the exact reconcile details."""
        why = f"RUNNER_ERROR {type(exc).__name__}: {exc}"[:300]
        cust = self._custody.pop(acct, None)
        if not cust:
            self._finish(w, "FAILED", reason=why)
            return "done"
        lease_key, jd, jd_path = cust["lease_key"], cust["jd"], cust["jd_path"]
        extra: Dict[str, Any] = {"lease_key": lease_key, **({"job_dir": jd} if jd else {})}
        stem = f"{w.wave_id}-{acct}-{w.attempts}"
        if not cust["token"] and not cust["producer"]:   # acquire outcome unknown: the lease may exist
            self._finish(w, "FAILED", reason=why, custody_held=True, producer_started=False,
                         reconcile_with=f"inspect broker lease {lease_key} (acquire outcome unknown); release if unsent",
                         **extra)
            return f"retire:acquire outcome unknown ({lease_key})"
        if not cust["producer"]:   # proven unsent
            released = False
            try:
                _, rout = self._step("release", self._cmd("film_pipeline.cli", "broker", "release", "--lease-key",
                                                          lease_key, "--token-stdin"), stem, w, acct,
                                     stdin=json.dumps({"lease_token": cust["token"]}) + "\n", scrub=[cust["token"]])
                released = _json(rout).get("code") == "OK"
            except Exception:   # noqa: BLE001 - reporting must survive a second failure
                pass
            if released:
                self._journal_drop(lease_key)
            self._finish(w, "FAILED", reason=why, lease_released=released, producer_started=False, **extra)
            return "done" if released else f"retire:lease {lease_key} not released after a runner error"
        intake_code = None
        ppid = (self._journal.get(lease_key) or {}).get("producer_pid")
        unconfirmed = isinstance(exc, ProducerNotStopped)   # the kill itself says a descendant may still run
        live = isinstance(ppid, int) and not isinstance(ppid, bool) and ppid > 0
        if self.speed_t and (unconfirmed or (live and self._producer_survives(ppid))):
            # same rule as startup recovery (D13): the producer is still sending/collecting, so intake now would settle
            # the job AMBIGUOUS before its result arrives. Custody stays held (journal entry kept), nothing is resent.
            # broker_hold: the autopilot's _detect_held reads it (not custody_held); without it a FAILED row with no QC
            # would be retried as MISSING with a new shot version while the first batch may still deliver (Codex H1)
            if unconfirmed and not self._journal_put(lease_key, tree_unconfirmed=True, kill_unconfirmed=True):
                try:   # Codex r4 H2: the restart must still see the flag
                    self._unconfirmed_marker(lease_key).touch()
                except OSError:
                    pass
                # Codex r2 H1 / r3 H2: a restart must not intake on a dead root pid while a descendant may run; if the
                # flag cannot be persisted nothing may continue to start sends
                self._stop(f"CUSTODY_JOURNAL_UNWRITABLE: cannot persist tree_unconfirmed for {lease_key}; "
                           f"its producer tree is not confirmed stopped")
            hold_jd = jd or Path(jd_path).name   # Codex r2 H2: the hold row always names a job (autopilot keys on it)
            held_entry = dict(self._journal.get(lease_key) or {}, wave_id=w.wave_id, kind=w.kind,
                              ids=list(w.ids), **({"spec_dropped": w.detail["spec_dropped"]}
                                                  if w.detail.get("spec_dropped") else {}))
            with self.cond:
                self._custody_jobs.append(self._custody_job(held_entry, lease_key, hold_jd,
                                                            "producer may still be running"))
            extra = {**extra, "job_dir": hold_jd}
            self._finish(w, "FAILED", reason=why, producer_started=True, custody_held=True, intake_code=None,
                         broker_hold=[f"producer pid {ppid or 'unknown'} may still be running ({lease_key})"],
                         reconcile_with=(f"producer pid {ppid or 'unknown'} may still be running: wait for it to exit "
                                         f"(or stop it), then lane intake --job {hold_jd} (idempotent); never resend "
                                         f"the batch"), **extra)
            return f"retire:custody held, producer may still be running ({lease_key})"
        if jd:   # the job's files hold the truth: let intake classify them
            try:
                _, out = self._step("intake", self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd,
                                                        "--lane-exit-code", str(cust["rc"])), stem, w, acct)
                intake_code = _json(out).get("code")
            except Exception:   # noqa: BLE001
                pass
        self._finish(w, "FAILED", reason=why, producer_started=True, custody_held=True, intake_code=intake_code,
                     reconcile_with=(f"lane intake --job {jd}; if the batch was sent: pool_runner recover-result "
                                     f"{jd_path} then lane intake --job {jd} --reconcile-late-result" if jd else
                                     f"broker lease {lease_key} is held; find its job dir and intake it"), **extra)
        return f"retire:custody held after a runner error ({lease_key})"

    # ---- async submit-then-collect ---------------------------------------------------------------------------------
    @staticmethod
    def _submitted_no_result(jd_path: str) -> bool:
        """True when the producer sent the batch and gave up waiting (lane_result FAILED / SUBMITTED_NO_RESULT)."""
        try:
            doc = json.loads((Path(jd_path) / "lane_result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(doc, dict) and (doc.get("status"), doc.get("reason")) == ("FAILED", "SUBMITTED_NO_RESULT")             and not doc.get("halted") and not doc.get("simulate")

    def _collect(self, w: Wave, acct: str, jd: str, jd_path: str, lease_key: str, stem: str, rc_prod: int,
                 intake: Mapping[str, Any]) -> str:
        """The batch is submitted and the lane held it AMBIGUOUS (lease QUARANTINED_PENDING_RECONCILE). Poll the
        batch's own chat through ``recover-result`` (read-only, no send) until the result zip is fetched, then settle
        it with ``lane intake --reconcile-late-result``. Never resends. Past the deadline (or on a block) the wave is
        reported FAILED with ``uncollected`` and the exact commands to finish it by hand; the account is retired,
        because its lease stays held until that is done."""
        p = self.plan
        with self.cond:
            w.state = "SUBMITTED"
            w.detail.update(job_dir=jd, lease_key=lease_key, producer_rc=rc_prod, submitted_at=_iso(self.clock()))
        self._save_state()
        t_sub = self.clock()
        cmd_hint = f"pool_runner recover-result {jd_path}; lane intake --job {jd} --reconcile-late-result"
        polls = 0
        while True:
            if self.stop_event.is_set():
                self._finish(w, "FAILED", reason=f"UNCOLLECTED stopped: {self.stop_reason}", uncollected=True,
                             collect_with=cmd_hint, collect_polls=polls)
                return f"retire:uncollected batch {jd} (lease held)"
            if polls and self.clock() - t_sub > p["collect_deadline_s"]:
                self._finish(w, "FAILED", reason=f"UNCOLLECTED after {p['collect_deadline_s']:.0f} s", uncollected=True,
                             collect_with=cmd_hint, collect_polls=polls)
                return f"retire:uncollected batch {jd} (lease held)"
            t_w = self.clock()
            self._sleep(self._collect_sleep(polls))
            self._timing("lane_wait", t_w, self.clock(), "COLLECT", account=acct, wave_id=w.wave_id)
            polls += 1
            rc, out = self._step("collect", self._cmd(
                "muse_studio.pool_runner", "recover-result", jd_path, "--wait-s", f"{p['collect_wait_s']:.0f}"),
                stem, w, acct, env={**self.env, **p["producer_env"]})
            rec = _json(out)
            if rc == 3:   # NO_RESULT: nothing was written, the lease stays held; ask again later
                continue
            if rc != 0:
                if rc == EXIT_HALTED:
                    self._stop(f"halt while collecting {w.wave_id}: {rec.get('status')}")
                self._finish(w, "FAILED", reason=f"COLLECT_{rec.get('status') or rc}: {str(rec.get('reason') or '')[:160]}",
                             uncollected=True, collect_with=cmd_hint, collect_polls=polls)
                return f"retire:collect {rec.get('status') or rc} for {jd}"
            rec_argv = self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd, "--reconcile-late-result")
            rc, out = self._step("reconcile", rec_argv, stem, w, acct)
            # the first reconcile registered the job: a settlement retry is a plain (idempotent) intake, because
            # --reconcile-late-result is RECONCILE_NOT_APPLICABLE on a job that is no longer AMBIGUOUS
            retry_argv = self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd)
            rcn, unsettled = self._settled_intake(w, acct, stem, rec_argv, _json(out), retry_argv=retry_argv)
            ok = bool(rcn.get("ok")) and rcn.get("code") == "OK" and not unsettled
            kf_detail: Dict[str, Any] = {}
            kf_wave: Optional[Wave] = None
            if not ok:
                ok, kf_detail, kf_wave = self._kf_gate(w, rcn, bool(rcn.get("ok")) and not unsettled)
            verdict, out_detail, out_wave = self._outage_gate(w, rcn, jd_path,
                                                              self._resend_block(rc_prod, rcn))
            self._custody.pop(acct, None)
            if not unsettled and self._proven_settled(rcn):
                self._journal_drop(lease_key)
            self._finish(w, "DONE" if ok else "FAILED", kf_wave or out_wave, verdict, job_dir=jd, lease_key=lease_key,
                         producer_rc=rc_prod, intake_code=rcn.get("code"), intake_state=rcn.get("state"), collected=True,
                         collect_polls=polls, collect_wall_s=round(self.clock() - t_sub, 1),
                         children=[(c.get("slot_id"), c.get("state")) for c in rcn.get("children") or []],
                         **({} if ok else {"reason": f"RECONCILE_{rcn.get('code') or rc}: "
                                                     f"{str(rcn.get('reason') or '')[:160]}",
                            "collect_with": cmd_hint}) | self._hold_detail(jd, unsettled) | kf_detail | out_detail)
            if not ok:
                return f"retire:reconcile refused for {jd} (lease held)"
            return "done"

    def _collect_sleep(self, polls: int) -> float:
        """Seconds to sleep before collect poll number ``polls + 1``: 1 s before the first, ``collect_early_s`` for the
        next ones, then ``collect_interval_s``. Never longer than ``collect_interval_s``."""
        p = self.plan
        if polls <= 0:
            return 1.0
        early = p["collect_early_s"]
        if polls <= len(early):
            return min(early[polls - 1], p["collect_interval_s"])
        return p["collect_interval_s"]

    def _busy_backoff(self, streak: int) -> float:
        """Seconds to wait after the ``streak``-th consecutive busy refusal (1-based): first, 2x, 4x ... up to backoff_s."""
        p = self.plan
        return min(p["busy_backoff_first_s"] * (2.0 ** max(0, streak - 1)), p["backoff_s"])

    def _on_refusal(self, w: Wave, acct: str, code: str, reason: str) -> str:
        if code in STOP_CODES:
            self._requeue(w)
            self._stop(f"{code}: {reason[:200]}")
            return "done"
        if code in BUDGET_CAP_CODES and w.attempts < self.plan["max_wave_attempts"]:
            with self.cond:   # a sibling wave of this run still holds a reservation: its settle may return capacity
                # R2b: a SUBMITTED sibling (async collect) still holds its reservation too
                sibling = any(o is not w and o.state in ("RUNNING", "SUBMITTED") for o in self.waves.values())
                if sibling:
                    w.cap_wait_acct, w.cap_wait_until = acct, self.clock() + self.plan["backoff_s"]
            if sibling:
                self._requeue(w)
                return f"wait:{self.plan['backoff_s']:.0f}"
        if code in WAVE_FATAL_CODES:
            self._finish(w, "FAILED", reason=f"ACQUIRE_{code}: {reason[:200]}")
            return "done"
        if code == "NO_ACCOUNT_LEASE":
            action, secs = _classify_account_refusal(reason)
            if action == "PARK" and secs > self.plan["max_park_s"]:   # beyond the horizon this run is willing to sit out
                action = "RETIRE"
            if action == "RETIRE":
                self._requeue(w)
                return f"retire:{reason[:200]}"
            if action == "WAVE_SKIP":
                self._requeue(w, exclude=True)
                return "requeue"
            self._requeue(w)
            if action == "REPROBE":   # L63: stale or never-probed quota probe; the worker probes, then retries
                return f"reprobe:{reason[:200]}"
            if action == "WAIT":
                return f"wait:{secs:.0f}"
            if action == "PARK":      # another account may take the wave meanwhile; this one comes back when the park ends
                return f"park:{secs:.0f}"
            return "busy" if action == "BUSY" else f"wait:{self.plan['backoff_s']:.0f}"
        # LEASE_EXISTS / LEASE_HELD and anything unknown: try again (a new attempt is a new lease key)
        if w.attempts >= self.plan["max_wave_attempts"]:
            self._finish(w, "FAILED", reason=f"ACQUIRE_{code} x{w.attempts}: {reason[:200]}")
            return "done"
        self._requeue(w)
        return "requeue" if code in NEW_KEY_CODES else f"wait:{self.plan['backoff_s']:.0f}"

    # ---- quota re-probe (L63) --------------------------------------------------------------------------------------
    def _reprobe(self, acct: str, why: str, wave_id: str = "", strict_login: bool = False) -> str:
        """Refresh the broker's quota probe for ``acct``: headless login/verify (refreshes usage_info), read the weekly
        and bonus remaining %, ``broker probe``. Returns 'ok' | 'retire:<why>' | 'halt' (a login block: stop all)."""
        p = self.plan
        t0 = self.clock()
        stem = f"reprobe-{acct}-{int(t0)}"
        seen: Dict[str, Any] = {}

        def run(stage: str, argv: List[str]) -> Tuple[int, str]:
            rc, out = self.run_cmd(argv, p["cwd"], self.env, None, self.logs / f"{stem}.{stage}.err")
            try:
                (self.logs / f"{stem}.{stage}.out").write_text(out, encoding="utf-8")
            except OSError:
                pass
            return rc, out

        def end(result: str, status: str) -> str:
            self._timing("lane_reprobe", t0, self.clock(), status, account=acct, wave_id=wave_id or None,
                         reason=why[:120], **seen)
            return result

        try:
            rc, _ = run("verify", self._cmd("muse_studio.cli", "accounts-verify", "--account-id", acct))
            seen["verify_rc"] = rc
            if rc == EXIT_HALTED:   # the login met a CAPTCHA / block: nobody touches Muse until the halt is lifted
                self._stop(f"PRODUCTION_HALT: re-probe login of {acct} was blocked")
                return end("halt", "HALTED")
            if rc not in (0, 1):    # 1 = no account READY (a COOLDOWN login): the status below decides
                return end(f"retire:re-probe login of {acct} failed (exit {rc})", "FAILED")
            rc, out = run("accounts", self._cmd("muse_studio.lane", "accounts", "--json"))
            try:
                rows = json.loads(out) if rc == 0 else []
            except ValueError:
                rows = []
            row = next((r for r in rows if isinstance(r, dict) and r.get("account_id") == acct), None) \
                if isinstance(rows, list) else None
            if row is None:
                return end(f"retire:re-probe could not read {acct} (lane accounts exit {rc})", "FAILED")
            weekly, bonus, status = row.get("weekly_remaining_pct"), row.get("bonus_remaining_pct"), row.get("status")
            seen.update(weekly_remaining_pct=weekly, bonus_remaining_pct=bonus, account_status=status)
            if strict_login and seen.get("verify_rc") != 0 and status not in ("READY", "COOLDOWN"):
                # WP SO4: a failed login leaves the OLD usage_info behind; never report such an account ok
                return end(f"retire:re-probe login of {acct} did not reach READY (status {status})", "FAILED")
            if not isinstance(weekly, (int, float)) or isinstance(weekly, bool):
                return end(f"retire:re-probe of {acct} read no weekly quota (status {status})", "FAILED")
            argv = self._cmd("film_pipeline.cli", "broker", "probe", "--account", acct,
                             "--weekly-remaining-pct", f"{float(weekly):g}")
            if isinstance(bonus, (int, float)) and not isinstance(bonus, bool):
                argv += ["--bonus-remaining-pct", f"{float(bonus):g}"]
            rc, out = run("probe", argv)   # recorded even when quota-out, so the broker refuses it for every runner
            if rc != 0 or _json(out).get("code") != "OK":
                return end(f"retire:broker probe of {acct} failed (exit {rc})", "FAILED")
            has_bonus = isinstance(bonus, (int, float)) and not isinstance(bonus, bool) and bonus > 0
            if status == "COOLDOWN" or (weekly <= 0 and not has_bonus):
                return end(f"retire:{acct} is out of quota on re-probe (status {status}, weekly {weekly}%, "
                           f"bonus {bonus}%)", "QUOTA_OUT")
            self.accounts[acct].probed_at = self.clock()
            return end("ok", "OK")
        except Exception as exc:   # a runner bug must not strand the wave: retire the account, keep the others going
            return end(f"retire:re-probe of {acct} crashed: {type(exc).__name__}: {str(exc)[:120]}", "ERROR")

    def _after_reprobe(self, w: Wave, acct: str, res: str) -> bool:
        """Settle a failed re-probe (the wave goes back to the queue); True when the worker must exit."""
        if res == "ok":
            return False
        self._requeue(w)
        if res.startswith("retire:"):
            self._retire(acct, res[len("retire:"):])
        return True

    def reprobe_many(self, accts: Sequence[str], why: str) -> Dict[str, str]:
        """WP SO4c: re-probe several accounts at once (during preprod, before any wave needs them). Parallel only with
        the plan flag ``send_pacing_v1.reprobe_parallel``; otherwise one at a time, same results. A ``halt`` result
        stops the run and skips accounts not yet started; a ``retire:`` result retires the account (it stays
        excluded); ``ok`` changes nothing. Returns {account: result}."""
        par = (self.plan.get("world_rules") or {}).get("send_pacing_v1", {}).get("reprobe_parallel") is True

        def halted() -> bool:   # a machine-wide halt raised by anyone: no login may start while it stands
            try:
                from film_pipeline.production.halt import stop_signals
                code, reason = stop_signals()
            except Exception:
                return False
            if code:
                self._stop(f"{code}: {reason}"[:300])
            return bool(code)

        res = reprobe_accounts_parallel(lambda a: self._reprobe(a, why, strict_login=True), accts,
                                        stop_event=self.stop_event,
                                        max_workers=_reprobe_max_workers(self.env, len(accts), par),
                                        halt_check=halted)
        for a, r in res.items():
            if r.startswith("retire:"):
                self._retire(a, r[len("retire:"):])
            elif r == "halt":   # accounts-verify halts from its own process, with no broker lane: quarantine it here
                try:   # best effort: the machine-wide halt is already set by the verify process
                    self.run_cmd(self._cmd("film_pipeline.cli", "broker", "halt", "--provider", "muse", "--account", a,
                                           "--reason", "re-probe login met a challenge"),
                                 self.plan["cwd"], self.env, None, self.logs / f"reprobe-halt-{a}.err")
                except Exception:
                    pass
        return res

    # ---- workers -------------------------------------------------------------------------------------------------
    def _worker(self, acct: str) -> None:
        a = self.accounts[acct]
        while True:
            t_idle = self.clock()
            w = self._next(acct)
            a.idle_s += self.clock() - t_idle
            if w is None:
                return
            if isinstance(w, tuple):   # ("FEED", wave_id) / ("PULL", idle accounts): only with a feed
                if w[0] == "PULL":
                    self._run_pull(w[1])
                else:
                    self._run_feed(w[1])
                continue
            after = self.plan["reprobe_after_s"]
            if after and a.probed_at and self.clock() - a.probed_at >= after:   # before the broker's age limit
                if self._after_reprobe(w, acct, self._reprobe(acct, f"idle {self.clock() - a.probed_at:.0f} s since "
                                                                    f"the last probe", w.wave_id)):
                    return
            t0 = self.clock()
            try:
                outcome = self._attempt(w, acct)
            except Exception as exc:  # a runner bug must not leave a wave RUNNING forever, nor a lease orphaned
                outcome = self._runner_error(w, acct, exc)
            self._custody.pop(acct, None)
            a.busy_s += self.clock() - t0
            if outcome == "stopped":   # the run is stopping (e.g. LOW_DISK); the wave is already back in the queue
                return
            if outcome != "busy":
                a.busy_streak = 0
            if outcome == "done":
                a.waves.append(w.wave_id)
                a.reprobes = 0
                continue
            if outcome.startswith("reprobe:"):
                a.reprobes += 1
                if a.reprobes > self.plan["max_reprobes"]:
                    self._retire(acct, f"still refused as stale after {a.reprobes - 1} re-probes: "
                                       f"{outcome[len('reprobe:'):][:120]}")
                    return
                res = self._reprobe(acct, outcome[len("reprobe:"):], w.wave_id)
                if res != "ok":   # the wave is already back in the queue (see _on_refusal)
                    if res.startswith("retire:"):
                        self._retire(acct, res[len("retire:"):])
                    return
                continue
            if outcome.startswith("retire:"):
                self._retire(acct, outcome[len("retire:"):])
                return
            if outcome == "requeue":
                continue
            if not outcome.startswith("park:"):   # a quota park is one long wait in max_wait_s chunks, not N failed waits
                a.waits += 1
                if a.waits > self.plan["max_account_waits"]:
                    self._retire(acct, f"waited {a.waits - 1} times without a lease")
                    return
            if outcome == "busy":
                a.busy_streak += 1
                secs = self._busy_backoff(a.busy_streak)
            else:
                secs = float(outcome.split(":", 1)[1])
            secs = max(1.0, min(secs + 1.0, self.plan["max_wait_s"]))
            t_w = self.clock()
            self._sleep(secs)
            self._timing("lane_wait", t_w, self.clock(), outcome.split(":", 1)[0].upper(), account=acct,
                         wave_id=w.wave_id)

    def run(self) -> Dict[str, Any]:
        self.logs.mkdir(parents=True, exist_ok=True)
        self.t_start = self.clock()
        self._resume()
        self._resuming = False
        if self.plan.get("producer_timeout_s", 0) > 0 and not self._runner_takes_timeout:   # Codex H2: say so, once
            self._timing("lane_producer_timeout_unenforced", self.clock(), self.clock(), "WARN")
        self._save_state()
        qc_thread = None
        qc_threads: List[threading.Thread] = []
        if self.plan["qc_async"] or self._qc_queue:   # Codex pre-1 M4: also when a QC_PENDING wave was restored
            if self.qc_parallel:   # SPEED WP S2: N workers, never two on one job dir
                qc_threads = [threading.Thread(target=self._qc_worker, name=f"lane-qc-{n}", daemon=True)
                              for n in range(1, int(self.plan.get("qc_workers", QC_WORKERS_DEFAULT)) + 1)]
            else:
                qc_threads = [threading.Thread(target=self._qc_worker, name="lane-qc", daemon=True)]
            qc_thread = qc_threads[0]
            for t in qc_threads:
                t.start()
        threads = [threading.Thread(target=self._worker, args=(a,), name=f"lane-{a}", daemon=True)
                   for a in self.accounts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if qc_thread is not None:   # it drains its queue (sends nothing), then exits
            with self.cond:
                self._qc_closing = True
                self.cond.notify_all()
            for t in qc_threads:
                t.join()
        for w in [x for x in list(self.waves.values()) if x.state == "QC_PENDING"]:   # only a bug leaves one
            self._qc_finish_wave(w, None)
        self._drain_qc()
        if self.plan.get("qc_scope") == "wave":
            self._qc_full_audit()
        with self.cond:
            self._sweep()
            for w in self.waves.values():   # nothing may stay PENDING once every worker has exited
                if w.state == "PENDING":
                    w.state, w.detail["reason"] = "NOT_RUN", "every account exited"
        self._timing("lane_run", self.t_start, self.clock(), self.stop_reason and "STOPPED" or "OK",
                     n=len(self.waves))
        self._save_state()
        return self.summary()


def run_plan(plan_path: Path, *, runner: Runner = default_runner,
             feed: Optional[Callable[[Wave, str, Dict[str, Any]], Tuple[List[Wave], str]]] = None,
             pull: Optional[Callable[[List[str]], Tuple[List[Wave], str]]] = None
             ) -> Tuple[Dict[str, Any], int]:
    """Exit 0 all DONE, 1 some wave not DONE or a Muse step still owed (code QC_DEFERRED / MUSE_STEP_FAILED, the jobs are
    listed under ``qc_deferred`` / ``qc_drain_issues``), 2 bad plan, 4 stopped by a halt."""
    try:
        from studio_face.cpu_governor import apply_worker_governor

        apply_worker_governor()
    except Exception:
        pass
    try:
        raw = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        plan = load_plan(raw)
    except (OSError, ValueError) as exc:   # PlanError is a ValueError
        return {"ok": False, "code": "USAGE", "reason": f"{type(exc).__name__}: {exc}"[:300]}, 2
    out = (LaneRunner(plan, runner=runner) if feed is None else
           LaneRunner(plan, runner=runner, feed=feed, **({"pull": pull} if pull is not None else {}))).run()
    halted = bool(out["stop_reason"]) and "halt" in out["stop_reason"].lower()
    all_done = out["counts"]["DONE"] == len(out["waves"])   # resend waves are added while running
    low = out["stop_reason"].startswith("LOW_DISK")
    code = "OK" if all_done else ("LOW_DISK" if low else ("HALTED" if halted else "INCOMPLETE"))
    owed = out.get("qc_deferred") or out.get("qc_drain_issues")
    if all_done and owed:   # every wave is DONE but a qc-audit / UI step is still owed: never a plain OK
        code = "QC_DEFERRED" if out.get("qc_deferred") else "MUSE_STEP_FAILED"
    if "qc_full" in out and (out["qc_full"] or {}).get("status") not in ("OK", SKIPPED_PLAN):   # WP-S1: the end-of-run full audit is owed
        owed = True
        if all_done and code == "OK":
            code = "QC_DEFERRED"
    # review r1 M3 (speed-t only: the reason exists only there): the start-up could not save its custody state, so the
    # run stopped; a wave credited DONE before that stop never makes the run OK
    if out["stop_reason"].startswith("CUSTODY_STATE_UNWRITABLE"):
        owed = True
        if code == "OK":
            code = "INCOMPLETE"
    if out.get("state_write_error"):   # runner_state.json could not be written (disk full, permission): loud, never OK
        owed = True
        code = "STATE_UNWRITABLE"
    ok = all_done and not owed
    return {"ok": ok, "code": code, **out}, (0 if ok else (4 if halted else 1))
