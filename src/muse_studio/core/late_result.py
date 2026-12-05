"""Late-result recovery for a sent lane batch (L47).

A lane run that submitted its batch but gave up waiting records FAILED / SUBMITTED_NO_RESULT; AFP intake then holds
every child AMBIGUOUS and the broker keeps the lease QUARANTINED_PENDING_RECONCILE. Muse may still post
``<batch>_result.zip`` in that chat later. ``recover_job`` reopens the batch's own chat (read-only: no upload, no
typing, no Enter), downloads the result zip, unpacks it with the same packager calls as the normal path and recomputes
``lane_result.json`` through ``lane_producer.reclassify_job(late_result=...)``. AFP intake
(``--reconcile-late-result``) is what settles the broker children; nothing here touches a lease.

No result found -> NO_RESULT: ``lane_result.json`` is not touched and the lease stays held (it is never released without
a receipt). Only a CONCLUSIVE ``--discover`` check is recorded in ``<job_dir>/no_result_check.json`` (D29c: the evidence
AFP ``lane intake --reconcile-no-result`` needs to close a send that never returned a result, after its own age gate and
a re-check under its locks). A chat-URL check, or a scan with any ``inconclusive`` flag set or nothing scanned, writes no
record and removes an older one.
Discovery (no receipt, L49) can also find the batch's Muse task and prove it failed on Muse's side (the handoff never
reached user/files, or nothing was rendered) -> MUSE_TASK_FAILED: the lease is still held, and that proof (a full,
unambiguous scan) is recorded in ``no_result_check.json`` too (``outcome`` MUSE_TASK_FAILED + ``muse_failure``) so
``--reconcile-no-result`` can close the batch after its own gates.
"""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional

try:
    from . import lane_producer as lp
    from . import send_halt
    from .batch_packager import BatchPackager, compute_sha256
    from .headless_muse_client import (BlockedException, HaltedException, NeedsLoginException, read_dispatch_receipt,
                                       safe_chat_url)
except ImportError:  # pragma: no cover - flat import layout
    from core import lane_producer as lp
    from core import send_halt
    from core.batch_packager import BatchPackager, compute_sha256
    from core.headless_muse_client import (BlockedException, HaltedException, NeedsLoginException,
                                           read_dispatch_receipt, safe_chat_url)


RECOVERABLE = lp.LATE_RESULT_FROM


def result_zip_name(batch_id: str, kind: str) -> str:
    return f"{batch_id}_kf_result.zip" if kind == "stills" else f"{batch_id}_result.zip"


def _out(code: str, detail: str = "", **extra: Any) -> Dict[str, Any]:
    return {"status": code, "detail": detail, **extra}


NO_RESULT_RECORD_NAME = "no_result_check.json"


def _conclusive_no_result(discovery: Dict[str, Any]) -> bool:
    """D29c: only a full Activity-task discovery can prove "nothing is coming": it scanned at least one task and none of
    its ``inconclusive`` flags (ambiguous / unread / unopened_named / named_unresolved / unfinished) is set. A chat-URL
    recovery (receipt or operator URL) proves nothing: the chat may have redirected, the card may sit above the fold, or
    the URL may be another chat."""
    flags = discovery.get("inconclusive") if isinstance(discovery, dict) else None
    scanned = discovery.get("scanned") if isinstance(discovery, dict) else None
    return (isinstance(flags, dict) and bool(flags) and not any(flags.values())
            and isinstance(scanned, int) and not isinstance(scanned, bool) and scanned >= 1)


def _clear_no_result_record(job_dir: Path) -> None:
    """A later check that is NOT conclusive supersedes an earlier conclusive record (the task may be running again)."""
    try:
        (job_dir / NO_RESULT_RECORD_NAME).unlink()
    except OSError:
        pass


