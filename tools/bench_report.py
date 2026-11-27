"""End-to-end throughput benchmark report for a Muse film project (NEXT-11, read-only).

Prints the Owner's throughput metric defined in ``docs/production/THROUGHPUT_PLAN.md``
(target ``5-10`` wall minutes per accepted film minute; Phase 5 gates ``15``, then ``10``),
with **first pass** and **total (including rework)** reported apart, per-stage share of
the union wall, and the top 5 time sinks.

Reuses ``tools/bench_stages.py`` and ``tools/lane_wall_breakdown.py`` primitives.
Writes nothing under ``<muse_project>``; ``--json OUT`` writes only when requested.

Usage:
    python tools/bench_report.py <muse_project> [--json OUT]
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

_TOOLS_DIR = Path(__file__).resolve().parent


def _load_sibling_tool(module_name: str, filename: str):
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(module_name, _TOOLS_DIR / filename)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {filename} from {_TOOLS_DIR}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


bench_stages = _load_sibling_tool("_tools_bench_stages", "bench_stages.py")
lane_wall_breakdown = _load_sibling_tool("_tools_lane_wall_breakdown", "lane_wall_breakdown.py")

TARGET_MIN_RATIO = 5.0
TARGET_MAX_RATIO = 10.0
PHASE5_GATE_INITIAL = 15.0
PHASE5_GATE_FINAL = 10.0

_REWORK_STAGE_EXACT = frozenset({"lane_kf_resend", "lane_outage_resend", "lane_outage"})
_REWORK_STAGE_RE = re.compile(
    r"(?:^|[_.-])(?:resend|redo\d*|outage|retry\d*|relift|repair|restage|recompile)(?:$|[_.-])",
    re.IGNORECASE,
)
_REWORK_WAVE_RE = re.compile(
    r"(?:_r\d+|_o\d+|(?:^|[_-])(?:redo|resend|retry|rework)\d*)(?:$|[_-])",
    re.IGNORECASE,
)
_NESTED_SUBSTEP_PREFIXES = ("producer.", "intake_")


def find_master_lock(project: Path, explicit: Optional[Path] = None) -> Path:
    """Locate ``master_lock.json`` read-only without writing anything under ``project``."""
    if explicit is not None:
        p = Path(explicit)
        if p.is_file():
            return p
        raise SystemExit(f"master_lock.json not found at {p}")
    candidates = (
        Path(project) / "MASTER_OUTPUT" / "master_lock.json",
        Path(project) / "master_lock.json",
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    raise SystemExit(
        f"no master_lock.json found in {Path(project) / 'MASTER_OUTPUT'} or {project}"
    )


def read_accepted_screen_seconds(lock_path: Path) -> Tuple[float, Dict[str, Any]]:
    """Return ``(accepted_screen_s, sanitized_lock_meta)`` from ``master_lock.json``."""
    try:
        doc = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"unreadable master_lock.json at {lock_path}: {exc}") from exc
    if not isinstance(doc, Mapping):
        raise SystemExit(f"invalid master_lock.json object at {lock_path}")
    dur = bench_stages._num(doc.get("duration_s"))
    if dur is None or dur <= 0.0:
        raise SystemExit(f"master_lock.json at {lock_path} has no positive duration_s ({doc.get('duration_s')!r})")
    shot_tl = doc.get("shot_timeline") if isinstance(doc.get("shot_timeline"), list) else []
    meta = {
        "lock_file": str(lock_path),
        "title": str(doc.get("title") or ""),
        "master_mp4": str(doc.get("master_mp4") or ""),
        "duration_s": round(float(dur), 3),
        "shots_in_master": len(shot_tl),
        "loudness_ok": doc.get("loudness_ok"),
        "stem_ok": doc.get("stem_ok"),
    }
    return float(dur), meta


def _load_ledger_rework_index(project: Path) -> Dict[str, Dict[str, bool]]:
    """Build ``{'by_batch': {batch_id: is_rework}, 'by_wave': {wave_id: is_rework}}`` from ``film_send_ledger.json``.

    Reads only ``take_identity`` / ``attempts`` structural fields (`wave_id`, `batch_id`, `shot_version`, `take_index`);
    never reads or retains ``account_id`` or any secret.
    """
    by_batch: Dict[str, bool] = {}
    by_wave: Dict[str, List[bool]] = collections.defaultdict(list)
    ledger_file = Path(project) / "film_send_ledger.json"
    if not ledger_file.is_file():
        return {"by_batch": {}, "by_wave": {}}
    try:
        doc = json.loads(ledger_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"by_batch": {}, "by_wave": {}}
    entries = doc.get("entries") if isinstance(doc, Mapping) else None
    if not isinstance(entries, list):
        return {"by_batch": {}, "by_wave": {}}

    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        ti = entry.get("take_identity") if isinstance(entry.get("take_identity"), Mapping) else {}
        attempts = entry.get("attempts") if isinstance(entry.get("attempts"), list) else []
        for idx, att in enumerate(attempts):
            if not isinstance(att, Mapping):
                continue
            ver = att.get("shot_version", ti.get("shot_version", 1))
            take = att.get("take_index", ti.get("take_index", 1))
            ver_i = ver if isinstance(ver, int) and not isinstance(ver, bool) else 1
            take_i = take if isinstance(take, int) and not isinstance(take, bool) else 1
            is_rework = bool(take_i > 1 or ver_i > 1 or idx > 0)
            bid = str(att.get("batch_id") or "").strip()
            wid = str(att.get("wave_id") or "").strip()
            if bid:
                by_batch[bid] = by_batch.get(bid, False) or is_rework
            if wid:
                by_wave[wid].append(is_rework)

    # A wave is rework when any recorded slot attempt in it is a take > 1, shot_version > 1, or rebind attempt.
    wave_rework = {wid: any(flags) for wid, flags in by_wave.items()}
    return {"by_batch": by_batch, "by_wave": wave_rework}


def _match_batch_rework(job_or_batch: str, by_batch: Mapping[str, bool]) -> Optional[bool]:
    key = job_or_batch.strip()
    if not key or not by_batch:
        return None
    if key in by_batch:
        return by_batch[key]
    matches = [v for k, v in by_batch.items() if k.startswith(key) or key.startswith(k)]
    if len(matches) == 1:
        return matches[0]
    return None


def _int_field(r: Mapping[str, Any], *names: str) -> Optional[int]:
    for name in names:
        val = r.get(name)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


def _row_span(r: Mapping[str, Any]) -> Tuple[Optional[Tuple[float, float]], float]:
    """Return ``((start_epoch, end_epoch), unanchored_wall_s)``."""
    st = bench_stages._ts_opt(r.get("start"))
    en = bench_stages._ts_opt(r.get("end"))
    w = bench_stages.row_wall(dict(r))
    if st is not None and en is not None and en >= st:
        return (st, en), 0.0
    if en is not None and w is not None and w >= 0.0:
        return (en - w, en), 0.0
    if st is not None and w is not None and w >= 0.0:
        return (st, st + w), 0.0
    if w is not None and w > 0.0:
        return None, float(w)
    return None, 0.0


def classify_row(
    r: Mapping[str, Any],
    ledger_idx: Mapping[str, Mapping[str, bool]],
    state: Dict[str, Any],
) -> Tuple[str, str]:
    """Classify one timing row into ``('first_pass' | 'rework', source_field)``."""
    stage = str(r.get("stage") or "?").strip()
    wave_id = str(r.get("wave_id") or "").strip()
    batch_or_job = str(r.get("batch_id") or r.get("job") or "").strip()

    # 1. Explicit row-level redo / attempt / version fields.
    if r.get("redo") is True or r.get("is_rework") is True:
        return "rework", "row.redo"
    if r.get("redo") is False or r.get("is_rework") is False:
        return "first_pass", "row.redo"

    resend_round = _int_field(r, "resend_round")
    if (resend_round is not None and resend_round > 0) or bool(str(r.get("resend_of") or "").strip()):
        return "rework", "row.resend_round"

    shot_ver = _int_field(r, "shot_version")
    if shot_ver is not None and shot_ver > 1:
        return "rework", "row.shot_version"

    take_num = _int_field(r, "take_index", "attempt", "take")
    if take_num is not None and take_num > 1:
        return "rework", "row.take_index"

    # 2. Explicit redo/resend stage names (`lane_kf_resend`, `lane_outage_resend`, `keyframes_resend_*`, etc.).
    if stage in _REWORK_STAGE_EXACT or _REWORK_STAGE_RE.search(stage):
        return "rework", "row.stage"

    if take_num == 1 and (shot_ver in (None, 1)):
        return "first_pass", "row.take_index"

    # 3. Cross-reference `<project>/film_send_ledger.json` via `batch_id`/`job` or `wave_id`.
    by_batch = ledger_idx.get("by_batch") or {}
    by_wave = ledger_idx.get("by_wave") or {}
    batch_verdict = _match_batch_rework(batch_or_job, by_batch)
    if batch_verdict is not None:
        return ("rework" if batch_verdict else "first_pass"), "film_send_ledger.batch_id"
    if wave_id and wave_id in by_wave:
        return ("rework" if by_wave[wave_id] else "first_pass"), "film_send_ledger.wave_id"

    # 4. Wave ID resend/redo suffix conventions (`_r1`, `_o1`, `kf_redo1`, etc.).
    if wave_id and _REWORK_WAVE_RE.search(wave_id):
        return "rework", "row.wave_id"

    # 5. Repeated post-production runs (`assemble` / `deliver` #2..N) or retries after a failed attempt.
    if stage in ("assemble", "deliver"):
        cnt = state["post_counts"].get(stage, 0) + 1
        state["post_counts"][stage] = cnt
        if cnt > 1:
            return "rework", f"repeat_{stage}"

    fail_key = (stage, wave_id) if wave_id else (stage, "__singleton__")
    was_failed = state["failed_keys"].get(fail_key, False)
    if bench_stages.is_failure(dict(r)):
        if wave_id or not stage.startswith(("lane_", "intake_", "qc_")):
            state["failed_keys"][fail_key] = True
    if was_failed:
        return "rework", "retry_after_failure"

    return "first_pass", "default_first_pass"


def build_report(
    project: Path,
    *,
    logs: Optional[Path] = None,
    master_lock: Optional[Path] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute the read-only NEXT-11 benchmark report dictionary for ``project``."""
    project = Path(project)
    rows = bench_stages.load_rows(project, since, until)
    lock_path = find_master_lock(project, explicit=master_lock)
    accepted_s, lock_meta = read_accepted_screen_seconds(lock_path)
    ledger_idx = _load_ledger_rework_index(project)

    has_atomic_lane_rows = any(
        str(r.get("stage") or "") != "lane_run" and str(r.get("stage") or "").startswith("lane_")
        for r in rows
    )
    has_lane_intake_parent = any(str(r.get("stage") or "") == "lane_intake" for r in rows)
    has_lane_producer_parent = any(str(r.get("stage") or "") == "lane_producer" for r in rows)

    all_spans: List[Tuple[float, float]] = []
    first_pass_spans: List[Tuple[float, float]] = []
    rework_spans: List[Tuple[float, float]] = []
    unanchored_first_s = 0.0
    unanchored_rework_s = 0.0

    stage_spans: Dict[str, List[Tuple[float, float]]] = collections.defaultdict(list)
    stage_fp_spans: Dict[str, List[Tuple[float, float]]] = collections.defaultdict(list)
    stage_rw_spans: Dict[str, List[Tuple[float, float]]] = collections.defaultdict(list)
    stage_unanchored: Dict[str, float] = collections.defaultdict(float)
    stage_fp_unanchored: Dict[str, float] = collections.defaultdict(float)
    stage_rw_unanchored: Dict[str, float] = collections.defaultdict(float)

    sink_spans: Dict[str, List[Tuple[float, float]]] = collections.defaultdict(list)
    sink_unanchored: Dict[str, float] = collections.defaultdict(float)
    sink_sum: Dict[str, float] = collections.defaultdict(float)
    sink_counts: Dict[str, int] = collections.defaultdict(int)
    sink_failures: Dict[str, int] = collections.defaultdict(int)

    source_counts: Dict[str, int] = collections.Counter()
    pass_counts: Dict[str, int] = collections.Counter()
    cls_state: Dict[str, Any] = {"post_counts": {}, "failed_keys": {}}

    atomic_rows: List[dict] = []
    preliminary: List[Tuple[dict, str, str, Optional[Tuple[float, float]], float]] = []
    rework_qc_parent_spans: List[Tuple[float, float]] = []

    for r in rows:
        stage = str(r.get("stage") or "?").strip()
        if stage == "lane_run" and has_atomic_lane_rows:
            continue
        atomic_rows.append(r)
        bucket, src = classify_row(r, ledger_idx, cls_state)
        span, extra_w = _row_span(r)
        if bucket == "rework" and span is not None and stage in ("lane_qc_async", "intake_qc", "lane_intake"):
            rework_qc_parent_spans.append(span)
        preliminary.append((r, bucket, src, span, extra_w))

    def _inside_rework_qc_parent(sp: Tuple[float, float]) -> bool:
        dur = max(1e-6, sp[1] - sp[0])
        ov = sum(max(0.0, min(sp[1], b) - max(sp[0], a)) for a, b in rework_qc_parent_spans)
        return (ov / dur) >= 0.5

    for r, bucket, src, span, extra_w in preliminary:
        stage = str(r.get("stage") or "?").strip()
        if (
            stage == "qc_audit"
            and bucket == "first_pass"
            and src == "default_first_pass"
            and span is not None
            and rework_qc_parent_spans
            and _inside_rework_qc_parent(span)
        ):
            bucket, src = "rework", "parent_qc_window"

        source_counts[src] += 1
        pass_counts[bucket] += 1
        if span is not None:
            all_spans.append(span)
            stage_spans[stage].append(span)
            if bucket == "first_pass":
                first_pass_spans.append(span)
                stage_fp_spans[stage].append(span)
            else:
                rework_spans.append(span)
                stage_rw_spans[stage].append(span)
        elif extra_w > 0.0:
            stage_unanchored[stage] += extra_w
            if bucket == "first_pass":
                unanchored_first_s += extra_w
                stage_fp_unanchored[stage] += extra_w
            else:
                unanchored_rework_s += extra_w
                stage_rw_unanchored[stage] += extra_w

        # Sink grouping omits nested child substeps when their parent stage (`lane_intake` / `lane_producer`) is logged.
        is_nested = (
            (stage.startswith("intake_") and has_lane_intake_parent)
            or (stage.startswith("producer.") and has_lane_producer_parent)
        )
        if not is_nested:
            kind = str(r.get("kind") or "").strip()
            sink_key = f"{stage}[{kind}]" if kind and stage.startswith("lane_") else stage
            sink_counts[sink_key] += 1
            if bench_stages.is_failure(r):
                sink_failures[sink_key] += 1
            rw = bench_stages.row_wall(r)
            if rw is not None:
                sink_sum[sink_key] += rw
            if span is not None:
                sink_spans[sink_key].append(span)
            elif extra_w > 0.0:
                sink_unanchored[sink_key] += extra_w

    total_wall_s = bench_stages.union_s(all_spans) + unanchored_first_s + unanchored_rework_s
    first_pass_wall_s = bench_stages.union_s(first_pass_spans) + unanchored_first_s
    rework_union_s = bench_stages.union_s(rework_spans) + unanchored_rework_s
    rework_added_s = max(0.0, total_wall_s - first_pass_wall_s)
    calendar_span_s = (
        (max(b for _, b in all_spans) - min(a for a, _ in all_spans))
        if all_spans
        else total_wall_s
    )

    accepted_film_min = accepted_s / 60.0
    first_pass_ratio = first_pass_wall_s / accepted_s
    total_ratio = total_wall_s / accepted_s
    rework_added_ratio = rework_added_s / accepted_s
    rework_union_ratio = rework_union_s / accepted_s

    base_table = bench_stages.stage_table(atomic_rows)
    stage_shares: List[Dict[str, Any]] = []
    for st_name, stats in base_table.items():
        if "[" in st_name:
            continue
        st_union = bench_stages.union_s(stage_spans.get(st_name, [])) + stage_unanchored.get(st_name, 0.0)
        fp_u = bench_stages.union_s(stage_fp_spans.get(st_name, [])) + stage_fp_unanchored.get(st_name, 0.0)
        rw_u = bench_stages.union_s(stage_rw_spans.get(st_name, [])) + stage_rw_unanchored.get(st_name, 0.0)
        share_pct = round(100.0 * st_union / max(1e-9, total_wall_s), 1) if total_wall_s > 0 else 0.0
        stage_shares.append({
            "stage": st_name,
            "count": stats["count"],
            "failures": stats["failures"],
            "sum_s": stats["total_s"],
            "union_s": round(st_union, 2),
            "first_pass_union_s": round(fp_u, 2),
            "rework_union_s": round(rw_u, 2),
            "wall_share_pct": share_pct,
            "median_s": stats["median_s"],
            "p90_s": stats["p90_s"],
        })
    stage_shares.sort(key=lambda d: (-d["union_s"], -d["sum_s"], d["stage"]))

    ranked_sinks: List[Dict[str, Any]] = []
    for sk in sink_counts:
        s_union = lane_wall_breakdown._union(list(sink_spans.get(sk, []))) + sink_unanchored.get(sk, 0.0)
        share_pct = round(100.0 * s_union / max(1e-9, total_wall_s), 1) if total_wall_s > 0 else 0.0
        ranked_sinks.append({
            "sink": sk,
            "count": sink_counts[sk],
            "failures": sink_failures[sk],
            "sum_s": round(sink_sum.get(sk, 0.0), 2),
            "union_s": round(s_union, 2),
            "wall_share_pct": share_pct,
        })
    ranked_sinks.sort(key=lambda d: (-d["union_s"], -d["sum_s"], d["sink"]))
    top_5_sinks = [
        {"rank": idx, **entry}
        for idx, entry in enumerate(ranked_sinks[:5], start=1)
    ]

    return {
        "schema": 1,
        "project": str(project),
        "master_lock": lock_meta,
        "accepted_screen_s": round(accepted_s, 3),
        "accepted_film_min": round(accepted_film_min, 3),
        "rows_total": len(rows),
        "rows_atomic": len(atomic_rows),
        "rows_by_pass": {
            "first_pass": int(pass_counts.get("first_pass", 0)),
            "rework": int(pass_counts.get("rework", 0)),
        },
        "classification_sources": dict(sorted(source_counts.items())),
        "calendar_span_s": round(calendar_span_s, 2),
        "wall_s": {
            "first_pass": round(first_pass_wall_s, 2),
            "rework_union": round(rework_union_s, 2),
            "rework_added": round(rework_added_s, 2),
            "total": round(total_wall_s, 2),
        },
        "wall_min": {
            "first_pass": round(first_pass_wall_s / 60.0, 2),
            "rework_union": round(rework_union_s / 60.0, 2),
            "rework_added": round(rework_added_s / 60.0, 2),
            "total": round(total_wall_s / 60.0, 2),
        },
        "wall_min_per_film_min": {
            "first_pass": round(first_pass_ratio, 2),
            "rework_union": round(rework_union_ratio, 2),
            "rework_added": round(rework_added_ratio, 2),
            "total": round(total_ratio, 2),
            "target_range": [TARGET_MIN_RATIO, TARGET_MAX_RATIO],
            "phase5_gates": [PHASE5_GATE_INITIAL, PHASE5_GATE_FINAL],
            "meets_gate_15": bool(total_ratio <= PHASE5_GATE_INITIAL),
            "meets_target_10": bool(total_ratio <= TARGET_MAX_RATIO),
        },
        "stage_shares": stage_shares,
        "top_5_time_sinks": top_5_sinks,
        "runs": bench_stages.runner_states(logs),
    }


