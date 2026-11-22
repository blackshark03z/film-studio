"""Muse -> AFP broker bridge (Round B, step A1).

This is the ONLY `muse_studio` module that may name the AFP package, even as a string (`tests/test_m3_import_boundary.py`
asserts it). Every call is a subprocess of the same runtime:

    [sys.executable, "-B", "-m", "film_pipeline.cli", <family>, <verb>, ...]

* No shell. The environment is inherited unchanged. On Windows the child gets `CREATE_NO_WINDOW`.
* The lease token goes to the child on stdin only, as one JSON line `{"lease_token": "..."}` (`--token-stdin`). It is
  never in argv, never in the environment we build, never logged, and never in an exception message or in a result
  (any text coming back from the child is scrubbed of it).
* One `_run()` helper serves every verb. On timeout it kills the WHOLE process tree (the venv python on Windows is a
  launcher that spawns the real interpreter) and the answer is UNCERTAIN.
* Parsing is strict: exactly one JSON object, a code from the known set, and an exit code that matches the object.
  Anything else is UNCERTAIN, which the caller must treat as AMBIGUOUS (possibly sent), never as NOT_SENT.
* Muse never calls this module while holding ANY Muse lock (halt-file, accounts, lane_leases, SessionLock): the broker
  takes the halt-file lock itself inside its transaction. The one exception is the lane producer's PRIVATE per-batch
  lock (`<film>/jobs/.<batch_id>.lock`): it is not a Muse registry lock, nothing else waits on it, and holding it keeps
  two runs of one batch from recording twice (see `test_a_record_holds_only_the_batch_lock`). Locks have no shared registry, so tests (and a debug build)
  register a probe with `add_call_probe()`; every probe runs right before the child is spawned and may raise.

Custody (contract `afp-muse-lane/1`, section 0): `NOT_SENT_PROVEN` is returned ONLY for the `check` verb, only when the
broker said so itself (`code` NOT_SENT_PROVEN, `possibly_sent` explicitly False, exit 1). Every other refusal of a
`check` means "do not press Enter, but not proven unsent".
"""
from __future__ import annotations

import enum
import json
import logging
import os
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Union

log = logging.getLogger("muse_studio.broker_bridge")

# The module run with `-m`. Tests repoint this at a fake CLI; nothing else may.
_CLI_MODULE = "film_pipeline.cli"

# Measured 2026-11-22 (`_archive/round_b/a1_broker_p95.json`): broker-check cold start, n=25, p50 1.10 s, p95 1.32 s,
# max 1.34 s. Rule: timeout = max(20 s, 3 x p95) = max(20, 3.96) = 20 s.
DEFAULT_TIMEOUT_S = 20.0
MAX_STDOUT_BYTES = 1 << 20
_REASON_MAX = 300
_TREE_KILL_TIMEOUT_S = 10.0
_DRAIN_TIMEOUT_S = 5.0

# Codes this bridge understands. An unlisted code is UNCERTAIN("unknown_code"), never a guess.
_OK_CODE = "OK"
_NOT_SENT_PROVEN = "NOT_SENT_PROVEN"
_USAGE = "USAGE"
_ERROR = "ERROR"
_BROKER_CODES = frozenset({
    _OK_CODE, _NOT_SENT_PROVEN, _USAGE, _ERROR,
    "NOT_FOUND", "TOKEN_MISMATCH",
    # check / mark refusals (possibly sent unless NOT_SENT_PROVEN)
    "ALREADY_SUBMITTING", "CHILD_NOT_PREPARING", "CHILD_PAST_ENTER", "CHILD_AMBIGUOUS", "CHILD_FENCED", "CHILD_FINAL",
    "LEASE_LOST", "LEASE_EXISTS", "LEASE_HELD", "STALE_EPOCH", "PRODUCTION_HALT", "ACCOUNT_NOT_ACTIVE",
    "ALLOCATOR_NOT_OWNED", "ALLOCATOR_UNKNOWN", "ENTER_NOT_ISSUED_REFUSED", "QUARANTINED_PENDING_RECONCILE",
    "WRONG_DATABASE",
    # `cause` of a NOT_SENT_PROVEN check that the codes above do not already cover (halt.stop_signals, before_enter)
    "HALT_PENDING", "ALREADY_NOT_SENT",
})
# `lane record-attempt` (AFP step A2, section 5 of the contract).
_RECORD_ATTEMPT_CODES = frozenset({
    _OK_CODE, _USAGE, _ERROR, "NOT_FOUND",
    "FILM_LEDGER_UNREADABLE", "BLOCKED_BY_FILM_LEDGER", "TAKE_IDENTITY_EXISTS", "REBIND_REFUSED",
})
# Codes whose broker exit code is 3 (everything else that is not ok is 1); `lane` verbs use 3 for every refusal.
_BROKER_EXIT_3 = frozenset({_ERROR, "NOT_FOUND", "TOKEN_MISMATCH"})

