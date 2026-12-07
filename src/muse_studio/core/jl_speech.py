"""jl_speech_v1: J/L-cut lap lengths from real speech timestamps (default OFF).

Flag-off, the dialogue stem laps a shot's own pre-trim / post-trim audio by a fixed 0.26 s. With
``world_rules.jl_speech_v1: true`` the lap follows the Faster-Whisper word times Muse QC already stored
(`metrics.dialogue_qc.words`, seconds on the raw clip):

* J lead: when the shot's own speech starts before the cut, the lap covers that onset (plus a small pad);
* L lag: when the shot's own speech runs past the cut, the lap covers the tail (plus a small pad);
* both are bounded by ``MAX_LEAD_S`` / ``MAX_LAG_S`` and by the neighbouring shot's own speech: a lead never
  runs into the previous shot's last word, a lag never runs into the next shot's first word;
* no speech crossing the cut -> the legacy 0.26 s room lap, still bounded by the neighbour.

Pure functions, no ffmpeg: every number is testable from synthetic word timings.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

FLAG = "jl_speech_v1"
LEGACY_LAP_S = 0.26     # the fixed cap flag-off keeps
MAX_LEAD_S = 0.60       # longest J lead (voice ahead of its picture)
MAX_LAG_S = 0.60        # longest L lag (voice after its picture)
SPEECH_PAD_S = 0.06     # room around a speech onset / tail inside the lap
NEIGHBOUR_GUARD_S = 0.05  # clear air kept between a lap and the neighbour's own speech
MIN_LAP_S = 0.02        # a bound this small means "no lap"
MAX_SILENT_BRIDGE_LAG_S = 1.25   # L-cut audio bridge over intra-scene silent reaction / prop cutaway (editorial_continuity_v5)
EDITORIAL_OFFLIP_LEAD_S = 0.38   # J-cut pre-lap onto off-lip / OTS listener shots (editorial_continuity_v5)
CROSS_SCENE_TAIL_MAX_S = 0.08    # Tight anti-click L-cut cap across hard location/scene cuts (prevents old room-tone bleed)


def _crosses_scene_boundary(sh_a: Mapping[str, Any], sh_b: Mapping[str, Any]) -> bool:
    """True when two adjacent shots belong to explicitly different locations, scenes, chapters, or flashback timelines."""
    if not sh_a or not sh_b:
        return False
    if ("is_flashback" in sh_a or "is_flashback" in sh_b) and bool(sh_a.get("is_flashback")) != bool(sh_b.get("is_flashback")):
        return True
    for k in ("location", "scene_id", "chapter_id"):
        va = str(sh_a.get(k) or "").strip()
        vb = str(sh_b.get(k) or "").strip()
        if va and vb and va != vb:
            return True
    return False


def _is_offlip_coverage(shot: Mapping[str, Any]) -> bool:
    """True when a shot carries off-lip dialogue coverage (offscreen/back/distant, OTS listener reaction, or cutaway)."""
    if not shot:
        return False
    lip_vis = str(shot.get("lip_visibility") or "").strip().lower()
    if lip_vis in ("offscreen_speaker", "back_of_speaker", "distant_wide"):
        return True
    spk_id = str(shot.get("speaker_id") or "").strip()
    if not spk_id:
        return False
    ots_cid = str(shot.get("ots_shoulder_cid") or "").strip()
    if ots_cid and ots_cid == spk_id:
        return True
    listener_cid = str(shot.get("on_camera_listener") or "").strip()
    if listener_cid and listener_cid != spk_id:
        return True
    blk = shot.get("blocking")
    in_f = blk.get("in_frame") if isinstance(blk, Mapping) else None
    if isinstance(in_f, list) and in_f and spk_id not in in_f:
        return True
    return False


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules")
    return isinstance(rules, dict) and rules.get(FLAG) is True   # only JSON true


def _spans(words: Optional[Iterable[Mapping[str, Any]]]) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for w in words or []:
        try:
            a, b = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if b > a >= 0.0:
            out.append((a, b))
    return sorted(out)


def window_speech_edges(
    words: Optional[Iterable[Mapping[str, Any]]], trim_in: float, window_s: float
) -> Optional[Tuple[float, float]]:
    """(first word start, last word end) of the speech inside the kept window, seconds from the window start."""
    lo, hi = float(trim_in), float(trim_in) + float(window_s)
    inside = [(max(a, lo), min(b, hi)) for a, b in _spans(words) if b > lo and a < hi]
    if not inside:
        return None
    return round(min(a for a, _b in inside) - lo, 3), round(max(b for _a, b in inside) - lo, 3)


def lead_s(
    words: Optional[Iterable[Mapping[str, Any]]],
    trim_in: float,
    *,
    prev_tail_free_s: Optional[float] = None,
    max_lead_s: float = MAX_LEAD_S,
) -> float:
    """Seconds of this shot's pre-trim audio to lay under the previous shot (J cut)."""
    avail = max(0.0, float(trim_in))
    before = [a for a, b in _spans(words) if a < trim_in < b]
    want = (float(trim_in) - before[0] + SPEECH_PAD_S) if before else LEGACY_LAP_S
    lap = min(want, float(max_lead_s), avail)
    if prev_tail_free_s is not None:
        lap = min(lap, float(prev_tail_free_s) - NEIGHBOUR_GUARD_S)
    return round(lap, 3) if lap >= MIN_LAP_S else 0.0


