"""Read-only calls into the Muse page's own gateway runtime (InnoMuse wave I2, docs/muse/I2_NOTES.md).

The Muse web app talks to its backend through ``window.__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot()
.sendRequest(method, params)``. This module calls that runtime for a fixed set of READ methods only; the allowlist is
enforced here in Python and again inside the page script, and there is no generic passthrough. Nothing here ever sends,
cancels, deletes or edits anything on Muse, and nothing is injected into the page.

Used for:
* finding the Muse session of a batch we sent (``find_batch_session``), recorded as an informational pointer
  (``muse_session_id``) in the dispatch receipt and the job-dir ledger; never custody evidence.
* reading a finished result zip from the session workspace (``read_sandbox_file``, the one ``fs.raw`` call) when the
  result card shows no Download button; the client proves the file's identity first (``result_file_entry``).
"""
from __future__ import annotations

import asyncio
import base64
import re
import secrets
from typing import Any, Dict, List, Optional

READ_METHODS = frozenset({"sessions.list", "chat.history"})
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")
RPC_READ_RETRIES = 4
RPC_READ_RETRY_SLEEP_S = 2.5
FS_RAW_RETRIES = 3
FS_RAW_RETRY_SLEEP_S = 3.5

# The page side refuses any other method by itself (a second, independent allowlist).
_RPC_JS = r"""async ([method, params, ms]) => {
  const ALLOWED = ['sessions.list', 'chat.history'];
  if (!ALLOWED.includes(method)) throw new Error('muse_rpc: method not allowed: ' + method);
  const st = window.__hatchEarlyGatewayRuntimeState;
  const rt = st && st.activeRuntime && typeof st.activeRuntime.getSnapshot === 'function'
    ? st.activeRuntime.getSnapshot() : null;
  if (!rt || typeof rt.sendRequest !== 'function') return { __muse_rpc_unavailable: true };
  let timer = null;
  const t = new Promise((_, rej) => { timer = setTimeout(() => rej(new Error('muse_rpc: timeout ' + method)), ms); });
  try { return { value: await Promise.race([rt.sendRequest(method, params), t]) }; }
  finally { clearTimeout(timer); }
}"""


class MuseRpcError(Exception):
    """A read call could not be made or answered (no runtime, a timeout, a gateway error)."""


async def rpc_read(page: Any, method: str, params: Dict[str, Any], timeout_ms: int = 10000) -> Any:
    """One allowlisted read call through the page's gateway runtime, with transient WebSocket reconnect retries."""
    if method not in READ_METHODS:
        raise MuseRpcError(f"method not allowed: {method}")
    last_err: Optional[MuseRpcError] = None
    for attempt in range(RPC_READ_RETRIES):
        try:
            out = await page.evaluate(_RPC_JS, [method, params, int(timeout_ms)])
            if not isinstance(out, dict) or out.get("__muse_rpc_unavailable") or "value" not in out:
                raise MuseRpcError(f"{method}: the page exposes no gateway runtime")
            return out["value"]
        except MuseRpcError as exc:
            last_err = exc
        except Exception as exc:   # a page error, a gateway WebSocket reconnect, a timeout
            last_err = MuseRpcError(f"{method}: {type(exc).__name__}: {str(exc)[:160]}")
        if attempt + 1 < RPC_READ_RETRIES:
            await asyncio.sleep(RPC_READ_RETRY_SLEEP_S)
    assert last_err is not None
    raise last_err


def _user_attachment_names(history: Any) -> List[str]:
    names: List[str] = []
    events = history.get("chat_events") if isinstance(history, dict) else None
    for ev in events if isinstance(events, list) else []:
        if not isinstance(ev, dict) or ev.get("role") != "user" or not isinstance(ev.get("payload"), dict):
            continue
        meta = ev["payload"].get("metadata")
        atts = meta.get("attachments") if isinstance(meta, dict) else None
        for att in atts if isinstance(atts, list) else []:
            if isinstance(att, dict) and isinstance(att.get("filename"), str):
                names.append(att["filename"])
    return names