def _write_no_result_record(job_dir: Path, *, batch_id: str, account_id: str, zip_name: str, chat_url_source: str,
                            checked_epoch: float, extra: Dict[str, Any], inconclusive: Dict[str, Any],
                            muse_failure: Optional[Dict[str, Any]] = None) -> str:
    """D29c: the evidence AFP ``lane intake --reconcile-no-result`` reads: a CONCLUSIVE discovery (see
    ``_conclusive_no_result``) that looked for the result zip and found none. ``lane_result.json`` is never touched (the
    lease stays held until AFP settles it). The latest check wins. Returns the file name, or "" if it could not be written
    (the recovery outcome itself is still NO_RESULT)."""
    matched = extra.get("matched")
    record = {
        "schema": 2, "status": "NO_RESULT", "batch_id": batch_id, "account_id": account_id, "result_zip": zip_name,
        "checked_epoch": float(checked_epoch),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(checked_epoch)),
        "chat_url_source": chat_url_source, "conclusive": True,
        "inconclusive": {str(k): bool(v) for k, v in inconclusive.items()},
        "scanned": extra.get("scanned"), "activity_items": extra.get("activity_items"),
        "matched_count": len(matched) if isinstance(matched, list) else None,
    }
    if muse_failure:   # the batch's own Muse task is proven failed: still a NO_RESULT, with the evidence kept
        record["outcome"] = "MUSE_TASK_FAILED"
        record["muse_failure"] = {str(k): v for k, v in muse_failure.items()}
    try:
        path = job_dir / NO_RESULT_RECORD_NAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return path.name
    except OSError:
        return ""


def _batch_lock(job_dir: Path) -> Any:
    """The lock of ``lane_producer.BatchLock`` (``<film>/jobs/.<batch_id>.lock``; AFP's stale close takes the same
    file). Held by hand here so a recovery can let it go just before ``reclassify_job`` takes it itself."""
    lock = lp.SessionLock(job_dir.parent, session_tag="late_result")
    lock.lock_path = job_dir.parent / f".{job_dir.name}.lock"
    return lock


def _locked_out(job_dir: Path) -> Dict[str, Any]:
    return _out("BATCH_LOCKED", f"another run holds batch {job_dir.name} (producer, recovery or AFP stale close): "
                                "nothing was read or written; retry when it ends")


def _unpack(kind: str, batch_id: str, batch_dir: Path, result_zip: Path, slots: list) -> Dict[str, Any]:
    if kind == "stills":
        return BatchPackager.unpack_keyframe_result(
            result_zip, batch_dir / lp.OUTPUT_FOLDER["stills"],
            expected_kf_ids=[str(s["slot_id"]) for s in slots],
            handoff_manifest_path=batch_dir / f"{batch_id}_kf_manifest.json")
    return BatchPackager.unpack_batch_result(
        result_zip, batch_dir / lp.OUTPUT_FOLDER["video"],
        handoff_manifest_path=batch_dir / f"{batch_id}_manifest.json", strict_min_bytes=None)


async def recover_job(job_dir: Path, client: Any, *, chat_url_override: Optional[str] = None,
                      wait_seconds: float = 60.0, project_dir: Optional[Path] = None,
                      now: Optional[float] = None, discover: bool = False, max_chats: int = 40) -> Dict[str, Any]:
    """Fetch a late result for one FAILED / SUBMITTED_NO_RESULT lane job, under the batch lock.
    Returns ``{"status": CODE, ...}``:

    RECOVERED       result zip on disk, unpacked, lane_result.json recomputed (``reclassify`` keys included)
    NO_RESULT       the chat holds no result card: ``no_result_check.json`` is written only after a conclusive discovery
                    (D29c); ``lane_result.json`` is untouched and the lease stays held
    MUSE_TASK_FAILED  discovery found the batch's Muse task and it proves a Muse-side failure (``evidence``): nothing
                    written, the lease stays held, no result can arrive
    NOT_APPLICABLE  the job is not a sent-without-result real run
    NO_CHAT_URL     no dispatch receipt and no operator URL (use the Owner-reconcile procedure)
    ACCOUNT_MISMATCH / BAD_CHAT_URL / UNPACK_FAILED / NEEDS_LOGIN / HALTED
    RECOVER_ERROR   unexpected error while opening the chat / discovering / downloading: nothing unpacked, the
                    lease stays held; retry later
    BLOCKED         challenge page: machine-wide halt published, account taken out; tell the Owner
    BATCH_LOCKED    another run holds the batch: nothing read or written
    """
    job_dir = Path(job_dir).resolve()
    kw: Dict[str, Any] = {"chat_url_override": chat_url_override, "wait_seconds": wait_seconds,
                          "project_dir": project_dir, "now": now, "discover": discover, "max_chats": max_chats}
    if not job_dir.is_dir():
        return await _recover_locked(job_dir, client, release_lock=lambda: None, **kw)
    lock = _batch_lock(job_dir)
    try:
        lock.acquire()
    except lp.SessionConflictError:
        return _locked_out(job_dir)
    try:
        return await _recover_locked(job_dir, client, release_lock=lock.release, **kw)
    finally:
        lock.release()      # a no-op when already released before the reclassify


