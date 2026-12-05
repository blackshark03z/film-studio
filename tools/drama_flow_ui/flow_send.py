"""Send ONE Flow generation and bind its output by identity, not gallery order.

Usage (repo root):
  python tools/drama_flow_ui/flow_send.py PROMPT_FILE OUT_MP4 [--attach TITLE|tok:TAIL ...]
                                          [--upload FILE ...] [--timeout 600]
                                          [--image] [--start tok:TAIL] [--start-file F]
                                          [--end tok:TAIL] [--end-file F] [--upload-frames]
                                          [--model NAME] [--duration SECONDS]

Custody (WP1b):
  1. baseline = the set of /asb/ thumbnail tokens in the gallery before send;
  2. batchexecute responses are read in memory while the job runs (never
     written; no signed URL, cookie or token is persisted);
  3. the output is the ONE new token absent from the baseline; it is
     network-bound when a decoded response frame holds both that token and
     the prompt text (``NETWORK_PROMPT_MATCH``), else ``NEW_TILE_ONLY``
     (images only);
  4. the image under that exact tile is saved and hashed.
Videos (P18-01) never use tokens, titles or the video count: the wait ends on a tile whose PIXELS are new and the
clip is bound by its detail page media id + whole prompt, not registered and not in the gallery before the send
(``RECONCILE_PROMPT_MATCH``, see ``reconcile_bind``), then downloaded and hashed.
With --upload-frames the start (and end) still is uploaded inside the send (--start-file / --end-file, start first so
the end is the newest) and picked as the newest picker item, checked by pixels; --start/--end tokens are then not needed.
Result: PASSED, BLOCKED, SEND_FAILED, FLOW_FAILED, AMBIGUOUS, UNBOUND or TIMEOUT, written as a JSON
manifest next to OUT_MP4 (``<stem>.take.json``). Every send spends credits.
Never reads cookies, never closes the browser.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping
import hashlib
import inspect
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import flow_bind as fb  # noqa: E402


def _ensure_src_path() -> None:
    resolved = Path(__file__).resolve()
    candidates: list[Path] = []
    if len(resolved.parents) > 2:
        candidates.append(resolved.parents[2] / "src")
    if len(resolved.parents) > 3:
        candidates.append(resolved.parents[3])
    for cand in candidates:
        if (cand / "film_pipeline").is_dir():
            s = str(cand)
            if s not in sys.path:
                sys.path.insert(0, s)
            return

CDP = "http://127.0.0.1:9333"
TOKEN_RE = re.compile(r"/asb/([A-Za-z0-9_\-]{24,})")
PLUS_XY = (358, 662)          # composer "+" (CSS px, 1280x720 viewport)
START_XY = (379, 563)         # "Khung hình" start-frame slot (fallback; the slot is found by its button text)
END_DX = 98                   # the end slot sits this many CSS px right of the start slot (measured, 56 px buttons)
# Flow shows its UI in the account language: the Vietnamese account says "Bắt đầu"/"Kết thúc", the English one "Start"/"End"
SLOT_LABEL = {"start": ["Bắt đầu", "Start"], "end": ["Kết thúc", "End"]}
MAX_BODIES = 400

# videos show an /asb/ thumbnail; generated images a flow-content /image/ URL
JS_TOKENS = r"""() => [...document.images].map(i => {
    const m = (i.currentSrc || i.src).match(
        /(?:\/asb\/|flow-content\.google\/image\/)([A-Za-z0-9_\-]{24,})/);
    return m ? m[1] : null }).filter(Boolean)"""

# the gallery scrolls inside a container, not the window
JS_TOP = r"""() => { window.scrollTo(0, 0); document.querySelectorAll('*')
    .forEach(e => { if (e.scrollTop > 0) e.scrollTop = 0 }) }"""

JS_TILE_RECT = r"""(tok) => { const i = [...document.images].find(
    i => (i.currentSrc || i.src).includes(tok));
    if (!i) return null; i.scrollIntoView({block: 'center'});
    const r = i.getBoundingClientRect();
    return [r.x + r.width / 2, r.y + r.height / 2] }"""

# picker items by token: the same token also sits on the gallery tile behind
# the overlay, only the small picker thumbnail is clickable
JS_PICKER_AT = r"""(t) => { const i = [...document.images].find(
    i => { const r = i.getBoundingClientRect();
        if (typeof i.closest === 'function') {
            if (i.closest('flow-grid-tile-container, flow-video-tile, flow-pending-tile')) return false;
            const b = i.closest('button');
            if (b && /\b(?:Bắt đầu|Kết thúc|Start|End)\b/.test(b.innerText || '')) return false;
        }
        return (i.currentSrc || i.src).includes(t) && r.width > 0
            && r.width < 80 && r.y > 0 && r.bottom < innerHeight });
    if (!i) return null; const r = i.getBoundingClientRect();
    return [r.x + r.width / 2, r.y + r.height / 2] }"""

# what a click at (x, y) would hit really is that item
JS_HIT = r"""([t, x, y]) => { const e = document.elementFromPoint(x, y);
    const i = e && (e.tagName === 'IMG' ? e : e.querySelector('img'));
    return !!i && (i.currentSrc || i.src).includes(t) }"""

# the filled slot shows a copy under another media id: compare pixels
# (the start and end slots are 98 px apart: take the image NEAREST to the point, within 60 px)
JS_SLOT_BYTES = r"""async ([x, y]) => { let i = null, best = 60;
    for (const m of document.images) { const r = m.getBoundingClientRect();
        if (!(r.width > 0)) continue;
        const d = Math.hypot(r.x + r.width / 2 - x, r.y + r.height / 2 - y);
        if (d < best) { best = d; i = m } }
    if (!i) return null;
    const opt = (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) ? { signal: AbortSignal.timeout(8000) } : {};
    const r = await fetch(i.currentSrc || i.src, opt);
    return Array.from(new Uint8Array(await r.arrayBuffer())) }"""

JS_SLOT_TOKEN_AT = r"""([x, y]) => { let i = null, best = 60;
    for (const m of document.images) { const r = m.getBoundingClientRect();
        if (!(r.width > 0)) continue;
        const d = Math.hypot(r.x + r.width / 2 - x, r.y + r.height / 2 - y);
        if (d < best) { best = d; i = m } }
    if (!i) return null;
    const hit = (i.currentSrc || i.src || '').match(/(?:\/asb\/|flow-content\.google\/image\/)([A-Za-z0-9_\-]{24,})/);
    return hit ? hit[1] : null }"""

# centre of the visible frame-slot button by its text ("Bắt đầu" start, "Kết thúc" end); the GPM window size changes
JS_FRAME_SLOT = r"""(arg) => { const labels = Array.isArray(arg) ? arg : [arg]; const b = [...document.querySelectorAll('button')].find(b => {
    const r = b.getBoundingClientRect(), t = (b.innerText || '').trim();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.y < innerHeight
        && labels.some(l => t === l || (!/^[ -~]*$/.test(l) && t.includes(l))) });
    if (!b) return null; const r = b.getBoundingClientRect();
    return [r.x + r.width / 2, r.y + r.height / 2] }"""

# centres of the picker thumbnails in view: the picker's item column (exclude top-right Google account avatars, composer slots & videos)
JS_PICKER_CENTRES = r"""() => [...document.images].filter(i => {
    const r = i.getBoundingClientRect(), s = i.currentSrc || i.src || '';
    if (/gstatic\.com\/gb\/|lh3\.google(?:usercontent)?\.com\/(?:u\/|a\/)/i.test(s)) return false;
    if (r.x > innerWidth - 140 && r.y < 80) return false;
    if (typeof i.closest === 'function') {
        if (i.closest('flow-grid-tile-container, flow-video-tile, flow-pending-tile')) return false;
        const b = i.closest('button');
        if (b && /\b(?:Bắt đầu|Kết thúc|Start|End)\b/.test(b.innerText || '')) return false;
        const row = i.closest('[role="option"], [role="menuitem"], mat-option, li, .picker-item') || b;
        if (row && (/\b(?:videocam|play_circle|play_arrow)\b|\b\d+\s*(?:giây|sec|s)\b/i.test(row.innerText || '') || row.querySelector('video'))) return false;
    }
    return r.width > 0 && r.width < 80 && r.y > 0 && r.bottom < innerHeight;
}).map(i => { const r = i.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })"""
JS_PICKER_TOKEN_AT = r"""(arg) => { const [x, y] = arg; let best = null, bestD = 40;
    for (const i of document.images) { const r = i.getBoundingClientRect();
        if (!(r.width > 0 && r.width < 80)) continue;
        const d = Math.hypot(r.x + r.width / 2 - x, r.y + r.height / 2 - y);
        if (d < bestD) { bestD = d; best = i.currentSrc || i.src; } }
    if (!best) return null;
    const m = best.match(/(?:\/asb\/|flow-content\.google\/image\/)([A-Za-z0-9_\-]{24,})/);
    return m ? m[1] : null }"""
SLOT_DIFF_MAX = 4.0      # mean abs grey diff at 64x36; the same still scores 0-1,
                         # a sibling still of the same room 7 (film04 plate), others >= 40
OUTPUT_COUNT = "x1"   # outputs per send: one (the quote of an x2 send is double)
PICKER_MARGIN = 3.0      # the best picker match must beat the runner-up by this much
SAME_STILL_MAX = 1.0     # ...unless the two are one still uploaded twice (their own diff at most this)


class _GreyPatch:
    """Lightweight float pixel vector supporting abs(a - b).mean() when cv2/numpy are absent."""
    __slots__ = ("vals",)

    def __init__(self, vals: list[float]) -> None:
        self.vals = vals

    def __sub__(self, other: "_GreyPatch") -> "_GreyPatch":
        return _GreyPatch([x - y for x, y in zip(self.vals, other.vals)])

    def __abs__(self) -> "_GreyPatch":
        return _GreyPatch([abs(x) for x in self.vals])

    def mean(self) -> float:
        return sum(self.vals) / len(self.vals) if self.vals else 0.0


def _grey(data: bytes):
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("undecodable image bytes")
        return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (64, 36)).astype(float)
    except ImportError:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            g = im.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
            return _GreyPatch([float(v) for v in g.tobytes()])


def slot_diff(data: bytes, still: Path) -> float:
    return float(abs(_grey(data) - _grey(Path(still).read_bytes())).mean())


def same_image(a: bytes, b: bytes) -> bool:
    """Two picker thumbnails of one still uploaded twice: equal bytes, or pixels within SAME_STILL_MAX."""
    if a == b:
        return True
    try:
        return float(abs(_grey(a) - _grey(b)).mean()) <= SAME_STILL_MAX
    except Exception:  # noqa: BLE001 - undecodable thumbnail
        return False

JS_VIDEO_AT =r"""([x, y]) => { const v = [...document.querySelectorAll('video')]
    .find(v => { const r = v.getBoundingClientRect();
        return r.left <= x && x <= r.right && r.top <= y && y <= r.bottom });
    return v ? (v.currentSrc || v.src) : null }"""


# over each picker's item column: "+" attach list, start-frame slot list
ATTACH_LIST_XY, START_LIST_XY = (384, 400), (142, 400)
LIST_COLUMN_TOL = 60   # px: a picker thumbnail sits within this of the list column centre


# the composer "+" (add-menu trigger); fixed PLUS_XY only when it is not in the DOM
JS_PLUS = r"""() => { const b = [...document.querySelectorAll('button.add-menu-trigger')].find(b => {
    const r = b.getBoundingClientRect(); return r.width > 0 && r.y < innerHeight && r.bottom > 0 });
    if (!b) return null; const r = b.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2] }"""


async def _plus_xy(page) -> tuple[float, float]:
    """The composer "+", found in the DOM: the GPM window size changes (1397x655 on 2026-11-08), PLUS_XY then misses."""
    xy = await page.evaluate(JS_PLUS)
    return (xy[0], xy[1]) if xy else PLUS_XY


async def _slot_xy(page, which: str) -> tuple[float, float]:
    """Centre of the start/end slot button, found by its text; fixed coordinates only when the text is not there."""
    xy = await page.evaluate(JS_FRAME_SLOT, SLOT_LABEL[which])
    if xy:
        return xy[0], xy[1]
    return START_XY if which == "start" else (START_XY[0] + END_DX, START_XY[1])


async def _list_xy(page) -> tuple[float, float]:
    """Where to wheel the open picker: median of its visible thumbnails (START_LIST_XY when none shows)."""
    centres = await page.evaluate(JS_PICKER_CENTRES)
    if not centres:
        return START_LIST_XY
    return statistics.median(c[0] for c in centres), statistics.median(c[1] for c in centres)


async def _check_autofilled_slot(page, which: str, slot: tuple[float, float], still: Path, rec: dict,
                                 polls: int = 1) -> bool:
    """True (and updates `rec`) if the composer frame slot already holds `still` within `SLOT_DIFF_MAX`."""
    for idx in range(max(1, polls)):
        try:
            data = await page.evaluate(JS_SLOT_BYTES, list(slot))
        except Exception:  # noqa: BLE001
            data = None
        diff = slot_diff(bytes(data), Path(still)) if data else None
        if diff is not None and diff <= SLOT_DIFF_MAX:
            rec[f"{which}_found_by"] = "upload_autofill"
            rec[f"{which}_slot_diff"] = round(diff, 1)
            try:
                raw_tok = await page.evaluate(JS_SLOT_TOKEN_AT, list(slot))
                if isinstance(raw_tok, str) and raw_tok.strip():
                    clean_tok = raw_tok.strip().removeprefix("tok:")
                    tail = clean_tok[-10:] if len(clean_tok) >= 10 else clean_tok
                    if tail:
                        rec[f"uploaded_{which}_token"] = "tok" + f":{tail}"
            except Exception:  # noqa: BLE001
                pass
            return True
        if idx + 1 < polls:
            await page.wait_for_timeout(800)
    return False


async def _fill_frame_slot(page, which: str, tok: str, still: Path | None, rec: dict,
                           newest_k: int | None = None) -> str | None:
    """Put a gallery image into the start or end "Khung hình" slot; None = done, else the failure result.

    By position: after a failed or prior job the slot may still hold an old frame; the first click clears it, the
    second opens the picker and uploads, and (if Flow closed the picker without auto-filling) a third re-opens it.

    ``newest_k`` set = upload mode: the still was uploaded in this send, so it is either auto-filled directly into the
    composer slot or one of the newest k picker items (pixels check only those, no full-list scroll)."""
    name = which.upper()
    slot = await _slot_xy(page, which)
    xy = None
    uploaded: bool | str = False
    max_clicks = 3 if newest_k is not None else 2
    for _ in range(max_clicks):
        await page.mouse.click(*slot)
        await page.wait_for_timeout(1500)
        if newest_k is not None and not uploaded:
            # Video mode has no composer "+" (2026-11-08): upload from inside this slot's picker
            uploaded = await _upload_in_picker(page, Path(still))
            if not uploaded:   # picker not open: the first click only cleared an old frame
                continue
            if uploaded == "AUTO_FILLED" and still and Path(still).is_file():
                if await _check_autofilled_slot(page, which, slot, Path(still), rec, polls=12):
                    return None
                continue
        over = await _list_xy(page)
        if newest_k is not None:
            xy = await _picker_newest(page, Path(still), over, newest_k)
            rec[f"{which}_found_by"] = "upload_newest"
            if xy is None and uploaded and still and Path(still).is_file():
                if await _check_autofilled_slot(page, which, slot, Path(still), rec, polls=2):
                    return None
        else:
            xy = await _picker_find(page, tok[4:], over)
            rec[f"{which}_found_by"] = "token_tail"
            if xy is None and still:   # tail changed: use pixels
                xy = await _picker_find_image(page, Path(still), over)
                rec[f"{which}_found_by"] = "pixels"
        if xy is not None:
            break
    await page.wait_for_timeout(500)
    if xy is None:
        return f"{name}_NOT_FOUND upload" if newest_k is not None else f"{name}_NOT_FOUND {tok}"
    captured_ref: str | None = None
    if newest_k is not None:
        try:
            raw_tok = await page.evaluate(JS_PICKER_TOKEN_AT, list(xy))
            if isinstance(raw_tok, str) and raw_tok.strip():
                clean_tok = raw_tok.strip().removeprefix("tok:")
                tail = clean_tok[-10:] if len(clean_tok) >= 10 else clean_tok
                if tail:
                    captured_ref = "tok" + f":{tail}"
        except Exception:  # noqa: BLE001 - best-effort token extraction for upload cache
            captured_ref = None
    await page.mouse.click(*xy)
    await page.wait_for_timeout(800)
    add = page.get_by_text(ADD_TO_PROMPT_RE)
    if await add.count():   # some picker states fill the slot directly
        await add.click()
    await page.wait_for_timeout(2000)
    # film03 SC02_g2/SC03_g1: the slot stayed empty and Flow made a
    # text-only video; check the slot holds this frame before paying
    if still:
        data = await page.evaluate(JS_SLOT_BYTES, list(slot))
        diff = slot_diff(bytes(data), Path(still)) if data else None
        rec[f"{which}_slot_diff"] = diff and round(diff, 1)
        if diff is None or diff > SLOT_DIFF_MAX:
            return f"{name}_NOT_SET {tok}"
    if captured_ref:
        rec[f"uploaded_{which}_token"] = captured_ref
    return None


async def _picker_to_top(page, over: tuple[int, int], wheels: int = 12):
    """The picker reopens at its last scroll position (film04 SC01_g1 t7: it
    opened mid-list, the search only wheeled down and never saw the newest
    still at the top). Skip synthetic wheel events when already at scrollTop 0."""
    eval_fn = getattr(page, "evaluate", None)
    if callable(eval_fn):
        try:
            scrolled = await eval_fn(
                r"""() => [...document.querySelectorAll('.cdk-overlay-pane *, [role=listbox], [role=dialog] *')]
                    .some(e => e.scrollTop > 0)"""
            )
            if scrolled is False:
                return
        except Exception:  # noqa: BLE001
            pass
    await page.mouse.move(*over)
    for _ in range(wheels):
        await page.mouse.wheel(0, -1000)
        await page.wait_for_timeout(150)


async def _picker_find(page, tok: str, over: tuple[int, int],
                       scrolls: int = 16):
    """The picker renders only the items in view (about 15; film03 lost
    its lobby plate after three new stills): wheel down until it shows.

    No scrollIntoView: the list is a cdk virtual scroll that recycles its
    <img> nodes, so after a programmatic scroll the node found showed a
    neighbour and the click picked it (film03: NORA attached for KESSLER,
    wrong start frames). Click only where elementFromPoint hits the item."""
    await _picker_to_top(page, over)
    for _ in range(scrolls + 1):
        await page.wait_for_timeout(300)
        xy = await page.evaluate(JS_PICKER_AT, tok)
        if xy is not None and await page.evaluate(JS_HIT, [tok, *xy]):
            await page.wait_for_timeout(300)
            if await page.evaluate(JS_PICKER_AT, tok) == xy:
                return xy
            continue
        await page.mouse.move(*over)
        await page.mouse.wheel(0, 250)
        await page.wait_for_timeout(500)
    return None


JS_PICKER_THUMBS = r"""async () => {
    const opt = (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) ? { signal: AbortSignal.timeout(4000) } : {};
    const cands = [...document.images].filter(i => {
        const r = i.getBoundingClientRect(), s = i.currentSrc || i.src || '';
        if (/gstatic\.com\/gb\/|lh3\.google(?:usercontent)?\.com\/(?:u\/|a\/)/i.test(s)) return false;
        if (r.x > innerWidth - 140 && r.y < 80) return false;
        if (!(r.width > 0 && r.width < 80 && r.y > 0 && r.bottom < innerHeight)) return false;
        if (typeof i.closest === 'function') {
            if (i.closest('flow-grid-tile-container, flow-video-tile, flow-pending-tile')) return false;
            const b = i.closest('button');
            if (b && /\b(?:Bắt đầu|Kết thúc|Start|End)\b/.test(b.innerText || '')) return false;
            const row = i.closest('[role="option"], [role="menuitem"], mat-option, li, .picker-item') || b;
            if (row && (/\b(?:videocam|play_circle|play_arrow)\b|\b\d+\s*(?:giây|sec|s)\b/i.test(row.innerText || '') || row.querySelector('video'))) return false;
        }
        return true;
    });
    const rows = await Promise.all(cands.map(async i => {
        const r = i.getBoundingClientRect(), s = i.currentSrc || i.src || '';
        try {
            const b = await (await fetch(s, opt)).arrayBuffer();
            return [r.x + r.width / 2, r.y + r.height / 2, Array.from(new Uint8Array(b))];
        } catch (_) { return null; }
    }));
    return rows.filter(Boolean); }"""


async def _picker_find_image(page, still: Path, over: tuple[int, int],
                             scrolls: int = 24):
    """Find the picker item that IS the approved still, by its pixels.

    A thumbnail token tail changes between page loads (P3-05 attempt 4: the
    same still showed under another token), so the tail cannot name it. The
    pixels can: one picker image must match the still (diff <=
    SLOT_DIFF_MAX) and beat the runner-up by PICKER_MARGIN (a sibling still of
    the same room scores about 7). Otherwise None. The slot is checked again
    after the click (start_slot_diff)."""
    await _picker_to_top(page, over)
    empty_runs = 0
    for _ in range(scrolls + 1):
        await page.wait_for_timeout(300)
        raw_thumbs = await page.evaluate(JS_PICKER_THUMBS)
        col_thumbs = [t for t in (raw_thumbs or []) if abs(t[0] - over[0]) <= LIST_COLUMN_TOL]
        if not col_thumbs:
            empty_runs += 1
            if empty_runs >= 2:
                break
        else:
            empty_runs = 0
        scored = []
        for x, y, data in col_thumbs:
            try:
                scored.append((slot_diff(bytes(data), still), x, y, bytes(data)))
            except Exception:  # noqa: BLE001 - undecodable thumbnail
                continue
        scored.sort(key=lambda s: s[:3])
        if scored and scored[0][0] <= SLOT_DIFF_MAX:
            # a runner-up that is the same image is the same still uploaded twice (film04 SC01_g2 t2/t3: two copies
            # of the v2 start, both 1.7; SC02_g1 t1: its start reuses end_SC01_g1, thumbnails 2 bytes apart);
            # either copy is right, so take the best
            if (len(scored) == 1 or scored[1][0] >= scored[0][0] + PICKER_MARGIN
                    or same_image(scored[1][3], scored[0][3])):
                return scored[0][1], scored[0][2]
            return None   # two near-identical candidates: refuse
        await page.mouse.move(*over)
        await page.mouse.wheel(0, 250)
        await page.wait_for_timeout(500)
    return None


async def _picker_newest(page, still: Path, over: tuple[int, int], k: int):
    """Upload mode: the still was uploaded in this send, so it is among the newest k picker items (top of the list).

    Scroll to the top, read the visible thumbnails once (no wheel down), keep the first k by (y, x) and score them by
    pixels. The best must score <= SLOT_DIFF_MAX and be the only one within PICKER_MARGIN of that bound, unless its
    competitor is the same image (one still uploaded twice). Otherwise None: an uploaded still outside the newest k
    is a failure, never something to search for."""
    await _picker_to_top(page, over)
    await page.wait_for_timeout(300)
    # only the list column: small page images (the header avatar at y~38, 2026-11-08) would sort above the list
    col = [t for t in await page.evaluate(JS_PICKER_THUMBS) if abs(t[0] - over[0]) <= LIST_COLUMN_TOL]
    thumbs = sorted(col, key=lambda t: (t[1], t[0]))[:k]
    scored = []
    for x, y, data in thumbs:
        try:
            scored.append((slot_diff(bytes(data), still), x, y, bytes(data)))
        except Exception:  # noqa: BLE001 - undecodable thumbnail
            continue
    scored.sort(key=lambda s: s[:3])
    if not scored or scored[0][0] > SLOT_DIFF_MAX:
        return None
    close = [s for s in scored if s[0] <= SLOT_DIFF_MAX + PICKER_MARGIN]
    if len(close) == 1 or all(same_image(c[3], scored[0][3]) for c in close[1:]):
        return scored[0][1], scored[0][2]
    return None


def _sha(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _frames(body: str):
    """Decoded JSON frames of a batchexecute body, nested strings expanded."""
    def expand(v, depth=0):
        if depth > 8:
            return v
        if isinstance(v, str) and v.strip()[:1] in "[{":
            try:
                return expand(json.loads(v), depth + 1)
            except ValueError:
                return v
        if isinstance(v, list):
            return [expand(x, depth + 1) for x in v]
        if isinstance(v, dict):
            return {k: expand(x, depth + 1) for k, x in v.items()}
        return v
    for line in body.splitlines():
        if line[:1] in "[{":
            try:
                yield expand(json.loads(line))
            except ValueError:
                continue


def _subtrees_with(frame, token: str):
    """Smallest list/dict nodes whose serialisation contains the token."""
    out = []

    def walk(v):
        if isinstance(v, (list, dict)):
            items = v if isinstance(v, list) else list(v.values())
            hit = [x for x in items
                   if token in json.dumps(x, ensure_ascii=False)]
            for x in hit:
                walk(x)
            if token in json.dumps(v, ensure_ascii=False):
                out.append(v)
    walk(frame)
    return out


def bind(bodies: list[str], token: str, prompt: str) -> bool:
    """True when one response record holds the token and the prompt text."""
    probe = " ".join(prompt.split())[:80]
    for body in bodies:
        if token not in body:
            continue
        for frame in _frames(body):
            for node in _subtrees_with(frame, token):
                text = " ".join(json.dumps(node, ensure_ascii=False).split())
                # record-level match: keep nodes small enough to be one item
                if probe in text.replace('\\"', '"') and len(text) < 60000:
                    return True
    return False


JS_SCROLL_STEP = r"""(y) => { let moved = false;
    document.querySelectorAll('*').forEach(e => {
        if (e.clientHeight > 300 && e.scrollHeight > e.clientHeight + 50
            && getComputedStyle(e).overflowY !== 'visible') {
            const was = e.scrollTop; e.scrollTop = y; if (e.scrollTop !== was) moved = true } });
    return moved }"""

# mark the n-th finished video tile of the grid at scroll 0 (skip pending/failed tiles that lack an /edit/ page)
JS_MARK_NTH = r"""(n) => { document.querySelectorAll('[data-vp-n]').forEach(e => e.removeAttribute('data-vp-n'));
    const cs = [...document.querySelectorAll('flow-grid-tile-container')]
        .filter(c => c.querySelector('flow-video-tile') && !c.querySelector('flow-pending-tile')
            && !/Không thành công|Unsuccessful|Something went wrong/.test(c.innerText || ''))
        .map(c => { const r = c.getBoundingClientRect(); return [r.top, r.left, c] })
        .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    if (!cs[n]) return false; cs[n][2].setAttribute('data-vp-n', '1'); return true }"""

JS_MARKED_TOKEN = r"""() => { const c = document.querySelector('[data-vp-n]');
    const i = c && c.querySelector('img');
    const m = i && (i.currentSrc || i.src).match(/\/asb\/([A-Za-z0-9_\-]{24,})/);
    return m ? m[1] : null }"""


# the picker's confirm button ("Add to prompt" is the English wording, unverified: a miss is harmless, the slot is checked)
ADD_TO_PROMPT_RE = re.compile(r"^\s*(Thêm vào câu lệnh|Add to prompt)\s*$")   # the English button text is " Add to prompt "
# a rejected job tile: "Không thành công" (vi); English wordings are best guesses, a miss only delays failure detection
FAILED_WORDS = ("Không thành công", "Unsuccessful", "Something went wrong")
FAILED_TEXT = FAILED_WORDS[0]   # the Vietnamese wording; kept for callers that need one marker
FAILED_JS_RE = "/" + "|".join(FAILED_WORDS) + "/g"
ACCOUNT_WARNING = "FLOW_ACCOUNT_WARNING"
RATE_LIMITED = "FLOW_RATE_LIMITED"
RATE_LIMIT_PATTERN = r"requesting too quickly|yêu cầu quá nhanh|sending requests too fast"


def has_failed_text(text: str) -> bool:
    return any(w in (text or "") for w in FAILED_WORDS)


def has_rate_limit_toast(text: str) -> bool:
    return re.search(RATE_LIMIT_PATTERN, text or "", re.I) is not None


# Account warning / captcha wording on a Flow page (English + Vietnamese "unusual activity", "verify you are human"):
# the same set the retired film08 pool runner used (flow_pool_runner.WARN_RE). Any hit -> FLOW_ACCOUNT_WARNING -> halt.
ACCOUNT_WARNING_PATTERN = (r"unusual activity|hoạt động bất thường|verify (?:you are|that you are|it.s you)"
                           r"|xác minh bạn là người")


def has_account_warning(text: str) -> bool:
    return re.search(ACCOUNT_WARNING_PATTERN, text or "", re.I) is not None


# Flow job state on the gallery page: a running job shows "NN%" (0-100) or <flow-pending-tile>, a rejected one "Không thành công"
JS_JOB_STATE = r"""() => { const t = document.body.innerText;
  const hasPendingTile = typeof document.querySelector === 'function' && !!document.querySelector('flow-pending-tile');
  return {running: /^\s*\d{1,3}%\s*$/m.test(t) || hasPendingTile,
          failed: 0,
          account_warning: 0,
          rate_limited: 0}; }"""
JS_JOB_STATE = JS_JOB_STATE.replace("failed: 0", "failed: (t.match(" + FAILED_JS_RE + ") || []).length")
JS_JOB_STATE = JS_JOB_STATE.replace("account_warning: 0", "account_warning: /" + ACCOUNT_WARNING_PATTERN + "/i.test(t)")
JS_JOB_STATE = JS_JOB_STATE.replace("rate_limited: 0", "rate_limited: /" + RATE_LIMIT_PATTERN + "/i.test(t)")


# The gallery is a virtual list that mixes images and videos: a young project shows only its first rows at scroll 0.
# Keys are "row:col" of the tile's container in absolute (scroll-independent) 40 px cells.
JS_VIDEO_KEYS = r"""() => { let top = 0;
    document.querySelectorAll('*').forEach(e => { if (e.clientHeight > 300 && e.scrollHeight > e.clientHeight + 50
        && getComputedStyle(e).overflowY !== 'visible' && e.scrollTop > top) top = e.scrollTop });
    const keys = [...document.querySelectorAll('flow-grid-tile-container')]
        .filter(c => c.querySelector('flow-video-tile') && !c.querySelector('flow-pending-tile')
            && !/Không thành công|Unsuccessful|Something went wrong/.test(c.innerText || ''))
        .map(c => { const r = c.getBoundingClientRect(); return Math.round((r.top + top) / 40) + ':' + Math.round(r.left / 40) });
    return {top, keys} }"""

JS_MARK_KEY = r"""(key) => { document.querySelectorAll('[data-vp-n]').forEach(e => e.removeAttribute('data-vp-n'));
    let top = 0;
    document.querySelectorAll('*').forEach(e => { if (e.clientHeight > 300 && e.scrollHeight > e.clientHeight + 50
        && getComputedStyle(e).overflowY !== 'visible' && e.scrollTop > top) top = e.scrollTop });
    for (const c of document.querySelectorAll('flow-grid-tile-container')) {
        if (!c.querySelector('flow-video-tile') || c.querySelector('flow-pending-tile')
            || /Không thành công|Unsuccessful|Something went wrong/.test(c.innerText || '')) continue;
        const r = c.getBoundingClientRect();
        if (Math.round((r.top + top) / 40) + ':' + Math.round(r.left / 40) === key) { c.setAttribute('data-vp-n', '1'); return true } }
    return false }"""

SCROLL_STEP_PX = 500   # below the 720 px viewport, so no row is skipped between two steps


async def mark_nth_video(page, n: int) -> bool:
    """Mark the n-th video tile (top-to-bottom, left-to-right), scrolling the virtual grid when the first rows hold fewer.
    False only once the grid is scrolled to its end and no n-th video exists: the gallery is exhausted."""
    if await page.evaluate(JS_MARK_NTH, n):
        return True
    seen: dict[str, float] = {}
    y = 0
    while True:
        state = await page.evaluate(JS_VIDEO_KEYS)
        for key in state["keys"]:
            seen.setdefault(key, state["top"])
        if len(seen) > n:
            break
        y += SCROLL_STEP_PX
        if not await page.evaluate(JS_SCROLL_STEP, y):
            return False
        await page.wait_for_timeout(700)
    key = sorted(seen, key=lambda k: tuple(int(p) for p in k.split(":")))[n]
    if seen[key] != state["top"]:
        await page.evaluate(JS_SCROLL_STEP, seen[key])
        await page.wait_for_timeout(700)
    return bool(await page.evaluate(JS_MARK_KEY, key))


# P18-01: the first K video tiles of the gallery at scroll 0 (top-to-bottom, left-to-right), CSS px rects in the viewport
JS_VIDEO_RECTS = r"""(k) => [...document.querySelectorAll('flow-grid-tile-container')]
    .filter(c => c.querySelector('flow-video-tile')).map(c => c.getBoundingClientRect())
    .filter(r => r.width > 20 && r.height > 20 && r.bottom > 0 && r.top < innerHeight)
    .sort((a, b) => a.top - b.top || a.left - b.left).slice(0, k)
    .map(r => [r.x, r.y, r.width, r.height])"""

TILE_SIG_SIZE = (32, 18)   # grey thumbnail signature (w, h)
TILE_SAME_MAX = 6.0        # mean abs grey diff: a re-issued thumbnail (same frame, new token) scores ~0-3
WAIT_MIN_S = 45            # Omni Flash 360p clips took 80-140 s on film05; never bind before this
WAIT_POLL_S = 10
VANISHED_AFTER_S = 600     # flow_reconcile.SETTLE_S: no clip this long after the submit -> the job vanished
MIN_SCAN = 6               # flow_reconcile.MIN_SCAN: ... and only after this many newest detail pages were read


def tile_signatures(png: bytes, rects: list, dpr: float) -> list:
    """Grey signatures of the tiles at `rects` (CSS px) in a viewport screenshot (device px = CSS px * dpr)."""
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return []
        h, w = img.shape[:2]
        sigs = []
        for x, y, rw, rh in rects:
            x0, y0 = max(0, int(x * dpr)), max(0, int(y * dpr))
            x1, y1 = min(w, int((x + rw) * dpr)), min(h, int((y + rh) * dpr))
            if x1 - x0 < 8 or y1 - y0 < 8:
                continue
            sigs.append(cv2.resize(img[y0:y1, x0:x1], TILE_SIG_SIZE, interpolation=cv2.INTER_AREA).astype(float))
        return sigs
    except ImportError:
        import io
        from PIL import Image
        try:
            with Image.open(io.BytesIO(png)) as raw_im:
                gray = raw_im.convert("L")
                w, h = gray.size
                sigs = []
                for x, y, rw, rh in rects:
                    x0, y0 = max(0, int(x * dpr)), max(0, int(y * dpr))
                    x1, y1 = min(w, int((x + rw) * dpr)), min(h, int((y + rh) * dpr))
                    if x1 - x0 < 8 or y1 - y0 < 8:
                        continue
                    tile = gray.crop((x0, y0, x1, y1)).resize(TILE_SIG_SIZE, Image.Resampling.BOX)
                    sigs.append(_GreyPatch([float(v) for v in tile.tobytes()]))
                return sigs
        except Exception:  # noqa: BLE001
            return []


def new_tiles(baseline: list, current: list, tol: float = TILE_SAME_MAX) -> int:
    """How many current tiles match no baseline tile by pixels (P18-01: a re-issued thumbnail keeps its pixels but gets
    a new token; film05 SC01_g1/SC01_g2/SC05_g1 ended the token wait at 38-59 s on such tiles)."""
    return sum(1 for c in current if not any(float(abs(c - b).mean()) <= tol for b in baseline))


def wait_verdict(elapsed: float, timeout: float, running: bool, failed_new: bool, fresh: int) -> str:
    """One step of the video wait: FAILED (a new failed tile), BIND (a tile with new pixels, no job running, at least
    WAIT_MIN_S in; or the timeout) or WAIT. No early BLOCKED: Omni Flash shows no pending signal, so a quiet page
    is not a block (a refused prompt stays in the composer: SEND_FAILED)."""
    if failed_new and not running:  # a failed tile while a job still renders may be another job's (Codex 2026-11-09)
        return "FAILED"
    if elapsed >= timeout:
        return "BIND"
    if running:
        return "WAIT"
    return "BIND" if fresh and elapsed >= WAIT_MIN_S else "WAIT"


async def gallery_signatures(page, k: int = 8) -> list:
    """Pixel signatures of the first k video tiles (gallery at scroll 0, mouse parked off the grid)."""
    await page.evaluate(JS_TOP)
    await page.mouse.move(2, 2)
    await page.wait_for_timeout(800)
    rects = await page.evaluate(JS_VIDEO_RECTS, k)
    if not rects:
        return []
    dpr = await page.evaluate("window.devicePixelRatio") or 1.0
    png = await viewport_png(page)
    return tile_signatures(png, rects, float(dpr)) if png else []


async def viewport_png(page, timeout_s: float = 15.0) -> bytes | None:
    """A viewport screenshot (JPEG bytes) over CDP, or None. P18-06 (film05 SC02_g2 v3): `page.screenshot` waited 30 s for fonts on
    the GPM Flow tab and the exception ended the send; pixels only steer the wait, so a missing shot never fails one."""
    import base64
    try:
        cdp = await page.context.new_cdp_session(page)
        try:
            # JPEG: on the GPM Flow tab a PNG capture hung for 20 s while JPEG returned in ~1 s (2026-11-09)
            shot = await asyncio.wait_for(cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 85}),
                                          timeout_s)
        finally:
            await cdp.detach()
        return base64.b64decode(shot["data"])
    except Exception:  # noqa: BLE001 - no pixels: every tile reads as new and reconcile_bind decides alone
        return None


async def flow_failed(page, failed_before: int, wait_s: float) -> bool:
    """True once the gallery shows one more "Không thành công" tile than before the send (polled up to wait_s)."""
    end = time.time() + wait_s
    while True:
        try:
            if (await page.evaluate(JS_JOB_STATE))["failed"] > failed_before:
                return True
        except Exception:  # noqa: BLE001 - page navigating; try again
            pass
        if time.time() >= end:
            return False
        await page.wait_for_timeout(3000)


async def _maybe_preserve_native_viewport(page) -> None:
    """Preserve GPMLogin's native desktop viewport (>=1000x560) without injecting CDP Emulation overrides."""
    if os.environ.get("AFP_FORCE_VIEWPORT_1280", "").strip().lower() in ("1", "true", "yes"):
        await page.set_viewport_size({"width": 1280, "height": 720})
        return
    eval_fn = getattr(page, "evaluate", None)
    if callable(eval_fn):
        try:
            vp = await eval_fn("() => [window.innerWidth || 0, window.innerHeight || 0]")
            if isinstance(vp, list) and len(vp) == 2 and int(vp[0]) >= 1000 and int(vp[1]) >= 560:
                return
        except Exception:  # noqa: BLE001
            pass
    set_vp = getattr(page, "set_viewport_size", None)
    if callable(set_vp):
        await set_vp({"width": 1280, "height": 720})


