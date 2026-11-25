"""Read-only calls into the Muse page's own gateway runtime (InnoMuse wave I2, docs/muse/I2_NOTES.md).

The Muse web app talks to its backend through ``window.__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot()
.sendRequest(method, params)``. This module calls that runtime for a fixed set of READ methods only; the allowlist is
enforced here in Python and again inside the page script, and there is no generic passthrough. Nothing here ever sends,
cancels, deletes or edits anything on Muse, and nothing is injected into the page.

Used for:
* finding the Muse session of a batch we sent (``find_batch_session``), recorded as an informational pointer
  (``muse_session_id``) in the dispatch receipt and the job-dir ledger; never custody evidence.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

READ_METHODS = frozenset({"sessions.list", "chat.history"})
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")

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
    """One allowlisted read call through the page's gateway runtime. Raises MuseRpcError on any failure."""
    if method not in READ_METHODS:
        raise MuseRpcError(f"method not allowed: {method}")
    try:
        out = await page.evaluate(_RPC_JS, [method, params, int(timeout_ms)])
    except Exception as exc:   # a page error, a gateway rejection, a timeout
        raise MuseRpcError(f"{method}: {type(exc).__name__}: {str(exc)[:160]}") from None
    if not isinstance(out, dict) or out.get("__muse_rpc_unavailable") or "value" not in out:
        raise MuseRpcError(f"{method}: the page exposes no gateway runtime")
    return out["value"]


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
                             slack_s: float = 120.0, timeout_ms: int = 10000) -> Optional[str]:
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
    if len(cands) > 4:   # too many look-alikes to confirm them all: refuse rather than guess
        return None
    confirmed: List[str] = []
    for sid in cands:
        hist = await rpc_read(page, "chat.history", {"session_id": sid, "limit": 50}, timeout_ms)
        if handoff_zip in _user_attachment_names(hist):
            confirmed.append(sid)
    return confirmed[0] if len(confirmed) == 1 else None
