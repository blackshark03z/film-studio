"""Lane wall breakdown from a film's ``timings.jsonl`` (WP-S1, read-only).

Usage: python tools/lane_wall_breakdown.py <muse_film>/timings.jsonl [--since 2026-11-24T13]

Prints, per stage (``lane_*``, ``intake_*``, ``qc_audit``), the row count, summed wall and union wall (overlapping
parallel lanes counted once), plus the lane-active wall (union of ``lane_run``) against the covered span.
"""
from __future__ import annotations

import argparse
import collections
import json
from datetime import datetime
from pathlib import Path


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _union(iv: list[tuple[float, float]]) -> float:
    tot, cur = 0.0, None
    for a, b in sorted(iv):
        if cur and a <= cur[1]:
            cur[1] = max(cur[1], b)
        else:
            if cur:
                tot += cur[1] - cur[0]
            cur = [a, b]
    return tot + (cur[1] - cur[0] if cur else 0.0)


def breakdown(path: Path, since: str = "") -> dict:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        st = str(d.get("stage", ""))
        if (st.startswith(("lane_", "intake_")) or st == "qc_audit") and d.get("start") and d.get("end") \
                and str(d["start"]) >= since:
            rows.append(d)
    agg: dict[str, list] = collections.defaultdict(lambda: [0, 0.0, []])
    for d in rows:
        key = d["stage"] + (":" + str(d.get("status")) if d["stage"] in ("lane_wait", "qc_audit") else "")
        a = agg[key]
        a[0] += 1
        a[1] += float(d.get("wall_s") or 0)
        a[2].append((_ts(d["start"]), _ts(d["end"])))
    runs = agg.get("lane_run", [0, 0.0, []])[2]
    span = (max(b for _, b in runs) - min(a for a, _ in runs)) if runs else 0.0
    return {"lane_active_s": _union(runs), "span_s": span,
            "stages": {k: {"n": n, "sum_s": round(s, 1), "union_s": round(_union(iv), 1)}
                       for k, (n, s, iv) in sorted(agg.items(), key=lambda x: -x[1][1])}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("timings", type=Path)
    ap.add_argument("--since", default="", help="ISO prefix; rows starting earlier are ignored")
    a = ap.parse_args()
    out = breakdown(a.timings, a.since)
    print(f"lane active {out['lane_active_s'] / 3600:.2f} h over span {out['span_s'] / 3600:.2f} h")
    for k, v in out["stages"].items():
        print(f"{k:36s} {v['n']:5d} sum {v['sum_s'] / 60:8.1f} min  union {v['union_s'] / 60:8.1f} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