async def return_to_gallery_home(page, home: str, settle_ms: int = 1200) -> None:
    """Return from `/edit/<id>` to the project gallery via SPA Back navigation first, falling back to `page.goto`."""
    go_back_fn = getattr(page, "go_back", None)
    if callable(go_back_fn):
        try:
            loc_fn = getattr(page, "locator", None)
            clicked_back = False
            if callable(loc_fn):
                back_btn = loc_fn(
                    "button[aria-label*='Quay lại'], button[aria-label*='Back'], button[aria-label*='Trở lại']"
                ).first
                if callable(getattr(back_btn, "count", None)) and await back_btn.count():
                    await back_btn.click(timeout=5000)
                    clicked_back = True
            if not clicked_back:
                await go_back_fn(timeout=15000)
            await page.wait_for_timeout(settle_ms)
            cur_url = str(getattr(page, "url", "") or "")
            if "/edit/" not in cur_url and flow_project_id(cur_url) == flow_project_id(home):
                return
        except Exception:  # noqa: BLE001 - fall back cleanly to direct navigation
            pass
    await page.goto(home, timeout=45000)
    await page.wait_for_timeout(max(1000, settle_ms))


async def read_nth_detail(page, n: int, home: str) -> dict | None:
    """Open the n-th video tile (gallery at scroll 0), read its detail page
    (URL has the media id, body has the prompt), come back to the gallery."""
    await page.evaluate(JS_TOP)
    await page.wait_for_timeout(500)
    if not await mark_nth_video(page, n):
        return None
    await page.locator("[data-vp-n] flow-video-tile").first.click(timeout=8000)
    await page.wait_for_timeout(3500)
    try:
        exp_btn = page.locator("button[aria-label*='Mở rộng câu lệnh'], button[aria-label*='Expand prompt']").first
        if await exp_btn.count():
            await exp_btn.click()
            await page.wait_for_timeout(400)
    except Exception:  # noqa: BLE001 - optional prompt expander on Angular CDK detail view
        pass
    out = {"url": page.url, "text": await page.evaluate("document.body.innerText")}
    await return_to_gallery_home(page, home, settle_ms=1400)
    await page.evaluate(JS_TOP)
    return out


