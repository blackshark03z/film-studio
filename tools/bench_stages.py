"""Per-stage timing table of a Muse project from its timings.jsonl (schema 1) and lane runner_state.json files.

Prints, per stage (and per stage x kind for lane stages): count, total s, median, p90, max, failures. Also the
account busy/idle split and wave queue time from every runner_state.json under the logs dir, and the film's
wall-clock span (first start to last end) with the union of busy time (critical-path proxy).

usage: python tools/bench_stages.py <muse_project> [--logs <lane_logs_dir>] [--since ISO] [--until ISO] [--json OUT]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from datetime import datetime
from pathlib import Path


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _ts_opt(s) -> float | None:
    """Epoch seconds of an ISO string, None when missing or unparseable."""
    if not isinstance(s, str) or not s:
        return None
    try:
        return _ts(s)
    except ValueError:
        return None


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def row_wall(r: dict) -> float | None:
    """wall_s when numeric, else end - start when both are ISO timestamps, else None."""
    w = _num(r.get("wall_s"))
    if w is not None:
        return w
    a, b = _ts_opt(r.get("start")), _ts_opt(r.get("end"))
    return (b - a) if a is not None and b is not None else None


def row_outcome(r: dict) -> str:
    v = r.get("outcome")
    if v is None or v == "":
        v = r.get("status")
    return "" if v is None else str(v)


_FAIL_PREFIXES = ("FAIL", "ERROR", "BLOCKED", "TIMEOUT", "REJECT", "ABORT")
_EXIT_RE = re.compile(r"(?:EXIT_|RC)(\d+)$")


def is_failure(r: dict) -> bool:
    """Failure by the first token of the upper-cased outcome; free text and OK/SENT/WARN/... are not failures."""
    parts = row_outcome(r).strip().upper().split()
    tok = parts[0] if parts else ""
    if tok.startswith(_FAIL_PREFIXES) or tok in ("HALTED", "QUOTA_OUT"):
        return True
    m = _EXIT_RE.match(tok)
    return bool(m) and int(m.group(1)) != 0


def _timings_file(project: Path) -> Path:
    for name in ("TIMINGS.jsonl", "timings.jsonl"):
        f = project / name
        if f.is_file():
            return f
    raise SystemExit(f"no TIMINGS.jsonl / timings.jsonl in {project}")


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def load_rows(project: Path, since: str | None, until: str | None) -> list[dict]:
    rows = []
    lo, hi = (_ts(since) if since else None), (_ts(until) if until else None)
    for line in _timings_file(project).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        st, en = _ts_opt(r.get("start")), _ts_opt(r.get("end"))
        if lo is not None and st is not None and st < lo:
            continue
        if hi is not None and en is not None and en > hi:
            continue
        rows.append(r)
    return rows


def stage_table(rows: list[dict]) -> dict[str, dict]:
    groups: dict[str, list[dict]] = {}
    for r in rows:
        stage = str(r.get("stage") or "?")
        groups.setdefault(stage, []).append(r)
        if r.get("kind"):
            groups.setdefault(f"{stage}[{r['kind']}]", []).append(r)
    out = {}
    for k, rs in sorted(groups.items()):
        timed = [(row_wall(r), r) for r in rs]
        timed = [(w, r) for w, r in timed if w is not None]
        w = [x for x, _ in timed]
        items = sum(max(1, int(_num(r.get("n")) or 1)) for _, r in timed)
        fails = [r for r in rs if is_failure(r)]
        out[k] = {"count": len(rs), "no_time": len(rs) - len(timed), "total_s": round(sum(w), 1),
                  "median_s": round(statistics.median(w), 2) if w else 0.0,
                  "p90_s": round(_pct(w, 0.9), 2), "max_s": round(max(w), 2) if w else 0.0,
                  "failures": len(fails),
                  "fail_outcomes": sorted({row_outcome(r) or "(none)" for r in fails}),
                  "per_item_s": round(sum(w) / max(1, items), 2)}
    return out


def union_s(spans: list[tuple[float, float]]) -> float:
    tot, cur = 0.0, None
    for a, b in sorted(spans):
        if cur is None or a > cur[1]:
            if cur:
                tot += cur[1] - cur[0]
            cur = [a, b]
        else:
            cur[1] = max(cur[1], b)
    if cur:
        tot += cur[1] - cur[0]
    return tot


def runner_states(logs: Path | None) -> list[dict]:
    if not logs or not logs.is_dir():
        return []
    out = []
    for p in sorted(logs.rglob("runner_state.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        accts = d.get("accounts") or {}
        busy = sum(a.get("busy_s", 0) for a in accts.values())
        idle = sum(a.get("idle_s", 0) for a in accts.values())
        out.append({"run": str(p.parent.relative_to(logs)), "wall_s": d.get("wall_s"), "accounts": len(accts),
                    "busy_s": round(busy, 1), "idle_s": round(idle, 1),
                    "idle_pct": round(100 * idle / max(1e-9, busy + idle), 1), "counts": d.get("counts"),
                    "stop_reason": d.get("stop_reason"),
                    "waves_failed": sorted(k for k, w in (d.get("waves") or {}).items() if w.get("state") == "FAILED"),
                    "intake_codes": sorted({str(w.get("intake_code")) for w in (d.get("waves") or {}).values()})})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("project", type=Path)
    ap.add_argument("--logs", type=Path)
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    rows = load_rows(a.project, a.since, a.until)
    table = stage_table(rows)
    spans = []
    for r in rows:
        if r.get("stage") == "lane_run":
            continue
        x, y = _ts_opt(r.get("start")), _ts_opt(r.get("end"))
        if x is not None and y is not None and y >= x:
            spans.append((x, y))
    span = (max(b for _, b in spans) - min(x for x, _ in spans)) if spans else 0.0
    busy = union_s(spans)
    no_time = sum(v["no_time"] for k, v in table.items() if "[" not in k)
    res = {"project": str(a.project), "rows": len(rows), "rows_no_time": no_time, "span_s": round(span, 1), "busy_union_s": round(busy, 1),
           "gap_s": round(span - busy, 1), "stages": table, "runs": runner_states(a.logs)}
    print(f"rows {len(rows)}  span {span/60:.1f} min  busy-union {busy/60:.1f} min  gaps {(span-busy)/60:.1f} min"
          f"  rows without time {no_time}")
    print(f"{'stage':28} {'n':>4} {'total':>8} {'med':>7} {'p90':>7} {'max':>7} {'fail':>4} {'s/item':>7} {'notime':>6}")
    for k, v in table.items():
        print(f"{k:28} {v['count']:>4} {v['total_s']:>8} {v['median_s']:>7} {v['p90_s']:>7} {v['max_s']:>7} "
              f"{v['failures']:>4} {v['per_item_s']:>7} {v['no_time']:>6}")
    fl = [(k, v["fail_outcomes"]) for k, v in table.items() if v["fail_outcomes"]]
    if fl:
        print("failure outcomes per stage:")
        for k, oc in fl:
            print(f"  {k}: " + ", ".join(o if len(o) <= 60 else o[:57] + "..." for o in oc))
    for r in res["runs"]:
        print(f"run {r['run']}: wall {r['wall_s']} s, busy {r['busy_s']} idle {r['idle_s']} ({r['idle_pct']}%),"
              f" failed {r['waves_failed']} intake {r['intake_codes']}")
    if a.json:
        a.json.write_text(json.dumps(res, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
