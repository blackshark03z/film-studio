"""Lane producer (contract ``afp-muse-lane/1``, Round B step A4).

    python -m muse_studio.pool_runner videos <job_dir> --batch-request <request> --film-project <film> --account <id>
        # the lease token arrives on stdin as ONE JSON line: {"lease_token": "..."}

This module holds everything the lane needs that is not the browser send itself:

* the token reader (in memory only, never echoed) and a deep scrub of every output;
* the request validator (exact slots, one take per shot version, no duplicate identity, runtime identity match);
* the film-ledger payload for ``broker_bridge.record_attempt`` (called BEFORE any Enter);
* a strict, on-disk per-slot result classifier (RESULT only with exact identity and clip sha256 == receipt sha256);
* the durable ``lane_result.json`` writer.

The send itself is ``ParallelPoolEngine._lane_send_async``; ``run_lane_videos`` below drives the whole run.

Custody rules kept here (contract section 0 and 10):
* ``NOT_SENT_PROVEN`` in ``children[]`` is a lane CLAIM. The broker accepts it only with its own committed settlement.
* Anything the lane cannot prove from files on disk is ``AMBIGUOUS``; nothing is ever deleted (quarantine only).
* The film-ledger attempt is never updated by Muse (the AFP ledger has a single writer); it stays ``PENDING_SEND``
  (blocking) for the whole lane run and the job-dir ledger carries the UNCONFIRMED / RESOLVED history.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import importlib
import io
import json
import os
import re
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

try:
    from .. import _runtime_bootstrap
    from . import broker_bridge, send_halt
    from .design_check import DESIGN_CHANGED, SHOT_REMOVED, design_mark, load_shots
    from .autoprod_orchestrator import SessionConflictError, SessionLock, _render_fingerprint
    from .batch_packager import INTEGRITY_FAILED_FILE, BatchPackager
    from .job_dir import (CONTRACT, FINGERPRINTS_NAME, MANIFEST_NAME, REQUEST_NAME, STILLS_INPUTS_NAME, JobDirError,
                              build_job_dir)
    from . import stage_timings
except ImportError:  # dual-import fallback (muse_studio dir on sys.path)
    import _runtime_bootstrap
    from core import broker_bridge, send_halt
    from core.design_check import DESIGN_CHANGED, SHOT_REMOVED, design_mark, load_shots
    from core.autoprod_orchestrator import SessionConflictError, SessionLock, _render_fingerprint
    from core.batch_packager import INTEGRITY_FAILED_FILE, BatchPackager
    from core.job_dir import (CONTRACT, FINGERPRINTS_NAME, MANIFEST_NAME, REQUEST_NAME, STILLS_INPUTS_NAME, JobDirError,
                                build_job_dir)
    from core import stage_timings

_LAZY_SIBLINGS: Dict[str, Tuple[str, str]] = {
    "FilmQCEngine": ("film_qc_engine", "FilmQCEngine"),
}


def _lazy(name: str) -> Any:
    """Resolve a lazily imported heavy dependency, honoring module-level monkeypatches in ``globals()``."""
    g = globals()
    if name in g:
        return g[name]
    if name in _LAZY_SIBLINGS:
        submod, attr = _LAZY_SIBLINGS[name]
        pkg = __package__
        if pkg:
            try:
                mod = importlib.import_module(f".{submod}", package=pkg)
            except ImportError:
                mod = importlib.import_module(f"core.{submod}")
        else:
            mod = importlib.import_module(f"core.{submod}")
        val = getattr(mod, attr)
        g[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __getattr__(name: str) -> Any:
    if name in _LAZY_SIBLINGS:
        return _lazy(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

LANE_RESULT_NAME = "lane_result.json"
LEDGER_NAME = "unconfirmed_submissions.json"
BATCHES_DIR = "BATCHES_V2"
VIDEO_SLOTS_MAX = 6
STILLS_SLOTS_MAX = 4
SLOTS_MAX = {"video": VIDEO_SLOTS_MAX, "stills": STILLS_SLOTS_MAX}   # contract section 2
# Lane output per kind: the file each slot's take is, under BATCHES_V2/<batch>/<folder>/<slot_id><ext>.
OUTPUT_FOLDER = {"video": "verified_clips", "stills": "keyframes"}
OUTPUT_EXTS = {"video": (".mp4",), "stills": (".png", ".jpg", ".jpeg", ".webp")}
# Batch receipt file names and entry groups per kind. kf_receipt.json is a batch receipt only in a stills batch: in a
# video batch it stays the per-slot receipt of a slot named "kf" (video parsing is unchanged).
BATCH_RECEIPT_NAMES = {"video": ("batch_receipt.json",), "stills": ("batch_receipt.json", "kf_receipt.json")}
_BATCH_OK_GROUPS = {"video": ("shots",), "stills": ("shots", "keyframes")}
_BATCH_FAILED_GROUPS = {"video": ("failed_shots",), "stills": ("failed_shots", "failed_keyframes")}
# lane subcommand <-> request kind (contract section 11: `pool_runner videos|keyframes ... --batch-request`)
LANE_SUBCOMMAND_KIND = {"videos": "video", "keyframes": "stills"}
LANE_KIND_SUBCOMMAND = {v: k for k, v in LANE_SUBCOMMAND_KIND.items()}

CUSTODY_NOT_SENT = "NOT_SENT_PROVEN"
CUSTODY_RESULT = "RESULT"
CUSTODY_FAILED = "FAILED_TERMINAL"
CUSTODY_AMBIGUOUS = "AMBIGUOUS"

# A design change / shot removal while a take is outstanding never releases it (contract section 5): the entry stays
# blocking and carries a durable ineligibility mark that lane intake reads (job-dir ledger entry AND lane_result child).
INELIGIBLE_KEY = "ineligible_reason"
_OUTSTANDING = ("PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE", "RESULT_CORRUPT")

EXIT_OK = 0
EXIT_INCOMPLETE = 1
EXIT_NO_ACCOUNTS = 2
EXIT_SESSION_CONFLICT = 3
EXIT_HALTED = 4
EXIT_INTEGRITY = 5
# 6 = pool_runner MUSE_TASK_FAILED_EXIT_CODE (recover-result), 7 = EXIT_RUNTIME. 8: Muse itself reported quota-out for
# this account (429 / "account video limit for the last 24 hours reached"): not a halt; AFP intake parks the account with
# a backoff (2 h, growing; the limit is a rolling 24 h window). An upstream outage / 5xx never gets 8.
EXIT_QUOTA_OUT = 8
QUOTA_OUT_REASON = "QUOTAEXCEEDEDEXCEPTION"
EXIT_RUNTIME = _runtime_bootstrap.EXIT_RUNTIME_REFUSED

_SLOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
_FAILED_STATUSES = frozenset({"failed", "error", "failed_terminal", "rejected", "blocked"})
# `record_attempt` refusals that prove this lane recorded nothing AND that no earlier attempt of the same identity
# exists (bad payload, unknown film). Every other refusal means the film ledger holds something for the identity.
_RECORD_NOT_WRITTEN_PROVEN = frozenset({"USAGE", "NOT_FOUND"})


class LaneRefusal(Exception):
    """A refusal with a stable ``code``. ``reason`` never echoes the token or any raw stdin text."""

    def __init__(self, code: str, reason: str, exit_code: int = EXIT_INCOMPLETE, status: str = "REFUSED"):
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason
        self.exit_code = exit_code
        self.status = status


# ---------------------------------------------------------------------------------------------------------------------
# token


class LeaseToken:
    """Holds the broker lease token in memory. Its repr and str never show it; ``reveal()`` is for the broker bridge
    (step B3). Never pickled, never written, never in argv or the environment."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        object.__setattr__(self, "_value", value)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("LeaseToken is immutable")

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "<lease-token>"

    __str__ = __repr__

    def __reduce__(self):  # pragma: no cover - guard against accidental serialisation
        raise TypeError("LeaseToken is not serialisable")


def read_token_stdin(stream: Any = None, max_bytes: int = 8192) -> LeaseToken:
    """Read the token once: exactly one JSON line ``{"lease_token": "<non-empty str>"}``. No terminal, EOF, a bad line
    or extra keys refuse the run; the messages never repeat what was read."""
    stream = sys.stdin if stream is None else stream
    try:
        if stream is None or stream.isatty():
            raise LaneRefusal("LEASE_TOKEN_MISSING", "the lease token must arrive on stdin as one JSON line")
        line = stream.readline(max_bytes + 1)
    except LaneRefusal:
        raise
    except (OSError, ValueError, UnicodeError):
        raise LaneRefusal("LEASE_TOKEN_MISSING", "stdin is not readable") from None
    if isinstance(line, bytes):
        try:
            line = line.decode("utf-8")
        except UnicodeError:
            raise LaneRefusal("LEASE_TOKEN_INVALID", "stdin line is not valid UTF-8") from None
    if not line.strip():
        raise LaneRefusal("LEASE_TOKEN_MISSING", "no lease token on stdin")
    if len(line) > max_bytes:
        raise LaneRefusal("LEASE_TOKEN_INVALID", "stdin line is too long")
    try:
        obj = json.loads(line)
    except ValueError:
        raise LaneRefusal("LEASE_TOKEN_INVALID", "stdin must carry one JSON line {\"lease_token\": \"...\"}") from None
    if not isinstance(obj, dict) or set(obj) != {"lease_token"} or not isinstance(obj["lease_token"], str) \
            or not obj["lease_token"].strip():
        raise LaneRefusal("LEASE_TOKEN_INVALID", "stdin must carry one JSON line {\"lease_token\": \"...\"}")
    return LeaseToken(obj["lease_token"])


def scrub(value: Any, secrets: Iterable[str]) -> Any:
    """Deep copy of ``value`` with every secret replaced by ``[redacted]`` (keys and values)."""
    secs = [s for s in secrets if s]
    if isinstance(value, str):
        for s in secs:
            value = value.replace(s, "[redacted]")
        return value
    if isinstance(value, dict):
        return {scrub(k, secs): scrub(v, secs) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v, secs) for v in value]
    return value


# ---------------------------------------------------------------------------------------------------------------------
# request validation and runtime identity


def runtime_identity() -> Optional[Dict[str, Any]]:
    """The running tree's identity as the Round A manifest states it (``tag``, ``commit``, sha256 of the manifest file
    bytes). None when no manifest is set: a lane run then refuses (fail closed)."""
    path = os.environ.get(_runtime_bootstrap.MANIFEST_ENV, "")
    if not path:
        return None
    manifest = _runtime_bootstrap._load_manifest()  # exits 7 itself when unreadable
    return {"tag": manifest.get("tag"), "commit": manifest.get("commit"),
            "manifest_sha256": _runtime_bootstrap._sha256_file(path)}


def check_runtime(req: Mapping[str, Any], ident: Optional[Mapping[str, Any]]) -> None:
    """Refuse (exit 7) without a manifest, or when the request names another tag, commit or manifest sha."""
    if ident is None:
        raise LaneRefusal(_runtime_bootstrap.TOKEN_LANE_NO_MANIFEST,
                          "a lane run needs STUDIO_RUNTIME_MANIFEST (fail closed)", EXIT_RUNTIME)
    for req_key, ident_key in (("muse_tag", "tag"), ("muse_commit", "commit"),
                               ("runtime_manifest_sha256", "manifest_sha256")):
        if req.get(req_key) != ident.get(ident_key):
            raise LaneRefusal(_runtime_bootstrap.TOKEN_MISMATCH,
                              f"request {req_key} differs from this runtime ({ident_key})", EXIT_RUNTIME)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def load_request(path: Path) -> Dict[str, Any]:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise LaneRefusal("REQUEST_UNREADABLE", f"{type(exc).__name__} reading the batch request") from None
    try:
        req = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise LaneRefusal("REQUEST_INVALID", "batch_request.json is not valid JSON") from None
    if not isinstance(req, dict):
        raise LaneRefusal("REQUEST_INVALID", "batch_request.json must be a JSON object")
    return req


