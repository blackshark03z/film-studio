"""WAVE_SCHEDULER_V1 (docs/production/WAVE_SCHEDULER_V1.md): full-batch packing and the per-run wall breakdown.

Pure helpers; the autopilot calls them only when the film's story_bible ``world_rules.wave_scheduler_v1`` is true.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

FLAG = "wave_scheduler_v1"
DEFAULT_PRODUCER_TIMEOUT_S = 2700.0   # above the headless client's 2400 s video render ceiling, plus margin
DEFAULT_MAX_ROUNDS = 50               # rounds stream; attempt caps and max_sends stay the real limits
SLOTS_PER_ACCOUNT = 6


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def min_fill(cap: int) -> int:
    """Smallest partial batch sent while more ids may still join: half a batch (3 video, 2 stills)."""
    return max(1, math.ceil(max(1, int(cap)) / 2))


def full_sizes(n: int, cap: int, last: bool) -> List[int]:
    """Batch sizes for ``n`` ready ids, at most ``cap`` each. ``last`` (nothing can join any more): every id goes in
    ``ceil(n/cap)`` balanced batches (20 -> [5,5,5,5], 9 -> [5,4]). Otherwise full batches of ``cap``; a remainder of
    at least :func:`min_fill` goes as one more batch, a smaller one is held back (sum(result) < n) for the next pull."""
    if n <= 0:
        return []
    cap = max(1, int(cap))
    if last:
        k = math.ceil(n / cap)
        base, rem = divmod(n, k)
        return [base + 1] * rem + [base] * (k - rem)
    full, rem = divmod(n, cap)
    return [cap] * full + ([rem] if rem and rem >= min_fill(cap) else [])


# ---- wall breakdown (same buckets and priority as tools/bench_wall_attr.py) -------------------------------------------

def _ts(s: Any) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _kind(r: Mapping[str, Any]) -> str:
    k = r.get("kind")
    if k in ("stills", "video"):
        return str(k)
    w = str(r.get("wave_id") or "")
    if "_stills" in w or "still" in w:
        return "stills"
    return "video" if w else ""


def _category(r: Mapping[str, Any]) -> Tuple[int, str]:
    s = r.get("stage")
    if s == "lane_producer":
        return (1, "video_gen") if _kind(r) == "video" else (2, "stills_gen")
    if s == "assemble":
        return (3, "assemble")
    if s in ("preprod", "onboard+spec"):
        return (3, "preprod")
    if s == "runtime_build":
        return (3, "runtime_build")
    if s == "agent_fix":
        return (3, "agent_fix_logged")
    if s in ("intake_qc", "qc_audit", "lane_qc_async", "lane_qc_full", "lane_qc_drain"):
        return (4, "qc_judge")
    if s == "intake_kf_check":
        return (5, "kf_check")
    if s in ("lane_intake", "intake_ui", "intake_stage", "intake_commit", "intake_design_check"):
        return (6, "intake_other")
    if s in ("lane_spec", "lane_prepare", "lane_acquire", "lane_reprobe", "lane_release"):
        return (7, "lane_overhead")
    if s == "lane_wait":
        return (8, "lane_wait")
    if s == "lane_run":
        return (9, "in_round_uncovered")
    return (10, "other_timed")


def read_timings(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("start") and r.get("end"):
            rows.append(r)
    return rows


def attribute(rows: Iterable[Mapping[str, Any]], since: float, until: float) -> Dict[str, float]:
    """Exclusive seconds per bucket inside [since, until]; uncovered time is ``between_rounds`` (idle)."""
    iv = []
    for r in rows:
        a, b = _ts(r.get("start")), _ts(r.get("end"))
        if a is not None and b is not None and b > a and b > since and a < until:
            iv.append((max(a, since), min(b, until), _category(r)))
    out: Counter = Counter()
    if until <= since:
        return {}
    pts = sorted({since, until, *[a for a, _, _ in iv], *[b for _, b, _ in iv]})
    for x, y in zip(pts, pts[1:]):
        mid = (x + y) / 2
        live = [c for a, b, c in iv if a <= mid < b]
        out[min(live)[1] if live else "between_rounds"] += y - x
    return {k: round(v, 1) for k, v in out.items()}


def breakdown(rows: Sequence[Mapping[str, Any]], wmeta: Mapping[str, Mapping[str, Any]], since: float, until: float,
              accounts: int, film_s: Optional[float]) -> Dict[str, Any]:
    """The run's wall breakdown: exclusive buckets, wall min per film min, batch sizes and slot utilisation."""
    buckets = attribute(rows, since, until)
    wall = max(0.0, until - since)
    sizes = Counter(len(m.get("ids") or []) for m in wmeta.values() if m.get("kind") == "video")
    ssizes = Counter(len(m.get("ids") or []) for m in wmeta.values() if m.get("kind") == "stills")
    slot_s = 0.0
    for r in rows:
        if r.get("stage") != "lane_producer" or _kind(r) != "video":
            continue
        a, b = _ts(r.get("start")), _ts(r.get("end"))
        meta = wmeta.get(str(r.get("wave_id") or ""))
        if a is None or b is None or not meta:
            continue
        a, b = max(a, since), min(b, until)
        if b > a:
            slot_s += (b - a) * len(meta.get("ids") or [])
    n_batches = sum(sizes.values())
    per_film = None
    if film_s and film_s > 0:
        fm = film_s / 60.0
        per_film = {"total": round(wall / 60.0 / fm, 2),
                    **{k: round(v / 60.0 / fm, 2) for k, v in sorted(buckets.items())}}
    return {
        "schema": 1, "since": since, "until": until, "wall_min": round(wall / 60.0, 1),
        "film_s": film_s, "wall_min_per_film_min": per_film,
        "buckets_min": {k: round(v / 60.0, 1) for k, v in sorted(buckets.items())},
        "summary_min": {
            "idle": round(buckets.get("between_rounds", 0.0) / 60.0, 1),
            "video_wait": round(buckets.get("video_gen", 0.0) / 60.0, 1),
            "stills": round(buckets.get("stills_gen", 0.0) / 60.0, 1),
            "qc": round((buckets.get("qc_judge", 0.0) + buckets.get("kf_check", 0.0)) / 60.0, 1),
            "assemble": round(buckets.get("assemble", 0.0) / 60.0, 1),
        },
        "video_batches": n_batches,
        "video_batch_sizes": {str(k): v for k, v in sorted(sizes.items())},
        "stills_batch_sizes": {str(k): v for k, v in sorted(ssizes.items())},
        "mean_slots_per_video_batch": round(sum(k * v for k, v in sizes.items()) / n_batches, 2) if n_batches else None,
        "single_shot_video_batches": sizes.get(1, 0),
        "accounts": accounts,
        "slot_utilisation": (round(slot_s / (accounts * SLOTS_PER_ACCOUNT * wall), 3)
                             if accounts > 0 and wall > 0 else None),
    }