async def front_snapshot(page, home: str, scan: int = 6) -> dict:
    """Before the send: how many videos exist, which media id is in front and the media ids of the newest `scan`
    videos (P17-05, Codex review: reconcile_bind must never bind a clip that existed before this send)."""
    # P18-01: no video_count here (film05: 37->30, 32->41 on an unchanged gallery); read until a tile is missing
    ids: list[str] = []
    front = None
    for i in range(scan):
        d = await read_nth_detail(page, i, home)
        if d is None:
            break
        mid = fb.media_id_from_url(d["url"])
        if i == 0:
            front = mid
        if mid:
            ids.append(mid)
    return {"front_id": front, "before_ids": ids, "signatures": await gallery_signatures(page)}


# the newest video tile's text: a job still rendering shows its progress (live SC05_g1 v4, 8 s after the submit:
# "play_circle 0% The given image is the first frame..."; a finished clip shows no percentage)
JS_FRONT_TILE_TEXT = r"""() => { const cs = [...document.querySelectorAll('flow-grid-tile-container')]
    .filter(c => c.querySelector('flow-video-tile'))
    .map(c => { const r = c.getBoundingClientRect(); return [r.top, r.left, c] })
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    return cs.length ? (cs[0][2].innerText || '').slice(0, 120) : null }"""
RENDERING_TILE_RE = re.compile(r"(?m)^\s*\d{1,2}%\s*$|\b\d{1,2}%")