def validate_lane_request(req: Mapping[str, Any], *, film_project: Path, job_dir: Path, account_id: str
                          ) -> List[Dict[str, Any]]:
    """Muse-side half of the lane contract. Raises ``LaneRefusal``; returns the slots in request order."""
    if req.get("contract") != CONTRACT:
        raise LaneRefusal("REQUEST_INVALID", f"contract must be {CONTRACT!r}")
    kind = req.get("kind")
    if kind not in SLOTS_MAX:
        raise LaneRefusal("REQUEST_INVALID", f"kind must be one of {sorted(SLOTS_MAX)}")
    for key in ("film_id", "wave_id", "batch_id", "muse_tag", "muse_commit", "runtime_manifest_sha256"):
        if not _nonempty_str(req.get(key)):
            raise LaneRefusal("REQUEST_INVALID", f"{key} must be a non-empty string")
    if req.get("account_id") != account_id:
        raise LaneRefusal("ACCOUNT_MISMATCH", "request account_id differs from --account")
    lease = req.get("lease")
    if not isinstance(lease, dict) or not _nonempty_str(lease.get("lease_key")) or not _is_int(lease.get("epoch")):
        raise LaneRefusal("REQUEST_INVALID", "lease must carry lease_key and an integer epoch")
    batch_id = req["batch_id"]
    if Path(job_dir).name != batch_id:
        raise LaneRefusal("BATCH_ID_MISMATCH", "batch_id differs from the job dir name")
    expected = (Path(film_project) / "jobs" / batch_id)
    if Path(job_dir).resolve() != expected.resolve():
        raise LaneRefusal("JOB_DIR_MISMATCH", "the job dir must be <film-project>/jobs/<batch_id>")
    slots = req.get("slots")
    if not isinstance(slots, list) or not slots:
        raise LaneRefusal("REQUEST_INVALID", "slots must be a non-empty list")
    if len(slots) > SLOTS_MAX[kind]:
        raise LaneRefusal("TOO_MANY_SLOTS", f"a {kind} batch holds at most {SLOTS_MAX[kind]} slots")
    seen: Dict[str, set] = {k: set() for k in ("slot_id", "child_key", "request_id")}
    for i, slot in enumerate(slots):
        if not isinstance(slot, dict):
            raise LaneRefusal("REQUEST_INVALID", f"slots[{i}] must be an object")
        for key in ("slot_id", "child_key", "shot_id", "input_digest", "request_id"):
            if not _nonempty_str(slot.get(key)):
                raise LaneRefusal("REQUEST_INVALID", f"slots[{i}].{key} must be a non-empty string")
        for key in ("shot_version", "take_index"):
            if not _is_int(slot.get(key)):
                raise LaneRefusal("REQUEST_INVALID", f"slots[{i}].{key} must be an integer")
        if not _SLOT_ID_RE.match(slot["slot_id"]):
            raise LaneRefusal("REQUEST_INVALID", f"slots[{i}].slot_id is not a safe file stem")
        if "prompt_suffix" in slot and (kind != "video" or not _nonempty_str(slot["prompt_suffix"])):
            raise LaneRefusal("REQUEST_INVALID", f"slots[{i}].prompt_suffix is a non-empty string on video slots only")
        rebind = slot.get("rebind_of")
        if rebind is not None and not (isinstance(rebind, dict) and _nonempty_str(rebind.get("batch_id"))
                                       and _nonempty_str(rebind.get("request_id"))):
            raise LaneRefusal("REQUEST_INVALID", f"slots[{i}].rebind_of must be null or {{batch_id, request_id}}")
        for key, bucket in seen.items():
            if slot[key] in bucket:
                raise LaneRefusal("DUPLICATE_IDENTITY", f"duplicate {key} in the batch")
            bucket.add(slot[key])
    versions = set()
    for slot in slots:
        ident = (slot["shot_id"], slot["shot_version"])
        if ident in versions:
            raise LaneRefusal("TWO_TAKES_OF_VERSION", "two takes of one shot version in one batch")
        versions.add(ident)
    if len({s["shot_id"] for s in slots}) != len(slots):
        raise LaneRefusal("DUPLICATE_SHOT", "one shot appears twice in a batch (results are keyed by shot)")
    return [dict(s) for s in slots]


def attempt_payload(req: Mapping[str, Any], film_project: Path) -> Dict[str, Any]:
    """The ``lane record-attempt`` payload (schema in ``lane_ledger``). No token, no lease."""
    return {
        "muse_film": str(Path(film_project).resolve()),
        "film_id": req["film_id"],
        "wave_id": req["wave_id"],
        "batch_id": req["batch_id"],
        "account_id": req["account_id"],
        "slots": [
            {"slot_id": s["slot_id"], "child_key": s["child_key"], "shot_id": s["shot_id"],
             "shot_version": s["shot_version"], "take_index": s["take_index"], "input_digest": s["input_digest"],
             "request_id": s["request_id"], "rebind_of": s.get("rebind_of")}
            for s in req["slots"]
        ],
    }


def job_dir_started(job_dir: Path) -> Optional[str]:
    """A job dir is single-use: the first run that reached the send step (or wrote a result) owns it."""
    job_dir = Path(job_dir)
    for name in (LANE_RESULT_NAME, BATCHES_DIR, LEDGER_NAME):
        if (job_dir / name).exists():
            return name
    return None


# ---------------------------------------------------------------------------------------------------------------------
# files


def write_json_durable(path: Path, payload: Any) -> None:
    """tmp file in the same dir, flush + fsync, ``os.replace``; the directory is synced where the OS allows it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    data = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class BatchLock:
    """Private per-batch lock beside the job dir (``<film>/jobs/.<batch_id>.lock``). It is NOT the project-wide
    ``.autoprod.lock`` (lanes of one film run in parallel) and is the only Muse lock held across the bridge call."""

    def __init__(self, film_project: Path, batch_id: str):
        self._lock = SessionLock(Path(film_project) / "jobs", session_tag="lane_videos")
        self._lock.lock_path = Path(film_project) / "jobs" / f".{batch_id}.lock"

    def __enter__(self) -> "BatchLock":
        self._lock.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._lock.release()


# ---------------------------------------------------------------------------------------------------------------------
# strict per-slot classifier


def _load_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _probe(path: Path) -> Dict[str, Any]:
    try:
        info, err = _lazy("FilmQCEngine").probe_clip(path)
    except Exception as exc:  # ffprobe missing etc.: evidence only, never a custody decision
        return {"probe": None, "probe_error": type(exc).__name__}
    if not info:
        return {"probe": None, "probe_error": str(err or "probe failed")[:200]}
    return {"probe": {k: info.get(k) for k in ("width", "height", "fps", "duration", "codec", "has_audio")},
            "probe_error": None}


def _child(slot: Mapping[str, Any], custody: str, reason: str, evidence: Optional[Dict[str, Any]] = None
           ) -> Dict[str, Any]:
    return {"slot_id": slot["slot_id"], "child_key": slot["child_key"], "request_id": slot["request_id"],
            "custody": custody, "reason": reason, "evidence": evidence or {}}


def uniform_children(slots: List[Mapping[str, Any]], custody: str, reason: str,
                     evidence: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return [_child(s, custody, reason, dict(evidence or {})) for s in slots]


def load_stills_inputs(job_dir: Path, slots: List[Mapping[str, Any]], batch_id: str
                       ) -> Optional[Dict[str, Dict[str, Any]]]:
    """``{slot_id: {prompt, aspect_ratio, refs: [Path]}}`` from the job dir's ``stills_inputs.json``, or None when it is
    missing, unreadable, of another batch, lacks a slot, or a frozen reference is missing or no longer matches its
    sha256. Read before any send: None means the batch is refused NOT_SENT."""
    data = _load_json(Path(job_dir) / STILLS_INPUTS_NAME)
    if not isinstance(data, dict) or data.get("batch_id") != batch_id or not isinstance(data.get("slots"), dict):
        return None
    out: Dict[str, Dict[str, Any]] = {}
    for slot in slots:
        e = data["slots"].get(slot["slot_id"])
        if not isinstance(e, dict):
            return None
        prompt, aspect, refs, shas = e.get("prompt"), e.get("aspect_ratio"), e.get("refs"), e.get("ref_sha256")
        if (not isinstance(prompt, str) or not prompt.strip() or not isinstance(aspect, str)
                or not isinstance(refs, list) or not isinstance(shas, list) or len(refs) != len(shas)):
            return None
        paths: List[Path] = []
        for ref, want in zip(refs, shas):
            if not isinstance(ref, str) or not isinstance(want, str):
                return None
            path = Path(ref)
            try:
                if not path.is_file() or sha256_file(path) != want:
                    return None
            except OSError:
                return None
            paths.append(path)
        out[slot["slot_id"]] = {"prompt": prompt, "aspect_ratio": aspect, "refs": paths}
    return out


def _output_files(folder: Path, exts: Tuple[str, ...]) -> List[Path]:
    """Sorted output files (case-insensitive extension match) under ``folder``; [] when it is not a directory."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in exts)


def _as_list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else []


def own_result_zip_name(batch_id: str, kind: str) -> str:
    """The result zip a batch downloads (same names as ``late_result.result_zip_name``, which imports this module)."""
    return f"{batch_id}_kf_result.zip" if kind == "stills" else f"{batch_id}_result.zip"


def _slot_accepts_shot_id(slot: Mapping[str, Any], rec_shot_id: Any, kind: str = "video") -> bool:
    """True when ``rec_shot_id`` matches ``slot['shot_id']`` (or is None), or — in a ``stills`` batch whose
    ``slot['shot_id']`` is ``KF_<stem>`` — matches the underlying shot stem ``<stem>`` (Muse VM agents frequently write
    ``shot_id: "SHOT_006_CH01"`` alongside ``slot_id: "KF_SHOT_006_CH01"``)."""
    want = slot.get("shot_id")
    if rec_shot_id in (None, want):
        return True
    if kind == "stills" and isinstance(want, str) and want.startswith("KF_") and len(want) > 3:
        return rec_shot_id == want[3:]
    return False


def _batch_item_key(item: Mapping[str, Any], slots: Optional[List[Mapping[str, Any]]], kind: str = "video") -> str:
    """The slot key of one batch-receipt item. Legacy items name ``slot_id`` or ``output_file``. The drifted Muse schema
    (``{file, shot_id, request_id, status, sha256}``, gpt1min 2026-11-25) names only ``file``: its stem is the key, and
    the caller still checks request_id / shot_id / sha256 against the slot. An item with no name at all gets a slot only
    when exactly one slot of this request has its request_id (and its shot_id, when given); otherwise '' (unknown)."""
    for name in (item.get("output_file"), item.get("file")):
        if isinstance(name, str) and name:
            return str(item.get("slot_id") or Path(name).stem)
    if item.get("slot_id"):
        return str(item["slot_id"])
    rid = item.get("request_id")
    if not rid or not slots:
        return ""
    hits = [s for s in slots if s.get("request_id") == rid and _slot_accepts_shot_id(s, item.get("shot_id"), kind)]
    return str(hits[0]["slot_id"]) if len(hits) == 1 else ""


