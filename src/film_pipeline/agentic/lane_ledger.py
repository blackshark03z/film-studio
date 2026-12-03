"""The film send ledger (lane contract §5, §8): ``<muse film>/film_send_ledger.json`` under the OS lock
``<muse film>/.film_ledger.lock``.

The lane writes it (the PENDING_SEND record before Enter, through ``record_attempts`` = ``afp-film lane record-attempt``,
and its own updates); AFP intake only UPDATES attempts it finds there and never creates one (§5 "After the record"). Intake takes this lock for one short read-modify-replace and never
calls the broker while holding it (§6 lock order).

File shape (the contract fixes the field names of an attempt, not the container; this is the shape intake reads, and a
file that does not have it is INVALID, which is AMBIGUOUS for every child of the batch, never a NOT_SENT)::

    {"entries": [{"take_identity": {"shot_id", "shot_version", "take_index"},
                  "attempts": [{"film_id", "wave_id", "batch_id", "slot_id", "child_key", "request_id", "shot_id",
                                "shot_version", "take_index", "account_id", "input_digest", "recorded_at",
                                "status", "reason", "result_eligible", "fenced", "history": [...]}]}]}

``record_attempts`` writes every attempt as ``status: PENDING_SEND``, ``result_eligible: true``, ``fenced: false``: a
RESULT for it is acceptable at intake from the first moment. ``result_eligible: false`` is NOT a record-time value; it is
reserved for a design change or shot removal while the attempt is outstanding (§10 #6, Round B A5), after which intake
holds every RESULT for it as AMBIGUOUS (``LEDGER_ATTEMPT_FENCED_OR_INELIGIBLE``).

An attempt is addressed by ``(batch_id, slot_id, request_id)`` (§5). A missing, unreadable or invalid ledger never
establishes NOT_SENT (§0).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from film_pipeline.agentic.broker import is_parallel_take
from film_pipeline.production.runtime import atomic_json

LEDGER_NAME = "film_send_ledger.json"
LOCK_NAME = ".film_ledger.lock"
LOCK_TIMEOUT_S = 30.0

# the statuses of §5 / §10; BLOCKING ones keep the shot version closed to every other wave
BLOCKING_STATUSES = ("PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE", "RESULT_CORRUPT", "AMBIGUOUS")
RESULT_REJECTED = "RESULT_REJECTED"  # a paid delivery that failed intake and was never registered


class LedgerError(Exception):
    """The film ledger is absent, unreadable or invalid (never a proof of anything)."""


class LedgerAbsent(LedgerError):
    """The film ledger file does not exist (``FileNotFoundError`` and nothing else). Structural: callers that treat an
    absent ledger differently from an unreadable or invalid one catch this class, never match on the message."""


def ledger_path(muse_film: Path | str) -> Path:
    return Path(muse_film) / LEDGER_NAME


@contextmanager
def film_ledger_lock(muse_film: Path | str, timeout_s: float = LOCK_TIMEOUT_S, *, create_dir: bool = True) -> Iterator[None]:
    """Exclusive 1-byte OS lock on ``.film_ledger.lock`` (``msvcrt.locking`` on Windows, ``flock`` elsewhere): the
    primitive Muse's SessionLock uses. TimeoutError after ``timeout_s``. ``create_dir=False`` never creates the film
    directory (``record_attempts`` validates it first; a missing one is an OSError, not a fresh film)."""
    lock = Path(muse_film) / LOCK_NAME
    if create_dir:
        lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o666)
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    locked = False
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"film ledger lock {lock} busy for {timeout_s:g}s") from exc
                time.sleep(0.02)
        if os.fstat(fd).st_size == 0:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"0")
        yield
    finally:
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _identity_problem(identity: Any) -> str:
    """Why ``identity`` is not a take identity ('' when it is): ``shot_id`` a non-empty str, ``shot_version`` and
    ``take_index`` real ints (a bool is not one). Nothing is coerced: ``"1"`` is not 1, so a take recorded under it would
    never block, or be blocked by, the same take asked for as 1."""
    if not isinstance(identity, dict):
        return "is not an object"
    shot_id, version, take = identity.get("shot_id"), identity.get("shot_version"), identity.get("take_index")
    if not isinstance(shot_id, str) or not shot_id:
        return "has no shot_id string"
    if not isinstance(version, int) or isinstance(version, bool):
        return "has a shot_version that is not an integer"
    if not isinstance(take, int) or isinstance(take, bool):
        return "has a take_index that is not an integer"
    return ""


def read_ledger(muse_film: Path | str) -> dict[str, Any]:
    """The parsed ledger, or ``LedgerError`` (absent, unreadable, not the expected shape, or an identity that is not a
    valid take identity or that disagrees with its attempts)."""
    path = ledger_path(muse_film)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise LedgerAbsent(f"{LEDGER_NAME} is absent") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise LedgerError(f"{LEDGER_NAME} is unreadable: {type(exc).__name__}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise LedgerError(f"{LEDGER_NAME} is not valid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise LedgerError(f"{LEDGER_NAME} has no 'entries' list")
    for entry in data["entries"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("attempts"), list) \
                or not all(isinstance(a, dict) for a in entry["attempts"]):
            raise LedgerError(f"{LEDGER_NAME} has an entry without an 'attempts' list of objects")
        problem = _identity_problem(entry.get("take_identity"))
        if problem:
            raise LedgerError(f"{LEDGER_NAME} has an entry whose take_identity {problem}")
        ti = entry["take_identity"]
        for attempt in entry["attempts"]:
            problem = _identity_problem(attempt)
            if problem:
                raise LedgerError(f"{LEDGER_NAME} has an attempt that {problem}")
            if (attempt["shot_id"], attempt["shot_version"], attempt["take_index"]) !=                     (ti["shot_id"], ti["shot_version"], ti["take_index"]):
                raise LedgerError(f"{LEDGER_NAME} has an attempt that does not match its entry's take_identity")
    return data


def attempts_of_batch(ledger: dict[str, Any], batch_id: str, slot_id: str) -> list[dict[str, Any]]:
    """Every attempt of this batch and slot (a well-formed ledger holds exactly one)."""
    return [a for e in ledger["entries"] for a in e["attempts"]
            if a.get("batch_id") == batch_id and a.get("slot_id") == slot_id]


def attempt_digest(attempt: dict[str, Any]) -> str:
    """A stable fingerprint of one attempt, to see that it did not change between the intake read and its commit."""
    return hashlib.sha256(json.dumps(attempt, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def update_attempts(muse_film: Path | str, patches: dict[tuple[str, str, str], Callable[[dict[str, Any]], None]],
                    *, expect: dict[tuple[str, str, str], str] | None = None) -> dict[str, Any]:
    """Under the CALLER's ``film_ledger_lock``: re-read the ledger, apply ``patches[(batch, slot, request)](attempt)``
    to the one attempt addressed by each key, and write tmp + fsync + replace. Never creates an attempt. ``expect`` maps a
    key to the ``attempt_digest`` the caller decided on: an attempt that changed since is NOT patched.

    Returns ``{"updated": [keys], "missing": [keys], "changed": [keys]}`` (``missing``: no attempt, or more than one, at
    that address; ``changed``: its digest differs from ``expect``). Raises ``LedgerError`` when the ledger is invalid.
    """
    ledger = read_ledger(muse_film)
    updated: list[tuple[str, str, str]] = []
    missing: list[tuple[str, str, str]] = []
    changed: list[tuple[str, str, str]] = []
    for key, patch in patches.items():
        batch_id, slot_id, request_id = key
        found = [a for a in attempts_of_batch(ledger, batch_id, slot_id) if a.get("request_id") == request_id]
        if len(found) != 1:
            missing.append(key)
        elif expect and key in expect and attempt_digest(found[0]) != expect[key]:
            changed.append(key)
        else:
            patch(found[0])
            updated.append(key)
    if updated:
        atomic_json(ledger_path(muse_film), ledger)
    return {"updated": updated, "missing": missing, "changed": changed}


# ---------------------------------------------------------------------------------------------------------------------
# `afp-film lane record-attempt` (Round B, A2): the lane's one locked check-and-record of a whole batch (contract §5).
#
# Payload (stdin, one JSON object; no token)::
#
#     {"muse_film": "<film dir that holds film_send_ledger.json>", "film_id", "wave_id", "batch_id", "account_id",
#      "slots": [{"slot_id", "child_key", "shot_id", "shot_version": int, "take_index": int, "input_digest",
#                 "request_id", "rebind_of": null | {"batch_id", "request_id"}}]}
#
# Result: ``{"ok": true, "code": "OK", "reason": "", "recorded": [{slot_id, request_id, shot_id, shot_version,
# take_index}]}`` or ``{"ok": false, "code": <refusal>, "reason", "slot_id"?}``. Codes: USAGE (bad payload), ERROR (lock
# busy or write failed), FILM_LEDGER_UNREADABLE, BLOCKED_BY_FILM_LEDGER, TAKE_IDENTITY_EXISTS, REBIND_REFUSED.
# ---------------------------------------------------------------------------------------------------------------------
RECORD_LOCK_TIMEOUT_S = 15.0   # below the Muse bridge's 20 s call timeout: a busy lock answers ERROR before it is killed

_PAYLOAD_STR_FIELDS = ("film_id", "wave_id", "batch_id", "account_id")
_SLOT_STR_FIELDS = ("slot_id", "child_key", "shot_id", "input_digest", "request_id")
_SLOT_INT_FIELDS = ("shot_version", "take_index")


class PayloadError(ValueError):
    """The record-attempt payload is malformed (code USAGE; nothing was read or written)."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(obj: dict[str, Any], field: str, where: str) -> str:
    value = obj.get(field)
    if not isinstance(value, str) or not value.strip():
        raise PayloadError(f"{where}{field} must be a non-empty string")
    return value