STRAY_RECHECKS = 4          # P19-02: re-reads of a new front tile that shows no percentage yet
STRAY_RECHECK_MS = 4000


async def _starts_rendering(page, home: str, mid: str) -> bool:
    """P19-02: a job Flow has only just queued shows no percentage yet (film06, 5 of 17 sends: the front tile read
    "play_circle The given image is the first frame..." 8 s after the submit, and that same media id was the clip
    bound later), so "no percentage" alone does not mean finished. A finished clip never shows a percentage again,
    so re-read the front tile a few times: if it starts rendering and is still the same media id, it is this send's."""
    for _ in range(STRAY_RECHECKS):
        await page.wait_for_timeout(STRAY_RECHECK_MS)
        await page.evaluate(JS_TOP)
        if RENDERING_TILE_RE.search(await page.evaluate(JS_FRONT_TILE_TEXT) or ""):
            d = await read_nth_detail(page, 0, home)
            return bool(d) and fb.media_id_from_url(d["url"]) == mid
    return False


async def submit_tile(page, home: str, before_ids: list[str], known: set[str]) -> dict:
    """P18-07: this send's own tile, read right after the submit. Flow puts a new job first, so the newest video tile
    is ours when its media id existed neither before the send (`before_ids`) nor as a registered take; its media id
    and pixels are the send's identity. Anything else (an old clip still in front, no tile yet) leaves the identity
    unknown and the bind falls back to the prompt match. Only a tile still rendering (a progress percentage; a new
    tile showing none is read again a few times, P19-02) is taken: a new tile that is already a finished clip 8 s
    after the submit cannot be this send's (Omni Flash takes 45 s+); it is an earlier job that finished meanwhile.
    film05 SC02_g2 v4: a pixel check before the submit fired on every send (the start-frame upload changes the
    gallery), so finished-or-not is read after the submit instead."""
    await page.evaluate(JS_TOP)
    front_text = await page.evaluate(JS_FRONT_TILE_TEXT)
    rendering = bool(RENDERING_TILE_RE.search(front_text or ""))
    d = await read_nth_detail(page, 0, home)
    mid = fb.media_id_from_url(d["url"]) if d else None
    sigs = await gallery_signatures(page, k=1)
    own = {"media_id": None, "pixels": [round(float(sigs[0].mean()), 1)] if sigs else [],
           "front_text": " ".join((front_text or "").split())[:60]}
    if not mid:
        own["why"] = "NO_TILE"
    elif mid in before_ids or fb.is_known(mid, known):
        own["why"] = "OLD_TILE_IN_FRONT"
    elif not rendering and not await _starts_rendering(page, home, mid):
        # a new tile still showing no percentage after the re-reads is a finished clip: not this send's job
        own.update(why="STRAY_IN_FRONT", stray_tail=mid[-8:])
    else:
        own.update(media_id=mid, failed_at_submit=has_failed_text(d.get("text")))
    return own


def own_tile_only(res: dict, details: list[dict], own_id: str, prompt: str) -> dict:
    """P18-07: with the send's own media id known, only that tile binds; any other unregistered clip holding the
    prompt is a stray (an earlier unbound job of the same shot finishing late) and is reported, never bound."""
    ids = [fb.media_id_from_url((d or {}).get("url", "")) for d in details]
    strays = [m for m in (res.get("media_ids") or [res.get("media_id")]) if m and m != own_id]
    own_text = (details[ids.index(own_id)] or {}).get("text", "") if own_id in ids else ""
    if has_failed_text(own_text):
        return {"result": "NOT_IN_GALLERY", "why": "own tile failed", "strays": strays}
    if own_id in ids and fb.prompt_on_page(prompt, own_text):
        return {"result": "BOUND", "media_id": own_id, "index": ids.index(own_id), "strays": strays}
    return {"result": "NOT_IN_GALLERY", "why": "own tile not among the scanned clips", "strays": strays}


def own_tile_state(details: list[dict], own_id: str) -> str:
    """FAILED (own tile shows the failure), OK (own tile present, not failed) or MISSING."""
    for d in details:
        if fb.media_id_from_url((d or {}).get("url", "")) == own_id:
            return "FAILED" if has_failed_text((d or {}).get("text")) else "OK"
    return "MISSING"


async def reconcile_bind(page, ctx, prompt: str, out: Path, rec: dict, deadline: float, failed_before: int,
                         before_ids: list[str], scan: int = 6, own_id: str | None = None,
                         seen: list | None = None, upscale_1080p: bool = False) -> bool:
    """P17-05: when the detail bind fails, bind like flow_reconcile does, inside the send: the newest `scan` video tiles
    are read (detail page: media id + prompt) until exactly one clip holds the whole prompt that is neither a
    registered take nor one of `before_ids` (videos that existed before this send), polled every 20 s until `deadline`
    or a new failed tile. Right before the download the tile at that index is read again and must still be that clip.
    film05: 5 of 13 sends needed flow_reconcile after the send. Returns True when it set rec["result"] (PASSED or the
    download failure); any error is recorded and returns False, so the paid send's record is still written."""
    import flow_reconcile as fr   # local: flow_reconcile imports this module
    tries, retries, res = 0, 0, {}
    try:
        known = fr.known_ids(out.parent, out.parent, frozenset({out.stem})) | set(before_ids)
        while True:
            tries += 1
            details = await fr.scan_gallery(page, scan)
            if seen is not None:
                seen[:] = details
            res = fb.reconcile(prompt, details, known)
            if own_id:
                res = own_tile_only(res, details, own_id, prompt)
                for m in res.get("strays", []):
                    tails = rec.setdefault("stray_media_tails", [])
                    if m[-8:] not in tails:
                        tails.append(m[-8:])
            if res["result"] == "BOUND":
                again = await read_nth_detail(page, res["index"], page.url)
                if again and fb.media_id_from_url(again["url"]) == res["media_id"]:
                    dl_kw: dict = {"media_id": res["media_id"], "prompt": prompt}
                    if upscale_1080p:
                        dl_kw["upscale_1080p"] = True
                    failed = await fr.download_nth(page, ctx, res["index"], out, **dl_kw)
                    rec["reconcile_bind"] = {"tries": tries, "media_id_tail": res["media_id"][-8:],
                                             "download": failed or "SAVED", "download_retries": retries}
                    if failed and time.time() < deadline:
                        # P18-01 (film05 SC02_g2 v1, SC03_g2): the bound clip's tile can still be rendering (no
                        # <video> under it yet); its media id is known, so poll again instead of ending the send
                        retries += 1
                        await page.wait_for_timeout(20000)
                        continue
                    if failed:
                        rec["result"] = failed
                        return True
                    data = out.read_bytes()
                    rec.update(result="PASSED", binding="RECONCILE_PROMPT_MATCH", media_id=res["media_id"], media_id_tail=res["media_id"][-8:],
                               file=out.name, sha256=_sha(data), bytes=len(data), duration_s=probe_duration(out))
                    return True
                res = {"result": "MOVED", "why": "the gallery moved before the download"}
            # P18-07: with the own tile known only its own failure ends the poll; a page-wide count can be a stray's
            failed_now = (own_tile_state(details, own_id) == "FAILED" if own_id else
                          (await page.evaluate(JS_JOB_STATE))["failed"] > failed_before)
            if time.time() >= deadline or failed_now:
                rec["reconcile_bind"] = {"tries": tries, "result": res["result"], "scanned": len(details)}
                return False
            await page.wait_for_timeout(20000)
    except Exception as e:  # noqa: BLE001 - never lose the record of a paid send
        rec["reconcile_bind"] = {"tries": tries, "error": f"{type(e).__name__}: {str(e)[:160]}"}
        return False


async def _video_wait_and_bind(page, ctx, args, prompt: str, out: Path, rec: dict, pre: dict, t0: float,
                               failed_before: int, *, lock=None, frg=None, release_slot=None) -> dict:
    """P18-01: wait for and bind a video send by identity only -- never by token, title or video count.

    Wait: every WAIT_POLL_S the first video tiles are compared by pixels with the ones before the send (a re-issued
    thumbnail keeps its pixels); see `wait_verdict`. Bind: `reconcile_bind` (detail page media id + whole prompt, not
    a registered take, not a clip that existed before the send), polled until the send timeout. film05: flow_send
    bound 5/13 sends itself because the token wait ended at 38-59 s and `video_count` read 37->30, 32->41."""
    wait = {"polls": 0, "fresh_max": 0}
    rec["wait"] = wait
    own_id = ((pre or {}).get("own") or {}).get("media_id")
    seen: list = []
    if lock is not None:
        lock.release()
    verdict = await _wait_for_verdict(page, args, pre, t0, failed_before, wait)
    if verdict == ACCOUNT_WARNING:
        rec["result"] = verdict
        return rec
    if verdict == RATE_LIMITED:
        _notify_rate_limited(frg, rec.get("cdp", ""), frg is not None)
        rec["result"] = verdict
        return rec
    if lock is not None:
        try:
            lock.acquire(timeout_s=180.0)
        except RuntimeError as exc:
            rec["result"], rec["lock_error"] = "UNBOUND", str(exc)[:160]
            return rec
    # a FAILED page still gets one bind scan: the failed tile is page-wide (Codex review 2026-11-09). P18-07: with the
    # own tile known, a page-wide failed tile proves nothing; the bind polls on until the own tile binds or fails
    deadline = t0 + args.timeout if verdict == "BIND" or own_id else 0.0
    if await reconcile_bind(page, ctx, prompt, out, rec, deadline, failed_before, pre.get("before_ids", []),
                            own_id=own_id, seen=seen, upscale_1080p=bool(getattr(args, "upscale_1080p", False))):
        rec["elapsed_s"] = round(time.time() - t0)
        if verdict == "FAILED":
            rec["stray_failures"] = 1   # the failed tile was another job's: this send's own clip bound
        if release_slot is not None:
            release_slot()
        await _maybe_refresh_idle_tab(page, rec, frg)
        return rec
    rec["elapsed_s"] = round(time.time() - t0)
    post_job = await page.evaluate(JS_JOB_STATE)
    if post_job.get("account_warning"):
        rec["result"] = ACCOUNT_WARNING
        return rec
    if post_job.get("rate_limited"):
        _notify_rate_limited(frg, rec.get("cdp", ""), frg is not None)
        rec["result"] = RATE_LIMITED
        return rec
    if wait.get("running"):
        # Codex 2026-11-09: a job still rendering at the deadline may yet deliver this clip; a provider-failure label
        # here would auto-resend and pay twice, so it stays an unbound charged send for P17-07 to settle later
        rec["result"], rec["job_running"] = "UNBOUND", True
        return rec
    if own_id:
        # P18-07: with the own tile known, only that tile can prove a provider failure
        state = own_tile_state(seen, own_id)
        rec["own_tile"] = state
        if state == "FAILED":
            rec["result"] = "FLOW_FAILED"
            if release_slot is not None:
                release_slot()
            await _maybe_refresh_idle_tab(page, rec, frg)
            return rec
        if verdict == "FAILED":
            rec["stray_failures"] = 1
        if state == "OK":   # own job still there, no clip yet: never a vanished job
            rec["result"] = "UNBOUND"
            return rec
    elif verdict == "FAILED" or await flow_failed(page, failed_before, 30):
        rec["result"] = "FLOW_FAILED"
        if release_slot is not None:
            release_slot()
        await _maybe_refresh_idle_tab(page, rec, frg)
        return rec
    rb = rec.get("reconcile_bind") or {}
    last = rb.get("result")
    if (verdict == "BIND" and rec["elapsed_s"] >= VANISHED_AFTER_S and last == "NOT_IN_GALLERY"
            and rb.get("scanned", 0) >= MIN_SCAN):
        # P18-03 (film05 SC02_g2 12:09, SC04_g1 13:23): the job vanished -- no clip holds the prompt among the newest
        # MIN_SCAN videos 10 min after the submit; a provider failure, proven inside the send (as P17-07 does later)
        rec["result"], rec["provider_no_clip"] = "FLOW_FAILED_NO_CLIP", True
        if release_slot is not None:
            release_slot()
        await _maybe_refresh_idle_tab(page, rec, frg)
        return rec
    rec["result"] = ("AMBIGUOUS" if last == "AMBIGUOUS" else
                     "TIMEOUT" if not wait["fresh_max"] and verdict == "BIND" else "UNBOUND")
    tail = await page.evaluate("document.body.innerText.slice(0, 1500)")
    rec["page_hint"] = [ln for ln in tail.splitlines()
                        if re.search(r"(?i)không|lỗi|policy|chính sách|thất bại|error", ln)][:5]
    return rec


async def _wait_for_verdict(page, args, pre: dict, t0: float, failed_before: int, wait: dict) -> str:
    """Poll the gallery every WAIT_POLL_S until `wait_verdict` says FAILED or BIND (see there)."""
    verdict = "WAIT"
    while verdict == "WAIT":
        await page.wait_for_timeout(WAIT_POLL_S * 1000)
        wait["polls"] += 1
        try:
            job = await page.evaluate(JS_JOB_STATE)
            if job.get("account_warning"):
                verdict = ACCOUNT_WARNING
                break
            if job.get("rate_limited"):
                verdict = RATE_LIMITED
                break
            fresh = new_tiles(pre.get("signatures") or [], await gallery_signatures(page))
        except Exception:  # noqa: BLE001 - page navigating; poll again
            job, fresh = {"running": True, "failed": failed_before}, 0
        wait["fresh_max"] = max(wait["fresh_max"], fresh)
        wait["running"] = bool(job["running"])
        verdict = wait_verdict(time.time() - t0, args.timeout, job["running"], job["failed"] > failed_before, fresh)
    wait["verdict"], wait["at_s"] = verdict, round(time.time() - t0)
    return verdict


