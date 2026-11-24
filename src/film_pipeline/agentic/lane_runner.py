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

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

# (argv, cwd, env, stdin_text, err_path) -> (exit code, stdout text)
Runner = Callable[[Sequence[str], Optional[str], Mapping[str, str], Optional[str], Optional[Path]], Tuple[int, str]]

SUBCOMMAND = {"video": "videos", "stills": "keyframes"}
STEP_OPEN = ("PENDING", "RUNNING", "FAILED")   # mirrors lane_intake.STEP_OPEN: qc_state / ui_state that still owe a step
KF_OPEN_JOB_STATES = ("AMBIGUOUS", "ADMITTED", "QUEUED")   # the job states lane_intake counts as attention
STOP_CODES = frozenset({"PRODUCTION_HALT", "HALT_PENDING", "STALE_EPOCH", "PROVIDER_DAILY_EXCEEDED"})
WAVE_FATAL_CODES = frozenset({"BATCH_INVALID", "NO_PRICE", "SHOT_VERSION_UNRESOLVED", "TAKE_REUSED", "CHILD_FENCED",
                              "USAGE"})
NEW_KEY_CODES = frozenset({"LEASE_EXISTS", "LEASE_HELD"})
EXIT_HALTED = 4   # muse_studio.core.lane_producer.EXIT_HALTED
EXIT_QUOTA_OUT = 8   # muse_studio.core.lane_producer.EXIT_QUOTA_OUT: Muse reported quota-out; intake parks the account
TERMINAL = ("DONE", "FAILED", "SKIPPED", "NOT_RUN")
# Muse video outage (HTTP 502/503, overloaded) in a failed receipt's reason/error text; quota/limit/policy text is not one
OUTAGE_TEXT = ("upstream unavailable", "upstream_unavailable", "overloaded", "http 502", "http 503", "502/503",
               "upstream_failure", "generation did not complete")
NOT_OUTAGE_TEXT = ("429", "quota", "limit", "captcha", "blocked", "policy")
OUTAGE_FIELDS = ("reason", "error", "error_kind", "upstream_kind", "upstream_status")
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
    resend_round: int = 0    # 0 for a planned wave, n for the nth automatic keyframe resend