def normalize_record_payload(raw: Any) -> dict[str, Any]:
    """Validate the payload strictly (unknown keys are refused, so a typo cannot silently drop a field). Raises
    ``PayloadError``. Returns a normalized copy."""
    if not isinstance(raw, dict):
        raise PayloadError("the payload must be a JSON object")
    extra = set(raw) - {"muse_film", *_PAYLOAD_STR_FIELDS, "slots"}
    if extra:
        raise PayloadError(f"unknown payload field(s): {sorted(extra)}")
    out: dict[str, Any] = {f: _text(raw, f, "") for f in ("muse_film", *_PAYLOAD_STR_FIELDS)}
    slots = raw.get("slots")
    if not isinstance(slots, list) or not slots:
        raise PayloadError("slots must be a non-empty list")
    seen_slot: set[str] = set()
    seen_identity: set[tuple[str, int, int]] = set()
    norm: list[dict[str, Any]] = []
    for i, slot in enumerate(slots):
        where = f"slots[{i}]."
        if not isinstance(slot, dict):
            raise PayloadError(f"slots[{i}] must be an object")
        extra = set(slot) - {*_SLOT_STR_FIELDS, *_SLOT_INT_FIELDS, "rebind_of"}
        if extra:
            raise PayloadError(f"{where}unknown field(s): {sorted(extra)}")
        item: dict[str, Any] = {f: _text(slot, f, where) for f in _SLOT_STR_FIELDS}
        for f in _SLOT_INT_FIELDS:
            if not _is_int(slot.get(f)) or slot[f] < 0:
                raise PayloadError(f"{where}{f} must be a non-negative integer")
            item[f] = slot[f]
        rebind = slot.get("rebind_of")
        if rebind is not None:
            if not isinstance(rebind, dict) or set(rebind) != {"batch_id", "request_id"}:
                raise PayloadError(f"{where}rebind_of must be null or an object with batch_id and request_id")
            rebind = {"batch_id": _text(rebind, "batch_id", where + "rebind_of."),
                      "request_id": _text(rebind, "request_id", where + "rebind_of.")}
        item["rebind_of"] = rebind
        identity = (item["shot_id"], item["shot_version"], item["take_index"])
        if item["slot_id"] in seen_slot:
            raise PayloadError(f"{where}slot_id repeats inside the batch")
        if identity in seen_identity:
            raise PayloadError(f"{where}take identity repeats inside the batch")
        seen_slot.add(item["slot_id"])
        seen_identity.add(identity)
        norm.append(item)
    out["slots"] = norm
    return out