def probe_duration(path: Path) -> float | None:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)], capture_output=True, text=True,
            timeout=60).stdout.strip()
        return float(out)
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


# composer settings (model + clip length): the chip is the button whose text has "Video" and "giây"
SETTINGS_CHIP_RE = re.compile(r"Video[\s\S]*(?:giây|\d+s\b)")   # vi "… 6 giây", en "Video · 360p · 6s"
# image mode shows another chip ("Nano Banana ... crop_16_9 x1"): any composer chip carries the aspect icon and the count
SETTINGS_CHIP_ANY_RE = re.compile(r"(?:Video|Hình ảnh|Image|Nano Banana)[\s\S]*crop_\d+_\d+[\s\S]*x\d")
SETTINGS_CHIP_ATTEMPTS = 3   # bounded retries for "settings chip not found" before the send is refused (0 credits)
MODEL_BUTTON_RE = re.compile(r"Omni|Veo")
DURATION_RE = re.compile(r"(?:Độ dài|Length|Thời lượng|Duration)\s*(\d+)\s*(?:giây|Sec|s\b)", re.I)
_EXPLICIT_COST_RE = re.compile(r"(?:tốn|will use)\s*(\d+)\s*(?:tín dụng|credits?)", re.I)
COST_RE = re.compile(r"(?:(?:tốn|will use)\s*)?(\d+)\s*(?:tín dụng|credits?)\b", re.I)
FREE_COST_RE = re.compile(
    r"(?im)(?:^|[·•|]\s*)(?:(?:(?:thao\s+tác|việc)\s+)?tạo(?:\s+video)?\s+(?:is\s+)?|(?:(?:video\s+)?generat(?:ing|ion)\s+is\s+)?)?(?:miễn\s+phí|free)(?:\s*\(\s*0\s*(?:tín\s+dụng|credits?)\s*\))?\s*[.!]?\s*$"
)
MIN_DURATION_S, MAX_DURATION_S = 3, 15   # fallback when slider lacks min/aria-valuemin; Home = min_s

DEPRECATED_FLOW_MODELS: dict[str, str] = {
    "veo 3.1 fast": "Veo 3.1 - Lite",
    "veo 3.1 - fast": "Veo 3.1 - Lite",
    "veo-3.1-fast": "Veo 3.1 - Lite",
    "veo 3.1 quality": "Veo 3.1 - Lite",
    "veo 3.1 - quality": "Veo 3.1 - Lite",
    "veo-3.1-quality": "Veo 3.1 - Lite",
    "omni 1.1 flash": "Omni 1.2 Flash",
    "omni flash 1.1": "Omni 1.2 Flash",
    "omni-1.1-flash": "Omni 1.2 Flash",
}
FLOW_MODEL_ALIASES: dict[str, str] = {
    "veo 3.1 lite": "Veo 3.1 - Lite",
    "veo 3.1 - lite": "Veo 3.1 - Lite",
    "veo-3.1-lite": "Veo 3.1 - Lite",
    "veo 3.1 lite [lower priority]": "Veo 3.1 - Lite [Lower Priority]",
    "veo 3.1 - lite [lower priority]": "Veo 3.1 - Lite [Lower Priority]",
    "omni flash 1.2": "Omni 1.2 Flash",
    "omni 1.2 flash": "Omni 1.2 Flash",
    "omni-1.2-flash": "Omni 1.2 Flash",
}


def normalize_flow_model(model: str) -> tuple[str, str | None]:
    """Map retired 2026-12-05 Flow models and spelling aliases to active composer dropdown names.

    Returns ``(canonical_model, upgraded_from)``, where ``upgraded_from`` is the caller's raw model string
    only when auto-upgraded from a deprecated sunset model (else ``None``).
    """
    raw = (model or "").strip()
    if not raw:
        return "", None
    key = " ".join(raw.split()).lower()
    if key in DEPRECATED_FLOW_MODELS:
        return DEPRECATED_FLOW_MODELS[key], raw
    if key in FLOW_MODEL_ALIASES:
        return FLOW_MODEL_ALIASES[key], None
    return raw, None

JS_OPTION_XY = r"""(name) => { const vis = e => { const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden' };
    const wantLow = String(name || '').toLowerCase().includes('[lower priority]');
    const hits = [...document.querySelectorAll('body *')].filter(e => {
        if (!vis(e)) return false;
        const t = (e.innerText || '').trim();
        if (t.includes('arrow_drop_down') || !t.startsWith(name)) return false;
        if (!wantLow && t.toLowerCase().includes('[lower priority]')) return false;
        return true;
    });
    if (!hits.length) return null;
    hits.sort((a, b) => a.getBoundingClientRect().width * a.getBoundingClientRect().height
        - b.getBoundingClientRect().width * b.getBoundingClientRect().height);
    const r = hits[0].getBoundingClientRect();
    return [r.x + r.width / 2, r.y + r.height / 2] }"""


def parse_duration_s(text: str) -> int | None:
    """Clip length shown in the composer settings ("Độ dài 8 giây"), or None."""
    m = DURATION_RE.search(text or "")
    return int(m.group(1)) if m else None


def parse_cost(text: str) -> int | None:
    """Credits the settings panel says the send costs ("tốn 8 tín dụng", "0 tín dụng", or 0 when free), or None."""
    m = _EXPLICIT_COST_RE.search(text or "") or COST_RE.search(text or "")
    if m:
        return int(m.group(1))
    if FREE_COST_RE.search(text or ""):
        return 0
    return None


def model_label(button_text: str) -> str:
    """The model name on the dropdown button: icon ligature and line breaks removed."""
    return " ".join((button_text or "").replace("arrow_drop_down", " ").split())


def model_matches(button_text: str, name: str) -> bool:
    shown = model_label(button_text)
    if not name or not shown.startswith(name):
        return False
    if "[lower priority]" not in name.lower() and "[lower priority]" in shown.lower():
        return False
    return True


JS_SETTINGS_TEXT = r"""() => {
    const EXCL = 'textarea, .flow-grid-tile-container, [contenteditable="true"]';
    const CTRL = '[role=slider], input[type=range], button[role=radio]';
    const POP = '[data-radix-popper-content-wrapper], .cdk-overlay-pane, [role=dialog], [role=menu]';
    const vis = e => {
        if (!e) return false;
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden';
    };
    const isExcluded = e => !!(e.closest && e.closest(EXCL));
    const isChangelog = p => !!((p.id || '').includes('changelog')) || !!(p.querySelector && p.querySelector('#changelog-dialog'));
    const okPopover = p => vis(p) && !isExcluded(p) && !p.querySelector(EXCL) && !isChangelog(p);
    const pops = [...document.querySelectorAll(POP)].filter(okPopover);
    // Prefer the most recently mounted (last) popover containing duration slider, then radio group
    let panel = [...pops].reverse().find(p => p.querySelector('[role=slider], input[type=range]'))
        || [...pops].reverse().find(p => p.querySelector('button[role=radio]'))
        || null;
    if (!panel) {
        const anchors = [...document.querySelectorAll(CTRL)].filter(e => vis(e) && !isExcluded(e));
        const anchor = anchors.find(e => e.matches('[role=slider], input[type=range]')) || anchors[anchors.length - 1];
        if (!anchor) return '';
        let cur = anchor;
        while (cur && cur !== document.body) {
            if (!cur.querySelector(EXCL) && cur.querySelector(CTRL)) {
                panel = cur;
            } else if (cur.querySelector(EXCL)) {
                break;
            }
            cur = cur.parentElement;
        }
        panel = panel || anchor.parentElement || anchor;
    }
    if (!panel.querySelector(EXCL)) {
        return (panel.innerText || '').trim();
    }
    const parts = [];
    for (const child of panel.children) {
        if (!isExcluded(child) && !child.querySelector(EXCL)) {
            const t = (child.innerText || '').trim();
            if (t) parts.push(t);
        }
    }
    return parts.join('\n');
}"""


def slider_presses(seconds: int, *, min_s: int = MIN_DURATION_S, max_s: int = MAX_DURATION_S) -> int:
    """ArrowRight presses after Home (`min_s`) that land the duration slider on `seconds`."""
    lo = int(min_s)
    hi = int(max_s)
    if hi < lo:
        lo, hi = MIN_DURATION_S, MAX_DURATION_S
    if not lo <= seconds <= hi:
        raise ValueError(f"duration {seconds} s outside {lo}-{hi}")
    return seconds - lo


async def _read_slider_bounds(slider) -> tuple[int, int]:
    get_attr = getattr(slider, "get_attribute", None)
    if not callable(get_attr):
        return (MIN_DURATION_S, MAX_DURATION_S)
    try:
        raw_min = await get_attr("min")
        if raw_min in (None, ""):
            raw_min = await get_attr("aria-valuemin")
        raw_max = await get_attr("max")
        if raw_max in (None, ""):
            raw_max = await get_attr("aria-valuemax")
        lo = int(float(raw_min)) if raw_min not in (None, "") else MIN_DURATION_S
        hi = int(float(raw_max)) if raw_max not in (None, "") else MAX_DURATION_S
        if lo <= 0 or hi < lo:
            return (MIN_DURATION_S, MAX_DURATION_S)
        return (lo, hi)
    except Exception:  # noqa: BLE001
        return (MIN_DURATION_S, MAX_DURATION_S)


async def _find_settings_chip(page, attempts: int = SETTINGS_CHIP_ATTEMPTS):
    """The composer settings chip (video chip, or the image-mode chip), retried a bounded number of times; None if absent.

    film07 pilot: right after an image-mode still the chip was briefly missing / not the video chip and the send died
    SETTINGS_NOT_SET. Each retry presses Escape (closes a stray popup) and waits for the composer to settle."""
    for attempt in range(max(1, attempts)):
        for pattern in (SETTINGS_CHIP_RE, SETTINGS_CHIP_ANY_RE):
            chip = page.locator("button").filter(has_text=pattern).first
            if await chip.count():
                return chip
        if attempt + 1 < attempts:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(1500)
    return None


RADIO_ALIASES = {
    "Khung hình": ("Khung hình", "Frames"),
    "Thành phần": ("Thành phần", "Ingredients"),
    "Hình ảnh": ("Hình ảnh", "Image"),
    "Ưu tiên thấp": ("Ưu tiên thấp", "Lower priority", "Lower Priority", "Relaxed"),
    "Tiêu chuẩn": ("Tiêu chuẩn", "Standard", "Standard priority"),
}   # Vietnamese label -> its wording in every UI language we drive


def _radio_re(label: str):
    # has_text matches textContent, where the icon ligature runs into the label ("videocamVideo"): case-sensitive substring
    return re.compile("|".join(re.escape(x) for x in RADIO_ALIASES.get(label, (label,))))


async def _ensure_radio(page, label: str, what: str) -> str | None:
    """Select the settings-menu radio whose text ends in `label` and verify it is checked. None = fine."""
    radio = page.locator("button[role=radio]").filter(has_text=_radio_re(label)).first
    if not await radio.count():
        return f"SETTINGS_NOT_SET {what} option {label!r} not found"
    if await radio.get_attribute("aria-checked") != "true":
        await radio.click()
        await page.wait_for_timeout(800)
        radio = page.locator("button[role=radio]").filter(has_text=_radio_re(label)).first
        if not await radio.count() or await radio.get_attribute("aria-checked") != "true":
            return f"SETTINGS_NOT_SET {what} did not switch to {label!r}"
    return None


async def _dismiss_changelog_dialog(page, init_job: Mapping[str, Any] | None = None) -> bool:
    """Dismiss Flow's first-visit `#changelog-dialog` modal (reload once if Escape does not clear it)."""
    if init_job and init_job.get("running"):
        return False
    loc_fn = getattr(page, "locator", None)
    if not callable(loc_fn):
        return False
    dlg = loc_fn("#changelog-dialog")
    count_fn = getattr(dlg, "count", None)
    if not callable(count_fn):
        return False
    if await count_fn() <= 0:
        return False
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(400)
    if await count_fn() > 0:
        reload_fn = getattr(page, "reload", None)
        if callable(reload_fn):
            try:
                await reload_fn(timeout=45000)
            except TypeError:
                await reload_fn()
            await page.wait_for_timeout(2500)
            await page.set_viewport_size({"width": 1280, "height": 720})
        return True
    return False