def _receipt_items(extract_dir: Path, batch_id: str, kind: str = "video",
                   slots: Optional[List[Mapping[str, Any]]] = None) -> Tuple[Dict[str, List[Tuple[str, Dict[str, Any]]]],
                                                                          List[Tuple[str, Dict[str, Any]]], List[str], List[str]]:
    """Returns (per-slot receipts by slot id [(kind, item)], failure records [(kind, item)], unreadable file names,
    names of batch receipts whose top-level batch_id is another batch). The item kind is 'slot' for a
    ``<slot_id>_receipt.json`` file and 'batch' for an item of a batch receipt (keyed by ``_batch_item_key``)."""
    by_slot: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    failures: List[Tuple[str, Dict[str, Any]]] = []
    bad: List[str] = []
    foreign: List[str] = []
    for jf in sorted(extract_dir.rglob("*receipt*.json")):
        data = _load_json(jf)
        if not isinstance(data, dict):
            bad.append(jf.name)
            continue
        # A batch receipt: the video one lists "shots"; a stills batch also has kf_receipt.json listing "keyframes".
        if jf.name in BATCH_RECEIPT_NAMES[kind] or any(isinstance(data.get(g), list) for g in _BATCH_OK_GROUPS[kind]):
            if data.get("batch_id") not in (None, batch_id):   # whatever its entries say, it is not this batch's receipt
                foreign.append(jf.name)
            for item in [i for g in _BATCH_OK_GROUPS[kind] for i in _as_list(data.get(g))]:
                if isinstance(item, dict):
                    item = {"batch_id": data.get("batch_id"), **item}
                    key = _batch_item_key(item, slots, kind)
                    by_slot.setdefault(key, []).append(("batch", item))
            for item in [i for g in _BATCH_FAILED_GROUPS[kind] for i in _as_list(data.get(g))]:
                if isinstance(item, dict):
                    failures.append(("batch", {"batch_id": data.get("batch_id"), **item}))
            continue
        stem = jf.stem[:-len("_receipt")] if jf.stem.endswith("_receipt") else jf.stem
        key = str(data.get("slot_id") or stem)
        by_slot.setdefault(key, []).append(("slot", data))
    return by_slot, failures, bad, foreign


def map_foreign_clips(slots: List[Mapping[str, Any]], clips: Mapping[str, List[Path]],
                      receipts: Mapping[str, List[Tuple[str, Dict[str, Any]]]], batch_id: str,
                      skip_stems: Iterable[str] = (), kind: str = "video") -> Dict[str, Path]:
    """``{slot_id: clip path}`` for clips whose file stem is NOT a slot id (a VM agent that named its outputs by index).
    A clip maps to slot X ONLY when every one of these holds; anything else is left unmapped (and so stays unknown):
      - the clip is the only file of that name and exactly one per-slot receipt file names it (``output_file``);
      - every batch-receipt item that names the same file agrees with that receipt (slot, request, sha256);
      - that receipt has this batch_id, slot_id X (a slot of this request), X's request_id (and its shot_id, if given)
        and sha256 == the clip's real sha256;
      - X has no clip of its own name, no other clip maps to X, and no other receipt item claims X.
    Nothing is renamed or moved: the caller records the real file as the slot's clip."""
    by_slot = {s["slot_id"]: s for s in slots}
    skip = set(skip_stems)
    by_name: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for items in receipts.values():
        for kind, item in items:
            of = item.get("output_file")
            if isinstance(of, str) and of:
                by_name.setdefault(Path(of).name, []).append((kind, item))
    found: Dict[str, List[Path]] = {}
    for stem, paths in clips.items():
        if stem in by_slot or stem in skip or len(paths) != 1:
            continue
        path = paths[0]
        named = by_name.get(path.name, [])
        own = [i for k, i in named if k == "slot"]
        if len(own) != 1:
            continue
        rec = own[0]
        sid = rec.get("slot_id")
        slot = by_slot.get(sid) if isinstance(sid, str) else None
        if slot is None or rec.get("batch_id") != batch_id or rec.get("request_id") != slot["request_id"]:
            continue
        if not _slot_accepts_shot_id(slot, rec.get("shot_id"), kind):
            continue
        if any((i.get("slot_id"), i.get("request_id"), str(i.get("sha256") or "").lower())
               != (sid, rec.get("request_id"), str(rec.get("sha256") or "").lower())
               for k, i in named if k == "batch"):
            continue
        try:
            have = sha256_file(path)
        except OSError:
            continue
        if not rec.get("sha256") or str(rec["sha256"]).lower() != have:
            continue
        found.setdefault(sid, []).append(path)
    out: Dict[str, Path] = {}
    for sid, paths in found.items():
        if len(paths) != 1 or sid in clips:
            continue
        claims = receipts.get(sid, [])
        if any(Path(str(i.get("output_file") or "")).name != paths[0].name for _k, i in claims):
            continue
        if len([1 for k, _i in claims if k == "slot"]) != 1 or len([1 for k, _i in claims if k == "batch"]) > 1:
            continue
        out[sid] = paths[0]
    return out


# V6: Muse normalises a first frame to 1280x720, so a larger still (~2048x1152) is dead weight on disk. The producer
# downscales a still it received (Lanczos, PNG, 16:9 only) before classification. Set False to keep Muse's images as is.
KEYFRAME_DOWNSCALE_ENABLED = True
KEYFRAME_TARGET_SIZE = (1280, 720)
_ASPECT_16_9_TOLERANCE = 0.01


def _receipt_item_names(item: Mapping[str, Any], doc_stem: str) -> set:
    """Names an item of a receipt file can be found under: output file stem, slot id, kf id, the file's own stem."""
    names = {str(item[k]) for k in ("slot_id", "kf_id") if item.get(k)}
    if item.get("output_file"):
        names.add(Path(str(item["output_file"])).stem)
    if not names:
        names.add(doc_stem[:-len("_receipt")] if doc_stem.endswith("_receipt") else doc_stem)
    return names


def _receipt_items_for(doc: Any, doc_stem: str, stem: str) -> List[Dict[str, Any]]:
    """The dicts of one parsed receipt document that carry a sha256 and name ``stem``."""
    found: List[Dict[str, Any]] = []
    if not isinstance(doc, dict):
        return found
    groups = [doc] if "sha256" in doc and not isinstance(doc.get("keyframes"), list) else []
    for g in ("keyframes", "shots"):
        groups += [i for i in _as_list(doc.get(g)) if isinstance(i, dict)]
    for item in groups:
        if item.get("sha256") and stem in _receipt_item_names(item, doc_stem):
            found.append(item)
    return found


def downscale_keyframes(batch_dir: Path) -> Dict[str, Any]:
    """Downscale each received still larger than ``KEYFRAME_TARGET_SIZE`` (PNG only, 16:9 only), then rewrite its sha256
    in every receipt item that names it (the old value is kept as ``original_sha256``) so the receipt check of
    ``classify_children`` and of intake still holds. Only an image whose bytes equal its receipt sha256 is touched; a
    failure leaves that image as Muse sent it. Returns ``{"resized": [...], "errors": [...]}``; never raises."""
    out: Dict[str, Any] = {"resized": [], "errors": []}
    if not KEYFRAME_DOWNSCALE_ENABLED:
        return out
    try:
        from PIL import Image
        extract_dir = Path(batch_dir) / OUTPUT_FOLDER["stills"]
        ok_list, excluded = BatchPackager.read_integrity_failed(Path(batch_dir))
        if not ok_list or not extract_dir.is_dir():
            return out
        tw, th = KEYFRAME_TARGET_SIZE
        for img in sorted(extract_dir.rglob("*.png")):
            if img.name in excluded:
                continue
            tmp = img.with_name(f".{img.name}.tmp.{os.getpid()}")
            try:
                with Image.open(img) as im:
                    w, h = im.size
                    if (w <= tw and h <= th) or abs(w / h - 16 / 9) > (16 / 9) * _ASPECT_16_9_TOLERANCE:
                        continue
                    work = im if im.mode in ("RGB", "RGBA", "L", "LA") else im.convert(
                        "RGBA" if "transparency" in im.info or "A" in im.getbands() else "RGB")
                    work.resize((tw, th), Image.LANCZOS).save(tmp, format="PNG")
                old_sha = sha256_file(img)
                docs: List[Tuple[Path, Any, List[Dict[str, Any]]]] = []
                for jf in sorted(extract_dir.rglob("*receipt*.json")):
                    doc = _load_json(jf)
                    items = _receipt_items_for(doc, jf.stem, img.stem)
                    if items:
                        docs.append((jf, doc, items))
                matched = [i for _, _, items in docs for i in items]
                if not matched or any(str(i["sha256"]).lower() != old_sha for i in matched):
                    continue   # not proven to be what Muse's receipt describes: leave it alone
                new_sha = sha256_file(tmp)
                for _, _, items in docs:
                    for i in items:
                        i["original_sha256"] = i["sha256"]
                        i["sha256"] = new_sha
                        i["downscaled_from"] = f"{w}x{h}"
                os.replace(tmp, img)
                for jf, doc, _ in docs:
                    write_json_durable(jf, doc)
                out["resized"].append(img.name)
            except Exception as exc:   # one bad image must not stop the batch or change its custody
                out["errors"].append(f"{img.name}: {type(exc).__name__}: {str(exc)[:120]}")
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
    except Exception as exc:
        out["errors"].append(f"{type(exc).__name__}: {str(exc)[:120]}")
    return out


IDENTITY_FROM_CONTENT = "content_hashes"
IDENTITY_FROM_SLOT_HANDOFF = "slot_handoff_hashes"
_CONTENT_OK_STATUSES = ("ok", "success", "succeeded")


def lane_stability_on(film: Path) -> bool:
    """``story_bible.json`` world_rules.lane_stability_v1 is JSON ``true``; unreadable = off."""
    bible = _load_json(Path(film) / "story_bible.json")
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get("lane_stability_v1") is True