def _refusal(code: str, reason: str, slot_id: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "code": code, "reason": reason}
    if slot_id:
        out["slot_id"] = slot_id
    return out


def _settled_not_sent(attempt: dict[str, Any]) -> bool:
    return attempt.get("status") == "RESOLVED" and attempt.get("reason") == "NOT_SENT" and attempt.get("fenced") is True


def _identity_of(attempt: dict[str, Any]) -> tuple[Any, Any, Any]:
    return attempt.get("shot_id"), attempt.get("shot_version"), attempt.get("take_index")


def _entry_identity(entry: dict[str, Any]) -> tuple[Any, Any, Any] | None:
    ti = entry.get("take_identity")
    if not isinstance(ti, dict):
        return None
    return ti.get("shot_id"), ti.get("shot_version"), ti.get("take_index")


FILM_DIR_MARKER = "story_bible.json"   # AFP writes it into every Muse project at the boundary (contract §2)


def _film_dir_problem(muse_film: Path) -> str:
    """Why ``muse_film`` cannot be a Muse film directory ('' when it can). A typo'd, relative or foreign path must not
    turn into a fresh film with an empty ledger, where every blocking check passes against nothing."""
    if not muse_film.is_absolute():
        return "muse_film must be an absolute path"
    if not muse_film.is_dir():
        return "muse_film is not an existing directory"
    if not (muse_film / FILM_DIR_MARKER).is_file():
        return f"muse_film is not a Muse film directory ({FILM_DIR_MARKER} is missing)"
    return ""