async def _set_composer_settings(page, model: str, duration: int | None, rec: dict,
                                 expected_credits: float | None = None, mode: str | None = None,
                                 resolution: str | None = None, submode: str | None = None,
                                 priority: str | None = None) -> str | None:
    """Set mode / model / resolution / priority / clip length in the composer settings menu and verify each. None = fine, else a result string.

    mode="Video" and resolution="360p" are forced before every video send: an image-mode still leaves the composer in
    image mode (film07 pilot SETTINGS_NOT_SET). submode="Khung hình" is forced for start-frame sends: after an image-mode
    detour the video composer comes back without the frame slots (film07 SC03_g01_t1 START_NOT_FOUND upload)."""
    if priority and priority not in ("relaxed", "standard"):
        return f"SETTINGS_NOT_SET unknown priority {priority!r}"
    if model:
        model, upgraded_from = normalize_flow_model(model)
        if upgraded_from:
            rec["deprecated_model_upgraded_from"] = upgraded_from
    chip = await _find_settings_chip(page)
    if chip is None:
        return "SETTINGS_NOT_SET settings chip not found"
    await chip.click()
    await page.wait_for_timeout(800)
    if mode:
        failed = await _ensure_radio(page, mode, "mode")
        if failed:
            return failed
        rec["mode_set"] = mode
    if submode:
        failed = await _ensure_radio(page, submode, "video sub-mode")
        if failed:
            return failed
        rec["submode_set"] = submode
    prio_label = ("Ưu tiên thấp" if priority == "relaxed" else "Tiêu chuẩn") if priority else ""
    has_prio_radio = bool(
        prio_label and await page.locator("button[role=radio]").filter(has_text=_radio_re(prio_label)).count() > 0
    )
    target_model = model
    if model == "Veo 3.1 - Lite" and priority == "relaxed" and not has_prio_radio:
        target_model = "Veo 3.1 - Lite [Lower Priority]"
    if target_model:
        dropdown = page.locator("button").filter(has_text="arrow_drop_down").filter(has_text=MODEL_BUTTON_RE).first
        if not await dropdown.count():
            return "SETTINGS_NOT_SET model dropdown not found"
        if not model_matches(await dropdown.inner_text(), target_model):
            await dropdown.click()
            await page.wait_for_timeout(600)
            xy = await page.evaluate(JS_OPTION_XY, target_model)
            if xy is None:
                return f"SETTINGS_NOT_SET model option {target_model!r} not found"
            await page.mouse.click(*xy)
            await page.wait_for_timeout(800)
        shown = model_label(await dropdown.inner_text())
        rec["model_set"] = shown
        if not model_matches(shown, target_model):
            return f"SETTINGS_NOT_SET model shows {shown!r}, wanted {target_model!r}"
    if resolution:   # after the model: the resolution options depend on it
        if resolution == "720p":
            has_720 = await page.locator("button[role=radio]").filter(has_text=_radio_re("720p")).count()
            has_360 = await page.locator("button[role=radio]").filter(has_text=_radio_re("360p")).count()
            if not has_720 and not has_360:
                rec["resolution_set"] = "720p"
            else:
                failed = await _ensure_radio(page, resolution, "resolution")
                if failed:
                    return failed
                rec["resolution_set"] = resolution
        else:
            failed = await _ensure_radio(page, resolution, "resolution")
            if failed:
                return failed
            rec["resolution_set"] = resolution
    if mode == "Video":   # a send is exactly ONE output: this account's composer defaults to x2 (double cost)
        failed = await _ensure_radio(page, OUTPUT_COUNT, "outputs")
        if failed:
            return failed
        rec["outputs_set"] = OUTPUT_COUNT
    elif mode == "Hình ảnh":
        if await page.locator("button[role=radio]").filter(has_text=_radio_re("16:9")).count() > 0:
            failed = await _ensure_radio(page, "16:9", "aspect")
            if failed:
                return failed
            rec["aspect_set"] = "16:9"
        if await page.locator("button[role=radio]").filter(has_text=_radio_re(OUTPUT_COUNT)).count() > 0:
            failed = await _ensure_radio(page, OUTPUT_COUNT, "outputs")
            if failed:
                return failed
            rec["outputs_set"] = OUTPUT_COUNT
    if priority:
        prio_count = await page.locator("button[role=radio]").filter(has_text=_radio_re(prio_label)).count()
        if prio_count > 0:
            failed = await _ensure_radio(page, prio_label, "priority")
            if failed:
                return failed
        else:
            # Live Angular CDK UI encodes Lower Priority on the model dropdown ("Veo 3.1 - Lite [Lower Priority]")
            shown_model = str(rec.get("model_set") or "")
            if not shown_model:
                dd = page.locator("button").filter(has_text="arrow_drop_down").filter(has_text=MODEL_BUTTON_RE).first
                if await dd.count():
                    shown_model = model_label(await dd.inner_text())
            if priority == "relaxed":
                if "[lower priority]" not in shown_model.lower():
                    return f"SETTINGS_NOT_SET priority option {prio_label!r} not found"
            elif "[lower priority]" in shown_model.lower() or not shown_model:
                return f"SETTINGS_NOT_SET priority option {prio_label!r} not found"
        rec["priority_set"] = priority
    used_duration_radio = False
    checked_dur_radio = None
    if duration is not None:
        slider = page.locator("input[type=range], [role=slider]").first  # Flow renders a range input
        if await slider.count() > 0:
            min_s, max_s = await _read_slider_bounds(slider)
            try:
                presses = slider_presses(duration, min_s=min_s, max_s=max_s)
            except ValueError as e:
                return f"SETTINGS_NOT_SET {e}"
            await slider.focus()
            await page.keyboard.press("Home")
            for _ in range(presses):
                await page.keyboard.press("ArrowRight")
            await page.wait_for_timeout(500)
        else:
            dur_re = re.compile(rf"^\s*{duration}\s*(?:giây|s|sec)\b", re.I)
            dur_radio = page.locator("button[role=radio]").filter(has_text=dur_re).first
            if not await dur_radio.count():
                return f"SETTINGS_NOT_SET duration option {duration}s not found (no slider)"
            if await dur_radio.get_attribute("aria-checked") != "true":
                await dur_radio.click()
                await page.wait_for_timeout(500)
                dur_radio = page.locator("button[role=radio]").filter(has_text=dur_re).first
                if not await dur_radio.count() or await dur_radio.get_attribute("aria-checked") != "true":
                    return f"SETTINGS_NOT_SET duration did not switch to {duration}s"
            used_duration_radio = True
            checked_dur_radio = dur_radio
    body = await page.evaluate(JS_SETTINGS_TEXT)
    shown_s, cost = parse_duration_s(body), parse_cost(body)
    if duration is not None and shown_s is None and used_duration_radio and checked_dur_radio is not None:
        if await checked_dur_radio.get_attribute("aria-checked") == "true":
            dur_txt = (await checked_dur_radio.inner_text()).strip()
            dm = re.match(r"^\s*(\d+)\s*(?:giây|s|sec)\b", dur_txt, re.I)
            if dm:
                shown_s = int(dm.group(1))
    if duration is not None:
        rec["duration_set"] = shown_s
    if cost is not None:
        rec["flow_credits"] = cost
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(500)
    if mode or resolution or duration is not None:
        chip = await _find_settings_chip(page) or chip
        chip_text = await chip.inner_text()
        if mode == "Hình ảnh":
            if not re.search(r"Nano Banana|Imagen|Hình ảnh|Image", chip_text, re.I):
                return f"SETTINGS_NOT_SET chip does not show {mode}"
        elif mode and mode not in chip_text:
            return f"SETTINGS_NOT_SET chip does not show {mode}"
        if resolution and resolution not in chip_text:
            return f"SETTINGS_NOT_SET chip does not show {resolution}"
    if duration is not None:
        if shown_s != duration:
            return f"SETTINGS_NOT_SET duration shows {shown_s}, wanted {duration}"
        if f"{duration} giây" not in chip_text and not re.search(rf"\b{duration}s\b", chip_text):
            return f"SETTINGS_NOT_SET chip does not show {duration} giây"
    if expected_credits is not None and cost != expected_credits:
        return f"PRE_SUBMIT_ERROR CREDIT_QUOTE_MISMATCH shown={cost} reserved={expected_credits:g}"
    return None


async def _verify_video_composer(page, resolution: str, duration: int | None) -> str | None:
    """Last look before the prompt is typed and submitted: the composer chip must show Video, the resolution, the
    intended length and ONE output (x1), and the "Agent" chip must be off. None = fine, else a pre-submit result.

    film07 shard-4: this account defaults to x2 / 720p / 8 s; attaching frames can reset the composer, so the settings
    forced earlier are read again right before the submit (nothing has been sent yet: 0 credits)."""
    chip = await _find_settings_chip(page)
    if chip is None:
        return "PRE_SUBMIT_ERROR COMPOSER_MISMATCH settings chip not found"
    text = await chip.inner_text()
    problems = []
    if "Video" not in text:
        problems.append("not video mode")
    if resolution and resolution not in text:
        problems.append(f"not {resolution}")
    if duration is not None and f"{duration} giây" not in text and not re.search(rf"\b{duration}s\b", text):
        problems.append(f"not {duration} s")
    if not re.search(rf"\b{OUTPUT_COUNT}\b", text):
        problems.append(f"not {OUTPUT_COUNT}")
    agent = page.locator("button").filter(has_text="Agent").first
    if await agent.count() and await agent.get_attribute("aria-pressed") == "true":
        problems.append("Agent chip is on")
    if problems:
        return f"PRE_SUBMIT_ERROR COMPOSER_MISMATCH {', '.join(problems)} (chip {' '.join(text.split())!r})"
    return None


FAST_UPLOAD_MAX_BYTES = 240_000
FAST_UPLOAD_MAX_EDGE = 1280


def _shrink_for_flow_upload(f: Path, *, force: bool = False) -> Path:
    """Transcode >240 KB PNG/BMP stills into a cached ~120 KB 1280x720 JPEG for 15x faster proxy uploads."""
    src = Path(f)
    if (not force and os.environ.get("PYTEST_CURRENT_TEST")) or not src.is_file():
        return src
    try:
        if src.stat().st_size <= FAST_UPLOAD_MAX_BYTES:
            return src
        import tempfile
        from PIL import Image, ImageOps

        raw = src.read_bytes()
        sha10 = hashlib.sha256(raw).hexdigest()[:10]
        cache_dir = Path(tempfile.gettempdir()) / "filmstudio_flow_upload_jpg"
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_jpg = cache_dir / f"{src.stem}_{sha10}.jpg"
        if out_jpg.is_file() and out_jpg.stat().st_size > 2048:
            return out_jpg
        with Image.open(src) as opened:
            opened.load()
            img = ImageOps.exif_transpose(opened).convert("RGB")
            longest = max(img.size)
            if longest > FAST_UPLOAD_MAX_EDGE:
                scale = FAST_UPLOAD_MAX_EDGE / float(longest)
                new_sz = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
                img = img.resize(new_sz, Image.Resampling.LANCZOS)
            img.save(out_jpg, format="JPEG", quality=88, optimize=True, progressive=True)
        return out_jpg if out_jpg.is_file() else src
    except Exception:  # noqa: BLE001
        return src


async def _upload_in_picker(page, f: Path) -> bool | str:
    """Upload one local file through the open frame picker's "Tải nội dung" button; False when no picker is open."""
    btn = page.locator("text=/Tải nội dung|Upload media/ >> visible=true")
    initial_btn_count = await btn.count()
    if not initial_btn_count:
        return False
    eval_fn = getattr(page, "evaluate", None)
    prev_slot_srcs: list[str] = []
    if callable(eval_fn):
        try:
            prev_slot_srcs = list(
                await eval_fn(
                    r"""() => [...document.images].filter(i => {
                        const r = i.getBoundingClientRect();
                        return r.y > 460 && r.width > 20 && r.width < 95;
                    }).map(i => i.currentSrc || i.src || '').filter(Boolean)"""
                )
                or []
            )
        except Exception:  # noqa: BLE001
            prev_slot_srcs = []
    up_path = _shrink_for_flow_upload(Path(f))
    async with page.expect_file_chooser(timeout=15000) as fc:
        await btn.last.click()
    await (await fc.value).set_files([str(up_path)])
    await page.wait_for_timeout(1600)
    if callable(eval_fn):
        stem_prefix = up_path.stem[:16]
        for _ in range(10):
            try:
                if await btn.count() < initial_btn_count:
                    await page.wait_for_timeout(400)
                    return "AUTO_FILLED"
                state = await eval_fn(
                    r"""([prefix, prevSrcs]) => {
                        const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
                        const prev = new Set(prevSrcs || []);
                        const slotChanged = [...document.images].some(i => {
                            const r = i.getBoundingClientRect(), s = i.currentSrc || i.src || '';
                            return r.y > 460 && r.width > 20 && r.width < 95 && i.complete && i.naturalWidth > 0 && s.startsWith('http') && !prev.has(s);
                        });
                        if (slotChanged) return 'SLOT_CHANGED';
                        const ready = [...document.querySelectorAll('button')].some(b => {
                            if (!vis(b) || !(b.innerText || '').includes(prefix)) return false;
                            const img = b.querySelector('img');
                            return !!(img && img.complete && img.naturalWidth > 0 && (img.currentSrc || img.src || '').startsWith('http'));
                        });
                        return ready ? 'READY_IN_PICKER' : 'WAITING';
                    }""",
                    [stem_prefix, prev_slot_srcs],
                )
                if state == "SLOT_CHANGED":
                    await page.wait_for_timeout(300)
                    return "AUTO_FILLED"
                if state == "READY_IN_PICKER":
                    await page.wait_for_timeout(300)
                    return True
            except Exception:  # noqa: BLE001
                break
            await page.wait_for_timeout(800)
    else:
        await page.wait_for_timeout(12000)
    return True


async def _upload(page, f) -> None:
    """Upload one local file through the composer "+" > "Tải nội dung" file chooser."""
    up_path = _shrink_for_flow_upload(Path(f))
    async with page.expect_file_chooser(timeout=15000) as fc:
        await page.mouse.click(*await _plus_xy(page))
        await page.wait_for_timeout(1200)
        await page.get_by_text(re.compile(r"Tải nội dung|Upload media")).last.click()
    await (await fc.value).set_files([str(up_path)])
    await page.wait_for_timeout(3500)
    eval_fn = getattr(page, "evaluate", None)
    if callable(eval_fn):
        fname = up_path.name
        for _ in range(18):
            try:
                ready = await eval_fn(
                    r"""(name) => [...document.querySelectorAll('button, flow-grid-tile-container')].some(b => {
                        if (!(b.innerText || '').includes(name)) return false;
                        const img = b.querySelector('img');
                        return !!(img && img.complete && img.naturalWidth > 0 && (img.currentSrc || img.src || '').startsWith('http'));
                    })""",
                    fname,
                )
                if ready:
                    await page.wait_for_timeout(400)
                    break
            except Exception:  # noqa: BLE001
                break
            await page.wait_for_timeout(1500)
    else:
        await page.wait_for_timeout(11500)
    await page.keyboard.press("Escape")


def _call_guard(fn, endpoint: str, **kwargs):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(endpoint, **kwargs)
    params = list(sig.parameters.values())
    has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    pos_args = ()
    if has_var_pos or (
        params
        and params[0].kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and params[0].name not in kwargs
    ):
        pos_args = (endpoint,)
    filtered_kw = (
        kwargs
        if has_var_kw
        else {
            k: v
            for k, v in kwargs.items()
            if k in sig.parameters and sig.parameters[k].kind != inspect.Parameter.POSITIONAL_ONLY
        }
    )
    return fn(*pos_args, **filtered_kw)


