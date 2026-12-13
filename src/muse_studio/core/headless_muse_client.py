"""
Headless Muse AI Client
Điều khiển trình duyệt Playwright hoàn toàn headless (`headless=True`, `accept_downloads=True`)
trên từng profile tài khoản để:
1. Gửi lô tối đa 4 Keyframe (`create_keyframe_handoff`) -> nhận `{batch_id}_kf_result.zip`
2. Gửi lô tối đa 6 Video Shot (`create_batch_handoff`) -> nhận `{batch_id}_result.zip`
3. Phát hiện sớm hết Quota (`QuotaExceededException`), chặn CAPTCHA/Payment (`BlockedException`),
   và chống click nhầm nút Download của batch cũ hoặc prompt người dùng.
"""

import asyncio
import contextlib
import contextvars
import json
import math
import os
import re
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from playwright.async_api import async_playwright, BrowserContext, Page

try:
    from . import send_halt, stage_timings
    from .account_manager import BLOCK_TEXT_MARKERS, CHALLENGE_PROBE_JS, AccountManager, challenge_reason
    from .batch_packager import BatchPackager, KeyframeItem, ShotItem, compute_sha256
    from .chrome_orphan_guard import kill_orphan_profile_chrome
    from .config import DEFAULT_MUSE_URL
    from .muse_onboarding import normalize_quotes, onboarding_state, thread_loaded
    from . import muse_rpc
except ImportError:
    from core import send_halt, stage_timings
    from core.account_manager import BLOCK_TEXT_MARKERS, CHALLENGE_PROBE_JS, AccountManager, challenge_reason
    from core.batch_packager import BatchPackager, KeyframeItem, ShotItem, compute_sha256
    from core.chrome_orphan_guard import kill_orphan_profile_chrome
    from core.config import DEFAULT_MUSE_URL
    from core.muse_onboarding import normalize_quotes, onboarding_state, thread_loaded
    from core import muse_rpc


def _mark_submitted(exc: BaseException) -> None:
    """Tag a failure raised after the batch was sent, so the pool never resends it in the same run."""
    try:
        setattr(exc, "submitted", True)
    except Exception:
        pass


DISPATCH_RECEIPT_NAME = "dispatch_receipt.json"
# I2: after the Enter, look up the batch's Muse session (read-only page RPC) at most this often until found.
SESSION_CAPTURE_EVERY_S = 20.0
SESSION_CAPTURE_TIMEOUT_S = 25.0


def batch_id_of_result_zip(name: str) -> str:
    """``<batch>`` of ``<batch>_result.zip`` / ``<batch>_kf_result.zip`` (``""`` for any other name)."""
    import re
    m = re.match(r"^([0-9A-Za-z][0-9A-Za-z_\-]*?)_(?:kf_)?result\.zip$", str(name or ""))
    return m.group(1) if m else ""

# Wait between attaching the handoff and pressing Enter. The old 2 s + 1 s/MB (cap 60 s) sent 37-41 MB handoffs
# before the upload finished: the Muse agent then reported the file missing from user files and no result ever came
# (P1 video batches, 2026-11-23). Budget a slow uplink (~0.25 MB/s) instead; the packager caps handoffs at 16 MB.
UPLOAD_SETTLE_BASE_S = 3.0
UPLOAD_SETTLE_S_PER_MB = 4.0
UPLOAD_SETTLE_MAX_S = 90.0


# Ship1 D24 (2026-12-02): proxied accounts may upload slower than 0.25 MB/s. Per-run overrides, defaults unchanged:
# AFP_UPLOAD_SETTLE_S_PER_MB (seconds per MB) and AFP_UPLOAD_SETTLE_MAX_S (ceiling). A missing, non-numeric or
# non-positive value falls back to the constant; an override never shortens the wait below the defaults.
UPLOAD_SETTLE_S_PER_MB_ENV = "AFP_UPLOAD_SETTLE_S_PER_MB"
UPLOAD_SETTLE_MAX_S_ENV = "AFP_UPLOAD_SETTLE_MAX_S"


def _env_float_at_least(env: Dict[str, str], key: str, floor: float) -> float:
    try:
        v = float(str(env.get(key, "")).strip())
    except ValueError:
        return floor
    return v if v == v and v > floor else floor   # NaN and smaller values keep the default


def upload_settle_seconds(zip_bytes: int, env: Optional[Dict[str, str]] = None) -> float:
    """Seconds to let an attached handoff upload before the message is sent."""
    env = os.environ if env is None else env
    per_mb = _env_float_at_least(env, UPLOAD_SETTLE_S_PER_MB_ENV, UPLOAD_SETTLE_S_PER_MB)
    cap = _env_float_at_least(env, UPLOAD_SETTLE_MAX_S_ENV, UPLOAD_SETTLE_MAX_S)
    return min(cap, UPLOAD_SETTLE_BASE_S + per_mb * zip_bytes / 1_000_000)


# Ship1 D33/D34: wait for the chat thread body to load before attaching the handoff zip.
THREAD_LOAD_MAX_S = 120.0   # ship1 D47: a slow proxied load took > 60 s; observed 12-46 s otherwise
THREAD_LOAD_MIN_S = 5.0
THREAD_LOAD_POLL_S = 1.0
THREAD_LOAD_MAX_S_ENV = "AFP_THREAD_LOAD_MAX_S"
# Activity panel load wait (ship1e: three discoveries read an unloaded panel as "0 tasks"; a read of 60 s or more showed
# 2 / 3 / 2). The list counts as loaded once ACTIVITY_SETTLE_READS reads in a row show the same tasks.
ACTIVITY_LOAD_MAX_S = 90.0
ACTIVITY_LOAD_POLL_S = 2.0
ACTIVITY_SETTLE_READS = 4
ACTIVITY_LOAD_MAX_S_ENV = "AFP_ACTIVITY_LOAD_MAX_S"
# request-thread scan (ship2-readiness W1, evidence (d)): read the main chat up to its top, looking for the relay message
THREAD_SCAN_MAX_SCROLLS = 150
THREAD_SCAN_PAUSE_S = 2.0
THREAD_TOP_STILL_READS = 5     # about 10 s without movement or new text: older messages loaded on scroll would show
USER_ATTACH_CARD_WINDOW_S = 20.0

_USER_ATTACH_CARD_JS = """(name) => {
  if (!name) return false;
  const matches = (s) => !!s && s.includes(name) && (s.includes(', ZIP') || s.includes('\\nZIP'));
  for (const el of document.querySelectorAll('[role="button"], [aria-label]')) {
    if (matches(el.getAttribute('aria-label')) || matches(el.innerText)) return true;
  }
  const body = (document.body && document.body.innerText) || '';
  return body.includes(name + ', ZIP') || body.includes(name + '\\nZIP');
}"""


def activity_load_max_seconds(env: Optional[Dict[str, str]] = None) -> float:
    """Cap in seconds to wait for the Activity list to load (default 90, floor 10)."""
    env = os.environ if env is None else env
    try:
        v = float(str(env.get(ACTIVITY_LOAD_MAX_S_ENV, "")).strip() or ACTIVITY_LOAD_MAX_S)
    except ValueError:
        return ACTIVITY_LOAD_MAX_S
    return max(10.0, v) if math.isfinite(v) else ACTIVITY_LOAD_MAX_S


def thread_load_max_seconds(env: Optional[Dict[str, str]] = None) -> float:
    """Cap in seconds to wait for the Muse thread body to load (default 60, floor 5)."""
    env = os.environ if env is None else env
    raw = str(env.get(THREAD_LOAD_MAX_S_ENV, "")).strip()
    if not raw:
        return THREAD_LOAD_MAX_S
    try:
        v = float(raw)
    except ValueError:
        return THREAD_LOAD_MAX_S
    if not math.isfinite(v):
        return THREAD_LOAD_MAX_S
    return v if v > THREAD_LOAD_MIN_S else THREAD_LOAD_MIN_S


DOWNLOAD_BUTTON_WAIT_S = 20.0
DOWNLOAD_BUTTON_POLL_S = 0.5
DOWNLOAD_BUTTON_WAIT_S_ENV = "AFP_DOWNLOAD_BUTTON_WAIT_S"
DOWNLOAD_TIMEOUT_MS = 600000
DOWNLOAD_TIMEOUT_MS_ENV = "AFP_DOWNLOAD_TIMEOUT_MS"
DOWNLOAD_START_TIMEOUT_MS = 180000
DOWNLOAD_START_TIMEOUT_MS_ENV = "AFP_DOWNLOAD_START_TIMEOUT_MS"
_READONLY_IGNORE_QUOTA = contextvars.ContextVar("_readonly_ignore_quota", default=False)
_SEND_QUOTA_SCOPE: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "_send_quota_scope", default=None
)

# Extracts ONLY active live UI quota surfaces (composer wrapper, alerts, dialogs, toasts) plus text appearing after
# the submitted batch anchor, excluding historical chat scrollback and old right-hand Activity panel rows.
_LIVE_QUOTA_SURFACE_JS = r"""
(args) => {
  try {
    if (!document || !document.body) return null;
    const anchor = String((args && args.anchor) || '').toLowerCase();
    const handoff = String((args && args.handoff) || '').toLowerCase();
    const ta = document.querySelector('textarea[placeholder*="Message" i], textarea');
    const hasComposer = !!ta;
    const chromeParts = [];
    if (ta) {
      let box = ta.closest('form');
      if (!box) {
        const p1 = ta.parentElement;
        const p2 = p1 && p1.parentElement;
        box = (p2 && p2.tagName !== 'MAIN' && p2.tagName !== 'BODY' && (p2.innerText || '').length <= 1200) ? p2 : p1;
      }
      if (box && box.tagName !== 'MAIN' && box.tagName !== 'BODY') {
        const cloneText = (box.innerText || '');
        const taVal = (ta.value || '');
        const cleaned = taVal ? cloneText.split(taVal).join(' ') : cloneText;
        if (cleaned.length <= 1500) chromeParts.push(cleaned);
        const prev = box.previousElementSibling;
        if (prev && prev.scrollHeight <= (prev.clientHeight || 0) + 20) {
          const pt = (prev.innerText || '').trim();
          if (pt && pt.length <= 500 && !prev.querySelector('[role="button"][aria-expanded]')) {
            chromeParts.push(pt);
          }
        }
      }
    }
    const alertSel = '[role="alert"], [role="status"], [data-sonner-toast], [class*="toast" i], [class*="banner" i]';
    for (const el of Array.from(document.querySelectorAll(alertSel))) {
      if (el.closest('h3') || el.hasAttribute('data-afp-activity')) continue;
      const t = (el.innerText || '').trim();
      if (t) chromeParts.push(t.slice(0, 1500));
    }
    for (const dlg of Array.from(document.querySelectorAll('[role="dialog"]'))) {
      if (dlg.getAttribute('data-state') === 'closed') continue;
      const dt = (dlg.innerText || '').trim();
      if (dt) chromeParts.push(dt.slice(0, 2000));
    }
    const bodyText = document.body.innerText || '';
    const mainText = ((document.querySelector('main') || document.body).innerText || '');
    const mainLow = mainText.toLowerCase();
    let postAnchor = '';
    let cutIdx = -1;
    if (handoff) {
      const hi = mainLow.lastIndexOf(handoff);
      if (hi >= 0) cutIdx = Math.max(cutIdx, hi + handoff.length);
    }
    if (anchor && anchor.length >= 6) {
      const ai = mainLow.lastIndexOf(anchor);
      if (ai >= 0) cutIdx = Math.max(cutIdx, ai + anchor.length);
    }
    if (cutIdx >= 0 && cutIdx < mainText.length) {
      postAnchor = mainText.slice(cutIdx);
    }
    return {
      has_composer: hasComposer,
      anchor_found: cutIdx >= 0,
      chrome: chromeParts.join('\n'),
      body: bodyText,
      post_anchor: postAnchor,
    };
  } catch (e) {
    return null;
  }
}
"""


def download_button_wait_seconds(env: Optional[Dict[str, str]] = None) -> float:
    """Cap in seconds to wait for the result preview's Download button (default 20, floor 2)."""
    env = os.environ if env is None else env
    try:
        v = float(str(env.get(DOWNLOAD_BUTTON_WAIT_S_ENV, "")).strip() or DOWNLOAD_BUTTON_WAIT_S)
    except ValueError:
        return DOWNLOAD_BUTTON_WAIT_S
    if not math.isfinite(v):
        return DOWNLOAD_BUTTON_WAIT_S
    return max(2.0, v)


def download_timeout_ms(env: Optional[Dict[str, str]] = None) -> int:
    """Cap in milliseconds for Playwright/RPC result zip download over throttled proxies (default 600000 ms, floor 10000 ms)."""
    env = os.environ if env is None else env
    try:
        v = int(float(str(env.get(DOWNLOAD_TIMEOUT_MS_ENV, "")).strip() or DOWNLOAD_TIMEOUT_MS))
    except (ValueError, OverflowError):
        return DOWNLOAD_TIMEOUT_MS
    return max(10000, v)


def download_start_timeout_ms(env: Optional[Dict[str, str]] = None, *, is_video_zip: bool = False) -> int:
    """Wait for the browser download event, which can lag the result card by several minutes.

    Keep the browser wait separate from the gateway's own media request timeout.
    An explicit start setting retains the 180 s video floor and respects the operator's cap.
    """
    env = os.environ if env is None else env
    cap = download_timeout_ms(env)
    raw = str(env.get(DOWNLOAD_START_TIMEOUT_MS_ENV, "")).strip()
    default = min(cap, DOWNLOAD_START_TIMEOUT_MS)
    if not raw:
        return default
    try:
        v = int(float(raw))
    except (ValueError, OverflowError):
        return default
    return min(cap, max(DOWNLOAD_START_TIMEOUT_MS if is_video_zip else 5000, v))


# WP SO4 (upload poll). `AFP_PACING_UPLOAD_POLL_V1`: unset/0 = the blind sleep above, exactly as before; `shadow` = poll
# and record when the composer looked done, but still sleep the whole cap (zero risk, gathers the evidence); `1` = end the
# wait early once the composer showed the attachment and nothing was uploading for UPLOAD_POLL_STABLE polls in a row.
# The cap is always `upload_settle_seconds`, so the worst case is today's wait. Read here (local configuration only).
UPLOAD_POLL_FLAG = "AFP_PACING_UPLOAD_POLL_V1"
UPLOAD_POLL_S = 1.0
UPLOAD_POLL_STABLE = 2
UPLOAD_POLL_MIN_S = 3.0


def upload_poll_mode(env: Optional[Dict[str, str]] = None) -> str:
    """'off' | 'shadow' | 'on' from AFP_PACING_UPLOAD_POLL_V1."""
    v = str((os.environ if env is None else env).get(UPLOAD_POLL_FLAG, "")).strip().lower()
    if v == "shadow":
        return "shadow"
    return "on" if v in ("1", "true", "yes", "on") else "off"


async def wait_for_upload(probe: Callable[[], Any], cap_s: float, *, shadow: bool = False,
                          poll_s: float = UPLOAD_POLL_S, stable: int = UPLOAD_POLL_STABLE,
                          min_s: float = UPLOAD_POLL_MIN_S, sleep: Optional[Callable[[float], Any]] = None,
                          now: Optional[Callable[[], float]] = None) -> Dict[str, Any]:
    """Wait for an attached file to finish uploading, never longer than ``cap_s``. ``probe()`` (async or sync) returns
    True only on positive evidence the upload is done (attachment shown and nothing in flight); an error or anything
    else counts as "not done". Done = ``stable`` consecutive True polls and at least ``min_s`` elapsed. ``shadow``
    records the poll's verdict but still waits the whole cap. Returns ``{mode: poll|cap|shadow, waited_s, cap_s,
    poll_done_s, errors}``; a failed or never-positive probe ends at the cap, i.e. today's blind sleep."""
    out = await _wait_for_upload(probe, cap_s, shadow=shadow, poll_s=poll_s, stable=stable, min_s=min_s,
                                 sleep=sleep, now=now)
    ev_fn = getattr(probe, "evidence", None)   # WP slice2 fixes: which request satisfied the probe (path/method/size only)
    if callable(ev_fn):
        try:
            out["evidence"] = ev_fn()
        except Exception:   # noqa: BLE001 - evidence is diagnostics, never a reason to fail a send
            pass
    return out


