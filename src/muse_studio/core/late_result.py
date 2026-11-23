"""Late-result recovery for a sent lane batch (L47).

A lane run that submitted its batch but gave up waiting records FAILED / SUBMITTED_NO_RESULT; AFP intake then holds
every child AMBIGUOUS and the broker keeps the lease QUARANTINED_PENDING_RECONCILE. Muse may still post
``<batch>_result.zip`` in that chat later. ``recover_job`` reopens the batch's own chat (read-only: no upload, no
typing, no Enter), downloads the result zip, unpacks it with the same packager calls as the normal path and recomputes
``lane_result.json`` through ``lane_producer.reclassify_job(late_result=...)``. AFP intake
(``--reconcile-late-result``) is what settles the broker children; nothing here touches a lease.

No result found -> NO_RESULT: nothing is written and the lease stays held (it is never released without a receipt).
Discovery (no receipt, L49) can also find the batch's Muse task and prove it failed on Muse's side (the handoff never
reached user/files, or nothing was rendered) -> MUSE_TASK_FAILED: still nothing written and the lease still held, but
the evidence says no result will ever come, so the batch can be settled through the Owner-reconcile procedure.
"""

from __future__ import annotations

import time
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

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
    """Fetch a late result for one FAILED / SUBMITTED_NO_RESULT lane job. Returns ``{"status": CODE, ...}``:

    RECOVERED       result zip on disk, unpacked, lane_result.json recomputed (``reclassify`` keys included)
    NO_RESULT       the chat holds no result card: nothing written, the lease stays held
    MUSE_TASK_FAILED  discovery found the batch's Muse task and it proves a Muse-side failure (``evidence``): nothing
                    written, the lease stays held, no result can arrive
    NOT_APPLICABLE  the job is not a sent-without-result real run
    NO_CHAT_URL     no dispatch receipt and no operator URL (use the Owner-reconcile procedure)
    ACCOUNT_MISMATCH / BAD_CHAT_URL / UNPACK_FAILED / NEEDS_LOGIN / HALTED
    RECOVER_ERROR   unexpected error while opening the chat / discovering / downloading: nothing unpacked, the
                    lease stays held; retry later
    BLOCKED         challenge page: machine-wide halt published, account taken out; tell the Owner
    """
    job_dir = Path(job_dir).resolve()
    try:
        req = lp.load_request(job_dir / lp.REQUEST_NAME)
    except Exception as exc:  # LaneRefusal / unreadable
        return _out("NOT_APPLICABLE", f"batch_request.json unreadable: {exc}")
    old = lp._load_json(job_dir / lp.LANE_RESULT_NAME)
    if not isinstance(old, dict):
        return _out("NOT_APPLICABLE", "lane_result.json is missing or unreadable")
    if (old.get("status"), old.get("reason")) != RECOVERABLE:
        return _out("NOT_APPLICABLE", f"status {old.get('status')}/{old.get('reason')} is not a sent batch without "
                                      "result")
    if old.get("simulate") or old.get("halted"):
        return _out("NOT_APPLICABLE", "simulated or halted run")
    batch_id = str(req.get("batch_id") or "")
    kind = str(req.get("kind") or "video")
    slots = [s for s in (req.get("slots") or []) if isinstance(s, dict)]
    if not batch_id or kind not in lp.OUTPUT_FOLDER or not slots or old.get("batch_id") not in (None, batch_id):
        return _out("NOT_APPLICABLE", "request has no usable batch_id / kind / slots")
    if batch_id != job_dir.name:   # the lane contract: <film>/jobs/<batch_id>; also no path components in the id
        return _out("NOT_APPLICABLE", "batch_id differs from the job dir name")
    account_id = str(old.get("account_id") or "")
    batch_dir = job_dir / lp.BATCHES_DIR / batch_id
    if not batch_dir.resolve().is_relative_to(job_dir / lp.BATCHES_DIR):
        return _out("NOT_APPLICABLE", "batch dir escapes the job dir")
    if not account_id or not batch_dir.is_dir():
        return _out("NOT_APPLICABLE", "no account_id in lane_result or no batch dir")
    zip_name = result_zip_name(batch_id, kind)
    result_zip = batch_dir / zip_name

    receipt = read_dispatch_receipt(batch_dir) or {}
    if receipt and str(receipt.get("account_id") or "") != account_id:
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
            if chat_url:
                got = await client.recover_result_zip(account_id, chat_url, result_zip, wait_seconds=wait_seconds)
            else:
                subs = [s.get("submitted_epoch") for s in (old.get("unconfirmed_submissions") or [])
                        if isinstance(s, dict)]
                subs = [float(x) for x in subs if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
                discovery = await client.discover_result_zip(
                    account_id, result_zip, max_chats=max_chats, batch_id=batch_id, kind=kind,
                    slot_count=len(slots), submitted_epoch=min(subs) if subs else None)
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
                     "matched": discovery.get("matched") or []} if discovery else {}
            failure = discovery.get("muse_failure") if discovery else None
            if failure:
                return _out("MUSE_TASK_FAILED", f"the Muse task for {batch_id} failed ({failure.get('reason')}): no "
                                                f"{zip_name} will come; the lease stays held",
                            chat_url_source="discovery", evidence=failure, **extra)
            where = "Muse chat or Activity tasks" if discovery else "chat"
            return _out("NO_RESULT", f"no {zip_name} in the {where}; the lease stays held", chat_url_source="discovery" if discovery else source, **extra)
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
    try:
        out = lp.reclassify_job(job_dir, late_result=late, now=now)
    except lp.LaneRefusal as r:
        return _out("RECLASSIFY_REFUSED", f"{r.code}: {r.reason}", late_result=late)
    return _out("RECOVERED", "lane_result.json recomputed; run AFP lane intake --reconcile-late-result",
                late_result=late, reclassify=out)