def _notify_rate_limited(frg, endpoint: str, guard_on: bool) -> None:
    if not guard_on or frg is None or not endpoint:
        return
    setter = getattr(frg, "set_endpoint_cooldown", None)
    if not callable(setter):
        return
    try:
        _call_guard(setter, endpoint, reason=RATE_LIMITED)
    except TypeError:
        try:
            setter(endpoint, 60.0)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


class _EndpointLockHolder:
    def __init__(self, frg, endpoint: str, enabled: bool) -> None:
        self._frg = frg
        self._endpoint = endpoint
        self._enabled = bool(enabled and frg is not None)
        self._cm = None

    @property
    def held(self) -> bool:
        return self._cm is not None

    def acquire(self, timeout_s: float | None = None) -> None:
        if not self._enabled or self._cm is not None:
            return
        if timeout_s is not None:
            try:
                cm = self._frg.acquire_endpoint_lock(self._endpoint, timeout_s=timeout_s)
            except TypeError:
                cm = self._frg.acquire_endpoint_lock(self._endpoint)
        else:
            cm = self._frg.acquire_endpoint_lock(self._endpoint)
        cm.__enter__()
        self._cm = cm

    def release(self) -> None:
        cm, self._cm = self._cm, None
        if cm is not None:
            cm.__exit__(None, None, None)


def _is_queue_managed() -> bool:
    return os.environ.get("AFP_FLOW_QUEUE_MANAGED", "").strip().lower() in ("1", "true", "yes", "on")


def _load_before_ids(before_ids_json: str | Path | None) -> list[str]:
    if not before_ids_json:
        return []
    p = Path(before_ids_json)
    if not p.is_file():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw = doc.get("before_ids") if isinstance(doc, Mapping) else doc
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


async def _maybe_refresh_idle_tab(page, rec: dict, frg) -> None:
    if frg is None or _is_queue_managed():
        return
    rec_fn = getattr(frg, "record_completed_send_for_refresh", None)
    if not callable(rec_fn):
        return
    try:
        info = _call_guard(rec_fn, rec.get("cdp", ""), project_id=rec.get("project", ""))
        needs_reload = bool(info.get("needs_reload") if isinstance(info, Mapping) else info)
        if not needs_reload:
            return
        job_now = await page.evaluate(JS_JOB_STATE)
        if not job_now.get("running") and hasattr(page, "reload"):
            try:
                await page.reload(timeout=45000)
            except TypeError:
                await page.reload()
            await page.wait_for_timeout(2000)
            mark_fn = getattr(frg, "mark_tab_refreshed", None)
            if callable(mark_fn):
                _call_guard(mark_fn, rec.get("cdp", ""), project_id=rec.get("project", ""))
            rec["tab_refreshed"] = True
    except Exception:  # noqa: BLE001 - optional idle refresh never invalidates a completed send
        pass


HARD_MAX_FLOW_TABS = 3


def _effective_max_flow_tabs(frg=None) -> int:
    raw = os.environ.get("AFP_FLOW_MAX_TABS", "").strip()
    if not raw:
        return 1
    try:
        val = int(raw)
    except ValueError:
        return 1
    guard_cap = getattr(frg, "DEFAULT_MAX_FLOW_TABS", HARD_MAX_FLOW_TABS) if frg is not None else HARD_MAX_FLOW_TABS
    try:
        cap = max(1, min(HARD_MAX_FLOW_TABS, int(guard_cap)))
    except (TypeError, ValueError):
        cap = HARD_MAX_FLOW_TABS
    return max(1, min(val, cap))


