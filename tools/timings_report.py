"""Short timing report for one project: count / total / median / p90 per stage and per producer substep.

    python tools/timings_report.py <project_dir>

Reads ``<project>/timings.jsonl`` plus ``<project>/jobs/*/timings.jsonl`` (the lane producer writes its per-run row and
its ``producer.<substep>`` rows into the job dir). Read-only; prints nothing but the summary.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

SUBSTEP_PREFIX = "producer."


def load_rows(project: Path) -> List[Dict[str, Any]]:
    files = [project / "timings.jsonl"] + sorted((project / "jobs").glob("*/timings.jsonl"))
    rows: List[Dict[str, Any]] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and "stage" in row and isinstance(row.get("wall_s"), (int, float)):
                rows.append(row)
    return rows


def _pct(sorted_vals: List[float], q: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    k = max(0, min(len(sorted_vals) - 1, int(-(-q * len(sorted_vals) // 1)) - 1))
    return sorted_vals[k]


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, float]]:
    by: Dict[str, List[float]] = {}
    for r in rows:
        by.setdefault(str(r["stage"]), []).append(float(r["wall_s"]))
    out: Dict[str, Dict[str, float]] = {}
    for stage, vals in by.items():
        vals.sort()
        n = len(vals)
        med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
        out[stage] = {"n": n, "total": sum(vals), "median": med, "p90": _pct(vals, 0.9)}
    return out


def _table(title: str, stats: Dict[str, Dict[str, float]], strip: str = "") -> List[str]:
    if not stats:
        return []
    lines = [title, f"  {'stage':<22}{'n':>5}{'total_s':>10}{'median_s':>10}{'p90_s':>9}"]
    for stage, s in sorted(stats.items(), key=lambda kv: -kv[1]["total"]):
        name = stage[len(strip):] if strip and stage.startswith(strip) else stage
        lines.append(f"  {name:<22}{int(s['n']):>5}{s['total']:>10.1f}{s['median']:>10.1f}{s['p90']:>9.1f}")
    return lines


def report(project: Path) -> str:
    rows = load_rows(project)
    if not rows:
        return f"no timing rows under {project}"
    stats = summarize(rows)
    stages = {k: v for k, v in stats.items() if not k.startswith(SUBSTEP_PREFIX)}
    subs = {k: v for k, v in stats.items() if k.startswith(SUBSTEP_PREFIX)}
    lines = [f"{project.name}: {len(rows)} rows"]
    lines += _table("stages", stages)
    if subs:
        lines += _table("producer substeps (inside one lane producer run)", subs, SUBSTEP_PREFIX)
    else:
        lines.append("producer substeps: none recorded yet (runs before the V4 change have no substep rows)")
    return "\n".join(lines)


def main(argv: List[str]) -> int:
    if len(argv) != 2:
        print("usage: timings_report.py <project_dir>", file=sys.stderr)
        return 2
    project = Path(argv[1])
    if not project.is_dir():
        print(f"not a directory: {project}", file=sys.stderr)
        return 2
    print(report(project))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