def lag_s(
    words: Optional[Iterable[Mapping[str, Any]]],
    trim_end: float,
    raw_dur: float,
    *,
    next_head_free_s: Optional[float] = None,
    max_lag_s: float = MAX_LAG_S,
) -> float:
    """Seconds of this shot's post-trim audio to carry over the next shot (L cut)."""
    avail = max(0.0, float(raw_dur) - float(trim_end))
    after = [b for a, b in _spans(words) if a < trim_end < b]
    want = (max(after) - float(trim_end) + SPEECH_PAD_S) if after else LEGACY_LAP_S
    lap = min(want, float(max_lag_s), avail)
    if next_head_free_s is not None:
        lap = min(lap, float(next_head_free_s) - NEIGHBOUR_GUARD_S)
    return round(lap, 3) if lap >= MIN_LAP_S else 0.0


def prev_tail_free_s(
    prev_words: Optional[Iterable[Mapping[str, Any]]], prev_trim_in: float, prev_window_s: float
) -> Optional[float]:
    """Speech-free seconds at the end of the previous shot, bounded by its kept window."""
    edges = window_speech_edges(prev_words, prev_trim_in, prev_window_s)
    return float(prev_window_s) if edges is None else max(0.0, float(prev_window_s) - edges[1])


def next_head_free_s(
    next_words: Optional[Iterable[Mapping[str, Any]]], next_trim_in: float, next_window_s: float
) -> Optional[float]:
    """Speech-free seconds at the start of the next shot, bounded by its kept window."""
    edges = window_speech_edges(next_words, next_trim_in, next_window_s)
    return float(next_window_s) if edges is None else edges[0]


def placed_vo_words(trim_in: float, offset_s: float, duration_s: float) -> List[Dict[str, float]]:
    """VO placement on the kept window -> speech on the raw-clip clock used by the lap guards.

    Without VO word timings the whole file is conservatively speech, including its internal pauses.
    """
    start = float(trim_in) + float(offset_s)
    return [{"start": start, "end": start + float(duration_s)}] if duration_s > 0 else []