async def run(args, before_submit=None) -> dict:
    try:
        from patchright.async_api import async_playwright
    except ImportError:
        from playwright.async_api import async_playwright

    raw_guard = os.environ.get("AFP_FLOW_RATE_GUARD_V1")
    raw_guard_val = ("0" if os.environ.get("PYTEST_CURRENT_TEST") else "1") if raw_guard is None else raw_guard
    guard_on = raw_guard_val.strip().lower() not in ("0", "false", "no", "off")
    _frg = None
    if guard_on:
        _ensure_src_path()
        from film_pipeline.providers import flow_rate_guard as _frg

    prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    out = Path(args.out)
    raw_model = getattr(args, "model", "") or ""
    effective_model, upgraded_from = normalize_flow_model(raw_model)
    image = bool(getattr(args, "image", False))
    force_image_mode = bool(getattr(args, "force_image_mode", False))
    duration = getattr(args, "duration", None)
    resolution = getattr(args, "resolution", "360p")
    expected_credits = getattr(args, "expected_credits", None)
    upload_frames = bool(getattr(args, "upload_frames", False))
    start_file = getattr(args, "start_file", "")
    end_file = getattr(args, "end_file", "")
    staggered = bool(getattr(args, "staggered", False))
    submit_only = bool(getattr(args, "submit_only", False))
    skip_front_snapshot = bool(getattr(args, "skip_front_snapshot", False))
    before_ids_json = getattr(args, "before_ids_json", "") or ""
    queue_managed = _is_queue_managed()
    priority = getattr(args, "priority", "") or ""

    rec = {"prompt_file": str(args.prompt_file), "prompt_sha256": _sha(prompt),
           "prompt_words": len(prompt.split()), "attach": args.attach,
           "start": args.start,
           **({"end": args.end} if args.end else {}),
           "upload": [Path(u).name for u in args.upload],
           "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if upgraded_from:
        rec["deprecated_model_upgraded_from"] = upgraded_from
    rec.update(submission_phase="PREPARING", result="PREPARING")
    checkpoint(out, rec)
    endpoint = cdp_endpoint()
    rec["cdp"] = endpoint
    lock = _EndpointLockHolder(_frg, endpoint, enabled=guard_on)
    slot_reserved = False

    def _release_slot_once() -> None:
        nonlocal slot_reserved
        if not slot_reserved or _frg is None:
            return
        slot_reserved = False
        release_fn = getattr(_frg, "release_inflight_slot", None)
        if callable(release_fn):
            try:
                _call_guard(release_fn, endpoint, job_id=out.stem, project_id=rec.get("project", ""))
            except Exception:  # noqa: BLE001
                pass
    try:
        lock_timeout_s = 90.0 if (staggered or submit_only) else None
        lock.acquire(timeout_s=lock_timeout_s)
    except RuntimeError as exc:
        rec["result"] = f"PRE_SUBMIT_ERROR {exc}"
        return rec
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(rec["cdp"], timeout=30000)
        ctx = browser.contexts[0]
        if guard_on:
            page_urls = [p.url for p in ctx.pages]
            try:
                max_tabs = _effective_max_flow_tabs(_frg) if staggered else 1
                if staggered:
                    tab_check = getattr(_frg, "verify_flow_tab_budget", None)
                    if callable(tab_check):
                        try:
                            tab_check(page_urls, max_tabs=max_tabs)
                        except TypeError:
                            tab_check(page_urls)
                    else:
                        _frg.verify_single_flow_tab(page_urls)
                else:
                    _frg.verify_single_flow_tab(page_urls)
            except RuntimeError as exc:
                rec["result"] = f"PRE_SUBMIT_ERROR {exc}"
                return rec
        page = select_flow_page(ctx.pages, flow_project())
        if page is None:   # 2026-11-09 SC03_g1 t1: no Flow tab crashed here and the receipt counted as a send
            rec["result"] = "PRE_SUBMIT_ERROR NO_FLOW_TAB"
            return rec
        project_url = page.url
        rec["project"] = flow_project_id(project_url)
        init_job = await page.evaluate(JS_JOB_STATE)
        if init_job.get("account_warning"):
            rec["result"] = f"PRE_SUBMIT_ERROR {ACCOUNT_WARNING}"
            return rec
        if init_job.get("rate_limited"):
            _notify_rate_limited(_frg, rec["cdp"], guard_on)
            rec["result"] = f"PRE_SUBMIT_ERROR {RATE_LIMITED}"
            return rec
        if guard_on:
            try:
                body_txt = await page.evaluate("() => (document.body ? document.body.innerText : '')")
                _frg.check_warning_text_and_halt(body_txt, source="flow_send")
                if queue_managed:
                    check_cd = getattr(_frg, "check_endpoint_cooldown", None)
                    if callable(check_cd):
                        _call_guard(check_cd, rec["cdp"])
                    rec["rate_guard"] = {"managed_by": "flow_staggered_queue", "skipped_duplicate_counts": True}
                elif staggered:
                    reserve_fn = getattr(_frg, "reserve_inflight_slot", None)
                    if callable(reserve_fn):
                        slot_info = _call_guard(reserve_fn, rec["cdp"], job_id=out.stem, project_id=rec["project"])
                        slot_reserved = True
                        if isinstance(slot_info, Mapping):
                            rec["inflight_slot"] = dict(slot_info)
                    spacing_fn = getattr(_frg, "enforce_staggered_submit_spacing", None)
                    if callable(spacing_fn):
                        rl_info = _call_guard(spacing_fn, rec["cdp"], project_id=rec["project"], job_id=out.stem)
                    else:
                        rl_info = _frg.enforce_send_rate_limit(rec["cdp"], min_interval_s=5.0)
                    if isinstance(rl_info, Mapping):
                        rec["rate_guard"] = dict(rl_info)
                else:
                    rl_info = _frg.enforce_send_rate_limit(rec["cdp"])
                    rec["rate_guard"] = dict(rl_info)
            except RuntimeError as exc:
                rec["result"] = f"PRE_SUBMIT_ERROR {exc}"
                return rec
        # Preserve GPMLogin native desktop viewport (>=1000x560) instead of injecting Emulation overrides on every send
        await _maybe_preserve_native_viewport(page)
        if await _dismiss_changelog_dialog(page, init_job):
            rec["changelog_dismissed"] = True
        await page.keyboard.press("Escape")
        await page.evaluate(JS_TOP)
        await page.wait_for_timeout(1500)
        baseline = set(await page.evaluate(JS_TOKENS))
        failed_before = (await page.evaluate(JS_JOB_STATE))["failed"]
        loaded_before_ids = _load_before_ids(before_ids_json)
        skip_snapshot = submit_only or skip_front_snapshot or bool(before_ids_json)
        # P12-01: the video count and the front media id BEFORE the send; a lazy
        # thumbnail can make an old clip look new by token, a media id never changes
        if skip_snapshot:
            pre = None if image else {"before_ids": loaded_before_ids, "signatures": []}
        else:
            try:
                pre = None if image else await front_snapshot(page, page.url)
            except Exception as e:  # noqa: BLE001 - P18-06: before the prompt is typed nothing is sent (0 credits)
                rec["result"] = f"PRE_SUBMIT_ERROR {type(e).__name__}"
                rec["error"] = str(e).splitlines()[0][:200] if str(e) else ""
                return rec
        bodies: list[str] = []

        trace: list[dict] = []   # P3-05: where does a video result arrive? paths only, never bodies or signed URLs

        async def on_response(resp):
            # video jobs answer on batchexecute, image jobs on a REST call
            wanted = "batchexecute" in resp.url or "generate" in resp.url.lower()
            seen = resp.request.resource_type in ("xhr", "fetch") and "flow.google" in resp.url
            if len(bodies) < MAX_BODIES and (wanted or seen):
                try:
                    body = await resp.text()
                except Exception:  # noqa: BLE001 - body may be gone
                    return
                if wanted:
                    bodies.append(body)
                if len(trace) < 80:
                    trace.append({"path": resp.url.split("?")[0].split("flow.google.com")[-1][-90:], "bytes": len(body),
                                  "status": resp.status, "kept": wanted, "_body": body})
        if not submit_only:
            page.on("response", on_response)

        try:   # nothing is submitted before the prompt Enter: any failure here costs no credits
            if image and force_image_mode:
                failed = await _set_composer_settings(page, effective_model, None, rec, mode="Hình ảnh")
                if failed:
                    rec["result"] = failed
                    return rec
            for f in args.upload:
                await _upload(page, f)
            # frame stills are uploaded inside their slot picker (_fill_frame_slot), each then the newest picker item
            uploaded = [f for f, t in ((start_file, args.start), (end_file, args.end)) if f and not t] if upload_frames else []
            rec["frames_uploaded"] = [Path(f).name for f in uploaded]
            if effective_model or duration is not None or priority:   # a mode change can clear frame slots
                # every video send forces video mode + resolution: an image-mode still leaves the composer in image mode
                video = not image and bool(effective_model)
                settings_kw: dict = {
                    "mode": "Video" if video else None,
                    "resolution": resolution if video else None,
                    "submode": "Khung hình" if video and (args.start or start_file) else None,
                }
                if priority:
                    settings_kw["priority"] = priority
                failed = await _set_composer_settings(page, effective_model, duration, rec, **settings_kw)
                if failed:
                    rec["result"] = failed
                    return rec
            for which, tok, still in (("start", args.start, start_file), ("end", args.end, end_file)):
                if (not image) and (tok or (upload_frames and still)):   # "Khung hình" mode: image into the start / end frame slot (start first)
                    failed = await _fill_frame_slot(page, which, tok, Path(still) if still else None, rec,
                                                    newest_k=1 if (upload_frames and not tok) else None)
                    if failed:
                        rec["result"] = failed
                        return rec
            for title in args.attach:
                await page.mouse.click(*await _plus_xy(page))
                await page.wait_for_timeout(1500)
                if title.startswith(("tok:", "file:")):   # picker item by thumbnail token, or by the pixels of a local copy
                    over = await _list_xy(page)
                    over = over if over != START_LIST_XY else ATTACH_LIST_XY
                    # token tails change between page loads (2026-11-08: tok:4a20dabf of the approved film04 still was gone)
                    xy = (await _picker_find(page, title[4:], over) if title.startswith("tok:")
                          else await _picker_find_image(page, Path(title[5:]), over))
                    if xy is None:
                        rec["result"] = f"ATTACH_NOT_FOUND {title}"
                        return rec
                    await page.mouse.click(*xy)
                else:
                    await page.locator(f"text={title} >> visible=true").first.click()
                await page.wait_for_timeout(800)
                add = page.get_by_text(ADD_TO_PROMPT_RE)
                if await add.count():   # image mode attaches on the click itself
                    await add.click()
                await page.wait_for_timeout(1500)
            if expected_credits is not None:  # frames/ingredients may change the final quote
                failed = await _set_composer_settings(page, "", None, rec, expected_credits)
                if failed:
                    rec["result"] = failed
                    return rec
        except Exception as e:  # noqa: BLE001 - recorded as a pre-submit result, not a lost send
            rec["result"] = f"PRE_SUBMIT_ERROR {type(e).__name__}"
            rec["error"] = str(e).splitlines()[0][:200] if str(e) else ""
            return rec

        if not image and effective_model:   # a video send: last look at the composer before anything is typed or sent
            failed = await _verify_video_composer(page, resolution, duration)
            if failed:
                rec["result"] = failed
                return rec
        box = page.locator("textarea, [contenteditable='true']").first
        # Codex 2026-11-09: re-read the failed-tile count right before the submit, so a job that failed during the
        # snapshot and composer setup is not taken for this send's failure
        await box.click()
        await box.fill(prompt)
        await page.wait_for_timeout(500)
        if flow_project_id(page.url) != rec["project"]:
            rec["result"] = "PRE_SUBMIT_ERROR FLOW_TARGET_CHANGED"
            return rec
        job = await page.evaluate(JS_JOB_STATE)
        if job.get("account_warning"):
            rec["result"] = f"PRE_SUBMIT_ERROR {ACCOUNT_WARNING}"
            return rec
        if job.get("rate_limited"):
            _notify_rate_limited(_frg, rec["cdp"], guard_on)
            rec["result"] = f"PRE_SUBMIT_ERROR {RATE_LIMITED}"
            return rec
        failed_before = job["failed"]
        if before_submit is None:   # S1: no broker pre-Enter check (halt + epoch + lease), no Enter
            if queue_managed:
                try:
                    if _frg is not None and hasattr(_frg, "_check_halt_or_raise"):
                        _frg._check_halt_or_raise()
                    else:
                        _ensure_src_path()
                        from film_pipeline.production.halt import is_halted, read_halt
                        if is_halted():
                            reason = (read_halt() or {}).get("reason", "halted")
                            raise RuntimeError(f"PRODUCTION_HALT: {reason}")
                except RuntimeError as exc:
                    rec["result"] = f"PRE_SUBMIT_ERROR {exc}"
                    return rec
            else:
                rec["result"] = "PRE_SUBMIT_ERROR NOT_CHECKPOINTED"
                return rec
        else:
            before_submit(rec)
        # submitting_at: a death between Enter and the SUBMITTED checkpoint still leaves a send time to settle from
        rec.update(before_ids=(pre or {}).get("before_ids", []), result="PENDING", submission_phase="SUBMITTING",
                   submitting_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
        checkpoint(out, rec)
        await page.keyboard.press("Enter")
        t0 = time.time()
        await page.wait_for_timeout(5000 if submit_only else 8000)
        post_enter_job = await page.evaluate(JS_JOB_STATE)
        if post_enter_job.get("account_warning"):
            if guard_on and _frg is not None and hasattr(_frg, "set_halt"):
                try:
                    _frg.set_halt(f"ACCOUNT_WARNING_OR_CAPTCHA: {ACCOUNT_WARNING}", source="flow_send")
                except Exception:  # noqa: BLE001
                    pass
            rec["result"] = ACCOUNT_WARNING
            return rec
        if post_enter_job.get("rate_limited"):
            _notify_rate_limited(_frg, rec["cdp"], guard_on)
            rec["result"] = RATE_LIMITED
            return rec
        left = await box.evaluate("e => (e.value ?? e.innerText) || ''")
        if prompt[:40] in left:
            rec["result"] = "SUBMIT_UNCONFIRMED"
            return rec

        if submit_only:
            rec["before_ids"] = pre.get("before_ids", []) if isinstance(pre, Mapping) else []
            rec["elapsed_s"] = round(time.time() - t0, 2)
            rec.update(
                result="SUBMITTED_DEFERRED",
                submission_phase="SUBMITTED",
                submitted_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            )
            checkpoint(out, rec)
            return rec

        if not image:
            try:
                import flow_reconcile as fr   # local: flow_reconcile imports this module
                known = fr.known_ids(out.parent, out.parent, frozenset({out.stem}))
                pre["own"] = await submit_tile(page, page.url, pre.get("before_ids", []), known)
            except Exception as e:  # noqa: BLE001 - the identity only narrows the bind; the send goes on without it
                pre["own"] = {"media_id": None, "why": f"ERROR {type(e).__name__}"}
            own = pre["own"]
            rec["own_tile_at_submit"] = {k: (v[-8:] if k == "media_id" and v else v) for k, v in own.items()}
            rec["before_ids"] = pre.get("before_ids", [])
            rec.update(result="PENDING", submission_phase="SUBMITTED", submitted_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
            checkpoint(out, rec)
            return await _video_wait_and_bind(
                page, ctx, args, prompt, out, rec, pre, t0, failed_before,
                lock=lock if (guard_on and staggered) else None,
                frg=_frg if (guard_on and staggered) else None,
                release_slot=_release_slot_once if (guard_on and staggered) else None,
            )

        probe = prompt[:30]
        new: set[str] = set()
        failed_seen = False
        while time.time() - t0 < args.timeout:
            await page.wait_for_timeout(10000)
            await page.evaluate(JS_TOP)
            new = set(await page.evaluate(JS_TOKENS)) - baseline
            pending = await page.evaluate(
                "(p) => document.body.innerText.includes(p)", probe)
            job = await page.evaluate(JS_JOB_STATE)
            if job.get("account_warning"):
                rec["result"] = ACCOUNT_WARNING
                return rec
            if job.get("rate_limited"):
                _notify_rate_limited(_frg, rec["cdp"], guard_on)
                rec["result"] = RATE_LIMITED
                return rec
            if job["failed"] > failed_before:
                # a failed tile is page-wide: it may be an older job. Stop waiting, but only call this send
                # FLOW_FAILED when no new clip can be bound to its prompt (Codex review 2026-11-09)
                failed_seen = True
                break
            # film04: binding at 18 s while the new tile still read "47%" gave UNBOUND; wait for the job to end
            pending = pending or job["running"]
            if new and not pending:
                break
            if not new and not pending and time.time() - t0 > 30:
                break
        rec["elapsed_s"] = round(time.time() - t0)
        page.remove_listener("response", on_response)
        rec["responses_seen"] = len(bodies)
        for entry in trace:   # booleans only: which response mentions the prompt / a new tile
            body = entry.pop("_body")
            entry["has_prompt"] = prompt[:30] in body or json.dumps(prompt[:30])[1:-1] in body
            entry["has_new_token"] = any(t in body for t in new)
        rec["net_trace"] = trace
        if not new and failed_seen:
            rec["result"] = "FLOW_FAILED"
            return rec
        if not new:
            tail = await page.evaluate(
                "document.body.innerText.slice(0, 1500)")
            rec["result"] = ("TIMEOUT" if rec["elapsed_s"] >= args.timeout
                             else "BLOCKED")
            rec["page_hint"] = [ln for ln in tail.splitlines()
                                if re.search(r"(?i)không|lỗi|policy|chính sách|thất bại|error", ln)][:5]
            return rec
        # lazy-loaded thumbnails can also be "new": the network binding
        # decides between several candidates, never gallery position
        bound = {t for t in new if bind(bodies, t, prompt)}
        rec["new_tiles"] = len(new)
        if len(bound) == 1:
            token, rec["binding"] = next(iter(bound)), "NETWORK_PROMPT_MATCH"
        elif len(new) == 1 and not bound and image:
            token, rec["binding"] = next(iter(new)), "NEW_TILE_ONLY"
        else:
            rec["result"] = "AMBIGUOUS"
            rec["bound_tiles"] = len(bound)
            return rec
        rec["output_token_sha256"] = _sha(token)
        rec["token_tail"] = token[-10:]   # media id tail for --attach/--start
        if image:   # image generations (0 credits): fetch the tile image
            data = bytes(await page.evaluate(
                """async (t) => { const i = [...document.images].find(
                       i => (i.currentSrc || i.src).includes(t));
                   const r = await fetch(i.currentSrc || i.src);
                   return Array.from(new Uint8Array(await r.arrayBuffer())) }""",
                token))
            if out.suffix.lower() == ".png" and len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                import io
                from PIL import Image
                with Image.open(io.BytesIO(data)) as im:
                    buf = io.BytesIO()
                    im.convert("RGB").save(buf, format="PNG")
                    data = buf.getvalue()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            rec.update(result="PASSED", submission_phase="DONE", file=out.name, sha256=_sha(data),
                       bytes=len(data))
            return rec
        xy = await page.evaluate(JS_TILE_RECT, token)
        await page.mouse.move(*xy)
        await page.wait_for_timeout(2500)
        src = await page.evaluate(JS_VIDEO_AT, xy)
        if not src:
            rec["result"] = "NO_VIDEO_UNDER_TILE"
            return rec
        resp = await ctx.request.get(src, timeout=300000)
        ctype = resp.headers.get("content-type", "")
        data = await resp.body()
        if resp.status != 200 or not ctype.startswith("video/"):
            rec["result"] = f"DOWNLOAD_FAILED {resp.status} {ctype}"
            return rec
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        rec.update(result="PASSED", file=out.name, sha256=_sha(data),
                   bytes=len(data), duration_s=probe_duration(out))
        return rec
    finally:
        rec["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if rec.get("submission_phase") == "PREPARING" and rec.get("result") not in ("PREPARING", None, ""):
            rec["submission_phase"] = "PRE_SUBMIT_ERROR"
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                checkpoint(out, rec)
            except Exception:  # noqa: BLE001
                pass
        elif image and rec.get("result") == "PASSED":
            try:
                checkpoint(out, rec)
            except Exception:  # noqa: BLE001
                pass
        await pw.stop()   # disconnect only; browser and tab stay open
        _release_slot_once()
        lock.release()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt_file")
    ap.add_argument("out")
    ap.add_argument("--attach", nargs="*", default=[],
                    help="picker items: TITLE, tok:TAIL, or file:PATH (found by the pixels of that local image)")
    ap.add_argument("--upload", nargs="*", default=[])
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--start", default="",
                    help="tok:TAIL of a gallery image for the start frame")
    ap.add_argument("--start-file", default="",
                    help="local copy of that frame: the filled slot must "
                         "match it before anything is sent")
    ap.add_argument("--end", default="",
                    help="tok:TAIL of a gallery image for the end frame")
    ap.add_argument("--end-file", default="",
                    help="local copy of the end frame: the filled end slot must match it")
    ap.add_argument("--upload-frames", action="store_true",
                    help="upload --start-file / --end-file inside the send (start first) and pick them as the newest "
                         "picker items by pixels; --start / --end tokens are not needed")
    ap.add_argument("--model", default="",
                    help="composer model name (dropdown text must start with it), e.g. 'Omni 1.2 Flash'")
    ap.add_argument("--resolution", default="360p",
                    help="video resolution forced before a video send (e.g. 360p or 720p)")
    ap.add_argument("--priority", choices=("", "standard", "relaxed"), default="",
                    help="video priority mode in the composer ('standard' or 'relaxed')")
    ap.add_argument("--duration", type=int, default=None,
                    help="clip length in seconds (3-15), set on the settings slider")
    ap.add_argument("--expected-credits", type=float,
                    help="refuse before submit if the displayed credit quote differs from the reserved amount")
    ap.add_argument("--staggered", action="store_true",
                    help="staggered mode: release endpoint lock during render wait (single tab enforced by default; override with AFP_FLOW_MAX_TABS)")
    ap.add_argument("--submit-only", action="store_true",
                    help="submit prompt and return SUBMITTED_DEFERRED immediately without waiting/reconciling")
    ap.add_argument("--skip-front-snapshot", action="store_true",
                    help="skip pre-submit front_snapshot gallery scan")
    ap.add_argument("--before-ids-json", default="",
                    help="optional JSON file containing pre-captured before_ids list")
    ap.add_argument("--upscale-1080p", action="store_true",
                    help="prefer Flow's native 1080p upscaled download on the detail page, falling back to 720p stream")
    ap.add_argument("--image", action="store_true",
                    help="composer is in image mode; save the output image")
    ap.add_argument("--force-image-mode", action="store_true",
                    help="switch composer to Image 16:9 x1 mode before minting a 0-credit still")
    return ap


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.image and not args.start and not args.upload_frames:
        ap.error("--start tok:TAIL is required unless --upload-frames is given")
    if args.upload_frames and not args.start_file:
        ap.error("--upload-frames needs --start-file")
    return args


def _runtime():
    _ensure_src_path()
    from film_pipeline.production import runtime
    return runtime


def cdp_endpoint() -> str:
    """The CDP endpoint of this process's Flow profile: AFP_FLOW_CDP, else the legacy CDP constant."""
    return _runtime().flow_cdp(None if os.environ.get("AFP_FLOW_CDP") else CDP)


def flow_project() -> str:
    """The Flow project this process is pinned to (AFP_FLOW_PROJECT); '' = the endpoint's first Flow tab, as before."""
    return _runtime().flow_project()


def flow_project_id(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        return ""
    prefix = {"flow.google.com": "/project/", "labs.google": "/fx/tools/flow/project/"}.get(parsed.netloc)
    if not prefix or not parsed.path.startswith(prefix):
        return ""
    project = parsed.path[len(prefix):].removesuffix("/")
    return project if re.fullmatch(r"[a-zA-Z0-9-]+", project) else ""


def select_flow_page(pages, project: str = ""):
    """Choose a Flow project composer, pinned to the exact project when configured."""
    for page in pages:
        found = flow_project_id(page.url)
        if found and (not project or found == project):
            return page
    return None


def checkpoint(out: Path, record: dict) -> None:
    _ensure_src_path()
    from film_pipeline.production.runtime import atomic_json
    atomic_json(Path(out).with_suffix(".take.json"), record)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    rec = asyncio.run(run(args))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    checkpoint(out, rec)
    print(rec.get("result"), rec.get("binding", ""), rec.get("sha256", ""),
          f"{rec.get('elapsed_s', '?')}s")


if __name__ == "__main__":
    main()
