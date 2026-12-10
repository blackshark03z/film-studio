"""trim_by_quality_v1: the model picks the longest good window of a take; code measures, validates and schedules.

Owner 2026-11-28 (docs/production/SHIP_STOP_LINE.md, "Shot length objective"): Muse renders 10 s at a fixed cost, so
the lever is how many seconds of each generation the film keeps. Owner design rule (same day): every judgement a model
makes better goes to the model; code only measures, validates and schedules. So:

1. ``hard_facts`` (called by ``FilmQCEngine.evaluate_generated_clip`` when the QC shot carries ``SHOT_KEY``) turns
   measurements the QC already made over the whole take into forbidden spans: hard cuts, freezes, the early transition,
   the unsettled (grid-unstable) parts, take-drift / camera-zoom spans and the pre-drift cap, the face-drift hint, the
   first hand spike onward, plus the whole dialogue line and stray speech words. It never moves the QC window.
   ``write_sheet`` draws a timestamped contact sheet per take (one grid <= 1280 px, one frame per 0.5 s).
2. The model reviewer (the delegated take review) watches the sheet and the take, picks the longest window it judges
   good on acting, hands, props, eyeline, lips and object continuity, and records it in the take verdict
   (``take-verdict record --window-start/--window-end``) with per-second reviewer evidence.
3. ``validate_window`` checks the picked window against the facts: inside the take and inside the measured part, no
   forbidden span in any part it adds to today's window, every dialogue line whole, stray speech kept clear of the
   added edges by the J/L audio lap, per-second evidence, and never shorter than today's window without a recorded
   reason. An invalid window is rejected back to the reviewer (nothing written; the master is held), never adjusted.
4. ``apply_windows`` (assemble, after the take-verdict gate) gives each approved window its screen time;
   ``plan_narration_lane`` lets a voice-over run across shot boundaries; ``run_report`` / ``timeline_report`` measure
   kept seconds per generation, shots >= 7 s and generations per film minute.

Flag: ``story_bible.world_rules.trim_by_quality_v1`` is JSON ``true``. OFF: nothing here runs; the QC shot record gets no
key, results and masters are unchanged.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

FLAG = "trim_by_quality_v1"
VERSION = "trim_by_quality/1"
SHOT_KEY = "trim_by_quality"          # per-shot key the QC run adds (part of the QC cache key)
FACTS_KEY = "trim_facts"              # metrics key the QC run writes when SHOT_KEY is set
VERDICT_KEY = "trim_window"           # take verdict key holding the reviewer's picked window

TOL_S = 0.01                          # float tolerance on recorded timecodes
WORD_MARGIN_S = 0.15                  # a stray speech word / hand spike blocks this much around it
LAP_GUARD_S = 0.60                    # J/L audio lap (jl_speech MAX_LEAD_S / MAX_LAG_S): stray words stay this far out
SHORTER_TOL_S = 0.05                  # shorter than today's window by more than this needs a recorded reason
MIN_PICK_S = 1.0                      # the assembler replaces a window of <= 0.5 s with the whole take
EVIDENCE_STEP_S = 1.0                 # per-second evidence: each reviewer item covers at most this much
EVIDENCE_GAP_S = 0.05
SHEET_STEP_S = 0.5                    # contact sheet: one frame per 0.5 s
SHEET_MAX_W = 1280
SHEET_COLS = 8
NARRATION_GAP_S = 0.25                # silence between two voice-overs on the narration lane
LONG_SHOT_S = 7.0                     # report: a shot that keeps at least this much counts as long


def enabled(bible: Any) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def shot_enabled(shot_spec: Any) -> bool:
    return isinstance(shot_spec, Mapping) and shot_spec.get(SHOT_KEY) == VERSION


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


# ---------------------------------------------------------------- 1. hard facts (QC engine)
def hard_facts(*, duration_s: float, current: Tuple[float, float], has_dialogue: bool,
               hard_cuts: Any, hard_cut_margin_s: float, motion: Any, spatial: Any, dialogue: Any, stray: Any,
               freeze_spans: Any, drift_spans: Any, drift_cap_s: Optional[float], face_hint_s: Optional[float],
               has_hand_action: bool, unmeasured: Sequence[str] = (), line: Optional[Tuple[Any, Any]] = None,
               asr_words: Any = None, extra_forbidden: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """The measured facts of one whole take, as forbidden spans. Pure; every input is a measurement the QC made.

    ``unmeasured``: reasons a required measurement is missing for the whole take; any reason shrinks ``measured`` to
    today's window (the reviewer may still keep or shorten it, never widen it). Dialogue: ``line`` is the line span the
    QC kept (after a repeated copy is cut off; default: the ASR speech span); every ASR word outside it is extra speech.
    ``extra_forbidden``: spans measured elsewhere (face identity outside the span where its verdict holds)."""
    dur = float(duration_s)
    cur_s, cur_e = round(float(current[0]), 3), round(float(current[1]), 3)
    why: List[str] = [str(x) for x in unmeasured if x]
    forbidden: List[Dict[str, Any]] = []

    def forbid(a: Optional[float], b: Optional[float], kind: str) -> None:
        if a is None or b is None:
            return
        a, b = max(0.0, float(a)), min(dur, float(b))
        if b > a:
            forbidden.append({"start_s": round(a, 3), "end_s": round(b, 3), "kind": kind})

    hc = _map(hard_cuts)
    if not hc or not isinstance(hc.get("cuts"), list):
        why.append("hard cuts not measured")
    for c in hc.get("cuts") or []:
        t = _num(_map(c).get("t"))
        if t is not None:
            forbid(t - hard_cut_margin_s, t + hard_cut_margin_s, "hard_cut")
    mo = _map(motion)
    if not mo or mo.get("error"):
        why.append("motion not measured")
    for key in ("is_frozen", "has_black_out", "has_flicker", "has_internal_cut"):
        if mo.get(key) is True:   # whole-take measures with no timecode: nothing outside today's window is cleared
            why.append(f"motion {key}")
    early = _num(mo.get("early_transition_cut_s"))
    forbid(0.0, early, "early_transition")
    if freeze_spans is None:
        why.append("freezes not measured")
    for sp in freeze_spans or []:
        forbid(_num(_map(sp).get("start_s")), _num(_map(sp).get("end_s")), "freeze")
    sp = _map(spatial)
    s_in, s_out = _num(sp.get("settled_in_s")), _num(sp.get("settled_out_s"))
    if not sp or sp.get("error") or s_in is None or s_out is None:
        why.append("grid stability not measured over the take")
    else:
        forbid(0.0, s_in, "unsettled")
        forbid(s_out, dur, "unsettled")
    for d in drift_spans or []:
        d = _map(d)
        forbid(_num(d.get("from_s")), _num(d.get("to_s")), f"take_drift:{d.get('code') or 'drift'}")
    forbid(drift_cap_s, dur, "pre_drift_cap")
    forbid(face_hint_s, dur, "face_drift")
    for x in extra_forbidden:
        x = _map(x)
        forbid(_num(x.get("start_s")), _num(x.get("end_s")), str(x.get("kind") or "measured"))
    spike = _num(mo.get("hand_spike_time_s"))
    if has_hand_action and spike is not None:   # only the first spike is recorded: nothing after it is cleared
        forbid(spike - WORD_MARGIN_S, dur, "hand_spike")
    lines: List[Dict[str, float]] = []
    words: List[Dict[str, Any]] = []
    if has_dialogue:
        dq = _map(dialogue)
        a, b = (_num(line[0]), _num(line[1])) if line is not None else (_num(dq.get("speech_start_s")),
                                                                         _num(dq.get("speech_end_s")))
        if a is None or b is None or b < a:
            why.append("dialogue line not measured")
        else:
            lines.append({"start_s": round(a, 3), "end_s": round(b, 3)})
            timed = dq.get("words") if asr_words is None else asr_words
            if not isinstance(timed, list):
                why.append("dialogue words not timed")
            for w in timed if isinstance(timed, list) else []:
                w0, w1 = _num(_map(w).get("start")), _num(_map(w).get("end"))
                if w0 is not None and w1 is not None and (w0 >= b - TOL_S or w1 <= a + TOL_S):
                    words.append({"start_s": round(w0, 3), "end_s": round(w1, 3), "kind": "extra_speech"})
    else:
        st = _map(stray)
        if st.get("checked") is not True or st.get("error"):
            why.append("stray speech not checked")
        for w in st.get("words") or []:
            a, b = _num(_map(w).get("start")), _num(_map(w).get("end"))
            if a is not None and b is not None:
                words.append({"start_s": round(a, 3), "end_s": round(b, 3), "kind": "stray_speech"})
    measured = (cur_s, cur_e) if why else (0.0, round(dur, 3))
    return {"version": VERSION, "duration_s": round(dur, 3), "current": {"start_s": cur_s, "end_s": cur_e},
            "measured": {"start_s": measured[0], "end_s": measured[1]}, "unmeasured": why,
            "forbidden": sorted(forbidden, key=lambda x: (x["start_s"], x["end_s"])), "lines": lines,
            "speech_words": words}


def parse_freezedetect(stderr: str, duration_s: float) -> List[Dict[str, float]]:
    """Freeze spans from ffmpeg ``freezedetect`` log lines (an open freeze runs to the end of the take)."""
    out: List[Dict[str, float]] = []
    start: Optional[float] = None
    for line in str(stderr or "").splitlines():
        for key in ("freeze_start:", "freeze_end:"):
            if key in line:
                try:
                    t = float(line.split(key, 1)[1].split()[0])
                except (IndexError, ValueError):
                    continue
                if key == "freeze_start:":
                    start = t
                elif start is not None:
                    out.append({"start_s": round(start, 3), "end_s": round(t, 3)})
                    start = None
    if start is not None:
        out.append({"start_s": round(start, 3), "end_s": round(float(duration_s), 3)})
    return out


# ---------------------------------------------------------------- 3. validator (take verdict + assemble)
def _overlap(a0: float, a1: float, b0: float, b1: float) -> bool:
    return min(a1, b1) - max(a0, b0) > TOL_S


def facts_of_record(record: Any) -> Optional[Mapping[str, Any]]:
    facts = _map(_map(_map(record).get("metrics")).get(FACTS_KEY))
    return facts if facts.get("version") == VERSION else None


def evidence_problem(start: float, end: float, evidence: Iterable[Any]) -> str:
    """Per-second reviewer evidence: reviewer items, each at most ``EVIDENCE_STEP_S`` long, cover the whole window."""
    items = sorted(((float(x["start_s"]), float(x["end_s"])) for x in evidence
                    if isinstance(x, Mapping) and x.get("source") == "reviewer"
                    and _num(x.get("start_s")) is not None and _num(x.get("end_s")) is not None
                    and x["end_s"] - x["start_s"] <= EVIDENCE_STEP_S + TOL_S), key=lambda p: p)
    reach = start
    for a, b in items:
        if b <= reach:
            continue
        if a > reach + EVIDENCE_GAP_S:
            break
        reach = b
    if reach < end - EVIDENCE_GAP_S:
        return (f"the picked window needs per-second reviewer evidence (items of <= {EVIDENCE_STEP_S:.0f} s, START-END|"
                f"check|what you saw|result) covering {start:.2f}-{end:.2f}s; covered up to {reach:.2f}s")
    return ""


def validate_window(facts: Optional[Mapping[str, Any]], start: Any, end: Any, *, reason: str = "",
                    evidence: Iterable[Any] = (), shot: Optional[Mapping[str, Any]] = None) -> List[str]:
    """Why the reviewer's window cannot be used (empty list = valid). Nothing is adjusted."""
    if not facts or facts.get("version") != VERSION:
        return ["the QC record has no trim facts: run qc-audit with trim_by_quality_v1 on, then review again"]
    a, b = _num(start), _num(end)
    if a is None or b is None or not 0 <= a < b:
        return ["the window needs 0 <= start_s < end_s (seconds)"]
    if b - a < MIN_PICK_S:
        return [f"the window must be at least {MIN_PICK_S:.1f} s long"]
    dur = float(facts["duration_s"])
    cur = _map(facts.get("current"))
    cur_s, cur_e = float(cur["start_s"]), float(cur["end_s"])
    meas = _map(facts.get("measured"))
    problems: List[str] = []
    if shot is not None and isinstance(shot.get("resolved_camera_craft"), Mapping):
        from . import cinema_grammar_v3 as _cg3_tq

        problems.extend(_cg3_tq.validate_specialty_window(shot, a, b))
    if b > dur + TOL_S:
        problems.append(f"the window ends at {b:.2f}s, after the take ({dur:.2f}s)")
    added = [(a, min(b, cur_s))] if a < cur_s - TOL_S else []
    if b > cur_e + TOL_S:
        added.append((max(a, cur_e), b))
    for x0, x1 in added:
        if x0 < float(meas["start_s"]) - TOL_S or x1 > float(meas["end_s"]) + TOL_S:
            problems.append(f"{x0:.2f}-{x1:.2f}s is not measured "
                            f"({'; '.join(facts.get('unmeasured') or []) or 'outside the measured span'})")
        for f in facts.get("forbidden") or []:
            if _overlap(x0, x1, float(f["start_s"]), float(f["end_s"])):
                problems.append(f"{x0:.2f}-{x1:.2f}s crosses {f['kind']} {f['start_s']:.2f}-{f['end_s']:.2f}s")
        for w in facts.get("speech_words") or []:
            w0, w1 = float(w["start_s"]), float(w["end_s"])
            if _overlap(x0 - LAP_GUARD_S, x1 + LAP_GUARD_S, w0, w1):
                problems.append(f"{w['kind']} word {w0:.2f}-{w1:.2f}s is inside, or within the {LAP_GUARD_S:.2f}s "
                                f"audio lap of, the added {x0:.2f}-{x1:.2f}s")
    for ln in facts.get("lines") or []:
        if a > float(ln["start_s"]) + TOL_S or b < float(ln["end_s"]) - TOL_S:
            problems.append(f"the dialogue line {ln['start_s']:.2f}-{ln['end_s']:.2f}s must be whole inside the window")
    if (b - a) < (cur_e - cur_s) - SHORTER_TOL_S and not str(reason or "").strip():
        problems.append(f"the window ({b - a:.2f}s) is shorter than today's ({cur_e - cur_s:.2f}s): record a reason")
    ev = evidence_problem(a, b, evidence)
    if ev:
        problems.append(ev)
    return problems