async def _recover_locked(job_dir: Path, client: Any, *, release_lock: Callable[[], None],
                          chat_url_override: Optional[str], wait_seconds: float, project_dir: Optional[Path],
                          now: Optional[float], discover: bool, max_chats: int) -> Dict[str, Any]:
    try:
        req = lp.load_request(job_dir / lp.REQUEST_NAME)
    except Exception as exc:  # LaneRefusal / unreadable
        return _out("NOT_APPLICABLE", f"batch_request.json unreadable: {exc}")
    lane_path = job_dir / lp.LANE_RESULT_NAME
    old = lp._load_json(lane_path)
    lane_present = isinstance(old, dict)
    if lane_present:
        if not lp.is_late_result_recoverable(old):
            return _out("NOT_APPLICABLE", f"status {old.get('status')}/{old.get('reason')} is not a sent batch without "
                                          "result")
        if old.get("simulate") or old.get("halted"):
            return _out("NOT_APPLICABLE", "simulated or halted run")
    elif lane_path.exists() or lane_path.is_symlink():
        return _out("NOT_APPLICABLE", "lane_result.json is unreadable")
    batch_id = str(req.get("batch_id") or "")
    kind = str(req.get("kind") or "video")
    slots = [s for s in (req.get("slots") or []) if isinstance(s, dict)]
    if (not batch_id or kind not in lp.OUTPUT_FOLDER or not slots
            or (lane_present and old.get("batch_id") not in (None, batch_id))):
        return _out("NOT_APPLICABLE", "request has no usable batch_id / kind / slots")
    if batch_id != job_dir.name:   # the lane contract: <film>/jobs/<batch_id>; also no path components in the id
        return _out("NOT_APPLICABLE", "batch_id differs from the job dir name")
    batch_dir = job_dir / lp.BATCHES_DIR / batch_id
    if not batch_dir.resolve().is_relative_to(job_dir / lp.BATCHES_DIR):
        return _out("NOT_APPLICABLE", "batch dir escapes the job dir")
    if not batch_dir.is_dir():
        return _out("NOT_APPLICABLE", "no batch dir")
    zip_name = result_zip_name(batch_id, kind)
    result_zip = batch_dir / zip_name

    receipt = read_dispatch_receipt(batch_dir) or {}
    if lane_present:
        account_id = str(old.get("account_id") or "")
        if not account_id:
            return _out("NOT_APPLICABLE", "no account_id in lane_result or no batch dir")
        if not lp.is_late_result_recoverable(old, batch_dir):
            return _out("NOT_APPLICABLE", f"status {old.get('status')}/{old.get('reason')} has no dispatch receipt proving "
                                          "a sent batch")
        if receipt and str(receipt.get("account_id") or "") != account_id:
            return _out("ACCOUNT_MISMATCH", "dispatch receipt names another account")
    else:
        account_id = str(receipt.get("account_id") or "")
        if not account_id:
            return _out("NOT_APPLICABLE", "no dispatch receipt naming the account: the account that sent the batch "
                                          "cannot be proven")
        if req.get("account_id") not in (None, "", account_id):
            return _out("ACCOUNT_MISMATCH", "dispatch receipt names another account")
    if receipt and receipt.get("expected_result_zip") not in (None, "", zip_name):
        return _out("ACCOUNT_MISMATCH", "dispatch receipt names another result zip")
    if chat_url_override:
        chat_url, source = chat_url_override, "operator"
    else:
        chat_url, source = str(receipt.get("chat_url") or ""), "dispatch_receipt"
    muse_url = getattr(client, "muse_url", "")

    discovery: Dict[str, Any] = {}
    if result_zip.is_file() and zipfile.is_zipfile(result_zip):
        # Already on disk (an earlier recovery, or the Owner saved it from the chat): never download again.
        source = "existing_file" if not chat_url else source
    else:
        if chat_url and not safe_chat_url(chat_url, muse_url):
            return _out("BAD_CHAT_URL", "the chat URL is not a Muse chat URL on the configured host")
        if not chat_url and not discover:
            return _out("NO_CHAT_URL", "no chat URL recorded; pass --chat-url, or --discover to search the account's "
                                       "recent chats for the result")
        try:
            got = None
            if chat_url:
                got = await client.recover_result_zip(account_id, chat_url, result_zip, wait_seconds=wait_seconds)
            # --discover: a recorded chat URL is only the first look. When it holds no result, the Activity tasks are
            # searched as well (D29c: a chat-URL check alone proves nothing, and every dispatched job has a receipt URL).
            if got is None and discover:
                sends = _stale_send_epochs(old, receipt)
                discovery = await client.discover_result_zip(
                    account_id, result_zip, max_chats=max_chats, batch_id=batch_id, kind=kind,
                    slot_count=len(slots), submitted_epoch=min(sends) if sends else None)
                got = discovery.get("path")
                chat_url, source = str(discovery.get("chat_url") or ""), "discovered"
        except BlockedException as exc:
            send_halt.record_block(project_dir, send_halt.halt_info(exc, account_id, batch_id),
                                   getattr(client, "account_manager", None), simulate=False)
            return _out("BLOCKED", f"challenge page on {account_id}: halt set, account taken out; tell the Owner")
        except HaltedException as exc:
            return _out("HALTED", str(exc)[:200])
        except NeedsLoginException as exc:
            return _out("NEEDS_LOGIN", str(exc)[:200])
        except Exception as exc:   # navigation timeout, quota page, failed download: retry later, lease stays held
            return _out("RECOVER_ERROR", f"{type(exc).__name__}: {str(exc)[:200]}; nothing unpacked, the lease stays "
                                         "held")
        if got is None:
            extra = {"candidates": discovery.get("candidates"), "scanned": discovery.get("scanned"),
                     "activity_items": discovery.get("activity_items"),
                     "load_reason": (discovery.get("scan") or {}).get("load_reason") or "",
                     "matched": discovery.get("matched") or []} if discovery else {}
            failure = discovery.get("muse_failure") if discovery else None
            if failure:
                # D29c: a proven Muse-side failure comes only from a full, unambiguous scan (see discover_result_zip),
                # so it is conclusive evidence that nothing is coming: record it for ``--reconcile-no-result``.
                # Anything less (not conclusive) writes nothing and removes an older record.
                record = ""
                if _conclusive_no_result(discovery):
                    record = _write_no_result_record(
                        job_dir, batch_id=batch_id, account_id=account_id, zip_name=zip_name,
                        chat_url_source="discovery", checked_epoch=now if now is not None else time.time(),
                        extra=extra, inconclusive=discovery["inconclusive"], muse_failure=failure)
                else:
                    _clear_no_result_record(job_dir)
                return _out("MUSE_TASK_FAILED", f"the Muse task for {batch_id} failed ({failure.get('reason')}): no "
                                                f"{zip_name} will come; the lease stays held",
                            chat_url_source="discovery", evidence=failure, no_result_record=record, **extra)
            where = "Muse chat or Activity tasks" if discovery else "chat"
            checked = now if now is not None else time.time()
            record, note = "", ""
            if discovery and _conclusive_no_result(discovery):
                record = _write_no_result_record(job_dir, batch_id=batch_id, account_id=account_id, zip_name=zip_name,
                                                 chat_url_source="discovery", checked_epoch=checked, extra=extra,
                                                 inconclusive=discovery["inconclusive"])
            else:   # not proof that nothing is coming: no record, and an older one no longer stands
                _clear_no_result_record(job_dir)
                flags = discovery.get("inconclusive") if discovery else None
                note = ("; no no-result record written (a chat-URL check proves nothing: use --discover)" if not discovery
                        else "; no no-result record written (discovery inconclusive: "
                             + (", ".join(sorted(k for k, v in flags.items() if v)) if isinstance(flags, dict) and any(flags.values())
                                else "nothing scanned") + ")")
            return _out("NO_RESULT", f"no {zip_name} in the {where}; the lease stays held{note}",
                        chat_url_source="discovery" if discovery else source, no_result_record=record, **extra)
        result_zip = Path(got)

    try:
        unpacked = _unpack(kind, batch_id, batch_dir, result_zip, slots)
    except Exception as exc:
        return _out("UNPACK_FAILED", str(exc)[:200])
    late = {
        "result_zip": result_zip.name,
        "result_zip_sha256": compute_sha256(result_zip),
        "chat_url": safe_chat_url(chat_url, muse_url) if chat_url else "",
        "chat_url_source": source,
        "recovered_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "unpack_verified": bool(unpacked.get("verified")),
    }
    release_lock()      # reclassify_job takes the batch lock itself and re-reads the job under it
    try:
        out = lp.reclassify_job(job_dir, late_result=late, now=now)
    except lp.LaneRefusal as r:
        return _out("RECLASSIFY_REFUSED", f"{r.code}: {r.reason}", late_result=late)
    return _out("RECOVERED", "lane_result.json recomputed; run AFP lane intake --reconcile-late-result",
                late_result=late, reclassify=out)


