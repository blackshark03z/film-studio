"""trim_by_quality_v1: keep the longest window of a take that every gate passes, and let narration span shots.

Owner 2026-11-28 (docs/production/SHIP_STOP_LINE.md, "Shot length objective"): Muse renders 10 s at a fixed cost, so
the lever is how many seconds of each generation the film keeps. Without this flag a silent shot keeps its planned
trim target (3.5 s short use / 8 s long) even when the take is clean for longer, and a HYBRID_VO shot is stretched to
its own voice-over (one shot per cue).

Flag: ``story_bible.world_rules.trim_by_quality_v1`` is JSON ``true``. OFF: nothing here runs; the QC shot record gets no
key, results and masters are unchanged. ON:

1. ``quality_window`` (called by ``FilmQCEngine.evaluate_generated_clip`` after every window-moving gate) widens the
   kept window to the longest span inside the measured clean bounds and between blocked points (hard cuts, stray speech
   words, hand spikes). The engine re-judges the face and take-drift gates on the wider window and falls back to the
   baseline window on any change. A dialogue window always holds the baseline window (the whole line) and is capped
   against dead air around the line.
2. ``plan_narration_lane`` places each HYBRID_VO voice-over on its own lane: it starts with its shot, or right after the
   previous voice-over, and may run across shot boundaries.
3. ``run_report`` measures kept seconds per generation, shots >= 7 s and generations per film minute.

Pure functions only (no I/O); the engine, ``cli`` and the assembler call them.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

FLAG = "trim_by_quality_v1"
VERSION = "trim_by_quality/1"
SHOT_KEY = "trim_by_quality"          # per-shot key the QC run adds (part of the QC cache key)

MIN_GAIN_S = 0.05                     # a wider window must gain more than this to replace the baseline
DIALOGUE_MAX_LEAD_S = 1.0             # dead-air cap: picture kept before the first spoken word
DIALOGUE_MAX_HOLD_S = 2.0             # dead-air cap after the last word (= cut_review REACTION_TAIL_S)
WORD_MARGIN_S = 0.15                  # a stray speech word / hand spike blocks this much around it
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


def blocked_spans(points: Iterable[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Sorted, merged ``(lo, hi)`` spans no window may overlap."""
    spans = sorted((float(a), float(b)) for a, b in points if b >= a)
    out: List[Tuple[float, float]] = []
    for a, b in spans:
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def quality_window(*, base: Tuple[float, float], lower: float, upper: float,
                   blocked: Sequence[Tuple[float, float]], has_dialogue: bool, min_keep_s: float,
                   speech: Optional[Tuple[float, float]] = None) -> Dict[str, Any]:
    """Longest window that passes, or the baseline.

    ``base``: the window the gates chose today. ``lower`` / ``upper``: the measured clean bounds (head trims, settled
    span, drift / face / repeat / defensive caps, clip end). ``blocked``: spans no window may overlap. Dialogue: the
    result always holds ``base`` and grows each side to the nearest bound, blocked span or dead-air cap around
    ``speech``. No dialogue: the longest blocked-free segment of ``[lower, upper]``. Returns ``{"action": "extended" |
    "kept", "trim_in", "trim_out", "reason"}``; ``kept`` returns ``base`` unchanged."""
    b_in, b_out = float(base[0]), float(base[1])
    base_len = b_out - b_in
    lo_b, hi_b = float(lower), float(upper)
    spans = blocked_spans(blocked)
    kept = {"action": "kept", "trim_in": b_in, "trim_out": b_out}
    if hi_b - lo_b <= base_len + MIN_GAIN_S:
        return {**kept, "reason": "clean bounds no longer than the baseline"}
    if has_dialogue:
        if speech is None:
            return {**kept, "reason": "no speech span"}
        if any(a < b_out and b > b_in for a, b in spans):
            return {**kept, "reason": "a blocked span lies inside the baseline window"}
        new_in = max(lo_b, float(speech[0]) - DIALOGUE_MAX_LEAD_S)
        new_out = min(hi_b, float(speech[1]) + DIALOGUE_MAX_HOLD_S)
        for a, b in spans:
            if b <= b_in:
                new_in = max(new_in, b)
            elif a >= b_out:
                new_out = min(new_out, a)
        new_in, new_out = min(new_in, b_in), max(new_out, b_out)
    else:
        edges = [lo_b]
        bounds: List[Tuple[float, float]] = []
        for a, b in spans:
            if b <= lo_b or a >= hi_b:
                continue
            bounds.append((edges[-1], max(edges[-1], a)))
            edges.append(min(hi_b, b))
        bounds.append((edges[-1], hi_b))
        new_in, new_out = max(bounds, key=lambda seg: (seg[1] - seg[0], -seg[0]))
        if new_out - new_in < float(min_keep_s) - 1e-6:
            return {**kept, "reason": "no blocked-free segment holds the minimum"}
    new_in, new_out = round(new_in, 2), round(new_out, 2)
    if new_out - new_in <= base_len + MIN_GAIN_S:
        return {**kept, "reason": "no longer passing window"}
    return {"action": "extended", "trim_in": new_in, "trim_out": new_out, "reason": "longest passing window"}