def _film_id_conflict(muse_film: Path, ledger: dict[str, Any], film_id: str) -> bool:
    """True when the film dir records a film id (``story_bible.json`` or an attempt already in its ledger) that is not
    ``film_id``. A film dir that records none cannot conflict."""
    recorded = {a.get("film_id") for e in ledger["entries"] for a in e["attempts"] if a.get("film_id")}
    try:
        bible = json.loads((muse_film / FILM_DIR_MARKER).read_text(encoding="utf-8"))
        if isinstance(bible, dict) and bible.get("film_id"):
            recorded.add(bible["film_id"])
    except (OSError, ValueError):
        pass
    return any(r != film_id for r in recorded)


def _read_for_record(muse_film: Path) -> dict[str, Any]:
    """The ledger to check against. An ABSENT file is the first record of a film (an empty ledger); an unreadable or
    invalid one is ``LedgerError``: it is never treated as empty."""
    if not ledger_path(muse_film).exists():
        return {"entries": []}
    return read_ledger(muse_film)


def _slot_refusal(ledger: dict[str, Any], payload: dict[str, Any], slot: dict[str, Any]) -> tuple[str, str] | None:
    """The §5 step-2 rules for one slot against the ledger as it was read (never against the batch's own slots: the
    payload already refused a repeated identity or slot_id)."""
    all_attempts = [a for e in ledger["entries"] for a in e["attempts"]]
    identity = (slot["shot_id"], slot["shot_version"], slot["take_index"])
    # an attempt address is unique for the life of the film (intake and the lane patch by (batch, slot, request))
    if any(a.get("batch_id") == payload["batch_id"] and a.get("slot_id") == slot["slot_id"] for a in all_attempts):
        return "TAKE_IDENTITY_EXISTS", "an attempt with this batch_id and slot_id is already recorded"
    # (a) the same shot version held open by another wave: any attempt not settled (RESOLVED) blocks, so a status the
    #     contract does not name fails closed
    for a in all_attempts:
        if a.get("shot_id") == slot["shot_id"] and a.get("shot_version") == slot["shot_version"] \
                and a.get("wave_id") != payload["wave_id"] and a.get("status") != "RESOLVED":
            if is_parallel_take(slot["child_key"]) and is_parallel_take(a.get("child_key")) \
                    and a.get("take_index") != slot["take_index"]:
                continue   # D25: another take of this version made side by side; both opted in, distinct take index
            return "BLOCKED_BY_FILM_LEDGER", (f"{slot['shot_id']} v{slot['shot_version']} has an unresolved attempt "
                                              f"({a.get('status')}) from another wave")
    # (b) the take identity
    held = [e for e in ledger["entries"] if _entry_identity(e) == identity]
    # an attempt whose own fields name this identity but that sits under another entry: a malformed ledger, never a rebind
    stray = [a for e in ledger["entries"] if _entry_identity(e) != identity for a in e["attempts"]
             if _identity_of(a) == identity]
    held_attempts = [a for e in held for a in e["attempts"]]
    rebind = slot["rebind_of"]
    if not held_attempts and not stray:
        if held:   # an empty entry: the identity exists but nothing in it can be rebound
            return ("REBIND_REFUSED" if rebind else "TAKE_IDENTITY_EXISTS"), "the take identity exists but holds no attempt"
        if rebind is not None:
            return "REBIND_REFUSED", "rebind_of names an attempt that does not exist for this take identity"
        return None
    if rebind is None:
        return "TAKE_IDENTITY_EXISTS", (f"{slot['shot_id']} v{slot['shot_version']} take {slot['take_index']} already "
                                        f"has an attempt: a new attempt needs rebind_of")
    if len(held) != 1 or stray:
        return "REBIND_REFUSED", "the take identity is not held by exactly one ledger entry"
    if not all(_settled_not_sent(a) for a in held_attempts):
        return "REBIND_REFUSED", "an attempt of this identity is not settled NOT_SENT and fenced"
    current = held_attempts[-1]
    if current.get("batch_id") != rebind["batch_id"] or current.get("request_id") != rebind["request_id"]:
        return "REBIND_REFUSED", "rebind_of does not name the identity's current attempt"
    if payload["batch_id"] == rebind["batch_id"] or any(a.get("request_id") == slot["request_id"] for a in held_attempts):
        return "REBIND_REFUSED", "a rebind needs a fresh batch_id and request_id"
    return None