def window_record(facts: Mapping[str, Any], start: float, end: float, reason: str = "") -> Dict[str, Any]:
    cur = _map(facts.get("current"))
    rec: Dict[str, Any] = {"version": VERSION, "start_s": round(float(start), 3), "end_s": round(float(end), 3),
                           "base": {"start_s": cur.get("start_s"), "end_s": cur.get("end_s")}}
    if str(reason or "").strip():
        rec["reason"] = str(reason).strip()
    return rec


def apply_windows(reports: Optional[Mapping[str, Any]], statuses: Mapping[str, Mapping[str, Any]],
                  verdicts: Mapping[str, Any], ok_statuses: Sequence[str],
                  cap_reports: Optional[Mapping[str, Any]] = None,
                  shots_by_id: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """``(reports, held)``: every take whose valid verdict carries a picked window gets that window as its trim window.
    The window is validated again against the QC record of now; ``held`` maps a shot to why its window is rejected
    (the caller holds the master; nothing is adjusted). The input is not changed. ``cap_reports``: the records whose
    ``drift_cap_s`` binds the window (default ``reports``); the caller passes the records before any step that caps a
    clean take at today's window end, so only a measured drift cap limits the pick."""
    out: Dict[str, Any] = dict(reports or {})
    held: Dict[str, str] = {}
    for sid, row in statuses.items():
        if row.get("status") not in ok_statuses:
            continue
        verdict = _map(verdicts.get(sid))
        win = verdict.get(VERDICT_KEY)
        if win is None:
            continue
        win = _map(win)
        if win.get("version") != VERSION:
            held[sid] = "the picked window has an unsupported version"
            continue
        rec = _map(out.get(sid))
        a, b = _num(win.get("start_s")), _num(win.get("end_s"))
        problems = validate_window(facts_of_record(rec), a, b, reason=str(win.get("reason") or ""),
                                   evidence=verdict.get("evidence") or [],
                                   shot=(shots_by_id.get(sid) if shots_by_id else None))
        tw = dict(_map(_map(rec.get("metrics")).get("trim_window")))
        cap_src = rec if cap_reports is None else _map(cap_reports.get(sid))
        cap = _num(_map(_map(cap_src.get("metrics")).get("trim_window")).get("drift_cap_s"))
        if not problems and cap is not None and b > cap + TOL_S:
            problems.append(f"the window ends at {b:.2f}s, after the drift cap {cap:.2f}s")
        kept = row.get("kept_span")
        if not problems and row.get("status") == "FLAGGED_KEPT" and isinstance(kept, list) and len(kept) == 2 \
                and (a < float(kept[0]) - TOL_S or b > float(kept[1]) + TOL_S):
            problems.append(f"the window {a:.2f}-{b:.2f}s leaves the FLAGGED kept span {kept[0]:.2f}-{kept[1]:.2f}s")
        if problems:
            held[sid] = "; ".join(problems)
            continue
        if cap_reports is not None:   # the cap the window was validated against (a review-span cap is not a defect)
            tw.pop("drift_cap_s", None)
            if cap is not None:
                tw["drift_cap_s"] = cap
        tw.update({"trim_in_s": round(float(a), 2), "trim_out_s": round(float(b), 2),
                   "trimmed_duration_s": round(max(0.1, float(b) - float(a)), 2), "picked_by": "take_verdict"})
        out[sid] = {**rec, "metrics": {**_map(rec.get("metrics")), "trim_window": tw}}
    return out, held


# ---------------------------------------------------------------- 1b. contact sheet (review input)
def write_sheet(clip: Path, out_path: Path, facts: Mapping[str, Any], *, step_s: float = SHEET_STEP_S,
                max_w: int = SHEET_MAX_W, cols: int = SHEET_COLS, ffmpeg: str = "ffmpeg") -> Dict[str, Any]:
    """One timestamped grid image of the take (one frame per ``step_s``), <= ``max_w`` px wide. Each tile is labelled
    with its time; a red bar marks a frame inside a forbidden span, a green bar a frame inside today's window."""
    from PIL import Image, ImageDraw

    dur = float(facts.get("duration_s") or 0.0)
    tile_w = max_w // cols
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep temporary decoded frames on the output drive (`out_path.parent`) instead of `C:\Users\...\Temp`
    with tempfile.TemporaryDirectory(dir=str(out_path.parent), prefix=".tq_sheet_") as tmp:
        pattern = str(Path(tmp) / "f_%04d.jpg")
        subprocess.run([ffmpeg, "-v", "error", "-y", "-threads", "2", "-i", str(clip), "-an", "-vf",
                        f"fps={1.0 / step_s:g},scale={tile_w}:-2", "-q:v", "3", pattern],
                       check=True, capture_output=True, timeout=180)
        frames = sorted(Path(tmp).glob("f_*.jpg"))
        if not frames:
            raise ValueError(f"no frames decoded from {clip}")
        with Image.open(frames[0]) as first:   # closed before the temp dir is removed (Windows file lock)
            tile_h = first.height
        bar = 14
        rows = (len(frames) + cols - 1) // cols
        sheet = Image.new("RGB", (tile_w * cols, rows * (tile_h + bar)), (0, 0, 0))
        draw = ImageDraw.Draw(sheet)
        cur = _map(facts.get("current"))
        times: List[float] = []
        for i, fp in enumerate(frames):
            t = round(i * step_s, 2)   # the fps filter emits one frame per step, at k * step_s
            times.append(t)
            x, y = (i % cols) * tile_w, (i // cols) * (tile_h + bar)
            with Image.open(fp) as im:
                sheet.paste(im.convert("RGB"), (x, y + bar))
            bad = any(float(f["start_s"]) <= t <= float(f["end_s"]) for f in facts.get("forbidden") or [])
            kept = _num(cur.get("start_s")) is not None and float(cur["start_s"]) <= t <= float(cur["end_s"])
            colour = (200, 30, 30) if bad else ((30, 160, 60) if kept else (60, 60, 60))
            draw.rectangle([x, y, x + tile_w - 1, y + bar - 1], fill=colour)
            draw.text((x + 3, y + 1), f"{t:.1f}s", fill=(255, 255, 255))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out_path, quality=85)
    return {"sheet": str(out_path), "frames": len(times), "step_s": step_s, "duration_s": dur,
            "width": sheet.width, "height": sheet.height}


# ---------------------------------------------------------------- narration lane (assembly)
def plan_narration_lane(items: Sequence[Mapping[str, Any]], *, film_end_s: Optional[float] = None,
                        gap_s: float = NARRATION_GAP_S) -> Dict[str, Any]:
    """Place voice-overs on one lane, in shot order.

    ``items``: ``{"shot_id", "shot_start_s", "vo_dur_s"}``. Each VO starts at its shot's start, or ``gap_s`` after the
    previous VO ends when that is later, and may run past its shot. Returns ``{"placements": [{shot_id, start_s, end_s,
    lag_s}], "overrun_s"}``; ``overrun_s`` > 0 when the last VO would end after ``film_end_s``."""
    out: List[Dict[str, Any]] = []
    prev_end: Optional[float] = None
    for it in items:
        dur = max(0.0, float(it["vo_dur_s"]))
        start = float(it["shot_start_s"])
        if prev_end is not None:
            start = max(start, prev_end + gap_s)
        end = start + dur
        out.append({"shot_id": it["shot_id"], "start_s": round(start, 3), "end_s": round(end, 3),
                    "lag_s": round(start - float(it["shot_start_s"]), 3)})
        prev_end = end
    overrun = 0.0
    if film_end_s is not None and out:
        overrun = max(0.0, out[-1]["end_s"] - float(film_end_s))
    return {"placements": out, "overrun_s": round(overrun, 3)}


# ---------------------------------------------------------------- report
def _window_s(rec: Mapping[str, Any]) -> Optional[float]:
    tw = ((rec.get("metrics") or {}).get("trim_window") or {}) if isinstance(rec, Mapping) else {}
    a, b = _num(tw.get("trim_in_s")), _num(tw.get("trim_out_s"))
    if a is None or b is None or b <= a:
        return None
    return b - a


def timeline_report(shot_timeline: Sequence[Mapping[str, Any]],
                    qc_reports: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Kept seconds of one assembled cut: one row per shot on the timeline (each row is one generation used).

    Generations per film minute counts every evaluated candidate of the cut's shots when ``qc_reports`` carries them,
    else one per shot."""
    durs = [float(r["duration_s"]) for r in shot_timeline if _num(r.get("duration_s")) is not None]
    gens = 0
    for r in shot_timeline:
        cands = ((qc_reports or {}).get(r.get("shot_id")) or {}).get("candidates")
        gens += len(cands) if isinstance(cands, list) and cands else 1
    film_min = sum(durs) / 60.0
    return {
        "shots": len(durs),
        "film_s": round(sum(durs), 2),
        "mean_kept_s_per_shot": round(sum(durs) / len(durs), 2) if durs else None,
        "shots_ge_7s": sum(1 for d in durs if d >= LONG_SHOT_S - 1e-6),
        "generations": gens,
        "mean_kept_s_per_generation": round(sum(durs) / gens, 2) if gens else None,
        "generations_per_film_min": round(gens / film_min, 2) if film_min > 0 else None,
    }


def run_report(audit: Mapping[str, Any], manifest: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Kept seconds per generation for one QC audit (``qc_audit_report.json``).

    A generation is one evaluated candidate take of a manifest shot (kept or not); the film minutes are the kept
    windows of the PASS shots. ``by_framing`` splits the kept shots by the manifest framing."""
    per = audit.get("per_shot_qc") or {}
    shots = {str(s.get("shot_id")): s for s in ((manifest or {}).get("shots") or []) if isinstance(s, Mapping)}
    kept: List[float] = []
    generations = 0
    by_framing: Dict[str, List[float]] = {}
    for sid, rec in per.items():
        if not isinstance(rec, Mapping):
            continue
        if shots and sid not in shots:
            continue
        cands = rec.get("candidates")
        generations += len(cands) if isinstance(cands, list) and cands else 1
        if rec.get("verdict") != "PASS":
            continue
        w = _window_s(rec)
        if w is None:
            continue
        kept.append(w)
        framing = str((shots.get(sid) or {}).get("framing") or "unknown")
        by_framing.setdefault(framing, []).append(w)
    film_min = sum(kept) / 60.0
    return {
        "version": VERSION,
        "kept_shots": len(kept),
        "generations": generations,
        "film_s": round(sum(kept), 2),
        "mean_kept_s_per_kept_generation": round(sum(kept) / len(kept), 2) if kept else None,
        "mean_kept_s_per_generation": round(sum(kept) / generations, 2) if generations else None,
        "shots_ge_7s": sum(1 for w in kept if w >= LONG_SHOT_S - 1e-6),
        "generations_per_film_min": round(generations / film_min, 2) if film_min > 0 else None,
        "by_framing": {k: {"n": len(v), "mean_kept_s": round(sum(v) / len(v), 2),
                           "ge_7s": sum(1 for w in v if w >= LONG_SHOT_S - 1e-6)}
                       for k, v in sorted(by_framing.items())},
    }