def laps_for_boundaries(
    jobs: List[Dict[str, Any]], *, max_lap_s: Optional[float] = None, editorial_v5: bool = False,
) -> List[Dict[str, float]]:
    """Per job {"pre_lap_max_s", "post_lap_max_s"} from each job's ``words`` / ``trim_in`` / ``clip_dur`` /
    ``raw_dur``; a job without raw audio words still gets the bounded legacy lap."""
    out: List[Dict[str, float]] = []
    for i, j in enumerate(jobs):
        trim_in, win = float(j["trim_in"]), float(j["clip_dur"])
        prev = jobs[i - 1] if i > 0 else None
        nxt = jobs[i + 1] if i + 1 < len(jobs) else None
        ptf = prev_tail_free_s(prev["words"], float(prev["trim_in"]), float(prev["clip_dur"])) if prev else None
        nhf = next_head_free_s(nxt["words"], float(nxt["trim_in"]), float(nxt["clip_dur"])) if nxt else None

        eff_max_lead = MAX_LEAD_S if max_lap_s is None else max_lap_s
        eff_max_lag = MAX_LAG_S if max_lap_s is None else max_lap_s
        sh_cur = j.get("shot") if isinstance(j.get("shot"), Mapping) else {}
        sh_nxt = nxt.get("shot") if (nxt and isinstance(nxt.get("shot"), Mapping)) else {}
        crosses_next = _crosses_scene_boundary(sh_cur, sh_nxt)
        is_offlip = _is_offlip_coverage(sh_cur)
        if editorial_v5 and max_lap_s is None:
            if is_offlip:
                eff_max_lead = max(eff_max_lead, EDITORIAL_OFFLIP_LEAD_S)
            nxt_silent = bool(
                nxt is not None
                and not crosses_next
                and not (nxt.get("words") or [])
                and not str(sh_nxt.get("dialogue") or "").strip()
            )
            if nxt_silent and nhf is not None and nhf >= 0.80:
                eff_max_lag = MAX_SILENT_BRIDGE_LAG_S

        pre_val = lead_s(j["words"], trim_in, prev_tail_free_s=ptf, max_lead_s=eff_max_lead)
        if editorial_v5 and max_lap_s is None and pre_val <= LEGACY_LAP_S:
            if is_offlip and trim_in >= EDITORIAL_OFFLIP_LEAD_S:
                cand_pre = min(EDITORIAL_OFFLIP_LEAD_S, trim_in)
                if ptf is not None:
                    cand_pre = min(cand_pre, float(ptf) - NEIGHBOUR_GUARD_S)
                if cand_pre >= MIN_LAP_S:
                    pre_val = round(cand_pre, 3)

        post_val = lag_s(j["words"], trim_in + win, float(j["raw_dur"]), next_head_free_s=nhf, max_lag_s=eff_max_lag)
        if editorial_v5 and max_lap_s is None:
            has_crossing_word = any(a < (trim_in + win) < b for a, b in _spans(j["words"]))
            if crosses_next and not has_crossing_word:
                post_val = min(post_val, CROSS_SCENE_TAIL_MAX_S)
            elif eff_max_lag > MAX_LAG_S and post_val <= LEGACY_LAP_S:
                avail_tail = max(0.0, float(j["raw_dur"]) - (trim_in + win))
                cand_post = min(0.85, eff_max_lag, avail_tail)
                if nhf is not None:
                    cand_post = min(cand_post, float(nhf) - NEIGHBOUR_GUARD_S)
                if cand_post > post_val and cand_post >= MIN_LAP_S:
                    post_val = round(cand_post, 3)

        rhythm = str(sh_cur.get("audio_rhythm_hint") or "").strip().lower()
        has_head_crossing = any(a < trim_in < b for a, b in _spans(j["words"]))
        has_tail_crossing = any(a < (trim_in + win) < b for a, b in _spans(j["words"]))
        if max_lap_s is None and bool(sh_nxt.get("silence_before_snap")) and not has_tail_crossing:
            post_val = 0.0
        elif max_lap_s is None and rhythm == "staccato_impact":
            if not has_head_crossing:
                pre_val = min(pre_val, 0.14)
            if not has_tail_crossing:
                post_val = min(post_val, 0.14)
        elif max_lap_s is None and rhythm == "tense_restrained":
            if not has_head_crossing:
                pre_val = min(pre_val, 0.20)
            if not has_tail_crossing:
                post_val = min(post_val, 0.22)
        elif max_lap_s is None and rhythm in ("pensive_lingering", "gentle_tail") and not crosses_next:
            target_cap = 1.05 if rhythm == "pensive_lingering" else 0.75
            avail_tail = max(0.0, float(j["raw_dur"]) - (trim_in + win))
            lingering = min(target_cap, MAX_SILENT_BRIDGE_LAG_S, avail_tail)
            if nhf is not None:
                lingering = min(lingering, float(nhf) - NEIGHBOUR_GUARD_S)
            if lingering > post_val and lingering >= MIN_LAP_S:
                post_val = round(lingering, 3)

        out.append({
            "pre_lap_max_s": pre_val,
            "post_lap_max_s": post_val,
        })
    # Clamp incoming L-cuts into staccato_impact cuts or silence_before_snap turns (when no word crosses the cut).
    if max_lap_s is None:
        for i in range(1, len(jobs)):
            sh_i = jobs[i].get("shot") if isinstance(jobs[i].get("shot"), Mapping) else {}
            prev_j = jobs[i - 1]
            prev_end = float(prev_j["trim_in"]) + float(prev_j["clip_dur"])
            prev_crosses = any(a < prev_end < b for a, b in _spans(prev_j["words"]))
            if prev_crosses:
                continue
            if bool(sh_i.get("silence_before_snap")):
                out[i - 1]["post_lap_max_s"] = 0.0
            elif str(sh_i.get("audio_rhythm_hint") or "").strip().lower() == "staccato_impact":
                out[i - 1]["post_lap_max_s"] = min(out[i - 1]["post_lap_max_s"], 0.14)

    # Two neighbours may both extend speech into a short silent shot; leave clear air between them.
    for i, j in enumerate(jobs):
        if 0 < i < len(jobs) - 1:
            incoming = out[i - 1]["post_lap_max_s"]
            outgoing = out[i + 1]["pre_lap_max_s"]
            room = max(0.0, float(j["clip_dur"]) - NEIGHBOUR_GUARD_S)
            if incoming + outgoing > room:
                scale = room / (incoming + outgoing)
                for caps, key, lap in (
                    (out[i - 1], "post_lap_max_s", incoming),
                    (out[i + 1], "pre_lap_max_s", outgoing),
                ):
                    bounded = int(lap * scale * 1000) / 1000
                    caps[key] = bounded if bounded >= MIN_LAP_S else 0.0
    return out
