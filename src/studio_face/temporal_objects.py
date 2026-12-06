"""Temporal object-consistency check (``world_rules.gap_g9_v1``, JSON ``true`` only, default OFF).

farmer25_s3 L88 (origin MODEL): kept clips passed FilmQC yet showed objects appearing or morphing inside the used window -
a letter lifts by itself (S002), a ladder pops in (S043), a loose arm and foot (S045), the dog changes breed and colour
(S046). FilmQC judges identity and speech, not object / animal continuity over time. This module looks at the USED window
of a kept take at ``FPS`` frames per second and reports what dense optical flow cannot explain:

* ``TEMPORAL_POP``   - one frame pair whose flow-warp residual is large while both neighbouring pairs are quiet: an object
  appears / vanishes / jumps between two frames (S043 ladder, hidden morph cuts).
* ``TEMPORAL_BURST`` - a run of frame pairs whose flow-unexplained area stays large (smoothed over ``BURST_RUN`` pairs):
  limbs or props entering from nowhere, a shot that turns into another shot (S002, S045).
* ``TEMPORAL_MORPH`` - a tracked foreground blob (static camera only: background = temporal median) whose chroma drifts
  between the start and the end of its track while its size stays similar: an animal / prop changing colour (S046).

Every result is advisory evidence for a reviewer, never a PASS: ``NO_SIGNAL`` means "nothing these cheap signals see",
``WARN`` / ``REVIEW_REQUIRED`` carry the event times and a dense window contact sheet (<= 1280 px). A clip that cannot be
read, or a morph test on a moving camera, is ``UNKNOWN`` - never silently clean. The fix preferred by the lessons ledger is
a trim: ``trim_candidate`` proposes the clean sub-window of the planned length closest to the current one.

An optional second opinion (``Runner``: prompt + image paths -> text, same shape as ``film_pipeline.agentic.take_judge``)
can only ESCALATE (WARN -> REVIEW_REQUIRED); it never clears a signal. It is injected so tests run offline.

Neutral module (no film_pipeline / muse_studio imports); cv2 / numpy are imported lazily.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "gap_g9_v1"
ANALYSIS_VERSION = "2026-11-28.1"
POP_CODE = "TEMPORAL_POP"
BURST_CODE = "TEMPORAL_BURST"
MORPH_CODE = "TEMPORAL_MORPH"
CODES = (POP_CODE, BURST_CODE, MORPH_CODE)
ORIGIN = "MODEL"
NO_SIGNAL, WARN, REVIEW, UNKNOWN = "NO_SIGNAL", "WARN", "REVIEW_REQUIRED", "UNKNOWN"
_RANK = {NO_SIGNAL: 0, UNKNOWN: 1, WARN: 2, REVIEW: 3}

FPS = 12.0                 # analysis rate (24 fps sources: every 2nd frame)
SIZE = (256, 144)          # analysis frame size (w, h)
RES_THR = 30.0             # grey-level flow-warp residual that counts as "unexplained" (after a 5x5 blur)
POP_MIN = 0.004            # share of the frame a single-pair pop must cover ...
POP_ISOLATION = 4.0        # ... and its multiple of the louder neighbouring pair
POP_FLOOR = 0.0005         # neighbour floor so a pop on a dead-still clip needs real area
POP_REVIEW = 0.008         # pop share at or above which the take needs review (below: WARN)
BURST_RUN = 3              # pairs averaged for a burst
BURST_WARN = 0.030         # smoothed unexplained share: WARN
BURST_REVIEW = 0.045       # smoothed unexplained share: REVIEW_REQUIRED
FG_DELTA_E = 22.0          # Lab distance to the temporal-median background that counts as foreground
BLOB_MIN = 0.004           # minimum blob share of the frame
TRACK_MIN_S = 1.0          # a morph needs a blob tracked at least this long
MORPH_SEG = 4              # samples (1/3 s) at each end of a track whose median chroma is compared
MORPH_AREA_RATIO = 4.0     # an object may grow / shrink this much (walks toward the camera) and stay one track
MORPH_WARN = 15.0          # chroma (a, b) drift between the head and tail of a track: WARN
MORPH_REVIEW = 25.0        # ... REVIEW_REQUIRED
STATIC_CAMERA_PX = 1.5     # median global flow (analysis px / pair) above which the morph test is not run
EVENT_MARGIN_S = 0.25      # an event this close to a window edge still counts for that window
SHEET_COLS, SHEET_ROWS = 4, 4

Runner = Callable[[str, List[Path]], str]
_FENCE = re.compile(r"\{.*\}", re.DOTALL)


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


# ----------------------------------------------------------------------------------------------------------- reading
def read_clip(clip: Path, fps: float = FPS) -> Tuple[List[float], List[Any]]:
    """Every frame of ``clip`` at about ``fps`` (sequential decode, no seeking), resized to ``SIZE``. Empty when unreadable."""
    import cv2
    cap = cv2.VideoCapture(str(clip))
    times: List[float] = []
    frames: List[Any] = []
    try:
        if not cap.isOpened():
            return times, frames
        src = cap.get(cv2.CAP_PROP_FPS) or 24.0
        step = max(1, int(round(src / fps)))
        i = 0
        while cap.grab():
            if i % step == 0:
                ok, f = cap.retrieve()
                if not ok:
                    break
                times.append(i / src)
                frames.append(cv2.resize(f, SIZE, interpolation=cv2.INTER_AREA))
            i += 1
    finally:
        cap.release()
    return times, frames


# ---------------------------------------------------------------------------------------------------------- analysis
def residual_series(frames: Sequence[Any]) -> Tuple[List[float], List[float]]:
    """Per consecutive pair: share of pixels the dense flow cannot explain, and the median flow magnitude (camera motion)."""
    import cv2
    import numpy as np
    grey = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    if not grey:
        return [], []
    h, w = grey[0].shape
    gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    res: List[float] = []
    mags: List[float] = []
    for k in range(1, len(grey)):
        flow = cv2.calcOpticalFlowFarneback(grey[k], grey[k - 1], None, 0.5, 3, 15, 3, 5, 1.2, 0)
        warped = cv2.remap(grey[k - 1], gx + flow[..., 0], gy + flow[..., 1], cv2.INTER_LINEAR)
        diff = cv2.GaussianBlur(np.abs(grey[k].astype(np.float32) - warped), (5, 5), 0)
        res.append(float((diff > RES_THR).mean()))
        mags.append(float(np.median(np.hypot(flow[..., 0], flow[..., 1]))))
    return res, mags


def blob_tracks(times: Sequence[float], frames: Sequence[Any]) -> List[Dict[str, Any]]:
    """Foreground blobs against the temporal-median background, tracked by nearest centroid of similar size."""
    import cv2
    import numpy as np
    if len(frames) < 3:
        return []
    lab = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2LAB).astype(np.float32) for f in frames])
    bg = np.median(lab, 0)
    h, w = lab.shape[1:3]
    kernel = np.ones((5, 5), np.uint8)
    live: List[Dict[str, Any]] = []
    for k in range(len(lab)):
        mask = (np.sqrt(((lab[k] - bg) ** 2).sum(-1)) > FG_DELTA_E).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        n, labels, stats, cents = cv2.connectedComponentsWithStats(mask)
        for j in range(1, n):
            area = int(stats[j, 4])
            if area < BLOB_MIN * w * h:
                continue
            px = lab[k][labels == j]
            c = cents[j]
            best = None
            for tr in live:
                dist = float(math.hypot(*(tr["c"] - c)))
                if k - 2 <= tr["last_k"] < k and dist < 0.12 * w and 0.5 < area / tr["area"] < 2.0:
                    if best is None or dist < best[0]:
                        best = (dist, tr)
            tr = best[1] if best else {"samples": []}
            if not best:
                live.append(tr)
            tr.update(c=c, last_k=k, area=area)
            tr["samples"].append({"t": float(times[k]), "L": float(np.median(px[:, 0])), "a": float(np.median(px[:, 1])),
                                  "b": float(np.median(px[:, 2])), "area": area / float(w * h),
                                  "box": [int(v) for v in stats[j, :4]]})
    return [{"samples": tr["samples"]} for tr in live if len(tr["samples"]) >= 3]


def analyse_frames(times: Sequence[float], frames: Sequence[Any]) -> Dict[str, Any]:
    """Pure analysis of decoded frames (whole clip): residual series, camera motion and blob tracks."""
    res, mags = residual_series(frames)
    return {"version": ANALYSIS_VERSION, "times": [float(t) for t in times], "residual": res, "flow_median": mags,
            "tracks": blob_tracks(times, frames), "size": list(SIZE)}


def analyse_clip(clip: Path) -> Optional[Dict[str, Any]]:
    times, frames = read_clip(Path(clip))
    if len(frames) < 3:
        return None
    return analyse_frames(times, frames)


# ------------------------------------------------------------------------------------------------------------ events
def _pair_time(times: Sequence[float], k: int) -> float:
    """Pair k is (times[k], times[k+1]); the change is shown at the later frame."""
    return float(times[k + 1])


def residual_events(times: Sequence[float], res: Sequence[float]) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    n = len(res)
    for k in range(n):
        left = res[k - 1] if k > 0 else 0.0
        right = res[k + 1] if k + 1 < n else 0.0
        loud = max(left, right, POP_FLOOR)
        if res[k] >= POP_MIN and res[k] >= POP_ISOLATION * loud:
            events.append({"code": POP_CODE, "t_start": float(times[k]), "t_end": _pair_time(times, k),
                           "score": round(res[k], 4), "level": REVIEW if res[k] >= POP_REVIEW else WARN,
                           "evidence": f"one-pair unexplained change {res[k]:.1%} of frame, neighbours {loud:.2%}"})
    run = BURST_RUN
    k = 0
    while k + run <= n:
        avg = sum(res[k:k + run]) / run
        if avg >= BURST_WARN:
            j = k
            peak = avg
            while j + run <= n and sum(res[j:j + run]) / run >= BURST_WARN:
                peak = max(peak, sum(res[j:j + run]) / run)
                j += 1
            end = min(j + run - 1, n - 1)
            events.append({"code": BURST_CODE, "t_start": float(times[k]), "t_end": _pair_time(times, end),
                           "score": round(peak, 4), "level": REVIEW if peak >= BURST_REVIEW else WARN,
                           "evidence": f"flow-unexplained area {peak:.1%} of frame over {run} pairs"})
            k = j + run - 1
        else:
            k += 1
    return events


def _chroma(samples: Sequence[Mapping[str, Any]]) -> Tuple[float, float]:
    a = sorted(s["a"] for s in samples)
    b = sorted(s["b"] for s in samples)
    return a[len(a) // 2], b[len(b) // 2]


def morph_events(tracks: Sequence[Mapping[str, Any]], window: Optional[Tuple[float, float]] = None
                 ) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for tr in tracks:
        s = [x for x in tr["samples"]
             if window is None or window[0] - 1e-6 <= x["t"] <= window[1] + 1e-6]
        if len(s) < 6 or s[-1]["t"] - s[0]["t"] < TRACK_MIN_S:
            continue
        head, tail = s[:MORPH_SEG], s[-MORPH_SEG:]
        ha, hb = _chroma(head)
        ta, tb = _chroma(tail)
        drift = math.hypot(ta - ha, tb - hb)
        area_h = sorted(x["area"] for x in head)[len(head) // 2]
        area_t = sorted(x["area"] for x in tail)[len(tail) // 2]
        if drift < MORPH_WARN or not 1.0 / MORPH_AREA_RATIO <= area_t / max(area_h, 1e-9) <= MORPH_AREA_RATIO:
            continue
        events.append({"code": MORPH_CODE, "t_start": float(s[0]["t"]), "t_end": float(s[-1]["t"]),
                       "score": round(drift, 1), "level": REVIEW if drift >= MORPH_REVIEW else WARN,
                       "box": s[-1]["box"],
                       "evidence": f"tracked blob chroma drift {drift:.1f} (a,b) from {s[0]['t']:.2f}s to "
                                   f"{s[-1]['t']:.2f}s "})
    return events


def _in_window(ev: Mapping[str, Any], window: Tuple[float, float], margin: float = EVENT_MARGIN_S) -> bool:
    return ev["t_end"] >= window[0] - margin and ev["t_start"] <= window[1] + margin


def window_events(analysis: Mapping[str, Any], window: Tuple[float, float]) -> Tuple[List[Dict[str, Any]], bool]:
    """Events inside ``window`` and whether the morph test could run (static camera)."""
    times = analysis["times"]
    # A frame pair counts when it overlaps the window at all (a pop on the pair that straddles the trim-in is still in
    # the cut); events are found on the whole clip so isolation uses the real neighbours, then kept if they overlap.
    idx = [k for k in range(len(analysis["residual"])) if times[k + 1] > window[0] + 1e-6 and times[k] < window[1] - 1e-6]
    events = [e for e in residual_events(times, analysis["residual"])
              if e["t_end"] > window[0] + 1e-6 and e["t_start"] < window[1] - 1e-6] if idx else []
    mags = [analysis["flow_median"][k] for k in idx]
    static = bool(mags) and sorted(mags)[len(mags) // 2] <= STATIC_CAMERA_PX
    if static:
        events += morph_events(analysis["tracks"], window)
    return sorted(events, key=lambda e: (e["t_start"], e["code"])), static


def _status(events: Sequence[Mapping[str, Any]], static: bool) -> str:
    if any(e["level"] == REVIEW for e in events):
        return REVIEW
    if events:
        return WARN
    return NO_SIGNAL if static else UNKNOWN


def trim_candidate(analysis: Mapping[str, Any], window: Tuple[float, float], duration: Optional[float] = None
                   ) -> Optional[Dict[str, Any]]:
    """The window of the same length with no event (any level, morph needs a static camera) closest to ``window``."""
    times = analysis["times"]
    if len(times) < 3:
        return None
    length = window[1] - window[0]
    end_t = duration if duration is not None else times[-1]
    step = 1.0 / FPS
    best = None
    start = 0.0
    while start + length <= end_t + 1e-6:
        cand = (round(start, 3), round(start + length, 3))
        events, static = window_events(analysis, cand)
        if not events and static:
            shift = abs(cand[0] - window[0])
            if best is None or shift < best[0]:
                best = (shift, cand)
        start += step
    if best is None or best[0] < 1e-6:
        return None
    return {"trim_in_s": best[1][0], "trim_out_s": best[1][1], "shift_s": round(best[0], 3),
            "note": "no temporal signal in this span; a reviewer still watches it before the pin"}


def judge(analysis: Optional[Mapping[str, Any]], window: Tuple[float, float], *,
          duration: Optional[float] = None) -> Dict[str, Any]:
    """Status of the used ``window`` of an analysed clip. Never a PASS: NO_SIGNAL is the best outcome."""
    if not analysis or len(analysis.get("times") or []) < 3:
        return {"status": UNKNOWN, "window": list(window), "events": [], "reason": "clip unreadable or too short",
                "trim_candidate": None, "version": ANALYSIS_VERSION}
    if not window[1] - window[0] > 1e-6:
        return {"status": UNKNOWN, "window": list(window), "events": [], "reason": "empty used window (no duration)",
                "trim_candidate": None, "version": ANALYSIS_VERSION}
    events, static = window_events(analysis, window)
    status = _status(events, static)
    out: Dict[str, Any] = {"status": status, "window": [round(window[0], 3), round(window[1], 3)], "events": events,
                           "morph_checked": static, "origin": ORIGIN if events else None,
                           "trim_candidate": None, "version": ANALYSIS_VERSION}
    if not static:
        out["reason"] = "camera moves: object colour drift (TEMPORAL_MORPH) not judged"
    if status in (WARN, REVIEW):
        out["trim_candidate"] = trim_candidate(analysis, window, duration)
    return out


# ------------------------------------------------------------------------------------------------------- evidence
def sheet_times(window: Tuple[float, float], events: Sequence[Mapping[str, Any]], n: int = SHEET_COLS * SHEET_ROWS
                ) -> List[float]:
    """Evenly spaced window times, with each event's start / end swapped in for the nearest slot."""
    a, b = window
    ts = [a + (b - a) * i / (n - 1) for i in range(n)]
    pinned: set = set()
    for ev in events:
        for t in (ev["t_start"], ev["t_end"]):
            t = min(max(t, a), b)
            free = [i for i in range(n) if i not in pinned]
            if not free or any(abs(ts[i] - t) < 1e-3 for i in pinned):
                continue
            k = min(free, key=lambda i: abs(ts[i] - t))
            ts[k] = t
            pinned.add(k)
    return sorted(ts)