# ---- WP S item 0: read-only evidence for AFP ``lane intake --reconcile-stale`` ---------------------------------------
STALE_RECORD_NAME = "stale_check.json"


def _clear_stale_record(job_dir: Path) -> None:
    try:
        (job_dir / STALE_RECORD_NAME).unlink()
    except OSError:
        pass


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _stale_send_epochs(old: Any, receipt: Dict[str, Any]) -> list:
    """Every send time the Muse side can read (lane result pending sends + dispatch receipt); sorted, de-duplicated."""
    found = []
    if isinstance(old, dict):
        for sub in old.get("unconfirmed_submissions") or []:
            if isinstance(sub, dict) and _num(sub.get("submitted_epoch")):
                found.append(_num(sub.get("submitted_epoch")))
    if _num(receipt.get("submitted_epoch")):
        found.append(_num(receipt.get("submitted_epoch")))
    return sorted(set(found))


def _compact_matched(matched: Any) -> list:
    """The opened Activity tasks of one scan, without their long summaries (the record is evidence, not a transcript)."""
    out = []
    for e in matched if isinstance(matched, list) else []:
        if not isinstance(e, dict):
            continue
        out.append({"names_batch": bool(e.get("names_batch")), "badge": str(e.get("badge") or "")[:40],
                    "status": str(e.get("status") or "")[:300], "group": str(e.get("group") or "")[:60],
                    "lines": [str(x)[:200] for x in (e.get("lines") or [])][:4], "opened": bool(e.get("opened")),
                    "ambiguous": bool(e.get("ambiguous")), "failure": str(e.get("failure") or "")[:80],
                    "other_batches": [str(x)[:40] for x in (e.get("other_batches") or [])][:5],
                    "time_delta_s": e.get("time_delta_s")})
    return out