def _handoff_expected(data: bytes, slot: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """``(prompt_sha256, first_frame_sha256)`` the dispatched handoff zip holds for this slot's request, recomputed from
    the zip's own prompt and first-frame bytes. None when the zip does not say exactly that."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            hits = []
            for name in z.namelist():
                if name.startswith("shots/") and name.endswith("/request.json"):
                    doc = json.loads(z.read(name).decode("utf-8"))
                    if doc.get("request_id") == slot["request_id"]:
                        hits.append((name[:-len("request.json")], doc))
            if len(hits) != 1:
                return None
            folder, doc = hits[0]
            if doc.get("slot_id") != slot["slot_id"] or doc.get("shot_id") != slot["shot_id"]:
                return None
            frame = doc["first_frame"]
            prompt = hashlib.sha256(z.read(folder + "prompt.txt")).hexdigest()
            image = hashlib.sha256(z.read(folder + str(frame["path"]))).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
        return None
    return (prompt, image) if (doc.get("prompt_sha256"), frame.get("sha256")) == (prompt, image) else None


def _content_hash_identity(slot: Mapping[str, Any], batch_dir: Path, batch_id: str, extract_dir: Path,
                           slot_items: List[Dict[str, Any]], batch_items: List[Dict[str, Any]],
                           fail_items: List[Dict[str, Any]], paths: List[Path]) -> Optional[Dict[str, Any]]:
    """W8 (ship1 D51): the Muse agent wrote receipts with no ``request_id`` anywhere. The slot receipt, with the slot's
    identity and the clip sha filled in, only when content hashes prove it: both receipts name this batch and shot and
    succeeded; the batch receipt's ``input.handoff_sha256`` is the dispatched zip's; both carry the prompt and first
    frame sha256 that zip holds for this slot's request; the clip's sha256 is the batch item's. None = not proven, and
    the normal rules hold the slot. A ``request_id`` that is present is never overridden."""
    sid = slot["slot_id"]
    if len(slot_items) != 1 or len(batch_items) != 1 or len(paths) != 1 or fail_items:
        return None
    own, row, clip = slot_items[0], batch_items[0], paths[0]
    if clip.name != f"{sid}.mp4":
        return None
    for rec in (own, row):
        if (rec.get("request_id") is not None or rec.get("batch_id") != batch_id
                or rec.get("shot_id") != slot["shot_id"] or rec.get("slot_id") not in (None, sid)
                or str(rec.get("status") or "").lower() not in _CONTENT_OK_STATUSES
                or (rec.get("output_file") is not None and Path(str(rec["output_file"])).name != clip.name)):
            return None
    docs = [d for d in (_load_json(p) for p in extract_dir.rglob("*receipt*.json"))
            if isinstance(d, dict) and any(isinstance(d.get(g), list) for g in _BATCH_OK_GROUPS["video"])]
    if len(docs) != 1 or docs[0].get("batch_id") != batch_id:
        return None
    sent = docs[0].get("input")
    handoff = Path(batch_dir) / f"{batch_id}_handoff.zip"
    if not isinstance(sent, dict) or (sent.get("handoff_zip") is not None
                                      and Path(str(sent["handoff_zip"])).name != handoff.name):
        return None
    try:
        data = handoff.read_bytes()
        have = sha256_file(clip)
    except OSError:
        return None
    if sent.get("handoff_sha256") != hashlib.sha256(data).hexdigest():
        return None
    expected = _handoff_expected(data, slot)
    if expected is None or any((r.get("prompt_sha256"), r.get("first_frame_sha256")) != expected for r in (own, row)):
        return None
    verified = own.get("verification")
    claimed = [own.get("sha256"), verified.get("sha256") if isinstance(verified, dict) else None]
    if row.get("sha256") != have or any(c not in (None, have) for c in claimed):
        return None
    return {**own, "request_id": slot["request_id"], "slot_id": sid, "sha256": have}


def _slot_handoff_hash_identity(slot: Mapping[str, Any], batch_dir: Path, batch_id: str, extract_dir: Path,
                                slot_items: List[Dict[str, Any]], batch_items: List[Dict[str, Any]],
                                fail_items: List[Dict[str, Any]], paths: List[Path]) -> Optional[Dict[str, Any]]:
    """D52 (batch 5ad0cc6f52ac): the Muse VM agent omitted ``request_id`` in ``<slot_id>_receipt.json`` and
    ``batch_receipt.json`` while writing ``snapshot_id``, ``prompt_sha256``, ``first_frame_sha256``, and ``sha256``
    directly into ``<slot_id>_receipt.json`` and matching ``sha256`` in ``batch_receipt.json``. Proven fail-closed only
    when neither receipt claims another ``request_id``, ``own`` carries a non-empty ``snapshot_id`` and top-level
    ``sha256`` equal to the clip's and batch row's, and ``(prompt_sha256, first_frame_sha256)`` matches the dispatched
    ``handoff.zip`` entry for ``slot['request_id']``."""
    sid = slot["slot_id"]
    if len(slot_items) != 1 or len(batch_items) != 1 or len(paths) != 1 or fail_items:
        return None
    own, row, clip = slot_items[0], batch_items[0], paths[0]
    if clip.name != f"{sid}.mp4":
        return None
    snap = own.get("snapshot_id")
    if not (isinstance(snap, str) and snap.strip()) or not isinstance(own.get("sha256"), str):
        return None
    if own.get("batch_id") != batch_id or row.get("batch_id") not in (None, batch_id):
        return None
    for rec in (own, row):
        if (rec.get("request_id") is not None
                or rec.get("shot_id") != slot["shot_id"] or rec.get("slot_id") not in (None, sid)
                or str(rec.get("status") or "").lower() not in _CONTENT_OK_STATUSES
                or (rec.get("output_file") is not None and Path(str(rec["output_file"])).name != clip.name)):
            return None
    docs = [d for d in (_load_json(p) for p in extract_dir.rglob("*receipt*.json"))
            if isinstance(d, dict) and any(isinstance(d.get(g), list) for g in _BATCH_OK_GROUPS["video"])]
    if len(docs) != 1 or docs[0].get("batch_id") != batch_id:
        return None
    handoff = Path(batch_dir) / f"{batch_id}_handoff.zip"
    try:
        if handoff.is_symlink():
            return None
        data = handoff.read_bytes()
        have = sha256_file(clip)
    except OSError:
        return None
    expected = _handoff_expected(data, slot)
    if expected is None or (own.get("prompt_sha256"), own.get("first_frame_sha256")) != expected:
        return None
    if row.get("prompt_sha256") not in (None, expected[0]) or row.get("first_frame_sha256") not in (None, expected[1]):
        return None
    verified = own.get("verification")
    claimed = [own.get("sha256"), verified.get("sha256") if isinstance(verified, dict) else None]
    if row.get("sha256") != have or own.get("sha256") != have or any(c not in (None, have) for c in claimed):
        return None
    return {**own, "request_id": slot["request_id"], "slot_id": sid, "sha256": have}


def classify_children(slots: List[Mapping[str, Any]], batch_dir: Path, batch_id: str,
                      shots_by_id: Optional[Mapping[str, Any]] = None,
                      kind: str = "video", content_identity: bool = False
                      ) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Custody per slot from the files on disk. RESULT needs an exact receipt (batch_id, request_id, shot_id, slot_id)
    and clip sha256 == receipt sha256. ``kind`` picks the output folder and file types (video: verified_clips/*.mp4,
    stills: keyframes/*.png|jpg|webp); the custody rules are the same. ``content_identity`` (lane_stability_v1, video):
    receipts with no request_id at all may be attributed by content hashes (``_content_hash_identity``).
    Returns (children, batch-level problems)."""
    batch_dir = Path(batch_dir)
    extract_dir = batch_dir / OUTPUT_FOLDER[kind]
    exts = OUTPUT_EXTS[kind]
    problems: List[str] = []
    slot_ids = {s["slot_id"] for s in slots}

    ok_list, excluded = BatchPackager.read_integrity_failed(batch_dir)
    excluded_stems = {Path(n).stem for n in excluded} | {n for n in excluded}
    quarantined = {p.stem for p in _output_files(batch_dir / "integrity_failed", exts)}
    clips: Dict[str, List[Path]] = {}
    for p in _output_files(extract_dir, exts):
        clips.setdefault(p.stem, []).append(p)
    receipts, failures, bad_receipts, foreign = (_receipt_items(extract_dir, batch_id, kind, slots) if extract_dir.is_dir()
                                                 else ({}, [], [], []))

    if not ok_list:
        problems.append(f"{INTEGRITY_FAILED_FILE} is unreadable: the whole batch is untrusted")
        return uniform_children(slots, CUSTODY_AMBIGUOUS, "INTEGRITY_LIST_UNREADABLE"), problems
    if foreign:
        problems.append("batch receipt(s) of another batch: " + ", ".join(foreign[:5]))
        return uniform_children(slots, CUSTODY_AMBIGUOUS, "RECEIPT_CONFLICT"), problems
    mapped = map_foreign_clips(slots, clips, receipts, batch_id, excluded_stems | quarantined, kind=kind)
    mapped_stems = {p.stem for p in mapped.values()}
    unknown = sorted((set(clips) | set(receipts)) - slot_ids - excluded_stems - quarantined - mapped_stems)
    if unknown:
        problems.append("unknown slot(s) in the result: " + ", ".join(unknown[:5]))
        return uniform_children(slots, CUSTODY_AMBIGUOUS, "UNKNOWN_SLOT_IN_RESULT",
                                {"unknown_slots": unknown[:10]}), problems
    if bad_receipts:
        problems.append("unreadable receipt file(s): " + ", ".join(bad_receipts[:5]))

    out: List[Dict[str, Any]] = []
    for slot in slots:
        sid = slot["slot_id"]
        ev: Dict[str, Any] = {}
        if sid in excluded_stems or sid in quarantined:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "INTEGRITY_FAILED",
                              {"integrity": "INTEGRITY_FAILED", "quarantined": sid in quarantined}))
            continue
        paths = clips.get(sid, [])
        if not paths and sid in mapped:
            paths = [mapped[sid]]
            ev["mapped_from"] = mapped[sid].name
        items = receipts.get(sid, [])
        slot_items = [i for k, i in items if k == "slot"]
        batch_items = [i for k, i in items if k == "batch"]
        fail_items = [i for k, i in failures
                      if i.get("slot_id") == sid or (i.get("request_id") == slot["request_id"])
                      or (i.get("shot_id") is not None and _slot_accepts_shot_id(slot, i.get("shot_id"), kind)
                          and not i.get("request_id") and not i.get("slot_id"))]
        if len(paths) > 1:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "DUPLICATE_CLIP", {"count": len(paths)}))
            continue
        if len(slot_items) > 1 or len(batch_items) > 1:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "DUPLICATE_RECEIPT", {"count": len(items)}))
            continue
        item = slot_items[0] if slot_items else (batch_items[0] if batch_items else None)
        if content_identity and kind == "video":
            proven = _content_hash_identity(slot, batch_dir, batch_id, extract_dir, slot_items, batch_items,
                                            fail_items, paths)
            if proven is not None:
                item, slot_items, batch_items = proven, [proven], [proven]
                ev["identity_from"] = IDENTITY_FROM_CONTENT
        if item is not None and item.get("request_id") is None and kind == "video":
            proven_sh = _slot_handoff_hash_identity(slot, batch_dir, batch_id, extract_dir, slot_items, batch_items,
                                                    fail_items, paths)
            if proven_sh is not None:
                item, slot_items, batch_items = proven_sh, [proven_sh], [proven_sh]
                ev["identity_from"] = IDENTITY_FROM_SLOT_HANDOFF
        if item is not None and slot_items and batch_items:
            a, b = slot_items[0], batch_items[0]
            if ((a.get("request_id"), a.get("sha256")) != (b.get("request_id"), b.get("sha256"))
                    or b.get("batch_id") != batch_id or not _slot_accepts_shot_id(slot, b.get("shot_id"), kind)):   # a batch receipt of another batch contradicts the slot
                out.append(_child(slot, CUSTODY_AMBIGUOUS, "RECEIPT_CONFLICT"))
                continue
        if item is None and not paths:
            exact = [f for f in fail_items if f.get("request_id") == slot["request_id"]
                     and f.get("batch_id") == batch_id]
            if exact:
                # no item means no per-slot receipt (item is the slot receipt when there is one), and intake holds a
                # FAILED_TERMINAL without exactly one <slot_id>_receipt.json: the lane must not claim it either
                reason = str(exact[0].get("reason") or exact[0].get("error") or "FAILED")[:200]
                out.append(_child(slot, CUSTODY_AMBIGUOUS, "RECEIPT_MISSING", {"failure": reason}))
            else:
                out.append(_child(slot, CUSTODY_AMBIGUOUS, "NO_RESULT_IN_BATCH"))
            continue
        if item is None:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "NO_RECEIPT"))
            continue
        if item.get("request_id") != slot["request_id"]:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "REQUEST_ID_MISMATCH"))
            continue
        if item.get("batch_id") != batch_id:
            # D18: a slot receipt WITHOUT a batch_id is attributable when the batch receipt positively names this batch
            # for the slot (already checked above: a batch item of another batch is a RECEIPT_CONFLICT). A different
            # batch_id, or no batch receipt to vouch for it, stays a mismatch.
            vouched = (item.get("batch_id") is None and bool(slot_items) and bool(batch_items)
                       and batch_items[0].get("batch_id") == batch_id)
            source = "batch_receipt"
            if not vouched and item.get("batch_id") is None and slot_items:
                # D18b: a FAILED slot is listed only in the batch receipt's failed_shots, never in its shots, so it has
                # no batch item. The same rule as the exact check above vouches for it: that fail item names this slot's
                # request AND this batch, and the slot receipt itself says failed (an "ok" slot receipt with a failed
                # batch entry is a contradiction and stays held). A non-None foreign batch_id never reaches this.
                failed_here = str(item.get("status") or "ok").lower() in _FAILED_STATUSES
                vouched = failed_here and any(f.get("request_id") == slot["request_id"] and f.get("batch_id") == batch_id
                                              for f in fail_items)
                source = "batch_receipt_failed_shots"
            if not vouched:
                out.append(_child(slot, CUSTODY_AMBIGUOUS, "BATCH_ID_MISMATCH"))
                continue
            ev["batch_id_from"] = source
        if not _slot_accepts_shot_id(slot, item.get("shot_id"), kind):
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "SHOT_ID_MISMATCH"))
            continue
        if item.get("slot_id") not in (None, sid):
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "SLOT_ID_MISMATCH"))
            continue
        if not slot_items:
            # a batch_receipt entry cannot stand in for the per-slot file: intake needs exactly one <slot_id>_receipt.json
            # for a RESULT and for a FAILED_TERMINAL alike, so this guard comes before both
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "RECEIPT_MISSING"))
            continue
        status = str(item.get("status") or "ok").lower()
        if status in _FAILED_STATUSES:
            reason = str(item.get("reason") or item.get("error") or status)[:200]
            out.append(_child(slot, CUSTODY_FAILED, reason, {**ev, "failure": reason}))
            continue
        if not paths:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "CLIP_MISSING"))
            continue
        want = str(item.get("sha256") or "").lower()
        if not want:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "NO_RECEIPT_SHA"))
            continue
        try:
            have = sha256_file(paths[0])
        except OSError:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "CLIP_UNREADABLE"))
            continue
        if have != want:
            out.append(_child(slot, CUSTODY_AMBIGUOUS, "SHA_MISMATCH", {"integrity": "INTEGRITY_FAILED"}))
            continue
        ev = {**ev, "clip": str(paths[0]), "sha256": have, "bytes": paths[0].stat().st_size,
              **(_probe(paths[0]) if kind == "video" else {})}
        out.append(_child(slot, CUSTODY_RESULT, "RESULT_RECEIVED", ev))
    return out, problems