def contact_sheet(clip: Path, window: Tuple[float, float], events: Sequence[Mapping[str, Any]], dest: Path) -> Optional[Path]:
    """Dense window sheet (4 x 4 tiles, 1280 px wide); tiles at an event time get a red frame and the event code."""
    import cv2
    import numpy as np
    times = sheet_times(window, events)
    cap = cv2.VideoCapture(str(clip))
    tiles = []
    try:
        if not cap.isOpened():
            return None
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, f = cap.read()
            tile = cv2.resize(f, (320, 180), interpolation=cv2.INTER_AREA) if ok else np.zeros((180, 320, 3), np.uint8)
            hits = [e["code"].replace("TEMPORAL_", "") for e in events
                    if e["t_start"] - 0.05 <= t <= e["t_end"] + 0.05]
            if hits:
                cv2.rectangle(tile, (0, 0), (319, 179), (0, 0, 255), 4)
                cv2.putText(tile, "/".join(sorted(set(hits))), (6, 172), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
            cv2.putText(tile, f"{t:.2f}s", (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
            tiles.append(tile)
    finally:
        cap.release()
    rows = [np.hstack(tiles[i:i + SHEET_COLS]) for i in range(0, len(tiles), SHEET_COLS)]
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dest), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 82])
    return dest


SECOND_OPINION_PROMPT = (
    "You review one kept AI video take. The image is a contact sheet of the USED window, times in seconds on each tile; "
    "red tiles are where a motion check found change that optical flow cannot explain. Look only for object / animal / "
    "body continuity: things that appear, vanish, move by themselves, change shape, breed or colour, or limbs not attached "
    "to a body. Ignore grade, compression and ordinary acting. Reply with one JSON object only: "
    '{"defect": true|false, "times_s": [..], "what": "<one sentence>"}')