FaceJudge = Callable[[float, float], Tuple[bool, Optional[float], Any]]
DriftJudge = Callable[[float, float], Tuple[bool, Any]]


def extend_window(*, base: Tuple[float, float], duration: float, has_dialogue: bool, min_keep_s: float,
                  lower: float, caps: Sequence[Optional[float]], blocked: Sequence[Tuple[float, float]],
                  speech: Optional[Tuple[float, float]] = None, judge_face: Optional[FaceJudge] = None,
                  judge_drift: Optional[DriftJudge] = None, max_rounds: int = 3) -> Dict[str, Any]:
    """``quality_window`` plus the re-judge loop the engine runs.

    ``judge_face(in, out) -> (same_status, drift_hint_s, judged)``: a hint inside the candidate caps the upper bound
    and the window is chosen again (``max_rounds``). ``judge_drift(in, out) -> (ok, judged)``. Any refusal keeps the
    baseline. Returns the ``metrics["trim_by_quality"]`` record plus ``face`` / ``drift`` (the accepted judgements, not
    recorded by the caller as such)."""
    b_in, b_out = round(float(base[0]), 2), round(float(base[1]), 2)
    upper = min([float(duration)] + [float(c) for c in caps if c is not None])
    rec: Dict[str, Any] = {"version": VERSION, "action": "kept", "base_trim_in_s": b_in, "base_trim_out_s": b_out,
                           "trim_in_s": b_in, "trim_out_s": b_out,
                           "limits": {"lower_s": round(float(lower), 2), "upper_s": round(upper, 2),
                                      "blocked": [[round(a, 2), round(b, 2)] for a, b in blocked_spans(blocked)]}}
    for _ in range(max(1, int(max_rounds))):
        cand = quality_window(base=(b_in, b_out), lower=lower, upper=upper, blocked=blocked,
                              has_dialogue=has_dialogue, min_keep_s=min_keep_s, speech=speech)
        if cand["action"] != "extended":
            return {**rec, "reason": cand["reason"], "face": None, "drift": None}
        c_in, c_out = cand["trim_in"], cand["trim_out"]
        face = None
        if judge_face is not None:
            same, hint, face = judge_face(c_in, c_out)
            if not same:
                return {**rec, "reason": "face verdict changes on the longer window", "face": None, "drift": None}
            if hint is not None and float(hint) < c_out - 1e-6:
                upper = min(upper, float(hint))
                rec["limits"]["upper_s"] = round(upper, 2)
                continue
        drift = None
        if judge_drift is not None:
            ok, drift = judge_drift(c_in, c_out)
            if not ok:
                return {**rec, "reason": "take drift judge refuses the longer window", "face": None, "drift": None}
        return {**rec, "action": "extended", "trim_in_s": c_in, "trim_out_s": c_out, "reason": cand["reason"],
                "face": face, "drift": drift}
    return {**rec, "reason": "face drift hints kept moving the upper bound", "face": None, "drift": None}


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