def design_marks(entries: Iterable[Mapping[str, Any]], film: Path) -> Dict[str, str]:
    """``{slot_id: reason}`` for every OUTSTANDING job-dir entry whose shot is gone from, or no longer renders as it
    did in, the LIVE film manifest. A manifest that cannot be read proves nothing and marks nothing. The entry's
    fingerprint is compared under both simulate values: only a match with neither is a design change."""
    try:
        shots = load_shots(film)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    marks: Dict[str, str] = {}
    for e in entries:
        if not isinstance(e, dict) or e.get("status") not in _OUTSTANDING or e.get(INELIGIBLE_KEY):
            continue
        mark = design_mark(shots, e.get("shot_id"), e.get("fingerprint"))
        if mark:
            marks[e["slot_id"]] = mark
    return marks


def mark_outstanding_design_changes(job_dir: Path, film: Path) -> Dict[str, str]:
    """Persist the marks of ``design_marks`` on a job dir that an earlier run left behind (caller holds the batch lock):
    into the job-dir ledger entry (status unchanged, still blocking) and, when one exists, the ``lane_result.json``
    child. Writes nothing when there is nothing to mark. Idempotent."""
    job_dir = Path(job_dir)
    ledger = _load_json(job_dir / LEDGER_NAME)
    if not isinstance(ledger, dict) or not isinstance(ledger.get("entries"), list):
        return {}
    marks = design_marks(ledger["entries"], film)
    if not marks:
        return {}
    for e in ledger["entries"]:
        if isinstance(e, dict) and e.get("slot_id") in marks:
            e[INELIGIBLE_KEY] = marks[e["slot_id"]]
    write_json_durable(job_dir / LEDGER_NAME, ledger)
    result = _load_json(job_dir / LANE_RESULT_NAME)
    if isinstance(result, dict) and isinstance(result.get("children"), list):
        for c in result["children"]:
            if isinstance(c, dict) and c.get("slot_id") in marks:
                c[INELIGIBLE_KEY] = marks[c["slot_id"]]
        write_json_durable(job_dir / LANE_RESULT_NAME, result)
    return marks


RECLASSIFY_STATUSES = ("COMPLETED", "INCOMPLETE")   # only a normally finished run may be recomputed
_CARRIED_KEYS = ("halt_publication", "broker_halt", "halted", "halt_file", "halt_cleared", "integrity_unpersisted",
                 "record", "stage", "broker", "late_result")
# A sent batch whose result never arrived in the wait window (L47) may be recomputed only with a late-result receipt.
LATE_RESULT_FROM = ("FAILED", "SUBMITTED_NO_RESULT")
LATE_RESULT_QUOTA_FROM = ("FAILED", QUOTA_OUT_REASON)


def is_late_result_recoverable(old: Mapping[str, Any], batch_dir: Optional[Path] = None) -> bool:
    """True when a failed batch may run late-result recovery/discovery or late reclassify:
    either FAILED/SUBMITTED_NO_RESULT, or FAILED/QUOTAEXCEEDEDEXCEPTION that actually entered Muse
    (at least one AMBIGUOUS child and, when ``batch_dir`` is given, a ``dispatch_receipt.json`` on disk)."""
    pair = (old.get("status"), old.get("reason"))
    if pair == LATE_RESULT_FROM:
        return True
    if pair != LATE_RESULT_QUOTA_FROM:
        return False
    children = old.get("children")
    if not isinstance(children, list) or not any(
        isinstance(c, Mapping) and c.get("custody") == CUSTODY_AMBIGUOUS for c in children
    ):
        return False
    if batch_dir is not None and not (Path(batch_dir) / "dispatch_receipt.json").is_file():
        return False
    return True
# Ledger statuses a late result may settle: sent and still waiting. RESULT_CORRUPT / RESOLVED / NOT_SENT stay as they are.
_LATE_SETTLES = ("PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE")


def _copy_durable(src: Path, dst: Path) -> None:
    """Byte-exact copy via tmp + fsync + ``os.replace`` (the copy is complete or absent, never partial)."""
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    with open(src, "rb") as fin, open(tmp, "wb") as fout:
        fout.write(fin.read())
        fout.flush()
        os.fsync(fout.fileno())
    os.replace(tmp, dst)


def _settle_late_entries(entries: List[Any], children: List[Mapping[str, Any]], batch_id: str,
                         late: Mapping[str, Any], prev_name: str, at: str) -> Tuple[List[Any], List[str]]:
    """The job-dir ledger entries after a late result: ``(entries, settled slot ids)``. An entry is settled the way the
    engine settles a result received in time, and only when it is of THIS batch, still waiting, unmarked, and its slot
    is RESULT in the new classification; the evidence goes into ``late_resolved``. Everything else is returned as is,
    so an unproven, failed or marked slot stays blocking."""
    proven = {c["slot_id"]: c for c in children if c["custody"] == CUSTODY_RESULT and not c.get(INELIGIBLE_KEY)}
    out: List[Any] = []
    settled: List[str] = []
    for e in entries:
        child = proven.get(e.get("slot_id")) if isinstance(e, dict) and e.get("batch_id") == batch_id else None
        if child is None or e.get("status") not in _LATE_SETTLES or e.get(INELIGIBLE_KEY):
            out.append(e)
            continue
        record = {"at": at, "from_status": e.get("status"), "from_reason": e.get("reason"), "batch_id": batch_id,
                  "result_zip": late.get("result_zip"), "result_zip_sha256": late.get("result_zip_sha256"),
                  "clip_sha256": (child.get("evidence") or {}).get("sha256"),
                  "recovered_at": late.get("recovered_at"), "prev_ledger": prev_name}
        out.append({**e, "status": "RESOLVED", "reason": "RESULT_RECEIVED", "result_eligible": True,
                    "resolved_at": at, "late_resolved": record})
        settled.append(str(child["slot_id"]))
    return out, settled


def _late_records(entries: List[Any], batch_id: str) -> List[Mapping[str, Any]]:
    return [e["late_resolved"] for e in entries if isinstance(e, dict) and e.get("batch_id") == batch_id
            and isinstance(e.get("late_resolved"), dict)]


def _check_late_ledger_consistency(entries: List[Any], batch_id: str, late: Mapping[str, Any]) -> None:
    """A ledger already settled by a late result of THIS batch (a crash between the two writes, or an earlier pass)
    must have been settled by the same result zip: two bodies of evidence for one batch are refused."""
    for rec in _late_records(entries, batch_id):
        if rec.get("result_zip_sha256") != late.get("result_zip_sha256"):
            raise LaneRefusal("RECLASSIFY_LATE_LEDGER_CONFLICT",
                              "the ledger was settled by a different result zip than the one now on disk")


def _reuse_recovered_at(entries: List[Any], batch_id: str, late: Mapping[str, Any]) -> Dict[str, Any]:
    """A rerun after a crash keeps the ``recovered_at`` already written into the ledger, so the ledger entries and
    ``lane_result.late_result`` cite one moment (same zip, checked by ``_check_late_ledger_consistency``)."""
    out = dict(late)
    for rec in _late_records(entries, batch_id):
        if rec.get("recovered_at"):
            out["recovered_at"] = rec["recovered_at"]
            break
    return out