@dataclass
class Account:
    account_id: str
    retired: str = ""
    waits: int = 0
    busy_s: float = 0.0
    idle_s: float = 0.0
    waves: List[str] = field(default_factory=list)
    probed_at: float = 0.0   # runner clock of the last re-probe this runner did (0 = unknown: the broker decides)
    reprobes: int = 0        # consecutive refusal-driven re-probes without an admitted wave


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
    kf_resend_max = raw.get("kf_resend_max", 1)
    if isinstance(kf_resend_max, bool) or not isinstance(kf_resend_max, int) or kf_resend_max < 0:
        raise PlanError("kf_resend_max is an integer >= 0")
    outage_resend_max = raw.get("outage_resend_max", 3)
    if isinstance(outage_resend_max, bool) or not isinstance(outage_resend_max, int) or outage_resend_max < 0:
        raise PlanError("outage_resend_max is an integer >= 0")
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
    return {
        "film_root": str(raw["film_root"]), "muse_film": str(raw["muse_film"]), "muse_tag": str(raw["muse_tag"]),
        "python": str(raw["python"]), "cwd": str(raw["cwd"]) if raw.get("cwd") else None,
        "logs_dir": str(raw["logs_dir"]), "accounts": accounts, "waves": waves,
        "env": {str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        "producer_env": {str(k): str(v) for k, v in (raw.get("producer_env") or {}).items()},
        "epoch": int(raw.get("epoch", 1)), "holder": str(raw.get("holder") or "agent:lane-runner"),
        "lease_prefix": str(raw.get("lease_prefix") or "L-run"), "dep_policy": policy,
        "backoff_s": float(raw.get("backoff_s", 60)), "max_wait_s": float(raw.get("max_wait_s", 600)),
        "max_account_waits": int(raw.get("max_account_waits", 60)),
        "max_park_s": float(raw.get("max_park_s", 86400)),   # longest broker quota park a lane sits out (else retire)
        "max_wave_attempts": int(raw.get("max_wave_attempts", 6)),
        "intake_retries": max(0, int(raw.get("intake_retries", 2))),
        "async_collect": bool(raw.get("async_collect", False)),
        "submit_wait_s": float(raw.get("submit_wait_s", 90)),
        "collect_interval_s": float(raw.get("collect_interval_s", 180)),
        "collect_deadline_s": float(raw.get("collect_deadline_s", 3600)),
        "collect_wait_s": float(raw.get("collect_wait_s", 45)),
        "kf_resend_max": kf_resend_max,
        # Muse video outage: one 1-shot canary wave at a time while it lasts, resend the outage-failed shots
        "outage_canary": bool(raw.get("outage_canary", True)), "outage_resend_max": outage_resend_max,
        "canary_max_fail": canary_max_fail,
        # L63: re-probe an idle account before the broker's probe_max_age_s (6 h) runs out; 0 = only on a refusal
        "reprobe_after_s": max(0.0, float(raw.get("reprobe_after_s", 18000))),
        "max_reprobes": max(1, int(raw.get("max_reprobes", 3))),
    }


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


def default_runner(argv: Sequence[str], cwd: Optional[str], env: Mapping[str, str], stdin_text: Optional[str],
                   err_path: Optional[Path]) -> Tuple[int, str]:
    err = open(err_path, "wb") if err_path else subprocess.DEVNULL
    try:
        p = subprocess.run(list(argv), cwd=cwd, env=dict(env), input=(stdin_text or "").encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=err)
    finally:
        if err_path:
            err.close()
    return p.returncode, p.stdout.decode("utf-8", errors="replace")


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


class LaneRunner:
    def __init__(self, plan: Dict[str, Any], *, runner: Runner = default_runner,
                 sleep: Optional[Callable[[float], None]] = None, clock: Callable[[], float] = time.time,
                 base_env: Optional[Mapping[str, str]] = None) -> None:
        self.plan = plan
        self.run_cmd = runner
        self.clock = clock
        self.stop_event = threading.Event()
        self._sleep = sleep or self._idle_sleep
        self.waves: Dict[str, Wave] = {w.wave_id: w for w in plan["waves"]}
        # per-account custody of the attempt in flight: lease key, token (until the producer starts), job dir, whether
        # the producer step began. Read only by _runner_error, when an exception leaves a lease behind.
        self._custody: Dict[str, Dict[str, Any]] = {}
        self.order = [w.wave_id for w in plan["waves"]]
        self.accounts: Dict[str, Account] = {a: Account(a) for a in plan["accounts"]}
        self.cond = threading.Condition()
        self._timing_lock = threading.Lock()
        self.stop_reason = ""
        self.logs = Path(plan["logs_dir"])
        self.env = {**(dict(base_env) if base_env is not None else dict(os.environ)), **plan["env"]}
        self.t_start = 0.0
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

    def _save_state(self) -> None:
        try:
            doc = self.summary()
            tmp = self.logs / "runner_state.json.tmp"
            tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.logs / "runner_state.json")
        except OSError:
            pass

    def summary(self) -> Dict[str, Any]:
        wall = (self.clock() - self.t_start) if self.t_start else 0.0
        return {
            "stop_reason": self.stop_reason,
            "wall_s": round(wall, 1),
            "waves": {wid: {"state": w.state, "account": w.account, "attempts": w.attempts, **w.detail}
                      for wid, w in ((i, self.waves[i]) for i in self.order)},
            "accounts": {a.account_id: {"retired": a.retired, "waves": a.waves, "busy_s": round(a.busy_s, 1),
                                        "idle_s": round(a.idle_s, 1)} for a in self.accounts.values()},
            "counts": {s: sum(1 for w in self.waves.values() if w.state == s)
                       for s in ("DONE", "FAILED", "SKIPPED", "NOT_RUN", "PENDING", "RUNNING", "SUBMITTED")},
            "outage": {"active": self.outage, "canary_inflight": self.canary_inflight,
                       "canary_fails": self.canary_fails},
        }

    # ---- scheduling (call with self.cond held) -------------------------------------------------------------------
    def _live_for(self, w: Wave) -> List[str]:
        allowed = w.accounts or list(self.accounts)
        return [a for a in allowed if not self.accounts[a].retired and a not in w.excluded]

    def _sweep(self) -> None:
        """Settle PENDING waves that can never run: a dependency that will not be DONE, or no live account."""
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
        want = ("DONE",) if self.plan["dep_policy"] == "done" else ("DONE", "FAILED")
        return all(self.waves[d].state in want for d in w.after)

    def _idle_sleep(self, secs: float) -> None:
        """Sleep ``secs`` s; end early on a stop or once no wave is left to run (so a lane waiting out a long quota park
        does not hold the run open after the other lanes finished everything)."""
        end = time.monotonic() + secs
        with self.cond:
            while not self.stop_event.is_set() and not self._none_left():
                left = end - time.monotonic()
                if left <= 0:
                    return
                self.cond.wait(timeout=min(left, 5.0))

    def _none_left(self) -> bool:
        return not any(w.state in ("PENDING", "RUNNING") for w in self.waves.values())

    def _next(self, acct: str) -> Optional[Wave]:
        """Block until a wave is ready for ``acct``; None when this account has nothing left to do."""
        with self.cond:
            while True:
                self._sweep()
                if self.stop_event.is_set() or self.accounts[acct].retired:
                    self.cond.notify_all()
                    return None
                gate = self.plan["outage_canary"] and self.outage
                for wid in self.order:
                    w = self.waves[wid]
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
                # anything that might still become ready for this account?
                if not any(w.state in ("PENDING", "RUNNING") and acct in (w.accounts or list(self.accounts))
                           and acct not in w.excluded for w in self.waves.values()):
                    self.cond.notify_all()
                    return None
                self.cond.wait(timeout=5.0)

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
                 resend_of=w.resend_of, resend_round=w.resend_round)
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

    def _retire(self, acct: str, why: str) -> None:
        with self.cond:
            self.accounts[acct].retired = why[:200]
            self._sweep()
            self.cond.notify_all()

    # ---- one wave on one account ---------------------------------------------------------------------------------
    def _cmd(self, *module_args: str) -> List[str]:
        return [self.plan["python"], "-m", *module_args]

    def _step(self, stage: str, argv: List[str], stem: str, w: Wave, acct: str, *, stdin: Optional[str] = None,
              env: Optional[Mapping[str, str]] = None, scrub: Sequence[str] = ()) -> Tuple[int, str]:
        t0 = self.clock()
        rc, out = self.run_cmd(argv, self.plan["cwd"], env or self.env, stdin, self.logs / f"{stem}.{stage}.err")
        for s in scrub:
            if s:
                out = out.replace(s, "<redacted>")
        try:
            (self.logs / f"{stem}.{stage}.out").write_text(out, encoding="utf-8")
        except OSError:
            pass
        self._timing(f"lane_{stage}", t0, self.clock(), "OK" if rc == 0 else f"EXIT_{rc}", wave_id=w.wave_id,
                     account=acct, kind=w.kind, n=len(w.ids), exit_code=rc)
        return rc, out

    def _attempt(self, w: Wave, acct: str) -> str:
        """Run one attempt. Returns 'done' | 'requeue' | 'requeue_exclude' | 'wait:<s>' | 'busy' | 'retire:<why>'."""
        p = self.plan
        w.attempts += 1
        stem = f"{w.wave_id}-{acct}-{w.attempts}"
        lease_key = f"{p['lease_prefix']}-{w.wave_id}-{w.kind}-{acct}-{w.attempts}"
        if w.pre:
            rc, _ = self._step("pre", list(w.pre), stem, w, acct)
            if rc != 0:
                self._finish(w, "FAILED", reason=f"PRE_FAILED rc={rc}")
                return "done"
        spec_path = self.logs / f"{stem}.spec.json"
        rc, out = self._step("spec", self._cmd(
            "muse_studio.cli", "lane-design", p["muse_film"], "spec", "--kind", w.kind, "--ids", ",".join(w.ids),
            "--film-root", p["film_root"], "--wave-id", w.wave_id, "--account-id", acct, "--lease-key", lease_key,
            "--epoch", str(p["epoch"]), "--muse-tag", p["muse_tag"], *w.spec_args, "--out", str(spec_path)),
            stem, w, acct)
        spec_out = _json(out)
        children = spec_out.get("broker_children") or []
        if rc != 0 or not spec_out.get("ok") or not children:
            self._finish(w, "FAILED", reason=f"SPEC_FAILED {spec_out.get('code') or rc}: "
                                             f"{str(spec_out.get('reason') or '')[:200]}")
            return "done"
        kid_args: List[str] = []
        for c in children:
            kid_args += ["--child", str(c)]
        # from here an exception may leave a lease behind (acquire may even have succeeded without us seeing the token)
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
        if code != "OK" or not token:
            self._custody.pop(acct, None)   # refused: no lease exists
            return self._on_refusal(w, acct, code or f"EXIT_{rc}", str(acq.get("reason") or ""))
        cust["token"] = token
        tok_line = json.dumps({"lease_token": token}) + "\n"
        rc, out = self._step("prepare", self._cmd("film_pipeline.cli", "lane", "prepare", "--spec", str(spec_path)),
                             stem, w, acct, scrub=[token])
        prep = _json(out)
        if rc != 0 or not prep.get("ok") or not prep.get("job_dir_path"):
            rrc, rout = self._step("release", self._cmd("film_pipeline.cli", "broker", "release", "--lease-key",
                                                        lease_key, "--token-stdin"), stem, w, acct, stdin=tok_line,
                                   scrub=[token])
            self._finish(w, "FAILED", reason=f"PREPARE_FAILED {prep.get('code') or rc}: "
                                             f"{str(prep.get('reason') or '')[:200]}",
                         lease_released=(_json(rout).get("code") == "OK"), lease_key=lease_key)
            return "done"
        jd, jd_path = str(prep.get("job_dir") or ""), str(prep["job_dir_path"])
        cust.update(jd=jd, jd_path=jd_path)
        br = str(prep.get("batch_request") or (Path(jd_path) / "batch_request.json"))
        penv = {**self.env, **p["producer_env"], "STUDIO_LANE_MODE": "1"}
        if p["async_collect"]:   # submit only: the producer gives up waiting early, the result is collected later
            penv["MUSE_VIDEO_TIMEOUT_S"] = penv["MUSE_KF_TIMEOUT_S"] = str(max(1, int(p["submit_wait_s"])))
        cust["producer"] = True   # from here the batch may have been sent: custody stays until intake decides
        rc_prod, _ = self._step("producer", self._cmd(
            "muse_studio.pool_runner", SUBCOMMAND[w.kind], jd_path, "--batch-request", br, "--film-project",
            p["muse_film"], "--account", acct), stem, w, acct, stdin=tok_line, env=penv, scrub=[token])
        token = tok_line = cust["token"] = ""  # noqa: F841 - drop the secret as soon as the producer is done
        cust["rc"] = rc_prod
        intake_argv = self._cmd("film_pipeline.cli", "lane", "intake", "--job", jd, "--lane-exit-code", str(rc_prod))
        rc, out = self._step("intake", intake_argv, stem, w, acct)
        intake = _json(out)
        if p["async_collect"] and rc_prod not in (0, EXIT_HALTED) and self._submitted_no_result(jd_path):
            return self._collect(w, acct, jd, jd_path, lease_key, stem, rc_prod, intake)
        intake, unsettled = self._settled_intake(w, acct, stem, intake_argv, intake)
        ok = rc_prod == 0 and intake.get("code") == "OK" and not unsettled
        kf_detail: Dict[str, Any] = {}
        kf_wave: Optional[Wave] = None
        if not ok:
            ok, kf_detail, kf_wave = self._kf_gate(w, intake, rc_prod == 0 and not unsettled)
        verdict, out_detail, out_wave = self._outage_gate(w, intake, jd_path)
        self._custody.pop(acct, None)
        self._finish(w, "DONE" if ok else "FAILED", kf_wave or out_wave, verdict, job_dir=jd, lease_key=lease_key,
                     producer_rc=rc_prod, intake_code=intake.get("code"), intake_state=intake.get("state"),
                     children=[(c.get("slot_id"), c.get("state")) for c in intake.get("children") or []],
                     **self._hold_detail(jd, unsettled), **kf_detail, **out_detail)
        if rc_prod == EXIT_HALTED or intake.get("code") in STOP_CODES:
            self._stop(f"halted after {w.wave_id} on {acct}")
        if unsettled:   # the lease is not settled at the broker: this account must not take another batch
            return f"retire:broker settlement of {jd} not verified ({lease_key})"
        if rc_prod == EXIT_QUOTA_OUT:   # Muse's own quota-out: intake parked the account for a backoff
            return f"retire:Muse reported quota-out on {acct} (parked with a backoff by intake, retried after it)"
        return "done"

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
    def _outage_ids(jd_path: str) -> List[str]:
        """Slot ids of the failed shot receipts below ``jd_path`` whose failure text is an upstream outage (502/503,
        overloaded), not a quota / policy / block. Read-only; unreadable or malformed files are ignored."""
        out: List[str] = []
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
                text = " ".join(str(e.get(k) or "") for k in OUTAGE_FIELDS).lower()
                sid = str(e.get("slot_id") or e.get("shot_id") or "")
                if sid and sid not in out and any(t in text for t in OUTAGE_TEXT) \
                        and not any(t in text for t in NOT_OUTAGE_TEXT):
                    out.append(sid)
        return out

    def _outage_gate(self, w: Wave, intake: Mapping[str, Any], jd_path: str
                     ) -> Tuple[Optional[Tuple[int, List[str]]], Dict[str, Any], Optional[Wave]]:
        """Classify a finished video wave. Returns (verdict (n videos produced, outage-failed ids) or None when there is
        nothing to classify, extra wave detail, resend wave for the outage-failed shots or None). The resend uses the
        next take index (the broker refuses a reused take) and no corrections."""
        kids = intake.get("children")
        kids = [c for c in kids if isinstance(c, Mapping)] if isinstance(kids, list) else []
        if w.kind != "video" or not kids:
            return None, {}, None
        done = {str(c.get("slot_id")) for c in kids if c.get("state") == "REGISTERED"}
        n_ok = sum(1 for c in kids if c.get("state") == "REGISTERED")
        outage = [i for i in self._outage_ids(jd_path) if i not in done]
        if not outage:
            return (n_ok, outage), {}, None
        now, detail = self.clock(), {}
        if w.resend_round >= self.plan["outage_resend_max"]:
            detail["outage_unresolved"] = outage
            self._timing("lane_outage_resend", now, now, "UNRESOLVED", wave_id=w.wave_id, kind=w.kind, n=len(outage),
                         shots=",".join(outage))
            return (n_ok, outage), detail, None
        root = w.resend_of or w.wave_id
        suffix = f"_o{w.resend_round + 1}"
        new_id, n = root[:40 - len(suffix)] + suffix, 0
        with self.cond:
            while new_id in self.waves:
                n += 1
                tag = f"-{n}"
                new_id = root[:40 - len(suffix) - len(tag)] + tag + suffix
        new = Wave(new_id, "video", list(outage),
                   self._spec_args_for_resend(w.spec_args, self._take_index_of(w.spec_args) + 1),
                   list(w.after), w.accounts, None, resend_of=root, resend_round=w.resend_round + 1)
        new.detail.update(resend_of=root, resend_round=new.resend_round)
        detail["outage_resend"] = {"wave_id": new_id, "ids": list(outage)}
        self._timing("lane_outage_resend", now, now, "QUEUED", wave_id=w.wave_id, kind=w.kind, n=len(outage),
                     shots=",".join(outage))
        return (n_ok, outage), detail, new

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
            self._finish(w, "FAILED", reason=why, lease_released=released, producer_started=False, **extra)
            return "done" if released else f"retire:lease {lease_key} not released after a runner error"
        intake_code = None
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
            self._sleep(p["collect_interval_s"] if polls else 1.0)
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
            verdict, out_detail, out_wave = self._outage_gate(w, rcn, jd_path)
            self._custody.pop(acct, None)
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

    def _on_refusal(self, w: Wave, acct: str, code: str, reason: str) -> str:
        if code in STOP_CODES:
            self._requeue(w)
            self._stop(f"{code}: {reason[:200]}")
            return "done"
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
    def _reprobe(self, acct: str, why: str, wave_id: str = "") -> str:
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

    # ---- workers -------------------------------------------------------------------------------------------------
    def _worker(self, acct: str) -> None:
        a = self.accounts[acct]
        while True:
            t_idle = self.clock()
            w = self._next(acct)
            a.idle_s += self.clock() - t_idle
            if w is None:
                return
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
            secs = self.plan["backoff_s"] if outcome == "busy" else float(outcome.split(":", 1)[1])
            secs = max(1.0, min(secs + 1.0, self.plan["max_wait_s"]))
            t_w = self.clock()
            self._sleep(secs)
            self._timing("lane_wait", t_w, self.clock(), outcome.split(":", 1)[0].upper(), account=acct,
                         wave_id=w.wave_id)

    def run(self) -> Dict[str, Any]:
        self.logs.mkdir(parents=True, exist_ok=True)
        self.t_start = self.clock()
        threads = [threading.Thread(target=self._worker, args=(a,), name=f"lane-{a}", daemon=True)
                   for a in self.accounts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with self.cond:
            self._sweep()
            for w in self.waves.values():   # nothing may stay PENDING once every worker has exited
                if w.state == "PENDING":
                    w.state, w.detail["reason"] = "NOT_RUN", "every account exited"
        self._timing("lane_run", self.t_start, self.clock(), self.stop_reason and "STOPPED" or "OK",
                     n=len(self.waves))
        self._save_state()
        return self.summary()


def run_plan(plan_path: Path, *, runner: Runner = default_runner) -> Tuple[Dict[str, Any], int]:
    """Exit 0 all DONE, 1 some wave not DONE, 2 bad plan, 4 stopped by a halt."""
    try:
        raw = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        plan = load_plan(raw)
    except (OSError, ValueError) as exc:   # PlanError is a ValueError
        return {"ok": False, "code": "USAGE", "reason": f"{type(exc).__name__}: {exc}"[:300]}, 2
    out = LaneRunner(plan, runner=runner).run()
    halted = bool(out["stop_reason"]) and "halt" in out["stop_reason"].lower()
    all_done = out["counts"]["DONE"] == len(out["waves"])   # resend waves are added while running
    return {"ok": all_done, "code": "OK" if all_done else ("HALTED" if halted else "INCOMPLETE"), **out}, (
        0 if all_done else (4 if halted else 1))
