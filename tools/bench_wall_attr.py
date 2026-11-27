"""Exclusive wall-clock attribution of a run from <projects>/<name>/timings.jsonl (read-only).

Usage: python tools/bench_wall_attr.py farmer25_s2 [name@since@until ...] [--projects DIR]
See docs/production/WALL_TIME_BREAKDOWN_20261127.md for the bucket priority."""
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

PROJ = os.environ.get("AFP_PROJECTS", "projects")


def ts(s):
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d.timestamp()


def load(f):
    p = f"{PROJ}/{f}/timings.jsonl"
    rows = []
    for line in open(p, encoding="utf-8", errors="replace"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("start") and r.get("end"):
            rows.append(r)
    return rows


def kind_of(r):
    k = r.get("kind")
    if k in ("stills", "video"):
        return k
    w = r.get("wave_id") or ""
    if "_stills" in w or "still" in w:
        return "stills"
    if w:
        return "video"
    return ""


# priority: lower wins when several things run at once
def category(r):
    s = r["stage"]
    k = kind_of(r)
    if s == "lane_producer":
        return (1, "video_gen") if k == "video" else (2, "stills_gen")
    if s == "assemble":
        return (3, "assemble")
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
    if s in ("preprod", "onboard+spec"):
        return (3, "preprod")
    if s == "runtime_build":
        return (3, "runtime_build")
    if s == "agent_fix":
        return (3, "agent_fix_logged")
    return (10, "other_timed")


def attribute(rows, since=None, until=None):
    iv = []
    for r in rows:
        c = category(r)
        a, b = ts(r["start"]), ts(r["end"])
        if b > a:
            iv.append((a, b, c))
    if not iv and (since is None or until is None):
        raise ValueError("no positive-duration timed rows; supply since and until")
    t0 = since if since is not None else min(a for a, _, _ in iv)
    t1 = until if until is not None else max(b for _, b, _ in iv)
    if t1 <= t0:
        raise ValueError("until must be later than since")
    pts = sorted({t0, t1, *[a for a, _, _ in iv if t0 < a < t1], *[b for _, b, _ in iv if t0 < b < t1]})
    out = Counter()
    gaps = []
    for x, y in zip(pts, pts[1:]):
        mid = (x + y) / 2
        live = [c for a, b, c in iv if c is not None and a <= mid < b]
        name = min(live)[1] if live else "between_rounds"
        out[name] += y - x
        if name == "between_rounds":
            if gaps and abs(gaps[-1][1] - x) < 1:
                gaps[-1][1] = y
            else:
                gaps.append([x, y])
    return t0, t1, out, gaps


def hm(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%d %H:%M")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--projects" in args:
        i = args.index("--projects")
        PROJ = args[i + 1]
        del args[i:i + 2]
    for arg in args:
        name, *win = arg.split("@")
        rows = load(name)
        since = ts(win[0]) if win else None
        until = ts(win[1]) if len(win) > 1 else None
        t0, t1, out, gaps = attribute(rows, since, until)
        tot = t1 - t0
        print(f"== {arg}: wall {tot/60:.1f} min {hm(t0)} -> {hm(t1)}")
        for k, v in out.most_common():
            print(f"   {k:20} {v/60:7.1f} min {100*v/tot:5.1f}%")
        print("   gaps>5min:", [(hm(a), hm(b), round((b - a) / 60, 1)) for a, b in gaps if b - a > 300])