async def find_batch_session(page: Any, *, batch_id: str, handoff_zip: str, submitted_epoch: Optional[float],
                             slack_s: float = 120.0, timeout_ms: int = 30000) -> Optional[str]:
    """The Muse ``session_id`` of the batch we sent, or None when it is not EXACTLY one session.

    Candidates: sessions whose ``snippet`` names ``batch_id`` (our relay text does) and, when ``submitted_epoch`` is
    known, that were created no earlier than ``submitted_epoch - slack_s``. Each candidate is confirmed by its
    ``chat.history``: a user message must carry an attachment named exactly ``handoff_zip``. Raises MuseRpcError when
    a call fails (the caller decides whether that matters)."""
    if not batch_id or not handoff_zip:
        return None
    listing = await rpc_read(page, "sessions.list", {}, timeout_ms)
    sessions = listing.get("sessions") if isinstance(listing, dict) else None
    if not isinstance(sessions, list):
        raise MuseRpcError("sessions.list: unexpected shape")
    floor_ms = (float(submitted_epoch) - slack_s) * 1000.0 if submitted_epoch else None
    cands: List[str] = []
    for s in sessions:
        if not isinstance(s, dict):
            continue
        sid, snippet = s.get("session_id"), s.get("snippet")
        if not (isinstance(sid, str) and SESSION_ID_RE.match(sid) and isinstance(snippet, str)):
            continue
        if not re.search(r"(?<![0-9A-Za-z])" + re.escape(batch_id) + r"(?![0-9A-Za-z])", snippet):
            continue
        created = s.get("created_at_ms")
        if floor_ms is not None and not (isinstance(created, (int, float)) and created >= floor_ms):
            continue
        cands.append(sid)
    if not cands:
        primaries = [
            s.get("session_id") for s in sessions
            if isinstance(s, dict) and s.get("is_primary") is True
            and isinstance(s.get("session_id"), str) and SESSION_ID_RE.match(s["session_id"])
        ]
        if 1 <= len(primaries) <= 2:
            cands = primaries
    if len(cands) > 4:   # too many look-alikes to confirm them all: refuse rather than guess
        return None
    confirmed: List[str] = []
    for sid in cands:
        hist = await rpc_read(page, "chat.history", {"session_id": sid, "limit": 1000}, timeout_ms)
        if handoff_zip in _user_attachment_names(hist):
            confirmed.append(sid)
    return confirmed[0] if len(confirmed) == 1 else None


# ---- the one file read: fs.raw (I2 item (a), the download fallback) -------------------------------------------------------
# fs.raw returns a Blob, which cannot cross page.evaluate: it is parked on `window` under a per-call random key, read in
# base64 slices and dropped. Only this one method, only a `workspace/<file name>` or `workspace/your_files/<file name>` path;
# never a URL, never a signed link.
RAW_PATH_RE = re.compile(
    r"^workspace/(?:your_files/|goals/[A-Za-z0-9_\-]{1,120}/files/)?[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,199}$"
)
METAAIVM_RAW_URL_RE = re.compile(
    r"^https://[a-z0-9\-]+\.metaaivm\.com/media/raw/workspace/(?:your_files/|goals/[A-Za-z0-9_\-]{1,120}/files/)?[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,199}$"
)
RAW_CHUNK = 512 * 1024
RAW_MAX_BYTES = 1024 * 1024 * 1024

_RAW_OPEN_JS = r"""async ([path, ms, key]) => {
  const st = window.__hatchEarlyGatewayRuntimeState;
  const rt = st && st.activeRuntime && typeof st.activeRuntime.getSnapshot === 'function'
    ? st.activeRuntime.getSnapshot() : null;
  if (!rt || typeof rt.sendRequest !== 'function') return { __muse_rpc_unavailable: true };
  let timer = null;
  const t = new Promise((_, rej) => { timer = setTimeout(() => rej(new Error('muse_rpc: timeout fs.raw')), ms); });
  let r;
  try { r = await Promise.race([rt.sendRequest('fs.raw', { path }), t]); } finally { clearTimeout(timer); }
  const blob = r instanceof Blob ? r : (r && r.data instanceof Blob ? r.data : null);
  if (!blob) return { size: null };
  window[key] = blob;
  return { size: blob.size };
}"""

_RAW_SLICE_JS = r"""async ([key, start, end]) => {
  const b = window[key];
  if (!(b instanceof Blob)) throw new Error('muse_rpc: no parked blob');
  const u8 = new Uint8Array(await b.slice(start, end).arrayBuffer());
  let s = '';
  for (let k = 0; k < u8.length; k += 32768) s += String.fromCharCode.apply(null, u8.subarray(k, k + 32768));
  return btoa(s);
}"""

_RAW_DROP_JS = r"""([key]) => { try { delete window[key]; } catch (e) {} return true; }"""