def format_report_text(rep: Mapping[str, Any]) -> str:
    wm = rep["wall_min"]
    ratio = rep["wall_min_per_film_min"]
    gate_str = (
        "PASS <=10 target"
        if ratio["meets_target_10"]
        else ("PASS <=15 gate (above 5-10 target)" if ratio["meets_gate_15"] else "ABOVE 15 gate")
    )
    lines = [
        f"Project: {rep['project']}",
        f"Accepted master: {rep['accepted_screen_s']:.2f} s ({rep['accepted_film_min']:.2f} film min)"
        f"  [lock: {rep['master_lock']['master_mp4'] or rep['master_lock']['lock_file']}]",
        f"Calendar span: {rep['calendar_span_s'] / 60.0:.2f} min  |  Union wall (preprod->delivery): {wm['total']:.2f} min",
        "",
        "Throughput (Owner metric — target 5-10 wall min / film min; Phase 5 gates 15 -> 10):",
        f"  First pass : {wm['first_pass']:8.2f} wall min  ->  {ratio['first_pass']:6.2f} wall min / film min",
        f"  Rework     : {wm['rework_added']:8.2f} wall min  -> +{ratio['rework_added']:6.2f} wall min / film min"
        f"  (rework union {wm['rework_union']:.2f} min)",
        f"  Total      : {wm['total']:8.2f} wall min  ->  {ratio['total']:6.2f} wall min / film min  [{gate_str}]",
        "",
        "Per-stage share of union wall:",
        f"  {'stage':28} {'n':>5} {'fail':>4} {'sum_min':>9} {'union_min':>10} {'wall_%':>7} {'rework_min':>11}",
    ]
    for st in rep["stage_shares"]:
        lines.append(
            f"  {st['stage']:28} {st['count']:>5} {st['failures']:>4}"
            f" {st['sum_s'] / 60.0:>9.2f} {st['union_s'] / 60.0:>10.2f}"
            f" {st['wall_share_pct']:>6.1f}% {st['rework_union_s'] / 60.0:>11.2f}"
        )
    lines.append("")
    lines.append("Top 5 time sinks:")
    for sk in rep["top_5_time_sinks"]:
        lines.append(
            f"  #{sk['rank']}  {sk['sink']:30} union {sk['union_s'] / 60.0:7.2f} min"
            f" ({sk['wall_share_pct']:5.1f}% of wall)  sum {sk['sum_s'] / 60.0:7.2f} min  n={sk['count']} fail={sk['failures']}"
        )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", type=Path, help="Muse project directory (read-only)")
    ap.add_argument("--logs", type=Path, default=None, help="Optional lane runner logs directory")
    ap.add_argument("--master-lock", type=Path, default=None, help="Optional explicit path to master_lock.json")
    ap.add_argument("--since", default=None, help="Optional ISO start filter")
    ap.add_argument("--until", default=None, help="Optional ISO end filter")
    ap.add_argument("--json", type=Path, default=None, help="Write full JSON report to this path")
    args = ap.parse_args(argv)

    rep = build_report(
        args.project,
        logs=args.logs,
        master_lock=args.master_lock,
        since=args.since,
        until=args.until,
    )
    print(format_report_text(rep))
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