def second_opinion(runner: Runner, sheet: Path) -> Optional[Dict[str, Any]]:
    """Ask the injected VLM runner; None when it fails or answers unparseably (an absent opinion never clears a take)."""
    try:
        text = runner(SECOND_OPINION_PROMPT, [Path(sheet)])
        m = _FENCE.search(text or "")
        data = json.loads(m.group(0)) if m else None
    except Exception:  # noqa: BLE001 - an advisory runner must not break the check
        return None
    if not isinstance(data, dict) or not isinstance(data.get("defect"), bool):
        return None
    return {"defect": data["defect"], "times_s": [float(t) for t in data.get("times_s") or []
                                                 if isinstance(t, (int, float))],
            "what": str(data.get("what") or "")[:300]}


def check_take(clip: Path, window: Tuple[float, float], *, sheet_path: Optional[Path] = None,
               runner: Optional[Runner] = None, analysis: Optional[Mapping[str, Any]] = None,
               duration: Optional[float] = None) -> Dict[str, Any]:
    """Analyse (or reuse ``analysis``), judge the used window, write the sheet for WARN / REVIEW, ask the runner if given."""
    if analysis is None:
        analysis = analyse_clip(Path(clip))
    result = judge(analysis, window, duration=duration)
    if result["status"] in (WARN, REVIEW) and sheet_path is not None:
        sheet = contact_sheet(Path(clip), window, result["events"], Path(sheet_path))
        result["sheet"] = str(sheet) if sheet else None
        if runner is not None and sheet is not None:
            opinion = second_opinion(runner, sheet)
            result["second_opinion"] = opinion
            if opinion and opinion["defect"] and result["status"] == WARN:
                result["status"] = REVIEW
                result["escalated_by"] = "second_opinion"
    return result