async def _wait_for_upload(probe: Callable[[], Any], cap_s: float, *, shadow: bool, poll_s: float, stable: int,
                           min_s: float, sleep: Optional[Callable[[float], Any]],
                           now: Optional[Callable[[], float]]) -> Dict[str, Any]:
    sleep = sleep or asyncio.sleep
    clock = now or time.monotonic
    t0 = clock()
    streak, errors, done_at = 0, 0, None
    while True:
        elapsed = clock() - t0
        if elapsed >= cap_s:
            return {"mode": "shadow" if shadow and done_at is not None else "cap", "waited_s": round(elapsed, 2),
                    "cap_s": round(cap_s, 2), "poll_done_s": done_at, "errors": errors}
        try:
            res = probe()
            if asyncio.iscoroutine(res):
                # a hung page.evaluate must not outlive the cap (it would also stretch shadow mode's receipt)
                res = await asyncio.wait_for(res, timeout=max(0.1, cap_s - elapsed))
            ok = res is True
        except Exception:
            ok, errors = False, errors + 1
        elapsed = clock() - t0
        streak = streak + 1 if ok else 0
        if streak >= stable and elapsed >= min_s and done_at is None:
            done_at = round(elapsed, 2)
            if not shadow:
                return {"mode": "poll", "waited_s": done_at, "cap_s": round(cap_s, 2), "poll_done_s": done_at,
                        "errors": errors}
        await sleep(min(poll_s, max(0.0, cap_s - elapsed)))


_UPLOAD_PROBE_JS = """(name) => {
  const input = document.querySelector('input[type="file"]');
  const box = (input && (input.closest('form') || input.parentElement && input.parentElement.parentElement))
              || document.body;
  const text = (box.innerText || '') + ' ' + Array.from(box.querySelectorAll('[title],[aria-label]'))
              .map(e => (e.getAttribute('title') || '') + ' ' + (e.getAttribute('aria-label') || '')).join(' ');
  const chip = text.includes(name);
  const busy = !!box.querySelector('[role="progressbar"], progress, [aria-busy="true"], .animate-spin') ||
               /uploading|đang tải/i.test(box.innerText || '');
  return {chip, busy};
}"""


def _req_path(req: Any) -> str:
    """The full URL path only (no scheme, host, query, fragment or ``;params``). Internal: compared, never recorded."""
    try:
        return urlsplit(str(getattr(req, "url", "") or "")).path
    except Exception:   # noqa: BLE001
        return ""


_SAFE_SEGMENTS = frozenset({"api", "upload", "uploads", "file", "files", "part", "parts", "chunk", "chunks", "attachment",
                            "attachments", "session", "sessions", "ping", "poll", "status", "health", "chat", "chats",
                            "message", "messages", "media", "assets", "asset", "blob", "blobs", "multipart", "complete",
                            "init", "start", "finish", "events", "event", "track", "log", "logs", "analytics"})
_SAFE_SEGMENT = re.compile(r"^v\d{1,2}$")


def _mask_path(path: str) -> str:
    """The receipt form of a URL path: only a small allowlist of generic route words and ``vN`` segments survive,
    anything else (an id, a session token, any other word) becomes ``<id>``; ``;params`` are dropped; capped at 200."""
    out = []
    for seg in str(path or "").split("/"):
        seg = seg.split(";", 1)[0]
        out.append(seg if not seg or seg in _SAFE_SEGMENTS or _SAFE_SEGMENT.match(seg) else "<id>")
    return "/".join(out)[:200]


def _req_body_bytes(req: Any) -> Optional[int]:
    """Request body size in bytes, or None when unknown: the larger of Playwright's ``post_data_buffer`` (it can omit
    file bytes of a multipart body) and the Content-Length header (read, never logged)."""
    sizes = []
    try:
        buf = getattr(req, "post_data_buffer", None)
        if buf is not None:
            sizes.append(len(buf))
    except Exception:   # noqa: BLE001
        pass
    try:
        headers = getattr(req, "headers", None) or {}
        cl = next((v for k, v in headers.items() if str(k).lower() == "content-length"), None)
        if cl is not None and str(cl).strip().isdigit():
            sizes.append(int(str(cl).strip()))
    except Exception:   # noqa: BLE001
        pass
    return max(sizes) if sizes else None


UPLOAD_EVIDENCE_IGNORED_MAX = 12


def make_upload_probe(page: Any, file_name: str, min_body_bytes: Optional[int] = None
                      ) -> Tuple[Callable[[], Any], Callable[[], None]]:
    """(probe, detach) for ``wait_for_upload`` on a Playwright page: True when an upload request seen since the attach
    finished ok (none failed or pending) and the composer shows ``file_name`` with no progress indicator. Selectors are
    NOT verified against live Muse; without positive evidence the wait simply runs to the cap.

    WP slice2 fixes: with ``min_body_bytes`` (the attached zip's size) only a non-GET request whose body is at least
    that big, or whose URL path equals the path of an earlier such request (the upload endpoint, once seen), counts; a
    smaller or unknown-size POST (a periodic call) is no evidence. ``min_body_bytes=None`` keeps the old rule (any
    non-GET). ``probe.evidence()`` returns ``{matched, ignored}``: URL path, method and body size only (no query string,
    header or cookie)."""
    # Positive evidence needs an upload request that STARTED after the attach and FINISHED ok (requestfinished). A failed
    # write request poisons the probe (cap fallback); another request finishing never counts for the upload's own.
    state: Dict[str, Any] = {"pending": set(), "seen": 0, "finished": 0, "failed": 0, "meta": {}, "qual": set(),
                             "endpoint": None, "matched": None, "ignored": [], "bad": set()}

    def _is_write(req: Any) -> bool:
        method = str(getattr(req, "method", "GET")).upper()
        # a size-gated probe looks at bodies only: OPTIONS / HEAD preflights carry none and are never the upload
        return method in ("POST", "PUT", "PATCH") if min_body_bytes is not None else method != "GET"

    def on_req(req: Any) -> None:
        if _is_write(req):
            state["pending"].add(id(req))
            state["seen"] += 1
            path, size = _req_path(req), _req_body_bytes(req)
            state["meta"][id(req)] = {"path": _mask_path(path), "method": str(getattr(req, "method", "")).upper(),
                                      "body_bytes": size}
            if min_body_bytes is None:
                state["qual"].add(id(req))
            elif size is not None and size >= min_body_bytes:
                state["qual"].add(id(req))
                state["endpoint"] = state["endpoint"] or path
            elif path and path == state["endpoint"]:
                state["qual"].add(id(req))

    def on_response(resp: Any) -> None:
        # Playwright emits requestfinished for HTTP errors too (413, 503...) and a 3xx is not an upload that succeeded
        try:
            req, status = resp.request, int(resp.status)
        except Exception:   # noqa: BLE001
            return
        if status >= 300 and id(req) in state["pending"]:   # an error, or a redirect (e.g. to a login page)
            state["bad"].add(id(req))

    def on_finished(req: Any) -> None:
        if id(req) in state["bad"]:
            on_failed(req)
            return
        if _is_write(req) and id(req) in state["pending"]:
            state["pending"].discard(id(req))
            meta = state["meta"].pop(id(req), None) or {}
            if id(req) in state["qual"]:
                state["qual"].discard(id(req))
                state["finished"] += 1
                state["matched"] = state["matched"] or meta
            elif len(state["ignored"]) < UPLOAD_EVIDENCE_IGNORED_MAX:
                state["ignored"].append(meta)

    def on_failed(req: Any) -> None:
        if _is_write(req) and id(req) in state["pending"]:
            state["pending"].discard(id(req))
            state["meta"].pop(id(req), None)
            state["qual"].discard(id(req))
            state["bad"].discard(id(req))
            state["failed"] += 1

    page.on("request", on_req)
    page.on("requestfinished", on_finished)
    page.on("requestfailed", on_failed)
    page.on("response", on_response)

    async def probe() -> bool:
        if state["failed"] or state["pending"] or state["finished"] < 1:
            return False
        res = await page.evaluate(_UPLOAD_PROBE_JS, file_name)
        return bool(res and res.get("chip") and not res.get("busy")) and not state["pending"] and not state["failed"]

    def evidence() -> Dict[str, Any]:
        return {"matched": dict(state["matched"]) if state["matched"] else None,
                "ignored": [dict(m) for m in state["ignored"]]}

    def detach() -> None:
        for ev, fn in (("request", on_req), ("requestfinished", on_finished), ("requestfailed", on_failed),
                    ("response", on_response)):
            with contextlib.suppress(Exception):
                page.remove_listener(ev, fn)

    probe.evidence = evidence   # type: ignore[attr-defined]
    return probe, detach


def safe_chat_url(url: Any, muse_url: str) -> str:
    """The Muse chat URL worth recording: same scheme + host as `muse_url`, a non-root path; query and fragment are
    dropped (they may carry session state). Anything else gives ""."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        got, base = urlsplit(str(url or "")), urlsplit(str(muse_url or ""))
    except Exception:
        return ""
    if got.scheme not in ("http", "https") or not got.netloc or got.scheme != base.scheme:
        return ""
    if got.netloc.lower() != base.netloc.lower() or "@" in got.netloc:
        return ""
    path = got.path or "/"
    if path.rstrip("/") in ("", (base.path or "").rstrip("/")):
        return ""
    return urlunsplit((got.scheme, got.netloc, path, "", ""))


# Muse late-result discovery (L49, 2026-11-23 live probe). Muse keeps ONE main chat at the root URL; every relay message
# starts a background task listed in the right-hand Activity panel (date groups "Today" / "Yesterday" / "Nov 20", each
# item a button with title, status line and local time "18:03"). Clicking an item opens a task dialog (badge "Error" /
# "Complete", title, status line, step list, "Summary"); the URL does not change. Result zips are attachment cards in
# the main chat. All of this is read-only: the scripts below only read text, mark item buttons and scroll.
ACTIVITY_ITEMS_JS = r"""
(() => {
  const out = [];
  let n = 0, g = 0;
  for (const h of Array.from(document.querySelectorAll('h3 > button[aria-expanded]'))) {
    if (h.closest('section')) continue;   // the "N scheduled tasks" block holds schedules, not task runs
    const group = (h.innerText || '').trim().slice(0, 60);
    const hkey = String(g++);
    h.setAttribute('data-afp-group', hkey);
    const expanded = h.getAttribute('aria-expanded') === 'true';
    const box = h.parentElement && h.parentElement.parentElement && h.parentElement.parentElement.parentElement;
    const list = box && box.children.length > 1 ? box.children[1] : null;
    if (!list || !expanded) { out.push({key: '', hkey, group, expanded, lines: []}); continue; }
    let rows = 0;
    for (const b of Array.from(list.querySelectorAll('button'))) {
      const lines = (b.innerText || '').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 4).map(s => s.slice(0, 200));
      if (!lines.length) continue;
      rows++;
      // kept: a row that cannot be read whole is never silently dropped (no key, so it is never opened)
      if (lines.length < 2) { out.push({key: '', group, expanded: true, short: true, lines}); continue; }
      const key = String(n++);
      b.setAttribute('data-afp-activity', key);
      out.push({key, group, expanded: true, lines});
    }
    if (!rows) out.push({key: '', hkey, group, expanded, lines: []});   // an open group that shows no row at all
  }
  return out;
})()
"""
# Scrolls the Activity panel's scroll container one page down (lazy groups); returns false when nothing scrolls.
ACTIVITY_SCROLL_JS = r"""
(() => {
  const h = Array.from(document.querySelectorAll('h3 > button[aria-expanded]')).find(x => !x.closest('section'));
  let e = h;
  while (e && e.parentElement) {
    if (e.scrollHeight > e.clientHeight + 20 && getComputedStyle(e).overflowY !== 'visible') break;
    e = e.parentElement;
  }
  if (!e || e === document.body || e === document.documentElement) return false;
  const before = e.scrollTop;
  e.scrollTop = before + Math.max(200, e.clientHeight - 40);
  return e.scrollTop > before;
})()
"""
# Minutes east of UTC of the clock the page prints the task times in (compared with this machine's by AFP).
PAGE_UTC_OFFSET_JS = "(() => -new Date().getTimezoneOffset())()"
# The open task dialog: badge, title, status line, failed step labels and the whole text (for the batch_id check).
TASK_DIALOG_JS = r"""
(() => {
  const ds = Array.from(document.querySelectorAll('[role=dialog]')).filter(d => d.getAttribute('data-state') !== 'closed');
  const d = ds.length ? ds[ds.length - 1] : null;
  if (!d) return null;
  const h2 = d.querySelector('h2');
  const spans = h2 ? Array.from(h2.children).filter(c => c.tagName === 'SPAN').map(s => (s.innerText || '').trim()) : [];
  const p = h2 && h2.parentElement ? Array.from(h2.parentElement.children).find(c => c.tagName === 'P') : null;
  const failed = Array.from(d.querySelectorAll('[data-testid=goal-action-failed-icon]')).map(i => {
    const b = i.closest('button'); return b ? (b.innerText || '').trim().slice(0, 200) : ''; });
  return {badge: spans.length > 1 ? spans[0].slice(0, 40) : '', title: (spans.length ? spans[spans.length - 1] : '').slice(0, 200),
          status: p ? (p.innerText || '').trim().slice(0, 2000) : '', failed_steps: failed,
          text: (d.innerText || '').slice(0, 30000)};
})()
"""
# Scrolls every scrollable element outside the Activity panel one page up, so the main chat renders older cards.
CHAT_SCROLL_UP_JS = r"""
(() => {
  let moved = 0;
  for (const e of Array.from(document.querySelectorAll('main, main *, body > div *'))) {
    if (e.scrollHeight <= e.clientHeight + 20 || e.scrollTop <= 0) continue;
    if (e.querySelector('h3 > button[aria-expanded]') || e.closest('[role=dialog]')) continue;
    const st = getComputedStyle(e).overflowY;
    if (st !== 'auto' && st !== 'scroll') continue;
    e.scrollTop = Math.max(0, e.scrollTop - Math.max(400, e.clientHeight)); moved++;
  }
  return moved;
})()
"""

# Request-thread scan: start at the newest end of every scroller, then go up less than one view at a time, so a list
# that only mounts visible messages shows each of them at least once. ``below`` counts scrollers not yet at their top.
# A column-reverse scroller counts its offset downwards from 0.
_SCROLLERS_JS = r"""
  const list = [document.scrollingElement].concat(Array.from(document.querySelectorAll('main, main *, body > div *')))
    .filter(e => e && e.scrollHeight > e.clientHeight + 20 && !e.closest('[role=dialog]')
      && (e === document.scrollingElement || ['auto', 'scroll', 'overlay'].includes(getComputedStyle(e).overflowY)));
  const rev = e => getComputedStyle(e).flexDirection === 'column-reverse';
  const top = e => rev(e) ? e.clientHeight - e.scrollHeight : 0;