_FAMILY_BROKER = "broker"
_FAMILY_LANE = "lane"


class Outcome(enum.Enum):
    OK = "OK"
    NOT_SENT_PROVEN = "NOT_SENT_PROVEN"
    REFUSED = "REFUSED"
    UNCERTAIN = "UNCERTAIN"


@dataclass(frozen=True)
class BridgeResult:
    """`outcome` OK | NOT_SENT_PROVEN | REFUSED(code) | UNCERTAIN(reason). `data` is the scrubbed JSON object (or {})."""

    outcome: Outcome
    code: str = ""        # the broker code for OK / NOT_SENT_PROVEN / REFUSED
    reason: str = ""      # the broker reason (REFUSED / NOT_SENT_PROVEN) or the bridge's own reason (UNCERTAIN)
    data: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.OK

    @property
    def uncertain(self) -> bool:
        return self.outcome is Outcome.UNCERTAIN

    @property
    def not_sent_proven(self) -> bool:
        return self.outcome is Outcome.NOT_SENT_PROVEN

    @property
    def possibly_sent(self) -> bool:
        """True for everything that is not a proof of NOT_SENT and not a plain OK of a non-Enter verb: callers that gate
        an Enter must read it as 'do not press Enter, and hold the child AMBIGUOUS if it already passed the check'."""
        return self.outcome in (Outcome.UNCERTAIN, Outcome.REFUSED)


_PROBES: List[Callable[[], None]] = []


def add_call_probe(probe: Callable[[], None]) -> Callable[[], None]:
    """Register `probe()`, run before every spawn; it raises (e.g. AssertionError) when a Muse lock is held. Returns a
    function that removes it again. Used by tests; production code registers none."""
    _PROBES.append(probe)

    def remove() -> None:
        try:
            _PROBES.remove(probe)
        except ValueError:
            pass

    return remove


@dataclass
class _Raw:
    """What `_run` saw. Exactly one of `failure` / (`returncode`, `stdout`) is meaningful."""

    returncode: Optional[int] = None
    stdout: bytes = b""
    failure: str = ""     # "" | "timeout" | "spawn_failed" | "io_error"


# --------------------------------------------------------------------------------------------------------------------
# subprocess helper