def reclassify_job(job_dir: Path, *, film_project: Optional[Path] = None, now: Optional[float] = None,
                   late_result: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Recompute ``lane_result.json`` of a FINISHED job from the files on disk (``lane reclassify``). No network, no
    send, no bridge call: ``classify_children`` is the same classifier the run used (F2 maps an index-named clip to its
    slot only with exact receipt evidence). The previous result is kept byte-exact as
    ``lane_result.prev-<utc>.json`` BEFORE the new one replaces it atomically. Existing ``ineligible_reason`` marks
    (old result children and job-dir ledger entries) are carried over and keep the child AMBIGUOUS; nothing here
    clears or judges a mark. Without ``late_result`` the job-dir ledger is read, never written. Nothing is renamed,
    moved or deleted.

    Returns ``{"changed", "batch_id", "prev", "before", "after"}`` (before/after: ``{slot_id: [custody, reason]}``).
    ``late_result`` (``late_result.recover_job`` only): the receipt of a result zip fetched from the batch's own Muse
    chat after the run gave up waiting. It also admits a FAILED/SUBMITTED_NO_RESULT run and is recorded as
    ``lane_result.late_result``. Only then are the ledger entries of the slots now proven RESULT settled
    (``_settle_late_entries``), or qc-audit would refuse the recovered take as still unconfirmed. The old ledger is
    kept byte-exact as ``unconfirmed_submissions.prev-<utc>.json`` and the ledger is written BEFORE the result: a
    crash in between leaves the old children blocking the take, and the recovery can run again.

    Raises ``LaneRefusal`` when the job is not a finished, single-batch, un-halted run."""
    job_dir = Path(job_dir).resolve()
    req = load_request(job_dir / REQUEST_NAME)
    slots = [s for s in (req.get("slots") or []) if isinstance(s, dict)]
    need = ("slot_id", "child_key", "request_id", "shot_id")
    if not slots or any(k not in s for s in slots for k in need):
        raise LaneRefusal("RECLASSIFY_REQUEST_INVALID", "batch_request.json has no usable slots")
    batch_id = str(req.get("batch_id") or "")
    if not batch_id:
        raise LaneRefusal("RECLASSIFY_REQUEST_INVALID", "batch_request.json has no batch_id")
    kind = req.get("kind") or "video"
    if kind not in OUTPUT_FOLDER:
        raise LaneRefusal("RECLASSIFY_REQUEST_INVALID", f"batch_request.json has an unknown kind {kind!r}")
    result_path = job_dir / LANE_RESULT_NAME
    batch_dir = job_dir / BATCHES_DIR / batch_id

    def read_state() -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, str], bool]:
        lane_present = result_path.exists() or result_path.is_symlink()
        old = _load_json(result_path) if lane_present else None
        if lane_present:
            if not isinstance(old, dict) or not isinstance(old.get("children"), list):
                raise LaneRefusal("RECLASSIFY_NO_RESULT", f"{LANE_RESULT_NAME} is missing or unreadable")
        else:
            if not late_result:
                raise LaneRefusal("RECLASSIFY_NO_RESULT", f"{LANE_RESULT_NAME} is missing or unreadable")
            receipt = _load_json(batch_dir / "dispatch_receipt.json")
            if not isinstance(receipt, dict) or not _nonempty_str(receipt.get("account_id")):
                raise LaneRefusal("RECLASSIFY_NO_RESULT", f"{LANE_RESULT_NAME} is missing or unreadable")
            old = {
                "status": "FAILED",
                "reason": "PRODUCER_CRASHED_NO_LANE_RESULT",
                "children": [],
                "batch_id": batch_id,
                "account_id": str(receipt["account_id"]),
                "muse_tag": req.get("muse_tag"),
                "muse_commit": req.get("muse_commit"),
                "runtime_manifest_sha256": req.get("runtime_manifest_sha256"),
                "incarnation_id": str(receipt.get("incarnation_id") or ""),
                "simulate": False,
            }
        late_ok = bool(late_result) and (not lane_present or is_late_result_recoverable(old, batch_dir))
        if (old.get("status") not in RECLASSIFY_STATUSES and not late_ok) or old.get("halted"):
            raise LaneRefusal("RECLASSIFY_NOT_APPLICABLE",
                              f"status {old.get('status')!r} is not a finished run (only COMPLETED/INCOMPLETE)")
        if old.get("batch_id") not in (None, batch_id):
            raise LaneRefusal("RECLASSIFY_BATCH_MISMATCH", "lane_result.json belongs to another batch")
        if not batch_dir.is_dir():
            raise LaneRefusal("RECLASSIFY_NO_BATCH_DIR", f"{BATCHES_DIR}/{batch_id} does not exist")
        ledger = _load_json(job_dir / LEDGER_NAME)
        if not isinstance(ledger, dict) or not isinstance(ledger.get("entries"), list):
            raise LaneRefusal("RECLASSIFY_NO_LEDGER", f"{LEDGER_NAME} is missing or unreadable")

        marks: Dict[str, str] = {}
        for c in old["children"]:
            if isinstance(c, dict) and c.get(INELIGIBLE_KEY) and c.get("slot_id"):
                marks[str(c["slot_id"])] = str(c[INELIGIBLE_KEY])
        for e in ledger["entries"]:
            if isinstance(e, dict) and e.get(INELIGIBLE_KEY) and e.get("slot_id"):
                marks[str(e["slot_id"])] = str(e[INELIGIBLE_KEY])
        return old, ledger, marks, lane_present

    read_state()   # refusals before the lock is taken
    lock = None
    if job_dir.parent.name == "jobs":
        film = Path(film_project).resolve() if film_project else job_dir.parent.parent
        try:
            lock = BatchLock(film, batch_id)
            lock.__enter__()
        except SessionConflictError:
            raise LaneRefusal("RECLASSIFY_BATCH_LOCKED", "another run holds this batch") from None
    try:
        # Re-read under the batch lock: a concurrent rejudge may have cleared a mark since the first read.
        old, ledger, marks, lane_present = read_state()
        children, problems = classify_children(
            slots, batch_dir, batch_id, kind=kind,
            content_identity=lane_stability_on(Path(film_project).resolve() if film_project else job_dir.parent.parent))
        for i, c in enumerate(children):
            mark = marks.get(c["slot_id"])
            if mark:
                children[i] = {**c, "custody": CUSTODY_AMBIGUOUS, "reason": mark, INELIGIBLE_KEY: mark,
                               "evidence": {**(c.get("evidence") or {}), "classified_custody": c["custody"]}}
        clean = all(c["custody"] == CUSTODY_RESULT for c in children)
        ident = {"tag": old.get("muse_tag"), "commit": old.get("muse_commit"),
                 "manifest_sha256": old.get("runtime_manifest_sha256")}
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time()))
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now if now is not None else time.time()))
        settled: List[str] = []
        prev_ledger: Optional[Path] = None
        # A plain reclassify of a job that was recovered late (``lane_result.late_result``) settles the slots that have
        # become RESULT since (e.g. after ``rejudge-marks`` cleared a mark): same evidence, never a new receipt (Codex N4).
        if late_result:
            _check_late_ledger_consistency(ledger["entries"], batch_id, late_result)
            late_result = _reuse_recovered_at(ledger["entries"], batch_id, late_result)
        settle_with = late_result or (dict(old["late_result"]) if isinstance(old.get("late_result"), dict) else None)
        if settle_with:
            prev_ledger = _prev_copy_path(job_dir, LEDGER_NAME[:-len(".json")], stamp)
            entries, settled = _settle_late_entries(ledger["entries"], children, batch_id, settle_with,
                                                    prev_ledger.name, at)
            ledger = {**ledger, "entries": entries}
        new = build_result(req=req, status="COMPLETED" if clean else "INCOMPLETE",
                           reason="ALL_SLOTS_RESULT" if clean else "SLOTS_NOT_ALL_RESULT", children=children,
                           ident=ident, incarnation_id=str(old.get("incarnation_id") or ""),
                           simulate=bool(old.get("simulate")), ledger=ledger, batch_errors=problems)
        if not new.get("account_id") and old.get("account_id"):
            new["account_id"] = old["account_id"]
        for k in _CARRIED_KEYS:
            if k in old:
                new[k] = old[k]
        if late_result:
            new["late_result"] = dict(late_result)
        before = {str(c.get("slot_id")): [c.get("custody"), c.get("reason")]
                  for c in old["children"] if isinstance(c, dict)}
        after = {c["slot_id"]: [c["custody"], c["reason"]] for c in children}
        # gpt1min: the batch's own result zip (already on disk) is cited so that `lane intake --reconcile-late-result`
        # can re-open a job the old classifier held (the same zip + sha256 rule as a recovered late result).
        own_zip = batch_dir / own_result_zip_name(batch_id, kind)
        cite: Dict[str, str] = {}
        if not late_result and own_zip.is_file() and not own_zip.is_symlink():
            cite = {"result_zip": own_zip.name, "result_zip_sha256": sha256_file(own_zip)}
        old_rec = old.get("reclassified") if isinstance(old.get("reclassified"), dict) else None
        if not settled and json.loads(json.dumps(new)) == {k: v for k, v in old.items() if k != "reclassified"}:
            # same classification; a job reclassified before the citation existed gets it now (interim review R3)
            # never REPLACE an existing citation (interim R3a): a zip whose sha256 no longer matches stays a mismatch
            if not (old_rec is not None and cite and "result_zip_sha256" not in old_rec):
                return {"changed": False, "batch_id": batch_id, "prev": None, "before": before, "after": after}
            new["reclassified"] = {**old_rec, **cite, "cited_at": at}
        else:   # never REPLACE an existing citation here either (R3a): a changed zip stays a sha256 mismatch
            keep = {k: old_rec[k] for k in ("result_zip", "result_zip_sha256") if k in old_rec} \
                if old_rec is not None and "result_zip_sha256" in old_rec else cite
            new["reclassified"] = {"at": at, "from_status": old.get("status"), **keep}
        prev: Optional[Path] = None
        if lane_present:
            prev = _prev_copy_path(job_dir, "lane_result", stamp)
            _copy_durable(result_path, prev)
        if settled and prev_ledger is not None:   # ledger first, then the result (see the docstring)
            _copy_durable(job_dir / LEDGER_NAME, prev_ledger)
            write_json_durable(job_dir / LEDGER_NAME, ledger)
        write_json_durable(result_path, new)
        return {"changed": True, "batch_id": batch_id, "prev": prev.name if prev else None, "before": before, "after": after}
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)


def _prev_copy_path(job_dir: Path, base: str, stamp: str) -> Path:
    """``<base>.prev-<stamp>.json`` in ``job_dir``; ``-2``, ``-3`` ... when that name is taken (never overwritten)."""
    prev = job_dir / f"{base}.prev-{stamp}.json"
    n = 1
    while prev.exists():
        n += 1
        prev = job_dir / f"{base}.prev-{stamp}-{n}.json"
    return prev


def rejudge_design_marks(job_dir: Path, *, film_project: Optional[Path] = None, now: Optional[float] = None
                         ) -> Dict[str, Any]:
    """Audited rejudge of ``DESIGN_CHANGED`` marks that the LIVE design no longer justifies (``lane rejudge-marks``).

    A mark is cleared only when the entry's recorded ``fingerprint`` is non-empty and ``design_mark`` against the live
    film manifest now returns None (the bytes the take was sent under match the current design). A still-true
    ``DESIGN_CHANGED`` and every other mark (``SHOT_REMOVED`` ...) are kept. Before anything is written, the ledger and
    the result (when present) are copied byte-exact to ``*.prev-<utc>.json``; each cleared ledger entry gets a
    ``rejudged`` record and each cleared result child loses its mark (custody/reason stay: the next ``reclassify``
    recomputes them). Nothing is renamed, moved or deleted; no network, no bridge.

    Returns ``{"changed", "batch_id", "cleared": {slot: fingerprint}, "kept": {slot: mark}, "prev_ledger",
    "prev_result"}``. Raises ``LaneRefusal`` when the job cannot be judged; then nothing has been written."""
    job_dir = Path(job_dir).resolve()
    if job_dir.parent.name != "jobs":
        raise LaneRefusal("REJUDGE_NO_FILM", "the job dir is not under <film>/jobs/")
    film = Path(film_project).resolve() if film_project else job_dir.parent.parent
    try:
        req = load_request(job_dir / REQUEST_NAME)
    except LaneRefusal:
        raise LaneRefusal("REJUDGE_REQUEST_INVALID", "batch_request.json is missing or unreadable") from None
    batch_id = str(req.get("batch_id") or "")
    if not batch_id:
        raise LaneRefusal("REJUDGE_REQUEST_INVALID", "batch_request.json has no batch_id")
    ledger_path = job_dir / LEDGER_NAME
    result_path = job_dir / LANE_RESULT_NAME

    def read_state() -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], Dict[str, Any]]:
        ledger = _load_json(ledger_path)
        if not isinstance(ledger, dict) or not isinstance(ledger.get("entries"), list):
            raise LaneRefusal("REJUDGE_NO_LEDGER", f"{LEDGER_NAME} is missing or unreadable")
        result: Optional[Dict[str, Any]] = None
        if result_path.exists():
            loaded = _load_json(result_path)
            if not isinstance(loaded, dict):
                raise LaneRefusal("REJUDGE_RESULT_UNREADABLE", f"{LANE_RESULT_NAME} is unreadable")
            if loaded.get("simulate") is not False or loaded.get("halted"):
                raise LaneRefusal("REJUDGE_NOT_APPLICABLE",
                                  f"{LANE_RESULT_NAME} is a simulated or halted run; nothing is rejudged")
            result = loaded
        try:
            shots = load_shots(film)
        except (OSError, ValueError, KeyError, TypeError):
            raise LaneRefusal("REJUDGE_DESIGN_UNREADABLE", "the live film manifest cannot be read") from None
        return ledger, result, shots

    read_state()   # every refusal is decided before the lock file is touched
    try:
        lock = BatchLock(film, batch_id)
        lock.__enter__()
    except SessionConflictError:
        raise LaneRefusal("REJUDGE_BATCH_LOCKED", "another run holds this batch") from None
    try:
        ledger, result, shots = read_state()   # re-read under the lock
        child_marked = {str(c.get("slot_id")) for c in ((result or {}).get("children") or [])
                        if isinstance(c, dict) and c.get(INELIGIBLE_KEY) == DESIGN_CHANGED}
        cleared: Dict[str, str] = {}
        kept: Dict[str, str] = {}
        cleared_entries: List[Dict[str, Any]] = []
        for e in ledger["entries"]:
            if not isinstance(e, dict):
                continue
            slot = str(e.get("slot_id"))
            ledger_marked = e.get(INELIGIBLE_KEY) == DESIGN_CHANGED
            if not ledger_marked and not (slot in child_marked and not e.get(INELIGIBLE_KEY)):
                continue
            fp = e.get("fingerprint")
            mark = design_mark(shots, e.get("shot_id"), fp)
            if mark is None and _nonempty_str(fp):
                cleared[slot] = fp
                cleared_entries.append(e)
            else:
                kept[slot] = mark or DESIGN_CHANGED       # no fingerprint to compare: the mark stays
        out: Dict[str, Any] = {"changed": False, "batch_id": batch_id, "cleared": cleared, "kept": kept,
                               "prev_ledger": None, "prev_result": None}
        if not cleared:
            return out

        t = now if now is not None else time.time()
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t))
        prev_ledger = _prev_copy_path(job_dir, "unconfirmed_submissions", stamp)
        _copy_durable(ledger_path, prev_ledger)
        prev_result: Optional[Path] = None
        if result is not None:
            prev_result = _prev_copy_path(job_dir, "lane_result", stamp)
            _copy_durable(result_path, prev_result)

        if result is not None:
            children = result.get("children")
            for c in children if isinstance(children, list) else []:
                if (isinstance(c, dict) and str(c.get("slot_id")) in cleared
                        and c.get(INELIGIBLE_KEY) == DESIGN_CHANGED):
                    del c[INELIGIBLE_KEY]
            records = result.get("rejudged")
            if not isinstance(records, list):
                records = []
            records.append({"at": at, "cleared": list(cleared), "prev_ledger": prev_ledger.name,
                            "prev_result": prev_result.name if prev_result else None})
            result["rejudged"] = records
            write_json_durable(result_path, result)
        # The ledger is written last: if the run stops between the two writes, the ledger mark is still there and a
        # rerun clears both (a child-only mark is also repaired from the ledger fingerprint above).
        for e in cleared_entries:
            e.pop(INELIGIBLE_KEY, None)
            e["rejudged"] = {"at": at, "cleared_mark": DESIGN_CHANGED, "fingerprint": e["fingerprint"],
                             "rule": "fingerprint matches live design"}
        write_json_durable(ledger_path, ledger)
        out.update(changed=True, prev_ledger=prev_ledger.name, prev_result=prev_result.name if prev_result else None)
        return out
    finally:
        lock.__exit__(None, None, None)


# ---------------------------------------------------------------------------------------------------------------------
# result assembly


def _short_halt(halted: Any) -> Any:
    return dict(halted) if isinstance(halted, dict) else halted


def build_result(*, req: Mapping[str, Any], status: str, reason: str, children: List[Dict[str, Any]],
                 ident: Optional[Mapping[str, Any]], incarnation_id: str, simulate: bool,
                 ledger: Optional[Dict[str, Any]] = None, batch_errors: Optional[List[str]] = None,
                 extra: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    entries = list((ledger or {}).get("entries") or [])
    by_shot = {c["slot_id"]: c for c in children}
    slots = list(req.get("slots") or [])
    shot_of = {s["slot_id"]: s["shot_id"] for s in slots if isinstance(s, dict) and "slot_id" in s}
    passed = [shot_of[c["slot_id"]] for c in children if c["custody"] == CUSTODY_RESULT and c["slot_id"] in shot_of]
    remaining = [sh for sh in dict.fromkeys(shot_of.values()) if sh not in passed]
    failed = [{"shot_id": shot_of.get(c["slot_id"]), "reason": c["reason"], "defects": []}
              for c in children if c["custody"] != CUSTODY_RESULT]
    sent = [shot_of[c["slot_id"]] for c in children if c["custody"] in (CUSTODY_RESULT, CUSTODY_FAILED)
            and c["slot_id"] in shot_of]
    result: Dict[str, Any] = {
        "contract": CONTRACT,
        "status": status,
        "reason": reason,
        "batch_id": req.get("batch_id"),
        "account_id": req.get("account_id"),
        "simulate": bool(simulate),
        "muse_tag": (ident or {}).get("tag"),
        "muse_commit": (ident or {}).get("commit"),
        "runtime_manifest_sha256": (ident or {}).get("manifest_sha256"),
        "incarnation_id": incarnation_id,
        "halt_publication": None,
        "broker_halt": None,
        "children": children,
        "quality": {"requested": req.get("quality"),
                    "observed": {c["slot_id"]: (c["evidence"].get("probe") or {}).get("height")
                                 for c in children if c["custody"] == CUSTODY_RESULT}},
        "passed_count": len(passed),
        "remaining_shot_ids": remaining,
        "failed_shots": failed,
        "sends_by_shot": {sh: 1 for sh in sent},
        "takes_by_shot": {sh: 1 for sh in dict.fromkeys(shot_of.values())},
        "submitted_unconfirmed_shot_ids": [e.get("shot_id") for e in entries
                                           if e.get("status") in ("UNCONFIRMED", "PENDING_SEND")],
        "unconfirmed_submissions": entries,
        "unconfirmed_expired": [],
        "unconfirmed_released": [],
        "unconfirmed_ttl_min": (ledger or {}).get("ttl_min"),
        "batch_errors": list(batch_errors or []),
        "halted": None,
    }
    result.update(dict(extra or {}))
    del by_shot
    return result


def exit_code_for(res: Mapping[str, Any]) -> int:
    status = res.get("status")
    if status == "COMPLETED":
        return EXIT_OK
    if status in ("HALTED", "HALT_PUBLICATION_PENDING"):
        return EXIT_HALTED
    if status == "INTEGRITY_UNPERSISTED":
        return EXIT_INTEGRITY
    if status == "BLOCKED_NO_ACCOUNTS":
        return EXIT_NO_ACCOUNTS
    if status == "FAILED" and res.get("reason") == QUOTA_OUT_REASON:   # Muse's own quota-out, not a block
        return EXIT_QUOTA_OUT
    if (
        status == "INCOMPLETE"
        and not res.get("halted")
        and not res.get("halt_publication")
        and int(res.get("passed_count") or 0) == 0
    ):
        kids = [c for c in (res.get("children") or []) if isinstance(c, Mapping)]
        if kids and not any(c.get("custody") == "RESULT" for c in kids):
            from .headless_muse_client import HeadlessMuseClient
            if any(HeadlessMuseClient.is_quota_out_text(str(c.get("reason") or "")) for c in kids):
                return EXIT_QUOTA_OUT
    return EXIT_INCOMPLETE


def write_result(job_dir: Path, res: Dict[str, Any], token: Optional[LeaseToken]) -> Dict[str, Any]:
    """Scrub, then write ``<job_dir>/lane_result.json`` durably. Never overwrites an existing result."""
    clean = scrub(res, [token.reveal()] if token else [])
    path = Path(job_dir) / LANE_RESULT_NAME
    if path.exists():
        raise LaneRefusal("BATCH_ALREADY_STARTED", f"{LANE_RESULT_NAME} already exists; not overwritten")
    write_json_durable(path, clean)
    return clean


# ---------------------------------------------------------------------------------------------------------------------
# the run


def lane_flag_problem(args: Any) -> Optional[str]:
    """Lane mode takes exactly one account and plans nothing: reject flags that would widen or re-plan the run."""
    if (getattr(args, "lane", None) or "").strip():
        return "--lane"
    if (getattr(args, "accounts", "") or "").strip() or (getattr(args, "exclude_accounts", "") or "").strip():
        return "--accounts/--exclude-accounts"
    if getattr(args, "max_accounts", None) not in (None, 1):
        return "--max-accounts"
    if getattr(args, "takes", 1) not in (None, 1):
        return "--takes"
    if (getattr(args, "release_unconfirmed", False) or getattr(args, "release_unconfirmed_shot", None)
            or getattr(args, "release_unconfirmed_kf", None)):
        return "--release-unconfirmed"
    if getattr(args, "include_setups", False) or getattr(args, "include_turnarounds", False):
        return "--include-setups/--include-turnarounds"   # a stills lane sends exactly the request's slots
    if getattr(args, "clear_halt", False):
        return "--clear-halt"
    if getattr(args, "unconfirmed_ttl_min", None) is not None:
        return "--unconfirmed-ttl-min"
    if getattr(args, "ui_sync", False):
        return "--ui-sync"       # a lane never writes the UI project projection (contract s6)
    return None


class BrokerGate:
    """The lane's pre-Enter broker gate (contract section 11, "Pre-Enter gate (v2 #4)"). One per lane run.

    ``before_enter`` is called from Muse's pre-submit ``lease_guard`` (the last synchronous step before the keystroke):
    it asks the broker to move EVERY child of the batch PREPARING -> SUBMITTING bound to this lane's incarnation. No
    Enter is ever issued unless that one check answered OK for exactly these child keys. The first outcome is final:
    the gate is never consulted twice, so a second call can never open a second Enter.

    State read by the engine afterwards: ``consulted``, ``check_ok``, ``enter_issued`` (set immediately BEFORE the
    keystroke and never reset), ``refusal`` (``NOT_SENT_PROVEN`` | ``UNCERTAIN`` | None). The token lives only in the
    ``LeaseToken`` and is revealed only into the bridge call (stdin of its subprocess); nothing here stores it."""

    def __init__(self, *, lease_key: str, token: LeaseToken, epoch: Optional[int], incarnation_id: str,
                 child_keys: List[str], bridge: Any = None) -> None:
        self._lease_key = str(lease_key)
        self._token = token
        self._epoch = epoch
        self._incarnation = str(incarnation_id)
        self.child_keys = [str(k) for k in child_keys]
        self._bridge = bridge if bridge is not None else broker_bridge
        self.consulted = False
        self.check_ok = False
        self.enter_issued = False
        self.refusal: Optional[str] = None
        self.refusal_refused = False      # the broker ANSWERED with a possibly-sent refusal (not a transport failure)
        self.check_code = ""
        self.check_cause = ""
        self.marks: List[Dict[str, Any]] = []

    def before_enter(self, still_allowed: Any) -> bool:
        """True = the caller may issue the Enter now. ``still_allowed`` is Muse's own gate, re-read synchronously
        after the broker said OK (a halt that arrived during the ~1 s check must still stop the keystroke)."""
        if self.consulted:
            return False
        self.consulted = True
        try:
            res = self._bridge.check(lease_key=self._lease_key, lease_token=self._token.reveal(),
                                     child_keys=list(self.child_keys), epoch=self._epoch,
                                     incarnation=self._incarnation)
        except Exception as exc:   # the bridge never puts the token in a message; keep only the type anyway
            self.refusal, self.check_code = "UNCERTAIN", f"BRIDGE_{type(exc).__name__}"
            return False
        self.check_code = str(getattr(res, "code", "") or "")
        if getattr(res, "ok", False) is True:
            self.check_ok = True
            try:
                allowed = bool(still_allowed())
            except Exception:
                allowed = False
            if not allowed:
                return False        # check passed, Enter never issued: the ENTER_NOT_ISSUED path
            self.enter_issued = True  # immediately before the keystroke; never reset
            return True
        if getattr(res, "not_sent_proven", False) is True:
            self.refusal = "NOT_SENT_PROVEN"
            data = getattr(res, "data", None) or {}
            self.check_cause = str(data.get("cause") or getattr(res, "reason", "") or "")[:80]
            return False
        self.refusal = "UNCERTAIN"
        self.refusal_refused = getattr(res, "uncertain", True) is False
        return False

    def mark_each(self, state: str, reason: str) -> List[Dict[str, Any]]:
        """``mark`` every child with the same state; returns the failures (empty = all accepted). Blocking."""
        failures: List[Dict[str, Any]] = []
        for key in self.child_keys:
            entry: Dict[str, Any] = {"child_key": key, "state": state, "reason": reason}
            try:
                res = self._bridge.mark(lease_key=self._lease_key, lease_token=self._token.reveal(), child_key=key,
                                        state=state, epoch=self._epoch, incarnation=self._incarnation, reason=reason)
                entry["ok"] = bool(getattr(res, "ok", False))
                entry["code"] = str(getattr(res, "code", "") or "")
            except Exception as exc:
                entry["ok"], entry["code"] = False, f"BRIDGE_{type(exc).__name__}"
            self.marks.append(entry)
            if not entry["ok"]:
                failures.append(entry)
        return failures

    def hold_after_send(self, children: List[Mapping[str, Any]]) -> None:
        """After an Enter that may have reached Muse: ``mark(AMBIGUOUS)`` per child. The lane never closes a child
        (finals and the spend belong to lane intake: QC, receipts and the reservation amount); AMBIGUOUS parks it HELD
        until intake settles it. A failed mark leaves the child SUBMITTING, which is still "possibly sent"."""
        by_key = {c.get("child_key"): c for c in children}
        for key in self.child_keys:
            custody = str((by_key.get(key) or {}).get("custody") or CUSTODY_AMBIGUOUS)
            entry: Dict[str, Any] = {"child_key": key, "state": "AMBIGUOUS", "reason": f"LANE_{custody}_AWAITS_INTAKE"}
            try:
                res = self._bridge.mark(lease_key=self._lease_key, lease_token=self._token.reveal(), child_key=key,
                                        state="AMBIGUOUS", epoch=self._epoch, incarnation=self._incarnation,
                                        reason=entry["reason"])
                entry["ok"] = bool(getattr(res, "ok", False))
                entry["code"] = str(getattr(res, "code", "") or "")
            except Exception as exc:
                entry["ok"], entry["code"] = False, f"BRIDGE_{type(exc).__name__}"
            self.marks.append(entry)

    def report(self) -> Dict[str, Any]:
        """What the gate did, for ``lane_result.json`` (no token, no reply bodies)."""
        return {"consulted": self.consulted, "check_ok": self.check_ok, "enter_issued": self.enter_issued,
                "refusal": self.refusal, "check_code": self.check_code, "check_cause": self.check_cause,
                "child_keys": list(self.child_keys), "marks": list(self.marks),
                "mark_failures": [m for m in self.marks if not m.get("ok")]}


class BrokerLeaseGuard:
    """The only ``lease_guard`` the headless client accepts in runtime lane mode (STUDIO_LANE_MODE=1): Muse's own
    gate, then the broker CHECK_GO through a real ``BrokerGate``. A plain callable cannot stand in for it, so no
    caller can reach Enter in lane mode without asking the broker."""

    __slots__ = ("_gate", "_still_allowed")

    def __init__(self, gate: "BrokerGate", still_allowed: Any) -> None:
        if not isinstance(gate, BrokerGate):
            raise TypeError("BrokerLeaseGuard needs a BrokerGate")
        self._gate = gate
        self._still_allowed = still_allowed

    def __call__(self) -> bool:
        return bool(self._still_allowed()) and self._gate.before_enter(self._still_allowed)


# The job dir whose request passed validate_lane_request in this run (None until then). The timing row is written only
# there: a refused path (e.g. project_dir == film root) must never get a timings.jsonl.
_TRUSTED_JOB_DIR: contextvars.ContextVar[Optional[Path]] = contextvars.ContextVar("lane_trusted_job_dir", default=None)


def run_lane_videos(engine: Any, args: Any, token: LeaseToken) -> Tuple[Dict[str, Any], int]:
    """Admission, record-before-Enter, one send, strict classification, ``lane_result.json``.
    Returns (result dict, exit code). Raises nothing for a refusal: it is returned as a result.
    Each run leaves one ``timings.jsonl`` row in its own job dir (stage = keyframes|videos); the lane write set allows
    nothing else, so the film root is never touched, and only once the request validated the job dir (a refused request
    leaves no row). It never alters the result."""
    t0 = time.time()
    _TRUSTED_JOB_DIR.set(None)
    stage_timings.bind_substeps(None)
    res: Dict[str, Any] = {}
    code: Optional[int] = None
    try:
        res, code = _run_lane_videos(engine, args, token)
        return res, code
    finally:
        try:
            kids = res.get("children") if isinstance(res, dict) else None
            trusted = _TRUSTED_JOB_DIR.get()
            if (trusted is not None and getattr(args, "project_dir", None)
                    and Path(args.project_dir).resolve() == trusted):   # a refused request leaves no row
                stage_timings.record(
                    Path(args.project_dir),
                    str(getattr(args, "subcommand", None) or "videos"), t0, time.time(),
                    str(res.get("status") or ("ERROR" if code is None else "UNKNOWN")) if isinstance(res, dict) else "ERROR",
                    batch_id=res.get("batch_id") if isinstance(res, dict) else None,
                    account=getattr(args, "account", None),
                    kind=LANE_SUBCOMMAND_KIND.get(getattr(args, "subcommand", None) or "videos"),
                    n=len(kids) if isinstance(kids, list) else None, exit_code=code)
        except Exception:  # timing is best-effort: it must never change a lane outcome
            pass
        finally:
            stage_timings.bind_substeps(None)


def _run_lane_videos(engine: Any, args: Any, token: LeaseToken) -> Tuple[Dict[str, Any], int]:
    film = Path(args.film_project).resolve()
    job_dir = Path(args.project_dir).resolve()
    simulate = bool(getattr(args, "simulate", False))
    incarnation_id = uuid.uuid4().hex
    ident: Optional[Dict[str, Any]] = None
    req: Dict[str, Any] = {}
    write_into: Optional[Path] = None  # where a refusal may leave lane_result.json (only once the request is trusted)

    def refusal(r: LaneRefusal, children_custody: str = CUSTODY_NOT_SENT) -> Tuple[Dict[str, Any], int]:
        slots = [s for s in (req.get("slots") or []) if isinstance(s, dict) and "slot_id" in s and "child_key" in s
                 and "request_id" in s]
        kids = uniform_children(slots, children_custody, r.code)
        res = build_result(req=req, status=r.status, reason=f"{r.code}: {r.reason}", children=kids, ident=ident,
                           incarnation_id=incarnation_id, simulate=simulate)
        if r.exit_code == EXIT_RUNTIME:
            res["status"] = "RUNTIME_REFUSED"
        if write_into is not None and r.code != "BATCH_ALREADY_STARTED":
            try:
                res = write_result(write_into, res, token)
            except (LaneRefusal, OSError):
                res = scrub(res, [token.reveal()])
        else:
            res = scrub(res, [token.reveal()])
        return res, r.exit_code

    try:
        req = load_request(Path(args.batch_request))
        slots = validate_lane_request(req, film_project=film, job_dir=job_dir, account_id=args.account)
        _TRUSTED_JOB_DIR.set(job_dir)
        want = LANE_SUBCOMMAND_KIND.get(getattr(args, "subcommand", None) or "videos")
        stage_timings.bind_substeps(job_dir, job_dir=job_dir.name, kind=want, account=args.account)
        if req.get("kind") != want:
            raise LaneRefusal("LANE_KIND_MISMATCH", f"a kind={req.get('kind')!r} request needs the "
                              f"{LANE_KIND_SUBCOMMAND.get(req.get('kind'), '?')!r} subcommand")
        ident = runtime_identity()
        check_runtime(req, ident)
    except LaneRefusal as r:
        return refusal(r)

    try:
        lock = BatchLock(film, req["batch_id"])
        lock.__enter__()
    except SessionConflictError:
        return {"status": "SESSION_CONFLICT", "reason": "another lane run holds this batch",
                "batch_id": req["batch_id"]}, EXIT_SESSION_CONFLICT
    try:
        started = job_dir_started(job_dir)
        if started:
            try:   # a take this dead job left outstanding must not be accepted if the shot changed since (contract s5)
                mark_outstanding_design_changes(job_dir, film)
            except OSError:
                pass
            return refusal(LaneRefusal("BATCH_ALREADY_STARTED", f"{started} exists: a job dir is single-use"))
        write_into = job_dir  # the request is valid and the dir is ours: a refusal now leaves a lane_result.json
        try:
            build_job_dir(film, Path(args.batch_request))
        except JobDirError as exc:
            status = "STALE_INPUT" if exc.code == "STALE_INPUT" else "REFUSED"
            return refusal(LaneRefusal(exc.code, exc.reason, EXIT_INCOMPLETE, status))
        lease = req.get("lease") or {}
        gate = BrokerGate(lease_key=str(lease.get("lease_key") or ""), token=token, epoch=lease.get("epoch"),
                          incarnation_id=incarnation_id, child_keys=[s["child_key"] for s in slots])
        res = asyncio.run(engine._run_with_lane(
            engine._lane_send_async, job_dir=job_dir, film=film, req=req, slots=slots, account_id=args.account,
            simulate=simulate, incarnation_id=incarnation_id, gate=gate))
        children = res.pop("children", None) or uniform_children(slots, CUSTODY_AMBIGUOUS, "NO_CLASSIFICATION")
        final = build_result(req=req, status=res.pop("status"), reason=str(res.pop("reason", "") or ""),
                             children=children, ident=ident, incarnation_id=incarnation_id, simulate=simulate,
                             ledger=res.pop("ledger", None), batch_errors=res.pop("batch_errors", None),
                             extra={k: v for k, v in res.items() if k in (
                                 "halted", "halt_file", "halt_cleared", "integrity_unpersisted", "record", "stage", "broker")})
        if final["status"] == "HALTED":
            # Publication of the halt to AFP, reported by its real name (what intake's HALT_NOT_PUBLISHED matches):
            # PUBLISHED | HALT_PUBLICATION_PENDING | HALT_PENDING_UNWRITTEN | None (this process published nothing).
            # Either not-published name makes the lane status HALT_PUBLICATION_PENDING (exit 4 all the same).
            pub = send_halt.finish_publication()
            final["halt_publication"] = pub
            final["broker_halt"] = send_halt.broker_halt()
            if pub not in (None, "PUBLISHED"):
                final["status"] = "HALT_PUBLICATION_PENDING"
        try:
            final = write_result(job_dir, final, token)
        except LaneRefusal as r:  # a result already exists: never overwritten
            return refusal(r, CUSTODY_AMBIGUOUS)
        return final, exit_code_for(final)
    finally:
        lock.__exit__(None, None, None)


def record_before_enter(slots: List[Mapping[str, Any]], req: Mapping[str, Any], film: Path
                        ) -> Tuple[bool, str, str, Optional[str]]:
    """Call the bridge ONCE before any Enter. Returns (ok, custody_if_not_ok, reason, bridge_code)."""
    result = broker_bridge.record_attempt(attempt_payload(req, film))
    if result.ok:
        return True, "", "", result.code
    code = result.code or ""
    if result.uncertain:
        return False, CUSTODY_AMBIGUOUS, "RECORD_UNCERTAIN", None
    if code in _RECORD_NOT_WRITTEN_PROVEN:
        return False, CUSTODY_NOT_SENT, f"RECORD_REFUSED_{code}", code
    return False, CUSTODY_AMBIGUOUS, f"RECORD_REFUSED_{code or 'UNKNOWN'}", code