"""
THREAD_BOTTOM_JS = "(() => {" + _SCROLLERS_JS + r"""
  for (const e of list) e.scrollTop = rev(e) ? 0 : e.scrollHeight;
  return list.length;
})()"""
THREAD_UP_JS = "(() => {" + _SCROLLERS_JS + r"""
  let moved = 0, below = 0;
  for (const e of list) {
    const before = e.scrollTop;
    if (before > top(e) + 1) e.scrollTop = Math.max(top(e), before - Math.max(100, Math.floor(e.clientHeight * 0.8)));
    if (Math.abs(e.scrollTop - before) >= 1) moved++;
    if (e.scrollTop > top(e) + 1) below++;
  }
  return {moved, below};
})()"""

_TASK_DIALOG_TEXT_CAP = 30000   # the text slice in TASK_DIALOG_JS
_TASK_SUMMARY_CAP = 6000
_TASK_STATUS_CAP = 2000     # the status slice in TASK_DIALOG_JS
_MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                           "dec"))}
# A task that proves Muse never had the handoff (or rendered nothing): its result can never arrive.
_TASK_FAILURE_MARKERS = (
    ("not found in user/files", "handoff_not_in_user_files"),
    ("not found in user files", "handoff_not_in_user_files"),
    ("receipt not found", "handoff_not_in_user_files"),
    ("handoff verification failed", "handoff_verification_failed"),
    ("no files found", "handoff_not_in_user_files"),
    # whole-batch statements only: "could not render S06" (one shot) is not a failure of the batch
    ("couldn't render them", "nothing_rendered"),
    ("could not render them", "nothing_rendered"),
    ("couldn't render any", "nothing_rendered"),
    ("could not render any", "nothing_rendered"),
    ("couldn't render the batch", "nothing_rendered"),
    ("could not render the batch", "nothing_rendered"),
    ("nothing was rendered", "nothing_rendered"),
    ("no shots were rendered", "nothing_rendered"),
    ("no videos were rendered", "nothing_rendered"),
    ("can't find that handoff", "handoff_not_in_user_files"),
    ("isn't in the workspace", "handoff_not_in_user_files"),
    ("never arrived", "handoff_not_in_user_files"),
)
# A "Complete" task whose status / summary also reports a success (a retry, a packaged result) is inconclusive: the
# failure words may describe an earlier attempt and the result can still be in the chat.
_TASK_SUCCESS_CUES = ("retried", "retry", "succeeded", "successfully", "packaged", "result zip", "result.zip",
                      "_result", "delivered", "ready", "saved", "rendered all", "all six", "all 6", "attached",
                      "generated", "in progress", "delivery", "videos are", "shots are")
# "could not render any more shots" after rendering some is a partial result, not a failure of the batch
_TASK_MARKER_QUALIFIER = r"\s*(?:more|further|other|remaining|of the remaining|additional)\b"
# a report that some shots did render ("Rendered S01 through S05", "produced 4 videos") is a partial success
_TASK_PARTIAL_RENDER = (r"\b(?:rendered|produced|created|made|finished)\s+(?:s\d|shots?\b|videos?\b|clips?\b|\d|one\b|"
                        r"two\b|three\b|four\b|five\b|six\b|seven\b|eight\b|the first|some\b|several\b|most\b)")
_WORD_NUM = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}


def activity_item_time(group: str, time_txt: str, now_local: Any) -> Any:
    """Local datetime of an Activity item from its date group ("Today", "Yesterday", "Nov 20", "20 Nov",
    "20 thg 11") and its time line ("18:03", "6:03 PM"); None when either does not parse."""
    import re
    from datetime import datetime, timedelta
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*(?:([ap])\.?\s*m\.?)?\s*", str(time_txt or ""), re.I)
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if m.group(3):
        if not 1 <= hh <= 12:
            return None
        hh = hh % 12 + (12 if m.group(3).lower() == "p" else 0)
    if hh > 23 or mm > 59:
        return None
    g = str(group or "").strip().lower()
    if g == "today":
        day = now_local.date()
    elif g == "yesterday":
        day = (now_local - timedelta(days=1)).date()
    else:
        month = dom = year = None
        a = re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,?\s*(\d{4}))?", g)
        b = re.fullmatch(r"(\d{1,2})\s+([a-z]{3})[a-z]*\.?(?:,?\s+(\d{4}))?", g)
        c = re.fullmatch(r"(\d{1,2})\s+thg\s+(\d{1,2})(?:,?\s*(\d{4}))?", g)
        if a and a.group(1) in _MONTHS:
            month, dom, year = _MONTHS[a.group(1)], int(a.group(2)), a.group(3)
        elif b and b.group(2) in _MONTHS:
            month, dom, year = _MONTHS[b.group(2)], int(b.group(1)), b.group(3)
        elif c:
            month, dom, year = int(c.group(2)), int(c.group(1)), c.group(3)
        if month is None:
            return None
        try:
            if year:
                day = datetime(int(year), month, dom).date()
            else:
                day = datetime(now_local.year, month, dom).date()
                if day > now_local.date():   # "Dec 30" seen on Jan 2 without a year: last year
                    day = datetime(now_local.year - 1, month, dom).date()
        except ValueError:
            return None
    return datetime(day.year, day.month, day.day, hh, mm)


def activity_scan_summary(items: List[Dict[str, Any]], stats: Optional[Dict[str, Any]], now_local: Any,
                          batch_id: str) -> Dict[str, Any]:
    """How far back one Activity listing reached (``--stale-check``; read-only arithmetic on what was listed).

    ``list_end``: the scroll stopped because the list stopped moving, not because the round limit or a failed read ended
    it. ``read_errors``: page reads or scrolls that raised (None: not counted, so not a clean read).
    ``collapsed_remaining``: date groups that never showed a row in any round. ``unparsed``: tasks whose date group or
    time did not parse, plus rows too short to be read as a task. ``oldest_epoch`` / ``newest_epoch``: local-clock epochs
    of the oldest and newest task with a parsed time (minute precision). ``named_items``: listed rows whose lines name
    ``batch_id``."""
    import re
    st = stats if isinstance(stats, dict) else {}
    keyed = [it for it in items if it.get("key")]
    bid = re.compile(r"(?<![0-9a-z])" + re.escape(batch_id.lower()) + r"(?![0-9a-z])") if batch_id else None
    short = [r for r in (st.get("short_rows") or []) if isinstance(r, dict)]
    times = []
    unparsed = len(short)
    oldest_group = ""
    for it in keyed:
        lines = [str(x) for x in (it.get("lines") or [])]
        t = activity_item_time(str(it.get("group") or ""), lines[-1] if lines else "", now_local)
        if t is None:
            unparsed += 1
        else:
            times.append((t.timestamp(), str(it.get("group") or "")))
    if times:
        oldest_group = min(times)[1]
    return {"items": len(keyed), "list_end": bool(st.get("list_end")), "rounds": st.get("rounds"),
            "loaded": st.get("loaded") is True, "load_wait_s": st.get("load_wait_s"),
            "load_reason": str(st.get("load_reason") or "")[:160],
            "read_errors": st.get("read_errors"),
            "collapsed_remaining": st.get("collapsed_remaining"), "unparsed": unparsed,
            "oldest_epoch": min(times)[0] if times else None, "oldest_group": oldest_group[:60],
            "newest_epoch": max(times)[0] if times else None,
            "named_items": sum(1 for it in keyed + short
                               if bid and bid.search(" ".join(str(x) for x in (it.get("lines") or [])).lower()))}


def _title_fits(text: str, kind: str, slot_count: Optional[int]) -> bool:
    """An Activity title that reads like this batch's task: "Render 6 video shots" / "Generate 3 keyframes"."""
    import re
    t = text.lower()
    if kind == "stills":
        fits = "keyframe" in t
    else:
        fits = bool(re.search(r"\b(render|video|shot)", t)) and "keyframe" not in t
    if fits and slot_count:
        n = int(slot_count)
        counts = re.findall(r"\b\d+\b", t)
        fits = not counts or str(n) in counts or _WORD_NUM.get(n, "\0") in t
    return fits


def rank_activity_items(items: List[Dict[str, Any]], *, batch_id: str, kind: str, slot_count: Optional[int],
                        submitted_epoch: Optional[float], now_local: Any, limit: int,
                        window_s: Tuple[float, float] = (-180.0, 6 * 3600.0)) -> List[Dict[str, Any]]:
    """The Activity items worth opening for one batch, best first, at most `limit`. An item names the batch, or it
    started inside `window_s` of the submit time (local clock, minute precision); one naming the batch ranks first,
    then a fitting title ("Render 6 video shots" / "Generate 3 keyframes"), then the time distance. Without a submit
    time only items that name the batch or carry a fitting title count, in page order."""
    import re
    from datetime import datetime
    sub = datetime.fromtimestamp(float(submitted_epoch)) if submitted_epoch else None
    bid = re.compile(r"(?<![0-9a-z])" + re.escape(batch_id.lower()) + r"(?![0-9a-z])") if batch_id else None
    ranked = []
    for pos, it in enumerate(items):
        lines = [str(x) for x in (it.get("lines") or [])]
        if len(lines) < 2 or not it.get("key"):
            continue
        named = bool(bid and bid.search(" ".join(lines).lower()))
        fits = _title_fits(lines[0], kind, slot_count)
        t = activity_item_time(str(it.get("group") or ""), lines[-1], now_local)
        delta = (t - sub).total_seconds() if (t is not None and sub is not None) else None
        in_window = delta is not None and window_s[0] <= delta <= window_s[1]
        if not (named or in_window or (sub is None and fits)):
            continue
        ranked.append(((0 if named else 1, 0 if fits else 1, abs(delta) if delta is not None else float("inf"), pos),
                       {**it, "time_delta_s": delta}))
    ranked.sort(key=lambda r: r[0])
    return [r[1] for r in ranked[:max(0, int(limit))]]


def task_dialog_evidence(dialog: Optional[Dict[str, Any]], batch_id: str) -> Dict[str, Any]:
    """Evidence from one open task dialog: whether it names the batch (the identity check) and whether it proves a
    Muse-side failure. Only a FINISHED task can: badge "Error" (reason from its status line / summary, else
    "task_error"), or badge "Complete" whose status line or summary says the handoff was missing / nothing was
    rendered. Either way the status line and the whole summary must report no success (a retry, a packaged result:
    `_TASK_SUCCESS_CUES`), the summary must not be cut off, and the dialog must name no other batch (another
    12-hex batch id or another `<id>_handoff/_result.zip`): the failure must be attributable to this batch.
    A running task, an unknown badge, a failed step later superseded by success, and marker words inside the step
    bodies (e.g. a quoted `|| echo "NOT FOUND in user/files"` command) never count."""
    import re
    d = dialog or {}
    text = str(d.get("text") or "")
    named = bool(batch_id) and re.search(
        r"(?<![0-9a-zA-Z])" + re.escape(batch_id) + r"(?![0-9a-zA-Z])", text) is not None
    bid = str(batch_id or "").lower()
    others = sorted({t for t in re.findall(r"(?<![0-9a-z])([0-9a-f]{12})(?![0-9a-z])", text.lower()) if t != bid}
                    | {t for t in re.findall(r"(?<![\w.\-])([\w\-]+?)_(?:kf_)?(?:handoff|result)\.zip", text.lower())
                       if t != bid})
    lines = [x.strip() for x in text.split("\n") if x.strip()]
    summary = ""
    for i, ln in enumerate(lines):
        if ln == "Summary" and i + 1 < len(lines):
            summary = " ".join(lines[i + 1:])     # the whole summary: a success may follow the failure it retried
    # the dialog text is capped (TASK_DIALOG_JS); a cut summary may have lost its success line
    truncated = (len(text) >= _TASK_DIALOG_TEXT_CAP or len(summary) > _TASK_SUMMARY_CAP
                 or len(str(d.get("status") or "")) >= _TASK_STATUS_CAP)
    summary = summary[:_TASK_SUMMARY_CAP]
    failed = [str(x)[:200] for x in (d.get("failed_steps") or []) if str(x).strip()]
    badge = str(d.get("badge") or "")[:40]
    hay = " ".join([str(d.get("status") or ""), summary]).lower()
    marker = next((why for mk, why in _TASK_FAILURE_MARKERS
                   if re.search(re.escape(mk) + r"(?!" + _TASK_MARKER_QUALIFIER + r")", hay)), "")
    state = badge.strip().lower()
    conclusive = (not truncated and not others and not any(cue in hay for cue in _TASK_SUCCESS_CUES)
                  and not re.search(_TASK_PARTIAL_RENDER, hay))
    if state == "error" and conclusive:
        reason = marker or "task_error"
    elif state == "complete" and conclusive:
        reason = marker
    else:
        reason = ""
    return {"names_batch": named, "badge": badge, "title": str(d.get("title") or "")[:200],
            "status": str(d.get("status") or "")[:300], "summary": summary[:400], "failed_steps": failed,
            "other_batches": others[:5], "failure": reason}


def _has_exact_name(text: str, name: str) -> bool:
    """`name` appears in `text` as a whole file name (not as the tail or head of a longer one)."""
    import re
    return re.search(r"(?<![\w.\-])" + re.escape(name) + r"(?![\w\-]|\.\w)", text) is not None