async def stale_check(job_dir: Path, client: Any, *, wait_seconds: float = 60.0, project_dir: Optional[Path] = None,
                      now: Optional[float] = None, max_chats: int = 40) -> Dict[str, Any]:
    """Read-only check of a sent batch whose result never came, for ``lane intake --reconcile-stale``. Unlike
    ``recover_job`` it also works for a job with NO ``lane_result.json`` (the producer died before writing one): the
    account, the zip name and the send time come from the dispatch receipt, and ``lane_result.json`` is never created
    or changed.

    STALE_CHECKED   nothing found: ``<job_dir>/stale_check.json`` written (batch id searched, scan coverage, the opened
                    Activity tasks); AFP decides whether that is enough, after its own age gates and re-checks
    FOUND_RESULT    the result zip is on disk, in the receipt chat or in the Activity tasks: a late-recovery case, not a
                    stale close; nothing is unpacked or reclassified, no record is left (an older one is removed)
    NOT_APPLICABLE / ACCOUNT_MISMATCH / BAD_CHAT_URL / NEEDS_LOGIN / HALTED / RECOVER_ERROR / BLOCKED / BATCH_LOCKED
    as ``recover_job``. The batch lock is held from the first read to the record write, so AFP's stale close (same
    lock) never reads a record while this check or a recovery is changing the job dir.
    """
    job_dir = Path(job_dir).resolve()
    kw: Dict[str, Any] = {"wait_seconds": wait_seconds, "project_dir": project_dir, "now": now, "max_chats": max_chats}
    if not job_dir.is_dir():
        return await _stale_check_locked(job_dir, client, **kw)
    lock = _batch_lock(job_dir)
    try:
        lock.acquire()
    except lp.SessionConflictError:
        return _locked_out(job_dir)     # the holder's files, an older record included, are left alone
    try:
        return await _stale_check_locked(job_dir, client, **kw)
    finally:
        lock.release()