def record_attempts(raw_payload: Any, *, lock_timeout_s: float = RECORD_LOCK_TIMEOUT_S) -> dict[str, Any]:
    """Contract §5 steps 1-3 as ONE locked transaction for the whole batch: read the film ledger, refuse the batch if any
    slot is refused (nothing is written), otherwise append every slot as PENDING_SEND with one atomic replace. Makes no
    broker call and starts no subprocess while it holds the lock. This module stays the only writer of the file.

    Never raises for a bad payload or a bad ledger: the answer carries the code. A lock that stays busy or a failed write
    answers ``ERROR`` and the caller must treat the batch as possibly recorded (no Enter)."""
    try:
        payload = normalize_record_payload(raw_payload)
    except PayloadError as exc:
        return _refusal("USAGE", str(exc))
    muse_film = Path(payload["muse_film"])
    problem = _film_dir_problem(muse_film)
    if problem:   # before the lock: a wrong path must never get a directory, a lock file or an empty ledger
        return _refusal("USAGE", problem)
    try:
        with film_ledger_lock(muse_film, lock_timeout_s, create_dir=False):
            try:
                ledger = _read_for_record(muse_film)
            except LedgerError as exc:
                return _refusal("FILM_LEDGER_UNREADABLE", str(exc))
            if _film_id_conflict(muse_film, ledger, payload["film_id"]):
                return _refusal("USAGE", "film_id does not match the film dir")
            for slot in payload["slots"]:
                refused = _slot_refusal(ledger, payload, slot)
                if refused:
                    return _refusal(refused[0], refused[1], slot["slot_id"])
            recorded_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            for slot in payload["slots"]:
                attempt = {
                    "film_id": payload["film_id"], "wave_id": payload["wave_id"], "batch_id": payload["batch_id"],
                    "slot_id": slot["slot_id"], "child_key": slot["child_key"], "request_id": slot["request_id"],
                    "shot_id": slot["shot_id"], "shot_version": slot["shot_version"], "take_index": slot["take_index"],
                    "account_id": payload["account_id"], "input_digest": slot["input_digest"],
                    "recorded_at": recorded_at, "status": "PENDING_SEND", "reason": "", "result_eligible": True,
                    "fenced": False, "history": [],
                }
                identity = (slot["shot_id"], slot["shot_version"], slot["take_index"])
                entry = next((e for e in ledger["entries"] if _entry_identity(e) == identity), None)
                if entry is None:
                    ledger["entries"].append({"take_identity": {"shot_id": identity[0], "shot_version": identity[1],
                                                                "take_index": identity[2]}, "attempts": [attempt]})
                else:
                    entry["attempts"].append(attempt)
            try:
                atomic_json(ledger_path(muse_film), ledger)
            except OSError as exc:
                return _refusal("ERROR", f"the film ledger could not be written: {type(exc).__name__}")
    except TimeoutError as exc:
        return _refusal("ERROR", str(exc))
    except OSError as exc:
        return _refusal("ERROR", f"the film ledger lock failed: {type(exc).__name__}")
    return {"ok": True, "code": "OK", "reason": "",
            "recorded": [{k: s[k] for k in ("slot_id", "request_id", "shot_id", "shot_version", "take_index")}
                         for s in payload["slots"]]}