async def read_sandbox_file(page: Any, path: str, *, expected_size: int, timeout_ms: int = 600000) -> bytes:
    """The bytes of ``path`` (``workspace/<file name>``, ``workspace/your_files/<file name>``, or
    ``workspace/goals/<slug>/files/<file name>``) in the Muse session sandbox, through ``fs.raw``.
    Retries up to ``FS_RAW_RETRIES`` times because Attempt 1 on a sleeping VM often wakes the container with
    ``GatewayRequestError: media request timed out: fs.raw`` or ``Gateway WebSocket reconnecting`` and Attempt 2 succeeds."""
    if not (isinstance(path, str) and RAW_PATH_RE.match(path) and ".." not in path):
        raise MuseRpcError("fs.raw: path outside workspace/<file name>")
    if not (isinstance(expected_size, int) and not isinstance(expected_size, bool) and 0 < expected_size <= RAW_MAX_BYTES):
        raise MuseRpcError("fs.raw: expected size out of range")
    open_timeout_ms = min(int(timeout_ms), 120000)
    last_err: Optional[MuseRpcError] = None
    for attempt in range(FS_RAW_RETRIES):
        key = "__afp_raw_" + secrets.token_hex(8)
        try:
            try:
                meta = await page.evaluate(_RAW_OPEN_JS, [path, open_timeout_ms, key])
            except Exception as exc:
                raise MuseRpcError(f"fs.raw: {type(exc).__name__}: {str(exc)[:160]}") from None
            if not isinstance(meta, dict) or meta.get("__muse_rpc_unavailable"):
                raise MuseRpcError("fs.raw: the page exposes no gateway runtime")
            size = meta.get("size")
            if size != expected_size:
                raise MuseRpcError(f"fs.raw: size {size!r} is not the announced {expected_size}")
            buf = bytearray()
            for start in range(0, size, RAW_CHUNK):
                try:
                    part = await page.evaluate(_RAW_SLICE_JS, [key, start, min(start + RAW_CHUNK, size)])
                    buf += base64.b64decode(part, validate=True)
                except Exception as exc:
                    raise MuseRpcError(f"fs.raw slice: {type(exc).__name__}: {str(exc)[:160]}") from None
            if len(buf) != expected_size:
                raise MuseRpcError(f"fs.raw: read {len(buf)} bytes, announced {expected_size}")
            return bytes(buf)
        except MuseRpcError as exc:
            last_err = exc
        finally:
            try:
                await page.evaluate(_RAW_DROP_JS, [key])
            except Exception:
                pass
        if attempt + 1 < FS_RAW_RETRIES:
            await asyncio.sleep(FS_RAW_RETRY_SLEEP_S)
    assert last_err is not None
    raise last_err


def result_file_entry(history: Any, zip_name: str) -> Optional[Dict[str, Any]]:
    """The ONE assistant file event of ``history`` that is exactly ``zip_name`` in the session workspace (label, path
    built by us, not missing, an integer size > 0), or None when there is none or more than one."""
    if not (isinstance(zip_name, str) and re.fullmatch(r"[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,199}", zip_name) and ".." not in zip_name):
        return None
    hits: List[Dict[str, Any]] = []
    events = history.get("chat_events") if isinstance(history, dict) else None
    for ev in events if isinstance(events, list) else []:
        if not isinstance(ev, dict) or ev.get("role") != "assistant" or not isinstance(ev.get("payload"), dict):
            continue
        data = ev["payload"].get("data")
        f = data.get("file") if isinstance(data, dict) else None
        if not isinstance(f, dict) or f.get("label") != zip_name:
            continue
        hits.append(f)
    if len(hits) != 1:
        return None
    f = hits[0]
    n = f.get("byte_len")
    fpath = f.get("path")
    rel_path = fpath[len("sandbox://"):] if isinstance(fpath, str) and fpath.startswith("sandbox://") else ""
    if (
        not rel_path
        or ".." in rel_path
        or not RAW_PATH_RE.match(rel_path)
        or not rel_path.endswith("/" + zip_name)
        or f.get("missing") not in (None, False)
        or not (isinstance(n, int) and not isinstance(n, bool) and n > 0)
    ):
        return None
    return {"path": rel_path, "byte_len": n}


def result_file_variant_url(history: Any, zip_name: str) -> str:
    """Return the exact ``https://<vm>.metaaivm.com/media/raw/workspace/.../<zip_name>`` URL from ``chat.history``
    for read-only sandbox HTTP liveness probing (404/410/502/503/504 expiry checks), or ``""`` if not uniquely proven."""
    if result_file_entry(history, zip_name) is None:
        return ""
    events = history.get("chat_events") if isinstance(history, dict) else None
    hits: List[Dict[str, Any]] = []
    for ev in events if isinstance(events, list) else []:
        if not isinstance(ev, dict) or ev.get("role") != "assistant" or not isinstance(ev.get("payload"), dict):
            continue
        data = ev["payload"].get("data")
        f = data.get("file") if isinstance(data, dict) else None
        if isinstance(f, dict) and f.get("label") == zip_name:
            hits.append(f)
    if len(hits) != 1:
        return ""
    variants = hits[0].get("variants")
    orig = variants.get("original") if isinstance(variants, dict) else None
    if isinstance(orig, str) and METAAIVM_RAW_URL_RE.match(orig) and orig.endswith("/" + zip_name):
        return orig
    return ""