# -------------------------------------------------------------------------------------------------------- project
REPORT_FILE = "TEMPORAL_REVIEW.json"
SHEET_DIR = "TEMPORAL_REVIEW"


def used_window(report: Optional[Mapping[str, Any]], duration: Optional[float]) -> Tuple[float, float]:
    """The span the master assembler uses: ``metrics.trim_window`` (in / out), else the whole clip."""
    metrics = (report or {}).get("metrics") or {}
    tw = metrics.get("trim_window") or {}
    dur = duration if duration is not None else float(((metrics.get("probe") or {}).get("duration")) or 0.0)
    a = tw.get("trim_in_s")
    b = tw.get("trim_out_s")
    a = float(a) if isinstance(a, (int, float)) and math.isfinite(a) else 0.0
    b = float(b) if isinstance(b, (int, float)) and math.isfinite(b) else dur
    return a, b


def check_project(pdir: Path, clips: Mapping[str, Path], reports: Mapping[str, Mapping[str, Any]], *,
                  shots: Optional[Sequence[str]] = None, runner: Optional[Runner] = None,
                  write: bool = True) -> Dict[str, Any]:
    """Check every kept take's used window; write ``TEMPORAL_REVIEW.json`` + sheets under ``TEMPORAL_REVIEW/``."""
    pdir = Path(pdir)
    out: Dict[str, Any] = {"version": ANALYSIS_VERSION, "flag": FLAG, "shots": {}}
    for sid in sorted(clips):
        if shots and sid not in shots:
            continue
        rep = reports.get(sid) or {}
        dur = ((rep.get("metrics") or {}).get("probe") or {}).get("duration")
        dur = float(dur) if isinstance(dur, (int, float)) and dur > 0 else None
        analysis = None
        if dur is None:    # no QC probe: the decoded clip gives the duration, never a 0-0 window
            analysis = analyse_clip(Path(clips[sid]))
            times = (analysis or {}).get("times") or []
            dur = float(times[-1]) if len(times) >= 3 else None
        window = used_window(rep, dur)
        sheet = pdir / SHEET_DIR / f"{sid}_window.jpg" if write else None
        res = check_take(Path(clips[sid]), window, sheet_path=sheet, runner=runner, duration=dur, analysis=analysis)
        res["clip"] = str(clips[sid])
        out["shots"][sid] = res
    counts: Dict[str, int] = {}
    for res in out["shots"].values():
        counts[res["status"]] = counts.get(res["status"], 0) + 1
    out["counts"] = counts
    if write:
        (pdir / REPORT_FILE).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