def _kill_tree(proc: "subprocess.Popen[bytes]") -> None:
    """Kill `proc` and every descendant. Best effort, never raises."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=_TREE_KILL_TIMEOUT_S,
                           creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001 - fall through to the direct kill below
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _run(verb_argv: Sequence[str], stdin_obj: Optional[Mapping[str, Any]], timeout_s: float) -> _Raw:
    """Run `[python, -B, -m, <cli>, *verb_argv]` once. `stdin_obj` (if any) is sent as one JSON line. No shell, inherited
    env. Never raises: every failure is reported in `_Raw.failure` (and never contains argv, stdin or child output)."""
    argv = [sys.executable, "-B", "-m", _CLI_MODULE, *verb_argv]
    kwargs: Dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    payload = b"" if stdin_obj is None else (json.dumps(stdin_obj, ensure_ascii=True) + "\n").encode("ascii")
    for probe in list(_PROBES):
        probe()
    try:
        proc = subprocess.Popen(argv, shell=False, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, **kwargs)
    except OSError:
        return _Raw(failure="spawn_failed")
    try:
        out, _ = proc.communicate(payload, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        _drain(proc)
        return _Raw(failure="timeout")
    except (OSError, ValueError):
        _kill_tree(proc)
        _drain(proc)
        return _Raw(failure="io_error")
    return _Raw(returncode=proc.returncode, stdout=out or b"")


def _drain(proc: "subprocess.Popen[bytes]") -> None:
    """Reap a killed child without blocking forever."""
    try:
        proc.communicate(timeout=_DRAIN_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            proc.wait(timeout=_DRAIN_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------------------------------------------------
# strict parsing


def _scrub(value: Any, secrets: Sequence[str]) -> Any:
    """Return `value` with every secret replaced (deep, strings only)."""
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, dict):
        return {_scrub(k, secrets): _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, secrets) for v in value]
    return value


def _unc(reason: str) -> BridgeResult:
    return BridgeResult(Outcome.UNCERTAIN, reason=reason)


def _expected_exit(family: str, ok: bool, code: str) -> int:
    if ok:
        return 0
    if family == _FAMILY_LANE:
        return 2 if code == _USAGE else 3
    if code == _USAGE:
        return 2
    if code in _BROKER_EXIT_3:
        return 3
    return 1


def _parse(raw: _Raw, *, family: str, verb: str, known: frozenset, secrets: Sequence[str]) -> BridgeResult:
    if raw.failure:
        return _unc(raw.failure)
    if len(raw.stdout) > MAX_STDOUT_BYTES:
        return _unc("stdout_too_large")
    try:
        text = raw.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return _unc("stdout_not_utf8")
    text = text.lstrip("﻿ \t\r\n")
    if not text:
        return _unc("empty_stdout")
    try:
        obj, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return _unc("not_json")
    if text[end:].strip():
        return _unc("not_exactly_one_json_object")
    if not isinstance(obj, dict):
        return _unc("json_not_an_object")
    ok, code = obj.get("ok"), obj.get("code")
    if not isinstance(ok, bool) or not isinstance(code, str):
        return _unc("missing_ok_or_code")
    if code not in known:
        return _unc("unknown_code")
    if ok != (code == _OK_CODE):
        return _unc("ok_code_mismatch")
    if raw.returncode != _expected_exit(family, ok, code):
        return _unc("exit_code_mismatch")
    clean = _scrub(obj, secrets)
    reason = clean.get("reason")
    reason = reason[:_REASON_MAX] if isinstance(reason, str) else ""
    if ok:
        return BridgeResult(Outcome.OK, code=code, reason=reason, data=clean)
    if code == _NOT_SENT_PROVEN:
        # Only a pre-Enter `check` may prove NOT_SENT, and only when the broker states possibly_sent is False.
        if family == _FAMILY_BROKER and verb == "check" and obj.get("possibly_sent") is False:
            return BridgeResult(Outcome.NOT_SENT_PROVEN, code=code, reason=reason, data=clean)
        return _unc("unexpected_not_sent_proven")
    if code == _ERROR:
        # The broker itself failed: whether it committed is unknown.
        return _unc("broker_error")
    return BridgeResult(Outcome.REFUSED, code=code, reason=reason, data=clean)


def _call(family: str, verb: str, extra_argv: Sequence[str], stdin_obj: Optional[Mapping[str, Any]], *,
          timeout_s: Optional[float], known: frozenset, secrets: Sequence[str] = ()) -> BridgeResult:
    timeout = DEFAULT_TIMEOUT_S if timeout_s is None else float(timeout_s)
    raw = _run([family, verb, *extra_argv], stdin_obj, timeout)
    result = _parse(raw, family=family, verb=verb, known=known, secrets=secrets)
    # Log the verb and the outcome only: never argv, stdin, the child's output or its reason text.
    log.info("broker bridge %s %s -> %s%s", family, verb, result.outcome.value,
             f" ({result.code})" if result.code else (f" ({result.reason})" if result.uncertain else ""))
    return result


# --------------------------------------------------------------------------------------------------------------------
# public verbs


def _opt(flag: str, value: Union[str, int, float, Path, None]) -> List[str]:
    return [] if value is None or value == "" else [flag, str(value)]


def _require_token(token: str) -> str:
    if not isinstance(token, str) or not token.strip():
        raise ValueError("a lease token is required")  # the value is never included
    return token.strip()


def check(*, lease_key: str, lease_token: str, child_keys: Sequence[str], epoch: Optional[int], incarnation: str,
          db: Union[str, Path, None] = None, timeout_s: Optional[float] = None) -> BridgeResult:
    """Pre-Enter check of the whole batch: OK = press Enter; NOT_SENT_PROVEN = do not press Enter, every child is closed
    NOT_SENT by the broker; REFUSED / UNCERTAIN = do not press Enter and treat the children as possibly sent."""
    token = _require_token(lease_token)
    keys = [str(k) for k in child_keys]
    if not keys or not all(k.strip() for k in keys):
        raise ValueError("check needs at least one child key")
    argv = ["--token-stdin", "--lease-key", str(lease_key)]
    for key in keys:
        argv += ["--child", key]
    argv += _opt("--epoch", epoch) + _opt("--incarnation", incarnation) + _opt("--db", db)
    return _call(_FAMILY_BROKER, "check", argv, {"lease_token": token}, timeout_s=timeout_s, known=_BROKER_CODES,
                 secrets=(token,))


def mark(*, lease_key: str, lease_token: str, child_key: str, state: str, epoch: Optional[int] = None,
         incarnation: str = "", spent: float = 0.0, reason: str = "", db: Union[str, Path, None] = None,
         timeout_s: Optional[float] = None) -> BridgeResult:
    """Mark one child (AMBIGUOUS, a final outcome, or NOT_SENT with reason ENTER_NOT_ISSUED). `SUBMITTING` is refused
    here: a child only becomes SUBMITTING through `check`."""
    token = _require_token(lease_token)
    state = str(state).strip().upper()
    if state == "SUBMITTING":
        raise ValueError("SUBMITTING is set by check(), not mark()")
    argv = ["--token-stdin", "--lease-key", str(lease_key), "--child", str(child_key), "--state", state,
            "--spent", repr(float(spent))]
    argv += _opt("--epoch", epoch) + _opt("--incarnation", incarnation) + _opt("--reason", reason) + _opt("--db", db)
    return _call(_FAMILY_BROKER, "mark", argv, {"lease_token": token}, timeout_s=timeout_s, known=_BROKER_CODES,
                 secrets=(token,))


def halt(*, provider: str, account_id: str, reason: str, kind: str = "ACCOUNT_WARNING",
         db: Union[str, Path, None] = None, timeout_s: Optional[float] = None) -> BridgeResult:
    """CAPTCHA / verification / unusual activity: quarantine the account and set the machine-wide halt (no token)."""
    argv = ["--provider", str(provider), "--account", str(account_id), "--reason", str(reason), "--kind", str(kind)]
    argv += _opt("--db", db)
    return _call(_FAMILY_BROKER, "halt", argv, None, timeout_s=timeout_s, known=_BROKER_CODES)


def record_attempt(payload: Mapping[str, Any], *, timeout_s: Optional[float] = None) -> BridgeResult:
    """`lane record-attempt` (AFP step A2): one locked check-and-record of the batch in the film ledger. No token; the
    payload goes to the child on stdin. Anything but OK means: no Enter, and the attempt may already be recorded."""
    return _call(_FAMILY_LANE, "record-attempt", [], dict(payload), timeout_s=timeout_s, known=_RECORD_ATTEMPT_CODES)