def write_dispatch_receipt(directory: Path, receipt: Dict[str, Any]) -> bool:
    """Atomically write `dispatch_receipt.json` (account, zip names, submit time, chat URL; never cookies).
    Best-effort: returns False instead of raising, so it can never replace a send's own outcome."""
    try:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / (DISPATCH_RECEIPT_NAME + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(receipt, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, directory / DISPATCH_RECEIPT_NAME)
        return True
    except Exception:
        return False


def read_dispatch_receipt(directory: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads((Path(directory) / DISPATCH_RECEIPT_NAME).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


class HeadlessMuseException(Exception):
    pass


class QuotaExceededException(HeadlessMuseException):
    pass


class SessionInvalidException(HeadlessMuseException):
    pass


class NeedsLoginException(SessionInvalidException):
    """The account needs an interactive/automatic login and this client was told it must not do one (lane mode)."""


class ThreadNotLoadedException(HeadlessMuseException):
    """The chat thread never loaded before attach (ship1 D47): nothing attached, nothing sent (NOT_SENT). Not a
    session fault, so the account is not marked ERROR."""


class GenerationFailedException(HeadlessMuseException):
    pass


class BlockedException(HeadlessMuseException):
    """CAPTCHA, verification or unusual-activity page: ALL Muse sending stops (never a failover to another account).

    Carries the `submitted` flag like the other failures, so a block after the submit keystroke is reconciled."""


class LeaseLostException(HeadlessMuseException):
    """The account's lane lease was lost before the submit keystroke: the batch was never sent."""


class HaltedException(LeaseLostException):
    """Muse sending is halted machine-wide (a block seen anywhere, or a stop signal present): never sent."""


def trip_block(reason: str, account_id: Optional[str] = None, batch_id: Optional[str] = None) -> "BlockedException":
    """A block was just seen: stop ALL Muse sending synchronously (Enter disabled in memory, halt published under the
    halt-file lock) BEFORE any awaited cleanup, then hand back the exception to raise."""
    exc = BlockedException(reason)
    exc.account_id, exc.batch_id = account_id, batch_id
    send_halt.publish_halt(send_halt.halt_info(exc, account_id, batch_id))
    return exc


def raise_if_halted(account_id: Optional[str] = None) -> None:
    stop = send_halt.send_stop()
    if stop is not None:
        exc = HaltedException(
            f"Muse sending halted ({stop.get('signal')}: {stop.get('reason')}); not sent on {account_id}"
        )
        exc.stop = dict(stop)  # the engine adopts this record as the run's halt (never a silent NOT_SENT loss)
        raise exc


async def pre_submit_gate(page: Any, account_id: str, lease_guard: Optional[Callable[[], bool]] = None,
                          batch_id: Optional[str] = None) -> None:
    """The ONE gate right before every real submit keystroke / Generate click (headless client and web UI worker).

    1. Probe the page for a visible challenge or notice (a challenge that appeared during the upload is caught here,
       and published as a machine-wide halt before raising). A page that cannot be probed is not submitted.
    2. Synchronously from here to the keystroke: the in-memory stop and the machine-wide stop signals (read under the
       halt-file lock), then the lease. Any of them refuses: the batch was never sent.
    3. Runtime lane mode (STUDIO_LANE_MODE=1): only a broker-backed ``BrokerLeaseGuard`` may open the Enter; a missing
       guard or a plain callable would skip the broker CHECK_GO, so it is refused before anything else. Simulated
       sends never reach this gate.
    """
    if os.environ.get("STUDIO_LANE_MODE") == "1":
        from muse_studio.core.lane_producer import BrokerLeaseGuard
        if not isinstance(lease_guard, BrokerLeaseGuard):
            raise LeaseLostException(f"LANE_MODE_STANDALONE_REFUSED: no broker lease_guard for {account_id} in "
                                     "runtime lane mode; batch not sent")
    try:
        probe = await page.evaluate(CHALLENGE_PROBE_JS)
    except Exception as exc:
        raise SessionInvalidException(f"Page probe failed before submit on {account_id}: {exc}") from exc
    reason = challenge_reason(probe)
    if reason:
        raise trip_block(reason, account_id, batch_id)
    raise_if_halted(account_id)
    if lease_guard is not None and not lease_guard():
        raise LeaseLostException(f"Lease of {account_id} lost before submit: batch not sent")


class HeadlessMuseClient:
    """Client Playwright Headless điều phối tương tác batch với Muse VM."""

    _profile_locks: Dict[str, asyncio.Lock] = {}

    QUOTA_MARKERS = (
        "out of usage",
        "quota exceeded",
        "out of credits",
        "out of credit",
        "limit reached",
        "no credits remaining",
        "insufficient credits",
        "daily limit",
        "hết lượt",
        # Muse's real quota-out (2026-11-24 12:53, HTTP 429, rolling 24 h video limit)
        "video limit for the last 24 hours",
        "daily budget exhausted",
        "quotaexceededexception",
        "http 429",
        "status 429",
        "error 429",
    )
    # A Muse outage is never a quota-out: it must not park an account.
    OUTAGE_MARKERS = (
        "upstream_unavailable",
        "generation did not complete",
    )
    CAPTCHA_MARKERS = (
        "verify you are human",
        "hcaptcha",
        "recaptcha",
        "cf-turnstile",
    )

    BLOCK_MARKERS = BLOCK_TEXT_MARKERS

    def __init__(self, account_manager: AccountManager, muse_url: str = DEFAULT_MUSE_URL):
        self.account_manager = account_manager
        self.muse_url = muse_url
        self._keep_warm: bool = False
        # Lane mode (AFP_MUSE_LANE_CONTRACT section 11) sets this False: no implicit login, no OTP fallback, an expired
        # session raises NeedsLoginException before anything is typed or sent. Standalone use keeps the default.
        self.allow_auto_login: bool = True
        self._warm_sessions: Dict[str, Tuple[Any, BrowserContext, Page]] = {}

    def enable_warm_pool(self, enabled: bool = True) -> None:
        """Bật/tắt chế độ giữ ấm phiên trình duyệt theo account_id giữa các batch liên tiếp."""
        self._keep_warm = bool(enabled)

    @property
    def warm_account_ids(self) -> set[str]:
        return {aid for aid, (_, _, page) in self._warm_sessions.items() if not page.is_closed()}

    @staticmethod
    def compute_adaptive_timeout(batch_size: int, is_video: bool = True) -> int:
        """Tính timeout thích ứng theo kích thước batch thay vì chờ cứng 240s/480s."""
        # A positive MUSE_VIDEO_TIMEOUT_S / MUSE_KF_TIMEOUT_S fixes the wait for that kind (operator override).
        env = os.environ.get("MUSE_VIDEO_TIMEOUT_S" if is_video else "MUSE_KF_TIMEOUT_S", "").strip()
        if env.isdigit() and int(env) > 0:
            wait = int(env)
        else:
            n = max(1, int(batch_size))
            if is_video:
                # Max-resolution video batches on Muse take well over the old 120 + 65 n (510 s for 6): P1 vt1b2/vt1b1
                # timed out with SUBMITTED_NO_RESULT, which holds the account lease until reconciled (L47, 2026-11-23).
                wait = max(600, min(2400, 300 + n * 240))
            else:
                # Multi-reference stills (plates, per-shot keyframes) often take 4-8 min for a 4-image batch on Muse;
                # the old 90 + 35 n (230 s for 4) timed out before the result zip appeared (P1 k1-k3, 2026-11-23).
                wait = max(300, min(900, 180 + n * 150))
        # MUSE_WAIT_CAP_S (set by the lane runner from producer_timeout_s): the wait never outlasts the kill that guards it
        cap = os.environ.get("MUSE_WAIT_CAP_S", "").strip()
        if cap.isdigit() and int(cap) > 0:
            wait = min(wait, int(cap))
        return wait

    async def _evict_warm_session(self, account_id: str) -> None:
        """Đóng và loại bỏ phiên trình duyệt giữ ấm của một tài khoản."""
        sess = self._warm_sessions.pop(account_id, None)
        if not sess:
            return
        pw, context, _page = sess
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    async def close_all_sessions(self, keep_account_ids: Iterable[str] = ()) -> None:
        """Đóng các phiên Playwright nằm ngoài danh sách tài khoản tiếp tục chạy."""
        for aid in set(self._warm_sessions).difference(keep_account_ids):
            await self._evict_warm_session(aid)

    async def _trim_warm_sessions_for_ram(self, current_account_id: str) -> None:
        """Bound warm Chromium pool size and evict idle sessions immediately when free physical RAM gets tight."""
        try:
            max_warm = max(0, int(os.environ.get("MUSE_MAX_WARM_BROWSERS", "2")))
        except ValueError:
            max_warm = 2
        try:
            from studio_face.cpu_governor import system_memory_status

            mem = system_memory_status()
            if int(mem.get("avail_mb") or 8192) < 2400 or int(mem.get("load_pct") or 0) >= 86:
                max_warm = min(max_warm, 1)
            if int(mem.get("avail_mb") or 8192) < 1600 or int(mem.get("load_pct") or 0) >= 92:
                max_warm = 0
        except Exception:
            pass
        stale_closed = [aid for aid, (_, _, pg) in list(self._warm_sessions.items()) if pg is None or pg.is_closed()]
        for aid in stale_closed:
            await self._evict_warm_session(aid)
        while len(self._warm_sessions) > max_warm:
            victim = next((aid for aid in self._warm_sessions if aid != current_account_id), next(iter(self._warm_sessions)))
            await self._evict_warm_session(victim)

    @classmethod
    def _get_lock(cls, account_id: str) -> asyncio.Lock:
        lock = cls._profile_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            cls._profile_locks[account_id] = lock
        return lock

    async def _ensure_logged_in(self, account_id: str) -> Dict[str, Any]:
        acc = self.account_manager.get_account(account_id)
        if not acc:
            raise SessionInvalidException(f"Không tìm thấy tài khoản {account_id}")
        if acc.get("status") != "READY":
            if not self.allow_auto_login:
                raise NeedsLoginException(f"NEEDS_LOGIN: account {account_id} is not READY and lane mode never logs in")
            await self._evict_warm_session(account_id)
            res = await asyncio.to_thread(self.account_manager.auto_login_and_verify, account_id, self.muse_url)
            if res.get("status") == "BLOCKED":
                raise trip_block(f"BLOCKED: CAPTCHA / verification page at login of {account_id}", account_id)
            if res.get("status") != "READY":
                raise SessionInvalidException(f"Tài khoản {account_id} chưa sẵn sàng: {res.get('message')}")
            acc = self.account_manager.get_account(account_id)
        return acc

    @staticmethod
    async def _is_chat_ready(page: Page, allow_onboarding_pending: bool = False) -> bool:
        """Composer + file input present and no blocking screen. `allow_onboarding_pending`: read-only result recovery
        and discovery may run on an account whose onboarding question is still open (Codex review 4105a973 #4)."""
        try:
            body_txt = await page.locator("body").inner_text(timeout=3000) or ""
            norm_body = normalize_quotes(body_txt)
            if not allow_onboarding_pending and onboarding_state(body_txt) == "pending":
                return False
            if any(k in norm_body for k in ("choose your", "confirm your birthday", "enter the 6-digit")):
                return False
            box = page.locator('textarea[placeholder*="Message" i], textarea').first
            file_in = page.locator('input[type="file"]').first
            return (await box.count() > 0 and await box.is_visible()) and (await file_in.count() > 0)
        except Exception:
            return False

    async def _wait_for_thread_loaded(self, page: Page, account_id: str, receipt: Dict[str, Any]) -> None:
        """Poll body inner_text until the chat thread loads or AFP_THREAD_LOAD_MAX_S elapses (ship1 D33).

        Each poll runs the page challenge check first, so a verification screen halts sending instead of timing out
        as a session error. A timeout raises ThreadNotLoadedException before any attach: on 2026-12-02 an attach after
        a 60 s timeout reached Muse without the zip (ship1 D47, job 5b69fcf0d901). This bundle has no empty new chat
        (`_start_fresh_chat` lands in the main thread, whose history always loads), so refusing is the safe default."""
        cap_s = thread_load_max_seconds()
        t0 = time.monotonic()
        reload_attempted = False
        while True:
            await self._check_page_errors(page, account_id)
            try:
                body_txt = await page.locator("body").inner_text(timeout=3000) or ""
            except Exception:
                body_txt = ""
            elapsed = time.monotonic() - t0
            if thread_loaded(body_txt):
                receipt["thread_wait_s"] = round(elapsed, 2)
                return
            # Single mid-wait SPA hydration recovery: when a real >=20s load cap is active and the page is stuck on a
            # blank/loading SPA shell (`body_chars <= 80`) past 35s (or 40% of `cap_s`), reload once before timing out.
            if (
                cap_s >= 20.0
                and not reload_attempted
                and elapsed >= min(35.0, cap_s * 0.40)
                and len(body_txt.strip()) <= 80
                and hasattr(page, "reload")
            ):
                reload_attempted = True
                receipt["thread_reload_attempted"] = True
                try:
                    await page.reload(wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass
                continue
            if elapsed >= cap_s:
                receipt["thread_wait_s"] = round(elapsed, 2)
                receipt["thread_wait_timeout"] = True
                receipt["thread_body_chars"] = len(body_txt.strip())
                raise ThreadNotLoadedException(
                    f"THREAD_NOT_LOADED after {elapsed:.1f}s (body_chars={len(body_txt.strip())}) on {account_id}")
            await asyncio.sleep(min(THREAD_LOAD_POLL_S, max(0.0, cap_s - elapsed)))

    @staticmethod
    async def _has_user_attachment_card(page: Page, handoff_name: str) -> bool:
        """Best-effort evidence check for the user's attached zip card after Enter. Never raises."""
        try:
            res = await asyncio.wait_for(page.evaluate(_USER_ATTACH_CARD_JS, handoff_name), timeout=2.0)
            return res is True
        except Exception:
            return False

    EXPLICIT_24H_BUDGET_MARKERS = (
        "video limit for the last 24 hours",
        "video_daily_budget_exhausted",
        "daily video limit",
        "daily budget exhausted",
    )

    @classmethod
    def matched_quota_marker(cls, text: str) -> Optional[str]:
        """Return the matched ``QUOTA_MARKERS`` entry when ``text`` reports quota-out (None on outage or clean text)."""
        low = (text or "").lower()
        if "upstream_unavailable" in low:
            return None
        for bm in cls.EXPLICIT_24H_BUDGET_MARKERS:
            if bm in low:
                return bm
        if any(m in low for m in cls.OUTAGE_MARKERS):
            return None
        for m in cls.QUOTA_MARKERS:
            if m in low:
                return m
        return None

    async def _wait_for_session_chat_ready(
        self, page: Page, account_id: Optional[str], max_wait_s: Optional[float] = None
    ) -> bool:
        """Wait for the SPA composer (`textarea` + `input[type=file]`) to hydrate after `domcontentloaded`, avoiding
        false `NEEDS_LOGIN` throws when a proxy load takes >2.0s while exiting early on real login/onboarding walls."""
        cap = (
            float(max_wait_s)
            if max_wait_s is not None
            else max(2.0, float(os.environ.get("AFP_SESSION_READY_MAX_S") or "18.0"))
        )
        t0 = time.monotonic()
        while True:
            await self._check_page_errors(page, account_id)
            if await self._is_chat_ready(page):
                return True
            elapsed = time.monotonic() - t0
            if elapsed >= 4.0:
                try:
                    cur_url = str(getattr(page, "url", "") or "").lower()
                    body_txt = await page.locator("body").inner_text(timeout=2000) or ""
                    norm_b = normalize_quotes(body_txt)
                    if any(u in cur_url for u in ("/login", "/signin", "/auth", "facebook.com", "instagram.com")):
                        return False
                    if onboarding_state(body_txt) == "pending":
                        return False
                    if any(
                        w in norm_b
                        for w in (
                            "log in to continue",
                            "sign in to continue",
                            "continue with instagram",
                            "continue with facebook",
                            "choose your",
                            "confirm your birthday",
                            "enter the 6-digit",
                        )
                    ):
                        return False
                except Exception:
                    pass
            if elapsed >= cap:
                return False
            await asyncio.sleep(min(1.5, max(0.2, cap - elapsed)))

    @classmethod
    def is_quota_out_text(cls, text: str) -> bool:
        """True when ``text`` is Muse itself reporting quota-out; False for an outage (``OUTAGE_MARKERS``)."""
        return cls.matched_quota_marker(text) is not None

    @classmethod
    async def _check_page_errors(cls, page: Page, account_id: Optional[str] = None,
                                 batch_id: Optional[str] = None) -> None:
        # Only a visible challenge or a system notice blocks (never chat text, script or resource URLs). A block is
        # published machine-wide right here, before the caller's cleanup awaits anything.
        try:
            probe = await page.evaluate(CHALLENGE_PROBE_JS)
        except Exception:
            probe = None
        reason = challenge_reason(probe)
        if reason:
            raise trip_block(reason, account_id, batch_id)
        if _READONLY_IGNORE_QUOTA.get():
            return
        scope = _SEND_QUOTA_SCOPE.get()
        surface = None
        if scope is not None and hasattr(page, "evaluate"):
            try:
                surface = await page.evaluate(
                    _LIVE_QUOTA_SURFACE_JS,
                    {"anchor": scope.get("anchor") or "", "handoff": scope.get("handoff_name") or ""},
                )
            except Exception:
                surface = None
        if isinstance(surface, dict):
            if not scope.get("submitted"):
                # Pre-Enter: ignore historical chat turns & old Activity rows; check live UI chrome (or top body wall if no composer).
                check_txt = str(surface.get("chrome") or "") if surface.get("has_composer") else str(surface.get("body") or "")[:4000]
            else:
                # Post-Enter: check live UI chrome (alerts/toasts/dialogs/composer banner).
                # While the VM is streaming (`anchor_found` and turn not idle), do NOT abort on `post_anchor`
                # assistant prose because Claude often writes "daily video limit reached" seconds BEFORE
                # attaching `{batch_id}_result.zip` (`shot_XX_receipt.json` proves 0-spent cleanly).
                parts = [str(surface.get("chrome") or "")]
                if not scope.get("defer_post_anchor_quota"):
                    parts.append(str(surface.get("post_anchor") or ""))
                pre_lines = scope.get("pre_enter_lines")
                if not surface.get("anchor_found") and isinstance(pre_lines, set):
                    relay_lines = scope.get("relay_lines") or set()
                    for raw_ln in str(surface.get("body") or "").splitlines():
                        ln = raw_ln.strip().lower()
                        if ln and ln not in pre_lines and ln not in relay_lines:
                            parts.append(ln)
                check_txt = "\n".join(p for p in parts if p)
            marker = cls.matched_quota_marker(check_txt)
            if marker:
                raise QuotaExceededException(f"Tài khoản Muse đã hết quota / credits ({marker}).")
            return
        try:
            body = (await page.locator("body").inner_text(timeout=2000) or "").lower()
        except Exception:
            return
        marker = cls.matched_quota_marker(body)
        if marker:
            raise QuotaExceededException(f"Tài khoản Muse đã hết quota / credits ({marker}).")

    @staticmethod
    async def _start_fresh_chat(page: Page, muse_url: str) -> None:
        """Mở cuộc trò chuyện mới để lịch sử DOM không lẫn thẻ tải ZIP cũ."""
        try:
            new_chat = page.locator(
                'a:has-text("New chat"), button:has-text("New chat"), [aria-label*="New side chat" i], [aria-label*="New chat" i]'
            ).first
            if await new_chat.count() > 0 and await new_chat.is_visible():
                await new_chat.click()
                await asyncio.sleep(2)
                return
        except Exception:
            pass
        await HeadlessMuseClient._goto_with_retry(page, muse_url, timeout_ms=45000)
        await asyncio.sleep(3)

    @staticmethod
    async def _goto_with_retry(
        page: Any,
        url: str,
        *,
        timeout_ms: int = 45000,
        retries: int = 1,
        retry_sleep_s: float = 2.0,
    ) -> None:
        """Navigate to ``url`` (`domcontentloaded`), retrying once on transient proxy/cold-start timeout."""
        last_exc: Optional[BaseException] = None
        for attempt in range(max(1, int(retries) + 1)):
            cur_timeout = int(timeout_ms) if attempt == 0 else max(int(timeout_ms), 60000)
            try:
                await page.goto(url, timeout=cur_timeout, wait_until="domcontentloaded")
                return
            except Exception as exc:
                msg = str(exc)
                is_transient = (
                    isinstance(exc, TimeoutError)
                    or "Timeout" in type(exc).__name__
                    or any(
                        tok in msg
                        for tok in (
                            "Timeout",
                            "ERR_TIMED_OUT",
                            "ERR_CONNECTION_RESET",
                            "ERR_PROXY_CONNECTION_FAILED",
                            "ERR_TUNNEL_CONNECTION_FAILED",
                            "ERR_NETWORK_CHANGED",
                        )
                    )
                )
                last_exc = exc
                if not is_transient or attempt >= int(retries):
                    raise
                await asyncio.sleep(retry_sleep_s)
        if last_exc is not None:
            raise last_exc

    @staticmethod
    async def _find_attachment_card(page: Page, expected_zip_name: str, exact: bool = False):
        """Find the returned attachment card: a `[role="button"]` element (Muse's `span.group/card`) whose text holds the
        expected zip name. Never the user's own message or plain text."""
        btn_cards = page.locator(f'[role="button"]:has-text("{expected_zip_name}")')
        cnt = await btn_cards.count()
        for i in reversed(range(cnt)):
            el = btn_cards.nth(i)
            try:
                txt = (await el.inner_text(timeout=1500) or "").strip()
                if expected_zip_name in txt and "AFP MUSE" not in txt and "The external system owns" not in txt and len(txt) <= 260:
                    if exact and not _has_exact_name(txt, expected_zip_name):
                        continue  # `xb1_result.zip` holds `b1_result.zip` as a substring: another batch's card
                    return el
            except Exception:
                continue

        # No loose fallback (R15, L38): a plain span/div/a/button that merely contains the name can be the user's own
        # message or the relay text, and matching it sent a Download-less "card" 5 s after Enter. Only a real attachment
        # element (`[role="button"]`) counts; otherwise keep waiting.
        return None

    def _mark_account_exhausted(self, account_id: str, qe: BaseException) -> None:
        acc_cur = self.account_manager.get_account(account_id) or {}
        u_info = dict(acc_cur.get("usage_info") or {})
        plan_name = u_info.get("plan") or "Free plan"
        reset_txt = u_info.get("reset_text") or ""
        q_low = str(qe or "").lower()
        is_rolling_24h_video = "video limit for the last 24 hours" in q_low
        cur_bonus_rem = u_info.get("bonus_remaining_pct")
        cur_bonus_left = u_info.get("bonus_tokens_left")
        has_gifted_bonus = (
            (isinstance(cur_bonus_rem, (int, float)) and not isinstance(cur_bonus_rem, bool) and float(cur_bonus_rem) > 0.0)
            or (isinstance(cur_bonus_left, (int, float)) and not isinstance(cur_bonus_left, bool) and float(cur_bonus_left) > 0.0)
        )
        lane_mode = os.environ.get("STUDIO_LANE_MODE") == "1"

        if is_rolling_24h_video or (lane_mode and has_gifted_bonus):
            # Rolling 24h video cap or transient 5h session banner in broker-managed lane mode:
            # NEVER overwrite gifted bonus_remaining_pct with 0%, and keep accounts.json status='READY' so
            # lease_pool.sqlite3 remains the sole cooldown authority (allowing stills & clean wakeup).
            if not is_rolling_24h_video:
                u_info["weekly_used_pct"] = 100.0
                u_info["weekly_remaining_pct"] = 0.0
            self.account_manager.update_account(
                account_id,
                status="READY" if lane_mode else "COOLDOWN",
                error_message=str(qe),
                usage_info=u_info,
            )
            return

        u_info.update({
            "plan": plan_name,
            "weekly_used_pct": 100.0,
            "weekly_remaining_pct": 0.0,
            "bonus_used_pct": 100.0 if u_info.get("bonus_used_pct") is not None or u_info.get("bonus_tokens_left") is not None else None,
            "bonus_remaining_pct": 0.0 if u_info.get("bonus_remaining_pct") is not None or u_info.get("bonus_tokens_left") is not None else None,
            "bonus_tokens_left": 0 if u_info.get("bonus_tokens_left") is not None else None,
            "is_exhausted": True,
            "summary": f"{plan_name}: Còn 0% (đã dùng 100%)" + (f" • {reset_txt}" if reset_txt else ""),
        })
        self.account_manager.update_account(
            account_id,
            status="COOLDOWN",
            error_message=str(qe),
            usage_info=u_info,
        )

    async def _launch_profile_context(
        self,
        pw: Any,
        launch_args: Dict[str, Any],
        account_id: str,
        profile_owner_check: Optional[Callable[[], bool]] = None,
    ) -> BrowserContext:
        """Launch the persistent context; on failure, clean an orphan headless browser of THIS profile and retry once.

        Cleanup only runs when `profile_owner_check()` confirms this process holds the account's lease; it only ever
        targets the headless Playwright browser root bound to this one profile folder (never a profile sweep).
        """
        try:
            return await pw.chromium.launch_persistent_context(**launch_args)
        except Exception:
            try:
                owner = profile_owner_check is not None and bool(profile_owner_check())
            except Exception:
                owner = False
            if not owner:
                raise
            killed = await asyncio.to_thread(
                kill_orphan_profile_chrome,
                Path(launch_args["user_data_dir"]),
                profiles_root=self.account_manager.profiles_dir,
                owner_check=profile_owner_check,
            )
            if not killed:
                raise
            await asyncio.sleep(1.5)
            try:
                still_owner = bool(profile_owner_check())
            except Exception:
                still_owner = False
            if not still_owner:  # lease lost while cleaning up: never relaunch on a profile we no longer hold
                raise
            return await pw.chromium.launch_persistent_context(**launch_args)  # one retry only

    async def _dispatch_zip_and_wait_result(
        self,
        account_id: str,
        handoff_zip: Path,
        relay_message: str,
        expected_result_zip: Path,
        timeout_seconds: int = 480,
        lease_guard: Optional[Callable[[], bool]] = None,
        profile_owner_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """Thực thi gửi ZIP handoff qua Playwright Headless (tái sử dụng warm session nếu bật), chờ kết quả và tải về đúng file.

        `lease_guard()` is checked right before the submit keystroke (after login and upload): when it returns False
        the batch is aborted unsent with `LeaseLostException`.
        """
        raise_if_halted(account_id)  # never even log in while Muse sending is halted
        lock = self._get_lock(account_id)
        async with lock:
            raise_if_halted(account_id)
            with stage_timings.substep("login_check"):
                acc = await self._ensure_logged_in(account_id)
            profile_dir = self.account_manager.get_profile_dir(account_id)
            proxy_cfg = self.account_manager.parse_proxy(acc.get("proxy"))
            expected_result_zip = Path(expected_result_zip)
            expected_result_zip.parent.mkdir(parents=True, exist_ok=True)
            expected_zip_name = expected_result_zip.name

            pw: Any = None
            context: Optional[BrowserContext] = None
            page: Optional[Page] = None
            keep_alive_on_exit = False
            submitted = False
            ph = stage_timings.Phases()   # substep rows of this send (a no-op outside a lane producer run)
            # Dispatch receipt (L47): lets a late result be fetched from the same chat after a wait timeout.
            receipt: Dict[str, Any] = {
                "schema": "muse_dispatch_receipt/v1",
                "account_id": account_id,
                "handoff_zip": Path(handoff_zip).name,
                "expected_result_zip": expected_zip_name,
                "submitted_at": "",
                "chat_url": "",
            }

            def _note_chat_url(force: bool = False) -> None:
                # Sync and best-effort: never raises, never replaces the send's own outcome.
                try:
                    url = safe_chat_url(page.url if page is not None else "", self.muse_url)
                except Exception:
                    url = ""
                if url and url != receipt.get("chat_url"):
                    receipt["chat_url"] = url
                    force = True
                if force and submitted:
                    write_dispatch_receipt(expected_result_zip.parent, receipt)

            session_next = 0.0

            async def _note_session_id() -> None:
                # I2, after the Enter only: the batch's Muse session id as an informational pointer in the receipt
                # (never custody evidence). Read-only page RPC, best-effort: never raises, never changes the outcome.
                nonlocal session_next
                if not submitted or page is None or receipt.get("muse_session_id") or time.time() < session_next:
                    return
                session_next = time.time() + SESSION_CAPTURE_EVERY_S
                await self._capture_session_id(page, receipt, expected_result_zip)

            _h_name_low = Path(handoff_zip).name.lower()
            _b_anchor = re.sub(r"_(?:kf_)?handoff$", "", Path(handoff_zip).stem, flags=re.I).lower()
            _q_scope: Dict[str, Any] = {
                "submitted": False,
                "anchor": _b_anchor,
                "handoff_name": _h_name_low,
                "pre_enter_lines": None,
                "relay_lines": {ln.strip().lower() for ln in str(relay_message or "").splitlines() if ln.strip()},
            }
            _q_scope_tok = _SEND_QUOTA_SCOPE.set(_q_scope)
            try:
                launch_args: Dict[str, Any] = {
                    "user_data_dir": str(profile_dir),
                    "headless": True,
                    "accept_downloads": True,
                    "args": [
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-blink-features=AutomationControlled",
                        "--renderer-process-limit=2",
                        "--js-flags=--max-old-space-size=512",
                        "--disable-dev-shm-usage",
                        "--disable-background-networking",
                        "--disable-backgrounding-occluded-windows",
                        "--mute-audio",
                        *AccountManager.chromium_disk_cache_args(profile_dir),
                    ],
                }
                if proxy_cfg:
                    launch_args["proxy"] = proxy_cfg

                ph.begin("browser_start")
                reused = False
                if self._keep_warm and account_id in self._warm_sessions:
                    pw, context, page = self._warm_sessions[account_id]
                    try:
                        if page is not None and not page.is_closed():
                            await self._start_fresh_chat(page, self.muse_url)
                            await self._check_page_errors(page, account_id)
                            reused = await self._is_chat_ready(page)
                    except (QuotaExceededException, BlockedException):
                        raise
                    except Exception:
                        reused = False

                    if not reused:
                        await self._evict_warm_session(account_id)
                        pw, context, page = None, None, None

                if not reused:
                    pw = await async_playwright().start()
                    context = await self._launch_profile_context(pw, launch_args, account_id, profile_owner_check)
                    if acc.get("raw_cookie"):
                        parsed = self.account_manager.parse_cookie_string(acc["raw_cookie"])
                        if parsed:
                            try:
                                await context.add_cookies(parsed)
                            except Exception:
                                pass
                    page = context.pages[0] if context.pages else await context.new_page()

                    ph.begin("session_check")
                    await self._goto_with_retry(page, self.muse_url, timeout_ms=45000)
                    await asyncio.sleep(2.0)
                    await self._check_page_errors(page, account_id)

                    if not await self._wait_for_session_chat_ready(page, account_id):
                        if not self.allow_auto_login:
                            raise NeedsLoginException(
                                f"NEEDS_LOGIN: session of {account_id} expired and lane mode never logs in")
                        await context.close()
                        context = None
                        res = await asyncio.to_thread(self.account_manager.auto_login_and_verify, account_id, self.muse_url)
                        if res.get("status") == "COOLDOWN":
                            raise QuotaExceededException(res.get("message", "Out of usage"))
                        if res.get("status") == "BLOCKED":
                            raise trip_block(f"BLOCKED: CAPTCHA / verification page at login of {account_id}",
                                             account_id)
                        if res.get("status") != "READY":
                            raise SessionInvalidException(f"Không thể đăng nhập lại {account_id}: {res.get('message')}")
                        acc = self.account_manager.get_account(account_id) or acc
                        context = await self._launch_profile_context(pw, launch_args, account_id, profile_owner_check)
                        if acc.get("raw_cookie"):
                            parsed = self.account_manager.parse_cookie_string(acc["raw_cookie"])
                            if parsed:
                                try:
                                    await context.add_cookies(parsed)
                                except Exception:
                                    pass
                        page = context.pages[0] if context.pages else await context.new_page()
                        await self._goto_with_retry(page, self.muse_url, timeout_ms=45000)
                        await asyncio.sleep(2.0)

                    await self._start_fresh_chat(page, self.muse_url)
                    await self._check_page_errors(page, account_id)

                    if not await self._wait_for_session_chat_ready(page, account_id):
                        raise SessionInvalidException(f"Không thấy ô chat/upload trên tài khoản {account_id}")

                assert page is not None
                await self._wait_for_thread_loaded(page, account_id, receipt)
                if not await self._is_chat_ready(page):
                    raise SessionInvalidException(
                        f"Chat not ready after thread load on account {account_id}"
                    )
                ph.begin("upload")
                # 1. Đính kèm file handoff ZIP
                file_input = page.locator('input[type="file"]').first
                _poll_mode = upload_poll_mode()
                _probe, _detach = (make_upload_probe(page, handoff_zip.name, min_body_bytes=handoff_zip.stat().st_size)
                                   if _poll_mode != "off"
                                   else (None, lambda: None))
                await file_input.set_input_files(str(handoff_zip.resolve()))
                if _probe is None:
                    await asyncio.sleep(upload_settle_seconds(handoff_zip.stat().st_size))
                else:   # WP SO4: poll for "done", the blind wait is the cap (shadow: record only, wait the cap)
                    try:
                        receipt["upload_wait"] = await wait_for_upload(
                            _probe, upload_settle_seconds(handoff_zip.stat().st_size), shadow=_poll_mode == "shadow")
                    finally:
                        _detach()

                # 2. Nhập relay message & gửi
                ph.begin("prompt_send")
                # Catch any quota / error banner that surfaced asynchronously during the 30-40s upload settle BEFORE
                # consulting BrokerLeaseGuard (`before_enter`), so a quota-out account fails NOT_SENT_PROVEN (0 spend,
                # 0 quarantine) instead of marking broker children SUBMITTING and locking slots for 2 hours!
                await self._check_page_errors(page, account_id)
                box = page.locator('textarea[placeholder*="Message" i], textarea').first
                await box.click()
                await box.fill(relay_message)
                await asyncio.sleep(0.8)
                await self._check_page_errors(page, account_id)
                # The one pre-Enter gate: page challenge, machine-wide halt, lease. Nothing awaits between its
                # synchronous checks and the keystroke.
                try:
                    _pre_body = await page.locator("body").inner_text(timeout=2000) or ""
                    _q_scope["pre_enter_lines"] = {ln.strip().lower() for ln in _pre_body.splitlines() if ln.strip()}
                except Exception:
                    _q_scope["pre_enter_lines"] = None
                await pre_submit_gate(page, account_id, lease_guard)
                # From here on the batch may be rendering on Muse (and spending credits): any later failure is
                # tagged `submitted` so the pool reconciles instead of resending.
                submitted = True
                _q_scope["submitted"] = True
                receipt["submitted_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                receipt["submitted_epoch"] = time.time()
                await page.keyboard.press("Enter")
                _note_chat_url(force=True)

                # 3. Chờ thẻ result.zip xuất hiện
                ph.begin("render_wait")
                start_t = time.time()
                found_card = None
                _q_scope["defer_post_anchor_quota"] = True
                try:
                    while time.time() - start_t < timeout_seconds:
                        _note_chat_url()
                        await self._check_page_errors(page, account_id)
                        card = await self._find_attachment_card(page, expected_zip_name)
                        if card is not None:
                            found_card = card
                            break
                        await _note_session_id()
                        if "user_attachment_card" not in receipt:
                            if await self._has_user_attachment_card(page, receipt["handoff_zip"]):
                                receipt["user_attachment_card"] = True
                                write_dispatch_receipt(expected_result_zip.parent, receipt)
                            elif time.time() - start_t >= USER_ATTACH_CARD_WINDOW_S:
                                receipt["user_attachment_card"] = False
                                write_dispatch_receipt(expected_result_zip.parent, receipt)
                        if time.time() - start_t >= 15.0 and await self._is_chat_ready(page):
                            # Assistant turn finished idle without attaching result.zip: check post-anchor reply for quota refusal
                            _q_scope["defer_post_anchor_quota"] = False
                            try:
                                await self._check_page_errors(page, account_id)
                            finally:
                                _q_scope["defer_post_anchor_quota"] = True
                        await asyncio.sleep(2.5)
                finally:
                    _q_scope["defer_post_anchor_quota"] = False

                _note_chat_url()
                if found_card is None:
                    raise GenerationFailedException(
                        f"Timeout {timeout_seconds}s không thấy {expected_zip_name} trên tài khoản {account_id}"
                    )

                # 4. Cuộn & bấm thẻ để mở nút Download, sau đó tải về chính xác
                ph.begin("download")
                await self._download_from_card(page, found_card, expected_result_zip, expected_zip_name, account_id)
                ph.end()

                try:
                    # Best-effort: the result is already on disk, a bookkeeping error must not discard it.
                    self.account_manager.update_account(
                        account_id,
                        status="READY",
                        error_message=None,
                        last_used=time.strftime("%Y-%m-%d %H:%M:%S")
                    )
                except Exception:
                    pass
                if self._keep_warm and context is not None and page is not None and not page.is_closed():
                    self._warm_sessions[account_id] = (pw, context, page)
                    await self._trim_warm_sessions_for_ram(account_id)
                    if account_id in self._warm_sessions:
                        keep_alive_on_exit = True
                return expected_result_zip

            except QuotaExceededException as qe:
                if submitted:
                    _mark_submitted(qe)
                    _note_chat_url()
                # Bookkeeping is best-effort: a failure here must never replace the original exception (and its
                # `submitted` flag), or the pool would resend a batch that already reached Muse.
                try:
                    self._mark_account_exhausted(account_id, qe)
                except Exception:
                    pass
                raise
            except SessionInvalidException as se:
                if submitted:
                    _mark_submitted(se)
                    _note_chat_url()
                try:
                    self.account_manager.update_account(account_id, status="ERROR", error_message=str(se))
                except Exception:
                    pass
                raise
            except BaseException as exc:
                if submitted:
                    _mark_submitted(exc)
                    _note_chat_url()
                    try:
                        setattr(exc, "chat_url", receipt.get("chat_url", ""))
                    except Exception:
                        pass
                raise
            finally:
                _SEND_QUOTA_SCOPE.reset(_q_scope_tok)
                ph.end("ERROR")   # only an exception leaves a phase open
                if not keep_alive_on_exit:
                    self._warm_sessions.pop(account_id, None)
                    if context is not None:
                        try:
                            await context.close()
                        except Exception:
                            pass
                    if pw is not None:
                        try:
                            await pw.stop()
                        except Exception:
                            pass

    @staticmethod
    async def _capture_session_id(page: Any, receipt: Dict[str, Any], expected_result_zip: Path) -> bool:
        """I2: look up the Muse session of the batch `receipt` describes (read-only page RPC) and, when exactly one
        session matches, record it in the receipt and rewrite `dispatch_receipt.json` next to the result zip. Call only
        after the Enter (the receipt already exists then). An informational pointer, never custody evidence.
        Best-effort: returns False on any failure and never raises."""
        try:
            sid = await asyncio.wait_for(muse_rpc.find_batch_session(
                page, batch_id=batch_id_of_result_zip(Path(expected_result_zip).name),
                handoff_zip=str(receipt.get("handoff_zip") or ""), submitted_epoch=receipt.get("submitted_epoch")),
                timeout=SESSION_CAPTURE_TIMEOUT_S)
        except Exception:
            return False
        if not sid:
            return False
        receipt["muse_session_id"] = sid
        receipt["muse_session_source"] = "sessions.list"
        return write_dispatch_receipt(Path(expected_result_zip).parent, receipt)

    async def _rpc_fallback_download(self, page: Any, expected_result_zip: Path, expected_zip_name: str,
                                     account_id: Optional[str], halt_gate: Callable[[], Any]) -> bool:
        """I2 (a), see `_rpc_fallback_attempt`. Every "no" answer is checked against the page once more: a challenge
        that made an RPC call fail (or appeared while the identity was being proven) is a block, never a plain
        failure. A machine-wide halt raised meanwhile is honoured the same way (the caller's halt gate)."""
        with stage_timings.substep("download_rpc") as span:
            if await self._rpc_fallback_attempt(page, expected_result_zip, expected_zip_name, account_id, halt_gate):
                return True
            span.set("MISS")
        await halt_gate()
        await self._check_page_errors(page, account_id)
        return False

    async def _rpc_fallback_attempt(self, page: Any, expected_result_zip: Path, expected_zip_name: str,
                                    account_id: Optional[str], halt_gate: Callable[[], Any]) -> bool:
        """I2 (a): the open result card yielded no download. Read the result zip through the page's own
        read-only RPC instead, only when its identity is proven (docs/muse/I2_NOTES.md s2.1):
        the batch's dispatch receipt names this zip and its handoff zip; exactly one Muse session carries that handoff
        upload; that session has exactly one assistant file that is exactly this zip in its workspace; the bytes have
        the announced size and are a valid ZIP. Returns True once the zip is in place. Returns False on any failed
        proof, RPC failure or bad bytes, leaving the caller to report the download error.
        A challenge or a machine-wide halt is never swallowed: it raises as on the button path.
        Kill switch: MUSE_RPC_DOWNLOAD_FALLBACK=0."""
        if os.environ.get("MUSE_RPC_DOWNLOAD_FALLBACK", "1").strip() == "0":
            return False
        expected_result_zip = Path(expected_result_zip)
        receipt = read_dispatch_receipt(expected_result_zip.parent)
        if not receipt:
            return False
        handoff = receipt.get("handoff_zip")
        if not (isinstance(handoff, str) and handoff) or receipt.get("expected_result_zip") not in (None, expected_zip_name):
            return False
        batch_id = batch_id_of_result_zip(expected_zip_name)
        if not batch_id:
            return False
        sid = receipt.get("muse_session_id")
        found = False
        part = expected_result_zip.with_name(expected_result_zip.name + ".rpc.part")
        try:
            if not (isinstance(sid, str) and muse_rpc.SESSION_ID_RE.match(sid)):
                sid = await muse_rpc.find_batch_session(page, batch_id=batch_id, handoff_zip=handoff,
                                                        submitted_epoch=receipt.get("submitted_epoch"), slack_s=600.0,
                                                        timeout_ms=30000)
                found = bool(sid)
            if not sid:
                return False
            hist = await muse_rpc.rpc_read(page, "chat.history", {"session_id": sid, "limit": 1000})
            if handoff not in muse_rpc._user_attachment_names(hist):
                return False
            entry = muse_rpc.result_file_entry(hist, expected_zip_name)
            if entry is None:
                return False
        except (BlockedException, QuotaExceededException, HaltedException):
            raise
        except Exception:   # an RPC failure or a malformed receipt/answer: no proof, so the caller's own error
            return False
        await halt_gate()
        await self._check_page_errors(page, account_id)
        started = time.time()
        try:
            data = await muse_rpc.read_sandbox_file(page, entry["path"], expected_size=entry["byte_len"],
                                                    timeout_ms=download_timeout_ms())
        except (BlockedException, QuotaExceededException, HaltedException):
            raise
        except Exception as exc:
            await self._check_page_errors(page, account_id)   # a challenge in place of the bytes is a block
            # The caller preserves the browser exception. Keep the distinct gateway cause in the
            # batch's own timing file even during read-only recovery, which has no producer sink.
            gateway_timeout = (isinstance(exc, muse_rpc.MuseRpcError)
                               and "media request timed out" in str(exc).lower())
            stage_timings.record(expected_result_zip.parent, "download.media", started, time.time(),
                                 "GATEWAY_MEDIA_TIMEOUT" if gateway_timeout else "READ_FAILED",
                                 reason=f"announced_bytes={entry['byte_len']}")
            return False
        await self._check_page_errors(page, account_id)
        try:
            with open(part, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            if not zipfile.is_zipfile(part):
                raise ValueError("not a zip")
            with zipfile.ZipFile(part) as zf:
                if zf.testzip() is not None:
                    raise ValueError("a corrupt member")
            os.replace(part, expected_result_zip)
        except Exception:
            with contextlib.suppress(OSError):
                part.unlink()
            return False
        if found:
            receipt["muse_session_id"] = sid
            receipt["muse_session_source"] = "download_fallback"
            write_dispatch_receipt(expected_result_zip.parent, receipt)
        return True

    async def _probe_expired_sandbox_zip(self, page: Any, expected_result_zip: Path, expected_zip_name: str,
                                         account_id: Optional[str] = None) -> str:
        """Read-only check after BOTH button download AND multi-attempt `fs.raw` failed: only when the batch was sent
        at least 2 hours ago (7200 s) AND `chat.history` proves the result file entry exists yet `fs.raw` still could
        not read it after retries, mark ``sandbox_vm_expired_unreachable``; never mark a fresh (<2h) batch expired."""
        expected_result_zip = Path(expected_result_zip)
        receipt = read_dispatch_receipt(expected_result_zip.parent)
        if not receipt:
            return ""
        sub_ep = receipt.get("submitted_epoch")
        if not isinstance(sub_ep, (int, float)) or (time.time() - float(sub_ep)) < 7200.0:
            return ""
        handoff = receipt.get("handoff_zip")
        if not (isinstance(handoff, str) and handoff) or receipt.get("expected_result_zip") not in (None, expected_zip_name):
            return ""
        batch_id = batch_id_of_result_zip(expected_zip_name)
        if not batch_id:
            return ""
        sid = receipt.get("muse_session_id")
        try:
            if not (isinstance(sid, str) and muse_rpc.SESSION_ID_RE.match(sid)):
                sid = await muse_rpc.find_batch_session(
                    page, batch_id=batch_id, handoff_zip=handoff,
                    submitted_epoch=sub_ep, slack_s=600.0, timeout_ms=30000,
                )
            if not sid:
                return ""
            hist = await muse_rpc.rpc_read(page, "chat.history", {"session_id": sid, "limit": 1000}, timeout_ms=25000)
            if handoff not in muse_rpc._user_attachment_names(hist):
                return ""
            if muse_rpc.result_file_entry(hist, expected_zip_name) is None:
                return ""
        except (BlockedException, QuotaExceededException, HaltedException):
            raise
        except Exception:
            await self._check_page_errors(page, account_id)
            return ""
        await self._check_page_errors(page, account_id)
        return "sandbox_vm_expired_unreachable"

    async def _download_from_card(self, page: Page, found_card: Any, expected_result_zip: Path,
                                  expected_zip_name: str, account_id: Optional[str] = None,
                                  honour_halt: bool = False, exact_name: bool = False) -> Path:
        """Open the result attachment card and save its download to `expected_result_zip` (must be a valid ZIP).

        Read-only recovery sessions already set `_READONLY_IGNORE_QUOTA` in `_readonly_session`; live producer sessions
        keep quota/challenge checks active on download failure (S2-D6)."""
        return await self._download_from_card_inner(
            page, found_card, expected_result_zip, expected_zip_name,
            account_id=account_id, honour_halt=honour_halt, exact_name=exact_name,
        )

    async def _download_from_card_inner(self, page: Page, found_card: Any, expected_result_zip: Path,
                                        expected_zip_name: str, account_id: Optional[str] = None,
                                        honour_halt: bool = False, exact_name: bool = False) -> Path:
        async def _halt_gate() -> None:
            if honour_halt:
                raise_if_halted(account_id)
                await self._check_page_errors(page, account_id)   # a challenge shown during the scroll/wait
                raise_if_halted(account_id)

        if exact_name:
            pin = getattr(found_card, "element_handle", None)
            if pin is not None:
                found_card = await pin(timeout=3000)   # a live locator re-resolves by index after a scroll
                if found_card is None:
                    raise GenerationFailedException(f"Thẻ {expected_zip_name} biến mất trước khi mở")

        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(0.8)
        await found_card.scroll_into_view_if_needed()
        await page.evaluate("window.scrollBy(0, -150)")
        await asyncio.sleep(0.8)

        if exact_name:
            try:
                txt = (await found_card.inner_text() or "").strip()
            except Exception:
                txt = ""
            if (not _has_exact_name(txt, expected_zip_name) or "AFP MUSE" in txt
                    or "The external system owns" in txt or len(txt) > 260):
                raise GenerationFailedException(
                    f"Thẻ kết quả đổi sau khi cuộn, không còn đúng tên {expected_zip_name}; không tải")

        await _halt_gate()
        # Optional RPC-first override (default OFF per I2 / S2-D6 contract: native browser Download button runs first
        # and verified `fs.raw` RPC runs automatically on missing button or download timeout).
        if os.environ.get("MUSE_RPC_DOWNLOAD_FIRST", "0").strip() == "1":
            if await self._rpc_fallback_download(page, expected_result_zip, expected_zip_name, account_id, _halt_gate):
                return expected_result_zip
        try:
            await found_card.click(force=True, timeout=5000)
        except Exception:
            await _halt_gate()
            await found_card.dispatch_event("click")
        # ship1 D49: the preview opened late on proxied accounts and a single look after 1.5 s missed the button, so
        # a delivered result was reported as failed. Poll for it, bounded by AFP_DOWNLOAD_BUTTON_WAIT_S (default 20 s).
        await asyncio.sleep(1.5)
        wait_cap = download_button_wait_seconds()
        t0 = time.monotonic()
        while True:
            await self._check_page_errors(page, account_id)
            dl_btn = await self._find_download_button(page)
            if dl_btn is not None or time.monotonic() - t0 >= wait_cap:
                break
            await asyncio.sleep(DOWNLOAD_BUTTON_POLL_S)

        if dl_btn is None:
            await self._check_page_errors(page, account_id)
            # I2: no button -> the read-only RPC fallback, only on a proven identity; otherwise the same error as before
            if await self._rpc_fallback_download(page, expected_result_zip, expected_zip_name, account_id, _halt_gate):
                return expected_result_zip
            raise GenerationFailedException(f"Tìm thấy thẻ {expected_zip_name} nhưng không thấy nút Download")

        await _halt_gate()
        download = None
        is_vid_zip = expected_zip_name.lower().endswith("_result.zip") and not expected_zip_name.lower().endswith("_kf_result.zip")
        try:
            start_ms = download_start_timeout_ms(is_video_zip=is_vid_zip)
            with stage_timings.substep("download_start", reason=f"timeout_ms={start_ms}"):
                async with page.expect_download(timeout=start_ms) as download_info:
                    await dl_btn.first.click(force=True)
                download = await download_info.value
            if exact_name:
                import re
                served = str(getattr(download, "suggested_filename", "") or "")
                hexid = r"(?<![0-9a-f])[0-9a-f]{12}(?![0-9a-f])"
                foreign_ids = set(re.findall(hexid, served.lower())) - set(re.findall(hexid, expected_zip_name.lower()))
                if served and served != expected_zip_name and (
                        foreign_ids or re.search(r"(?:_result|_handoff)\.zip$", served, re.I)):
                    raise GenerationFailedException(
                        f"Tải về {served!r} thay vì {expected_zip_name}; không lưu")
            await download.save_as(str(expected_result_zip))
            if not expected_result_zip.exists() or not zipfile.is_zipfile(expected_result_zip):
                raise GenerationFailedException(
                    f"File tải về {expected_result_zip} bị rỗng hoặc không phải ZIP hợp lệ")
        except (BlockedException, QuotaExceededException):
            raise
        except Exception as exc:
            # a challenge page served as the "download" (or in place of it) is a block, not a plain failure
            await self._check_page_errors(page, account_id)
            if download is None and (isinstance(exc, asyncio.TimeoutError) or "Timeout" in type(exc).__name__):
                if await self._rpc_fallback_download(page, expected_result_zip, expected_zip_name, account_id, _halt_gate):
                    return expected_result_zip
            raise
        return expected_result_zip

    @staticmethod
    async def _find_download_button(page: Page) -> Optional[Any]:
        """The result preview's Download control, or None when it is not on the page yet."""
        for make in (lambda: page.get_by_role("button", name="Download", exact=True),
                     lambda: page.locator('button:has-text("Download"), a:has-text("Download")'),
                     lambda: page.locator('[aria-label*="download" i], [title*="download" i]')):
            try:
                loc = make()   # lazily, in the old order: a later selector is built only when the earlier found nothing
                if await loc.count() > 0:
                    return loc
            except Exception:
                continue
        return None

    @contextlib.asynccontextmanager
    async def _readonly_session(self, account_id: str, profile_owner_check: Optional[Callable[[], bool]] = None):
        """Read-only headless session on the account's own profile (L47 recovery / discovery). Yields a page.

        Never logs in (a lapsed session raises NeedsLoginException), never uploads or types. Holds the account's
        profile lock for the whole session and closes the browser on the way out."""
        raise_if_halted(account_id)
        lock = self._get_lock(account_id)
        async with lock:
            raise_if_halted(account_id)
            acc = self.account_manager.get_account(account_id)
            if not acc:
                raise SessionInvalidException(f"Không tìm thấy tài khoản {account_id}")
            if acc.get("status") != "READY":  # recovery never logs in, whatever allow_auto_login says
                raise NeedsLoginException(f"NEEDS_LOGIN: account {account_id} is not READY; recovery never logs in")
            profile_dir = self.account_manager.get_profile_dir(account_id)
            proxy_cfg = self.account_manager.parse_proxy(acc.get("proxy"))
            # Warm sessions hold a different chat: evict so this one is opened cleanly.
            await self._evict_warm_session(account_id)
            pw: Any = None
            context: Optional[BrowserContext] = None
            try:
                launch_args: Dict[str, Any] = {
                    "user_data_dir": str(profile_dir),
                    "headless": True,
                    "accept_downloads": True,
                    "args": [
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-blink-features=AutomationControlled",
                        *AccountManager.chromium_disk_cache_args(profile_dir),
                    ],
                }
                if proxy_cfg:
                    launch_args["proxy"] = proxy_cfg
                pw = await async_playwright().start()
                context = await self._launch_profile_context(pw, launch_args, account_id, profile_owner_check)
                if acc.get("raw_cookie"):
                    parsed = self.account_manager.parse_cookie_string(acc["raw_cookie"])
                    if parsed:
                        try:
                            await context.add_cookies(parsed)
                        except Exception:
                            pass
                page = context.pages[0] if context.pages else await context.new_page()
                q_tok = _READONLY_IGNORE_QUOTA.set(True)
                try:
                    yield page
                finally:
                    _READONLY_IGNORE_QUOTA.reset(q_tok)
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if pw is not None:
                    try:
                        await pw.stop()
                    except Exception:
                        pass

    @staticmethod
    async def _is_prehydrating(page: Page) -> bool:
        """True only on Muse's real SSR shell while Next.js chunks/gateway runtime have not hydrated yet."""
        eval_fn = getattr(page, "evaluate", None)
        if not callable(eval_fn):
            return False
        try:
            return bool(await eval_fn(
                "() => Boolean(window.__HATCH_PREHYDRATION_NAVIGATION_GUARD__) && "
                "!Boolean(window.__hatchEarlyGatewayRuntimeState && window.__hatchEarlyGatewayRuntimeState.activeRuntime "
                "&& window.__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot "
                "&& window.__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot().sendRequest)"
            ))
        except Exception:
            return False

    async def _wait_chat_ready(
        self, page: Page, account_id: str, *, initial_wait_s: float = 3.0, polls: int = 7, poll_s: float = 2.0,
        allow_onboarding_pending: bool = True, max_hydration_polls: int = 40,
    ) -> bool:
        """Wait for Muse SPA hydration before raising NeedsLoginException or returning on SSR shell."""
        await asyncio.sleep(initial_wait_s)
        ready_seen = False
        total = max(1, polls)
        idx = 0
        while idx < total:
            await self._check_page_errors(page, account_id)
            if await self._is_chat_ready(page, allow_onboarding_pending=allow_onboarding_pending):
                ready_seen = True
                if not await self._is_prehydrating(page):
                    return True
                if total < max_hydration_polls:
                    total = max_hydration_polls
            idx += 1
            if idx < total:
                await asyncio.sleep(poll_s)
        return ready_seen

    async def recover_result_zip(
        self,
        account_id: str,
        chat_url: str,
        expected_result_zip: Path,
        wait_seconds: float = 60.0,
        profile_owner_check: Optional[Callable[[], bool]] = None,
    ) -> Optional[Path]:
        """Late-result recovery (L47): reopen an already-sent chat and download `<batch>_result.zip` if Muse posted it.

        Read-only on Muse: never attaches a file, never types, never presses Enter, never logs in (a lapsed session
        raises NeedsLoginException). A challenge page trips the machine-wide halt (BlockedException). Returns the zip
        path, or None when the chat holds no result card (yet)."""
        url = safe_chat_url(chat_url, self.muse_url)
        if not url:
            raise GenerationFailedException("recover: chat URL is not a Muse chat URL on the configured host")
        expected_result_zip = Path(expected_result_zip)
        expected_result_zip.parent.mkdir(parents=True, exist_ok=True)
        async with self._readonly_session(account_id, profile_owner_check) as page:
            await page.goto(url, timeout=45000, wait_until="domcontentloaded")
            if not await self._wait_chat_ready(page, account_id, initial_wait_s=2.0, allow_onboarding_pending=True):
                raise NeedsLoginException(
                    f"NEEDS_LOGIN: session of {account_id} expired; recovery never logs in")
            if safe_chat_url(page.url, self.muse_url) != url:
                return None  # redirected away from the recorded chat: it is gone or belongs elsewhere
            start_t = time.time()
            while True:
                raise_if_halted(account_id)
                await self._check_page_errors(page, account_id)
                card = await self._find_attachment_card(page, expected_result_zip.name, exact=True)
                if card is not None:
                    return await self._download_from_card(page, card, expected_result_zip,
                                                          expected_result_zip.name, account_id,
                                                          honour_halt=True, exact_name=True)
                if time.time() - start_t >= wait_seconds:
                    return None
                await asyncio.sleep(2.5)

    @staticmethod
    async def _eval_list(page: Page, script: str, errors: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """The script's list of dicts; ``[]`` when the read fails, which is then noted in ``errors`` (when given)."""
        try:
            got = await page.evaluate(script)
        except Exception as exc:
            if errors is not None:
                errors.append(type(exc).__name__)
            return []
        if errors is not None and not isinstance(got, list):
            errors.append("NOT_A_LIST")
        return [x for x in (got or []) if isinstance(x, dict)]

    @staticmethod
    async def _page_utc_offset(page: Page) -> Optional[int]:
        """Minutes east of UTC on the page's clock; None when it cannot be read."""
        try:
            got = await page.evaluate(PAGE_UTC_OFFSET_JS)
        except Exception:
            return None
        if isinstance(got, bool) or not isinstance(got, (int, float)) or not -900 <= got <= 900:
            return None
        return int(got)

    async def _wait_for_card(self, page: Page, name: str, account_id: Optional[str], wait_s: float):
        """The exact `name` attachment card, polling up to `wait_s` (cards of a long chat render a moment late)."""
        card = await self._find_attachment_card(page, name, exact=True)
        waited = 0.0
        while card is None and waited < wait_s:
            await asyncio.sleep(2.0)
            waited += 2.0
            raise_if_halted(account_id)
            await self._check_page_errors(page, account_id)
            card = await self._find_attachment_card(page, name, exact=True)
        return card

    @staticmethod
    def _activity_identity(it: Dict[str, Any]) -> Tuple[str, str, str]:
        """(group, title, time) of an Activity item: stable while the task runs (its status line changes)."""
        lines = [str(x) for x in (it.get("lines") or [])]
        return (str(it.get("group") or ""), lines[0] if lines else "", lines[-1] if lines else "")

    async def _expand_collapsed_groups(self, page: Page, items: List[Dict[str, Any]], account_id: Optional[str],
                                       done: set, limit: int = 12) -> bool:
        """Expand date groups shown collapsed (their tasks are not mounted). A header toggle only; each group once."""
        clicked = False
        for it in items:
            if it.get("key") or it.get("expanded") or not it.get("hkey"):
                continue
            group = str(it.get("group") or "")
            if group in done or len(done) >= limit:
                continue
            done.add(group)
            raise_if_halted(account_id)
            try:
                await page.locator(f'[data-afp-group="{it["hkey"]}"]').first.click(timeout=5000)
            except Exception:
                continue
            clicked = True
            await asyncio.sleep(1.0)
            await self._check_page_errors(page, account_id)
        return clicked

    async def _wait_for_activity_loaded(self, page: Page, account_id: Optional[str],
                                        read: Callable[[], Any], items: List[Dict[str, Any]]
                                        ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Poll the Activity panel until ACTIVITY_SETTLE_READS reads in a row show the same tasks (or collapsed groups),
        or the cap passes. An empty panel never counts as loaded: it cannot be told from one still loading. Returns
        ``(last read, {"loaded", "load_wait_s", "load_reason"})``."""
        cap = activity_load_max_seconds()
        waited, same, prev, shown = 0.0, 0, None, False
        while True:
            ready = any(it.get("key") or it.get("short") or (it.get("hkey") and not it.get("expanded")) for it in items)
            shown = shown or ready
            sig = sorted((self._activity_identity(it) if it.get("key") else
                          (str(it.get("group") or ""), "", str(it.get("lines") or ""))) for it in items)
            same = (same + 1 if sig == prev else 1) if ready else 0
            prev = sig
            if same >= ACTIVITY_SETTLE_READS:
                return items, {"loaded": True, "load_wait_s": waited, "load_reason": ""}
            if waited >= cap:
                why = "the list kept changing" if shown else "no task row appeared"
                return items, {"loaded": False, "load_wait_s": waited,
                               "load_reason": f"ACTIVITY_NOT_LOADED after {int(waited)} s: {why}"}
            await asyncio.sleep(ACTIVITY_LOAD_POLL_S)
            waited += ACTIVITY_LOAD_POLL_S
            raise_if_halted(account_id)
            await self._check_page_errors(page, account_id)
            items = await read()

    async def _scan_request_thread(self, page: Page, account_id: str, batch_id: str,
                                   result_name: str) -> Tuple[Dict[str, Any], Any]:
        """Read the chat now open from its newest message up to the top, looking for any mention of ``batch_id`` (the relay
        message names it) and for the result card. Returns ``({"loaded", "top_reached", "request_seen", "scrolls",
        "reason"}, card or None)``. Only ``loaded and top_reached and not request_seen`` says the message is absent.
        Read-only: reads text and scrolls."""
        import re
        info: Dict[str, Any] = {"loaded": False, "top_reached": False, "request_seen": False, "history_seen": False,
                                "scrolls": 0, "reason": ""}
        try:
            await self._wait_for_thread_loaded(page, account_id, {})
        except ThreadNotLoadedException as exc:
            info["reason"] = str(exc)[:160]
            return info, None
        info["loaded"] = True
        named = re.compile(r"(?<![0-9a-z])" + re.escape(batch_id.lower()) + r"(?![0-9a-z])")
        still, prev = 0, None
        try:
            await page.evaluate(THREAD_BOTTOM_JS)
        except Exception:
            info["reason"] = "the thread could not be scrolled"
            return info, None
        await asyncio.sleep(THREAD_SCAN_PAUSE_S)
        while True:
            raise_if_halted(account_id)
            await self._check_page_errors(page, account_id)
            try:
                body = await page.locator("body").inner_text(timeout=5000) or ""
            except Exception:
                info["reason"] = "the thread text could not be read"
                return info, None
            info["request_seen"] = info["request_seen"] or bool(named.search(body.lower()))
            # positive control: another batch's relay message shows the history of this chat has rendered
            info["history_seen"] = info["history_seen"] or any(
                other != batch_id.lower() for other in
                re.findall(r"afp muse (?:batch request|keyframe batch)[ \t]+([0-9a-f]{12})(?![0-9a-z_])",
                           body.lower()))
            card = await self._find_attachment_card(page, result_name, exact=True)
            if card is not None or info["request_seen"]:
                return info, card
            try:
                step = await page.evaluate(THREAD_UP_JS)
                moved, below = int(step["moved"]), int(step["below"])
            except Exception:
                info["reason"] = "the thread could not be scrolled"
                return info, None
            still = still + 1 if not moved and not below and body == prev else 0
            prev = body
            if still >= THREAD_TOP_STILL_READS:
                info["top_reached"] = True
                return info, None
            if info["scrolls"] >= THREAD_SCAN_MAX_SCROLLS:
                info["reason"] = "the scroll limit was reached before the top"
                return info, None
            await asyncio.sleep(THREAD_SCAN_PAUSE_S)
            info["scrolls"] += 1

    async def _scan_request_chats(self, page: Page, account_id: str, batch_id: str, result_name: str,
                                  chat_url: str) -> Tuple[Dict[str, Any], Any]:
        """:meth:`_scan_request_thread` over the main chat and, when the send recorded one, its own chat URL. The request
        is absent only if every chat loaded, was read to its top and does not mention it. A failed read is recorded, not
        raised (the rest of the check stands); a challenge, halt or quota screen still propagates."""
        own = safe_chat_url(chat_url, self.muse_url)
        total: Dict[str, Any] = {"loaded": True, "top_reached": True, "request_seen": False, "history_seen": False,
                                 "scrolls": 0, "chats": 0, "receipt_chat_scanned": False, "reason": ""}
        for url in [self.muse_url] + ([own] if own else []):
            card = None
            try:
                await page.goto(url, timeout=45000, wait_until="domcontentloaded")
                await asyncio.sleep(3.0)
                if url == own and safe_chat_url(page.url, self.muse_url) != own:
                    info = {"loaded": False, "top_reached": False, "request_seen": False, "scrolls": 0,
                            "reason": "the receipt chat redirected elsewhere"}
                else:
                    info, card = await self._scan_request_thread(page, account_id, batch_id, result_name)
            except (BlockedException, HaltedException, QuotaExceededException):
                raise
            except Exception as exc:
                info = {"loaded": False, "top_reached": False, "request_seen": False, "scrolls": 0,
                        "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
            for key in ("loaded", "top_reached"):
                total[key] = total[key] and info[key]
            total["request_seen"] = total["request_seen"] or info["request_seen"]
            total["scrolls"] += info["scrolls"]
            if url == self.muse_url:
                total["history_seen"] = info.get("history_seen") is True
            total["chats"] += 1
            total["reason"] = total["reason"] or info["reason"]
            if url == own:
                total["receipt_chat_scanned"] = info["loaded"]
            if card is not None or total["request_seen"]:
                return total, card
        return total, None

    async def list_activity_items(self, page: Page, account_id: Optional[str] = None,
                                  max_rounds: int = 12) -> List[Dict[str, Any]]:
        """Every task listed in the Activity panel as {"key", "group", "lines", "dup"}, page order (newest first).
        Opens the panel when no date group shows, expands collapsed date groups, then scrolls it until it stops moving
        (or `max_rounds`). Tasks sharing (group, title, time) are all kept and flagged `dup`.
        Read-only: panel / group toggles and scrolling only. Keys are only valid until the next enumeration."""
        errors: List[str] = []
        bare: set = set()      # date groups seen as a header without any row
        rowed: set = set()     # date groups that showed at least one row in some round
        short: Dict[Tuple[str, Tuple[str, ...]], Dict[str, Any]] = {}

        async def _read() -> List[Dict[str, Any]]:
            got = await self._eval_list(page, ACTIVITY_ITEMS_JS, errors)
            for it in got:
                group = str(it.get("group") or "")
                if it.get("key"):
                    rowed.add(group)
                elif it.get("short"):
                    rowed.add(group)
                    lines = tuple(str(x) for x in (it.get("lines") or []))
                    short.setdefault((group, lines), {"group": group, "lines": list(lines)})
                else:
                    bare.add(group)
            return got

        items = await _read()
        if not items:
            raise_if_halted(account_id)
            try:
                await page.locator('button[aria-label="Activity"]:visible').first.click(timeout=5000)
            except Exception:
                pass
            await asyncio.sleep(2.0)
            await self._check_page_errors(page, account_id)
            items = await _read()
        items, load = await self._wait_for_activity_loaded(page, account_id, _read, items)
        expanded: set = set()
        seen: Dict[Tuple[str, str, str, int], Dict[str, Any]] = {}
        dups: set = set()
        list_end, rounds = False, 0
        for _round in range(max(1, int(max_rounds))):
            rounds += 1
            raise_if_halted(account_id)
            if await self._expand_collapsed_groups(page, items, account_id, expanded):
                items = await _read()
            occ: Dict[Tuple[str, str, str], int] = {}
            for it in items:
                if it.get("key"):
                    ident = self._activity_identity(it)
                    occ[ident] = occ.get(ident, 0) + 1
                    prev = seen.get(ident + (occ[ident],))
                    if occ[ident] > 1 or (prev is not None and prev.get("lines") != it.get("lines")):
                        dups.add(ident)   # two tasks share (group, title, time) (or may): keep both, flag them
                    seen.setdefault(ident + (occ[ident],), it)
            # Keep scrolling while the list moves: a group spanning several viewports adds nothing for a few rounds
            # before the older groups load.
            raise_if_halted(account_id)
            try:
                moved = await page.evaluate(ACTIVITY_SCROLL_JS)
            except Exception as exc:
                errors.append(type(exc).__name__)
                break                       # where the list ends is not known
            if not moved:
                list_end = True
                break
            await asyncio.sleep(1.0)
            await self._check_page_errors(page, account_id)   # a challenge raised by the lazy load ends the scan here
            items = await _read()
        # How far this listing reached (read by ``activity_scan_summary``; a later call overwrites it).
        self.last_activity_stats = {"rounds": rounds, "list_end": list_end, "read_errors": len(errors),
                                    "collapsed_remaining": len(bare - rowed), "short_rows": list(short.values()),
                                    **load}
        out = []
        for ukey, it in seen.items():
            it = dict(it)
            it["dup"] = self._activity_identity(it) in dups
            it["uid"] = "\x1f".join(map(str, ukey))   # stable across enumerations, unlike the DOM key
            out.append(it)
        return out

    async def _open_activity_item(self, page: Page, item: Dict[str, Any], account_id: Optional[str],
                                  wait_s: float) -> Optional[Dict[str, Any]]:
        """Click one Activity item and read the task dialog it opens; None when the item is gone, ambiguous or no
        dialog shows. Keys change on every enumeration, so the item is found again by (group, title, time); its status
        line may have changed meanwhile. Two items with that identity resolve only by an exact full match, and the
        item is then marked `dup` (ambiguous evidence)."""
        want = self._activity_identity(item)
        now_items = await self._eval_list(page, ACTIVITY_ITEMS_JS)
        same = [x for x in now_items if x.get("key") and self._activity_identity(x) == want]
        if len(same) > 1:
            item["dup"] = True        # a twin appeared since the list was read: its evidence is ambiguous
            same = [x for x in same if list(x.get("lines") or []) == list(item.get("lines") or [])]
        if len(same) != 1:
            return None
        raise_if_halted(account_id)   # a halt published while the list was read: no click
        try:
            await page.locator(f'[data-afp-activity="{same[0]["key"]}"]').first.click(timeout=5000)
        except Exception:
            return None
        dialog = None
        waited = 0.0
        while True:
            await asyncio.sleep(1.5)
            waited += 1.5
            raise_if_halted(account_id)
            await self._check_page_errors(page, account_id)
            try:
                dialog = await page.evaluate(TASK_DIALOG_JS)
            except Exception:
                dialog = None
            txt = str(dialog.get("text") or "").strip() if isinstance(dialog, dict) else ""
            still_loading = bool(txt) and "loading activity details" in txt.lower() and not any(
                w in txt.lower() for w in ("\ncomplete\n", "\nerror\n", "failed")
            )
            if (txt and not still_loading) or waited >= wait_s:
                break
        return dialog if isinstance(dialog, dict) else None

    async def _close_task_dialog(self, page: Page, account_id: Optional[str] = None) -> None:
        raise_if_halted(account_id)
        try:
            close = page.locator('[role="dialog"] button[aria-label="Close"]')
            n = await close.count()
            raise_if_halted(account_id)
            if n:
                await close.first.click(timeout=3000)
            else:
                await page.keyboard.press("Escape")
        except (BlockedException, HaltedException):
            raise
        except Exception:
            raise_if_halted(account_id)
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
        await asyncio.sleep(0.8)

    async def discover_result_zip(
        self,
        account_id: str,
        expected_result_zip: Path,
        *,
        max_chats: int = 40,
        pause_s: float = 2.5,
        per_chat_wait_s: float = 15.0,
        profile_owner_check: Optional[Callable[[], bool]] = None,
        batch_id: Optional[str] = None,
        kind: Optional[str] = None,
        slot_count: Optional[int] = None,
        submitted_epoch: Optional[float] = None,
        now: Optional[float] = None,
        thread_check: bool = False,
        thread_chat_url: str = "",
    ) -> Dict[str, Any]:
        """Late-result discovery (L49): the batch has no receipt and no chat URL. Muse keeps one main chat; every relay
        message runs as a task in the Activity panel. Look for the exact `<batch>_result.zip` card in the main chat
        first; otherwise list the Activity tasks, rank them by the submit time and the batch title
        (`rank_activity_items`), open at most `max_chats` of them one at a time (`pause_s` apart), read each task
        dialog (`task_dialog_evidence`) and look for the card again. Same read-only rules as `recover_result_zip`: no
        upload, no typing, no Enter, no login.

        Returns {"path": Path | None, "chat_url": "", "candidates", "scanned", "activity_items", "matched": [evidence],
        "muse_failure": {"reason", "items"} | None}; once the Activity list is read also "scan"
        (``activity_scan_summary``), "candidates_total" (before ``max_chats``) and the page / host UTC offsets. `muse_failure` is set only when no card was found and every
        opened task that names the batch proves a Muse-side failure (e.g. the handoff never reached user/files): the
        result can never arrive. A challenge page trips the machine-wide halt (BlockedException) at once."""
        from datetime import datetime
        import re
        expected_result_zip = Path(expected_result_zip)
        expected_result_zip.parent.mkdir(parents=True, exist_ok=True)
        name = expected_result_zip.name
        if not batch_id or not kind:
            if name.endswith("_kf_result.zip"):
                batch_id, kind = batch_id or name[:-len("_kf_result.zip")], kind or "stills"
            elif name.endswith("_result.zip"):
                batch_id, kind = batch_id or name[:-len("_result.zip")], kind or "video"
        batch_id, kind = str(batch_id or ""), str(kind or "video")
        now_local = datetime.fromtimestamp(now if now is not None else time.time())
        out: Dict[str, Any] = {"path": None, "chat_url": "", "candidates": 0, "scanned": 0, "activity_items": 0,
                               "matched": [], "muse_failure": None}
        expired_vm_reason = ""

        async def _download(card) -> Optional[Dict[str, Any]]:
            nonlocal expired_vm_reason
            raise_if_halted(account_id)
            try:
                out["path"] = await self._download_from_card(page, card, expected_result_zip, name, account_id,
                                                             honour_halt=True, exact_name=True)
                return out
            except (BlockedException, QuotaExceededException, HaltedException, NeedsLoginException):
                raise
            except Exception:
                probe_reason = await self._probe_expired_sandbox_zip(page, expected_result_zip, name, account_id)
                if probe_reason:
                    expired_vm_reason = probe_reason
                    return None
                raise

        async with self._readonly_session(account_id, profile_owner_check) as page:
            await self._goto_with_retry(page, self.muse_url, timeout_ms=45000)
            if not await self._wait_chat_ready(page, account_id, initial_wait_s=3.0, allow_onboarding_pending=True):
                raise NeedsLoginException(
                    f"NEEDS_LOGIN: session of {account_id} expired; discovery never logs in")
            # 1) The main chat: the card of a finished task is already there (older ones render on scrolling up).
            card = await self._wait_for_card(page, name, account_id, per_chat_wait_s)
            for _ in range(3):
                if card is not None:
                    break
                try:
                    moved = await page.evaluate(CHAT_SCROLL_UP_JS)
                except Exception:
                    moved = 0
                if not moved:
                    break
                await asyncio.sleep(1.5)
                raise_if_halted(account_id)
                await self._check_page_errors(page, account_id)
                card = await self._find_attachment_card(page, name, exact=True)
            if card is not None and not expired_vm_reason:
                got_dl = await _download(card)
                if got_dl is not None:
                    return got_dl
                if expired_vm_reason:
                    # Clicking the attachment card opened the preview overlay; reload main chat cleanly before Activity scan.
                    await self._close_task_dialog(page, account_id)
                    await self._goto_with_retry(page, self.muse_url, timeout_ms=45000)
                    await self._wait_chat_ready(page, account_id, initial_wait_s=2.0, allow_onboarding_pending=True)
            # 2) The Activity panel: open the tasks that fit this batch, best first.
            # Mature production accounts hold >60 historical tasks across days, so --stale-check (thread_check=True,
            # which requires list_end=True) scrolls up to 80 viewports while regular discovery keeps max_rounds=12.
            items = await self.list_activity_items(page, account_id, max_rounds=80 if thread_check else 12)
            out["activity_items"] = len(items)
            out["scan"] = activity_scan_summary(items, getattr(self, "last_activity_stats", None), now_local, batch_id)
            out["page_utc_offset_min"] = await self._page_utc_offset(page)
            out["host_utc_offset_min"] = int(now_local.astimezone().utcoffset().total_seconds() // 60)
            # --stale-check (thread_check) must show EVERY task since the send, however late it started
            window = {"window_s": (-180.0, float("inf"))} if thread_check else {}
            every = rank_activity_items(items, batch_id=batch_id, kind=kind, slot_count=slot_count,
                                        submitted_epoch=submitted_epoch, now_local=now_local, limit=len(items),
                                        **window)
            ranked = every[:max(0, int(max_chats))]
            out["candidates"], out["candidates_total"] = len(ranked), len(every)
            for it in ranked:
                raise_if_halted(account_id)
                if out["scanned"]:
                    await asyncio.sleep(pause_s)
                    raise_if_halted(account_id)  # a halt published by another lane during the pause
                out["scanned"] += 1
                dialog = await self._open_activity_item(page, it, account_id, per_chat_wait_s)
                ev = task_dialog_evidence(dialog, batch_id)
                ev.update({"group": str(it.get("group") or "")[:60], "lines": list(it.get("lines") or [])[:4],
                           "time_delta_s": it.get("time_delta_s"), "opened": dialog is not None,
                           "ambiguous": bool(it.get("dup"))})
                out["matched"].append(ev)
                card = None if expired_vm_reason else await self._find_attachment_card(page, name, exact=True)
                if dialog is not None:
                    await self._close_task_dialog(page, account_id)
                if card is None and not expired_vm_reason:
                    card = await self._find_attachment_card(page, name, exact=True)
                if card is not None and not expired_vm_reason:
                    got_dl = await _download(card)
                    if got_dl is not None:
                        return got_dl
            raise_if_halted(account_id)
            await self._check_page_errors(page, account_id)
            card = None if expired_vm_reason else await self._find_attachment_card(page, name, exact=True)
            if card is not None and not expired_vm_reason:
                got_dl = await _download(card)
                if got_dl is not None:
                    return got_dl
                if expired_vm_reason:
                    # Clicking the attachment card opened the preview overlay; reload main chat cleanly before Activity scan.
                    await self._close_task_dialog(page, account_id)
                    await self._goto_with_retry(page, self.muse_url, timeout_ms=45000)
                    await self._wait_chat_ready(page, account_id, initial_wait_s=2.0, allow_onboarding_pending=True)
            bid = re.compile(r"(?<![0-9a-z])" + re.escape(batch_id.lower()) + r"(?![0-9a-z])") if batch_id else None

            def _lines_name(lines: Any) -> bool:
                return bool(bid) and bool(bid.search(" ".join(map(str, lines or [])).lower()))

            if expired_vm_reason:
                for e in out["matched"]:
                    if (e.get("names_batch") or _lines_name(e.get("lines"))) and str(
                        e.get("badge") or ""
                    ).strip().lower() in ("complete", "error"):
                        e["names_batch"] = True
                        if not e.get("failure"):
                            e["failure"] = expired_vm_reason

            named = [e for e in out["matched"] if e.get("names_batch")]
            # A task sharing its (group, title, time) with another may be a twin that is still running and could
            # not be told apart; a candidate whose dialog could not be read, or a listed task naming the batch that
            # was never opened, may be the one still producing the result: no failure verdict then.
            ambiguous = any(e.get("ambiguous") for e in out["matched"])
            unread = any(not e.get("opened") for e in out["matched"])
            scanned_uids = {r.get("uid") for r in ranked[:out["scanned"]]}
            unopened_named = any(it.get("uid") not in scanned_uids and _lines_name(it.get("lines")) for it in items)
            # a task listed under this batch whose dialog no longer shows the id (or shows no failure), and any
            # opened candidate that has not finished, may still deliver the result
            named_unresolved = any(_lines_name(e.get("lines")) and not (e.get("names_batch") and e.get("failure"))
                                   for e in out["matched"])
            unfinished = any(e.get("opened") and not e.get("other_batches")
                             and str(e.get("badge") or "").strip().lower() not in ("complete", "error")
                             for e in out["matched"])
            out["inconclusive"] = {"ambiguous": ambiguous, "unread": unread, "unopened_named": unopened_named,
                                   "named_unresolved": named_unresolved, "unfinished": unfinished,
                                   "not_loaded": not out["scan"]["loaded"]}   # "0 scanned" of an unloaded list
            if named and not any(out["inconclusive"].values()) and all(e.get("failure") for e in named):
                reasons = sorted({str(e["failure"]) for e in named})
                out["muse_failure"] = {"reason": reasons[0] if len(reasons) == 1 else "+".join(reasons),
                                       "items": len(named)}
            elif expired_vm_reason and out["scanned"] >= 1 and not any(out["inconclusive"].values()):
                out["muse_failure"] = {"reason": expired_vm_reason, "items": 1}
            if thread_check and batch_id:   # evidence (d): is the relay message in the thread at all?
                out["thread"], card = await self._scan_request_chats(page, account_id, batch_id, name, thread_chat_url)
                if card is not None and not expired_vm_reason:
                    got_dl = await _download(card)
                    if got_dl is not None:
                        return got_dl
            return out

    async def generate_keyframes_batch(
        self,
        account_id: str,
        keyframes: List[KeyframeItem],
        batch_id: str,
        output_dir: Path,
        timeout_seconds: Optional[int] = None,
        simulate: bool = False,
        lease_guard: Optional[Callable[[], bool]] = None,
        profile_owner_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Sinh tối đa 4 keyframe 16:9 trên Muse VM, tải và giải nén đối soát."""
        eff_timeout = (
            int(timeout_seconds)
            if timeout_seconds is not None
            else self.compute_adaptive_timeout(len(keyframes), is_video=False)
        )
        output_dir = Path(output_dir)
        with stage_timings.substep("handoff_pack"):
            handoff_zip, relay_msg = BatchPackager.create_keyframe_handoff(batch_id, keyframes, output_dir)
        result_zip = output_dir / f"{batch_id}_kf_result.zip"
        extract_dir = output_dir / "keyframes"

        dry = simulate or os.environ.get("MUSE_SIMULATE") == "1"
        if dry:
            self._simulate_keyframe_zip(keyframes, result_zip, batch_id)
        else:
            await self._dispatch_zip_and_wait_result(
                account_id=account_id,
                handoff_zip=handoff_zip,
                relay_message=relay_msg,
                expected_result_zip=result_zip,
                timeout_seconds=eff_timeout,
                lease_guard=lease_guard,
                **({"profile_owner_check": profile_owner_check} if profile_owner_check is not None else {}),
            )

        try:
            unpacked = stage_timings.wrap_substep("unpack", BatchPackager.unpack_keyframe_result)(
                result_zip,
                extract_dir,
                expected_kf_ids=[k.kf_id for k in keyframes],
                handoff_manifest_path=output_dir / f"{batch_id}_kf_manifest.json",
            )
        except BaseException as exc:
            # The batch already reached Muse: a local post-processing failure must never cause a resend.
            if not dry:
                _mark_submitted(exc)
            raise
        unpacked["batch_id"] = batch_id
        unpacked["handoff_zip"] = str(handoff_zip)
        return unpacked

    async def generate_videos_batch(
        self,
        account_id: str,
        shots: List[ShotItem],
        batch_id: str,
        output_dir: Path,
        timeout_seconds: Optional[int] = None,
        simulate: bool = False,
        lease_guard: Optional[Callable[[], bool]] = None,
        profile_owner_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Sinh tối đa 6 video shot trên Muse VM, tải và đối soát chặt chẽ với manifest."""
        eff_timeout = (
            int(timeout_seconds)
            if timeout_seconds is not None
            else self.compute_adaptive_timeout(len(shots), is_video=True)
        )
        output_dir = Path(output_dir)
        with stage_timings.substep("handoff_pack"):
            handoff_zip, relay_msg = BatchPackager.create_batch_handoff(batch_id, shots, output_dir)
        result_zip = output_dir / f"{batch_id}_result.zip"
        extract_dir = output_dir / "verified_clips"

        dry = simulate or os.environ.get("MUSE_SIMULATE") == "1"
        if dry:
            self._simulate_video_zip(shots, batch_id, result_zip)
        else:
            await self._dispatch_zip_and_wait_result(
                account_id=account_id,
                handoff_zip=handoff_zip,
                relay_message=relay_msg,
                expected_result_zip=result_zip,
                timeout_seconds=eff_timeout,
                lease_guard=lease_guard,
                **({"profile_owner_check": profile_owner_check} if profile_owner_check is not None else {}),
            )

        try:
            unpacked = stage_timings.wrap_substep("unpack", BatchPackager.unpack_batch_result)(
                result_zip,
                extract_dir,
                handoff_manifest_path=output_dir / f"{batch_id}_manifest.json",
                strict_min_bytes=1024 if dry else None,
            )
        except BaseException as exc:
            # The batch already reached Muse: a local post-processing failure must never cause a resend.
            if not dry:
                _mark_submitted(exc)
            raise
        verified_count = len(unpacked.get("verified_shots", {}))
        if verified_count > 0 and not dry:
            # Dry runs never write accounts.json. A failed usage-counter write never discards verified clips.
            try:
                # Atomic increment under the accounts lock (a read-then-update here lost concurrent increments).
                self.account_manager.increment_account(account_id, "total_rendered", verified_count)
            except Exception:
                pass
        unpacked["batch_id"] = batch_id
        unpacked["handoff_zip"] = str(handoff_zip)
        return unpacked

    @staticmethod
    def _simulate_keyframe_zip(keyframes: List[KeyframeItem], result_zip: Path, batch_id: Optional[str] = None) -> None:
        from PIL import Image, ImageDraw
        import io as _io
        import numpy as _np
        receipt_items = []
        with zipfile.ZipFile(result_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for kf in keyframes:
                # Tạo ảnh textured 1280x720 > 20KB thực tế
                rng = _np.random.default_rng(int(compute_sha256(kf.kf_id.encode())[:16], 16))
                noise = rng.integers(25, 65, size=(720, 1280, 3), dtype=_np.uint8)
                img = Image.fromarray(noise, mode="RGB")
                d = ImageDraw.Draw(img)
                d.rectangle([120, 140, 520, 620], fill=(90, 120, 155))
                d.rectangle([760, 140, 1160, 620], fill=(130, 95, 110))
                buf = _io.BytesIO()
                img.save(buf, format="PNG")
                raw = buf.getvalue()
                zf.writestr(f"{kf.kf_id}.png", raw)
                item = {"kf_id": kf.kf_id, "output_file": f"{kf.kf_id}.png", "sha256": compute_sha256(raw)}
                if kf.slot_id:
                    # Lane mode: the same per-slot receipt a VM agent writes for a lane batch.
                    item.update({"slot_id": kf.slot_id, "request_id": kf.request_id})
                    zf.writestr(f"{kf.slot_id}_receipt.json", json.dumps({
                        "batch_id": batch_id, "slot_id": kf.slot_id, "shot_id": kf.shot_id,
                        "request_id": kf.request_id, "output_file": f"{kf.kf_id}.png", "bytes": len(raw),
                        "sha256": item["sha256"], "status": "ok"}, indent=2))
                receipt_items.append(item)
            receipt = {"keyframes": receipt_items}
            if any(kf.slot_id for kf in keyframes):
                receipt = {"batch_id": batch_id, **receipt}
            zf.writestr("kf_receipt.json", json.dumps(receipt, indent=2))

    @staticmethod
    def _simulate_video_zip(shots: List[ShotItem], batch_id: str, result_zip: Path) -> None:
        try:
            from .video_processor import VideoProcessor
        except ImportError:
            from core.video_processor import VideoProcessor
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            receipt_shots = []
            with zipfile.ZipFile(result_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                for idx, sh in enumerate(shots, start=1):
                    slot_id = sh.slot_id or f"shot_{idx:02d}"
                    mp4_p = tdp / f"{slot_id}.mp4"
                    VideoProcessor.create_synthetic_test_clip(mp4_p, duration_s=min(4.0, sh.duration_s), text=sh.shot_id)
                    raw = mp4_p.read_bytes()
                    zf.writestr(f"{slot_id}.mp4", raw)
                    entry = {
                        "slot_id": slot_id,
                        "shot_id": sh.shot_id,
                        "output_file": f"{slot_id}.mp4",
                        "bytes": len(raw),
                        "sha256": compute_sha256(raw),
                        "status": "ok",
                    }
                    if sh.request_id:
                        # Lane mode: the slot receipt carries the full identity (batch + slot + request).
                        entry["request_id"] = sh.request_id
                        zf.writestr(f"{slot_id}_receipt.json", json.dumps(
                            {"batch_id": batch_id, **entry}, indent=2))
                    receipt_shots.append(entry)
                zf.writestr("batch_receipt.json", json.dumps({"batch_id": batch_id, "shots": receipt_shots, "failed_shots": []}, indent=2))