REVIEW_CHECK = "temporal_objects"   # take-verdict reviewer evidence item that clears a held window


def reviewed(result: Mapping[str, Any], verdicts: Mapping[str, Optional[Mapping[str, Any]]]) -> List[str]:
    """Held shots a reviewer cleared: the shot's valid take-verdict record (``verdicts[sid]``, already checked against
    THIS clip) has reviewer evidence ``check == "temporal_objects"`` covering every flagged event span (the whole used
    window for an UNKNOWN). A ``fail`` item never clears."""
    out: List[str] = []
    for sid in blocking(result):
        rec = verdicts.get(sid)
        if not isinstance(rec, Mapping):
            continue
        items = [x for x in rec.get("evidence") or [] if isinstance(x, Mapping)
                 and x.get("source") == "reviewer" and x.get("check") == REVIEW_CHECK]
        if any(x.get("result") == "fail" for x in items):
            continue
        spans = []
        for x in items:
            lo, hi = x.get("start_s"), x.get("end_s")
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and not isinstance(lo, bool):
                spans.append((float(lo), float(hi)))
        res = (result.get("shots") or {}).get(sid) or {}
        need = [(float(e["t_start"]), float(e["t_end"])) for e in res.get("events") or []]
        if not need:
            w = res.get("window") or []
            if len(w) != 2 or not float(w[1]) - float(w[0]) > 1e-6:
                continue       # an empty / unknown window can never be cleared by review
            need = [(float(w[0]), float(w[1]))]
        # exact cover, no margin: each flagged span lies inside one reviewer span
        if spans and all(any(lo <= a + 1e-6 and b <= hi + 1e-6 for lo, hi in spans) for a, b in need):
            out.append(sid)
    return out


def blocking(result: Mapping[str, Any]) -> List[str]:
    """Shots whose used window still needs a reviewer before assembly (WARN, REVIEW_REQUIRED, UNKNOWN)."""
    return sorted(sid for sid, r in (result.get("shots") or {}).items() if r.get("status") in (WARN, REVIEW, UNKNOWN))