async def _stale_check_locked(job_dir: Path, client: Any, *, wait_seconds: float, project_dir: Optional[Path],
                              now: Optional[float], max_chats: int) -> Dict[str, Any]:
    try:
        req = lp.load_request(job_dir / lp.REQUEST_NAME)
    except Exception as exc:
        return _out("NOT_APPLICABLE", f"batch_request.json unreadable: {exc}")
    old = lp._load_json(job_dir / lp.LANE_RESULT_NAME)
    lane_present = isinstance(old, dict)
    if lane_present:
        if not lp.is_late_result_recoverable(old):
            return _out("NOT_APPLICABLE", f"status {old.get('status')}/{old.get('reason')} is not a sent batch without "
                                          "result")
        if old.get("simulate") or old.get("halted"):
            return _out("NOT_APPLICABLE", "simulated or halted run")
    elif (job_dir / lp.LANE_RESULT_NAME).exists():
        return _out("NOT_APPLICABLE", "lane_result.json is unreadable")
    batch_id = str(req.get("batch_id") or "")
    kind = str(req.get("kind") or "video")
    slots = [s for s in (req.get("slots") or []) if isinstance(s, dict)]
    if (not batch_id or kind not in lp.OUTPUT_FOLDER or not slots
            or (lane_present and old.get("batch_id") not in (None, batch_id))):
        return _out("NOT_APPLICABLE", "request has no usable batch_id / kind / slots")
    if batch_id != job_dir.name:
        return _out("NOT_APPLICABLE", "batch_id differs from the job dir name")
    batch_dir = job_dir / lp.BATCHES_DIR / batch_id
    if not batch_dir.resolve().is_relative_to(job_dir / lp.BATCHES_DIR) or not batch_dir.is_dir():
        return _out("NOT_APPLICABLE", "no batch dir")
    zip_name = result_zip_name(batch_id, kind)
    result_zip = batch_dir / zip_name
    receipt = read_dispatch_receipt(batch_dir) or {}
    account_id = str(receipt.get("account_id") or "")
    if not account_id:
        return _out("NOT_APPLICABLE", "no dispatch receipt naming the account: the account that sent the batch cannot be "
                                      "proven")
    if lane_present and str(old.get("account_id") or "") not in ("", account_id):
        return _out("ACCOUNT_MISMATCH", "dispatch receipt names another account than the lane result")
    if receipt.get("expected_result_zip") not in (None, "", zip_name):
        return _out("ACCOUNT_MISMATCH", "dispatch receipt names another result zip")
    if result_zip.exists():
        _clear_stale_record(job_dir)
        return _out("FOUND_RESULT", f"{zip_name} is already in the batch dir: a late-recovery case, not a stale close")
    sends = _stale_send_epochs(old, receipt)
    chat_url = str(receipt.get("chat_url") or "")
    muse_url = getattr(client, "muse_url", "")
    checked_chat = False
    discovery: Dict[str, Any] = {}
    try:
        got = None
        if chat_url:
            if not safe_chat_url(chat_url, muse_url):
                return _out("BAD_CHAT_URL", "the receipt chat URL is not a Muse chat URL on the configured host")
            checked_chat = True
            got = await client.recover_result_zip(account_id, chat_url, result_zip, wait_seconds=wait_seconds)
        if got is None:
            discovery = await client.discover_result_zip(
                account_id, result_zip, max_chats=max_chats, batch_id=batch_id, kind=kind, slot_count=len(slots),
                submitted_epoch=min(sends) if sends else None, thread_check=True, thread_chat_url=chat_url)
            got = discovery.get("path")
    except BlockedException as exc:
        _clear_stale_record(job_dir)
        send_halt.record_block(project_dir, send_halt.halt_info(exc, account_id, batch_id),
                               getattr(client, "account_manager", None), simulate=False)
        return _out("BLOCKED", f"challenge page on {account_id}: halt set, account taken out; tell the Owner")
    except HaltedException as exc:
        _clear_stale_record(job_dir)
        return _out("HALTED", str(exc)[:200])
    except NeedsLoginException as exc:
        _clear_stale_record(job_dir)
        return _out("NEEDS_LOGIN", str(exc)[:200])
    except Exception as exc:
        _clear_stale_record(job_dir)
        return _out("RECOVER_ERROR", f"{type(exc).__name__}: {str(exc)[:200]}; nothing written")
    if got is not None:
        _clear_stale_record(job_dir)
        return _out("FOUND_RESULT", f"{zip_name} was found for {batch_id}: a late-recovery case, not a stale close; "
                                    "nothing was unpacked or reclassified")
    checked = now if now is not None else time.time()
    scan, flags = discovery.get("scan"), discovery.get("inconclusive")
    record = {
        "schema": 1, "status": "STALE_CHECKED", "batch_id": batch_id, "account_id": account_id, "result_zip": zip_name,
        "batch_ids_searched": [batch_id], "checked_epoch": float(checked),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(checked)),
        "send_epochs": sends, "lane_result_present": lane_present, "chat_url_checked": checked_chat,
        "scan": {str(k): v for k, v in scan.items()} if isinstance(scan, dict) else None,
        "inconclusive": {str(k): bool(v) for k, v in flags.items()} if isinstance(flags, dict) else None,
        "scanned": discovery.get("scanned"), "candidates": discovery.get("candidates"),
        "candidates_total": discovery.get("candidates_total"),
        "page_utc_offset_min": discovery.get("page_utc_offset_min"),
        "host_utc_offset_min": discovery.get("host_utc_offset_min"),
        "activity_items": discovery.get("activity_items"), "matched": _compact_matched(discovery.get("matched")),
        "muse_failure": discovery.get("muse_failure") or None,
        "thread": dict(discovery["thread"]) if isinstance(discovery.get("thread"), dict) else None,
    }
    try:
        path = job_dir / STALE_RECORD_NAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        _clear_stale_record(job_dir)
        return _out("RECOVER_ERROR", f"{type(exc).__name__}: the check record could not be written")
    return _out("STALE_CHECKED", f"no {zip_name} in the receipt chat or the Activity tasks for {batch_id}; "
                                 f"{STALE_RECORD_NAME} written (the lease stays held until AFP closes it)",
                record=STALE_RECORD_NAME, scanned=discovery.get("scanned"),
                activity_items=discovery.get("activity_items"), scan=record["scan"])
