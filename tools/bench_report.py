"""End-to-end throughput benchmark report for a Muse film project (NEXT-11, read-only).

Prints the Owner's throughput metric defined in ``docs/production/THROUGHPUT_PLAN.md``
(target ``5-10`` wall minutes per accepted film minute; Phase 5 gates ``15``, then ``10``),
with **first pass** and **total (including rework)** reported apart, per-stage share of
the union wall, and the top 5 time sinks.

Reuses ``tools/bench_stages.py`` and ``tools/lane_wall_breakdown.py`` primitives.
Writes nothing under ``<muse_project>``; ``--json OUT`` refuses any target inside the
project directory or equal to any input file/directory (exit code 2).

Usage:
    python tools/bench_report.py <muse_project> [--json OUT]
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import os
import re
import sys
import tempfile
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
_ALLOWED_SINK_KINDS = frozenset({"video", "stills", "videos", "keyframes"})
_ALLOWED_COUNT_KEYS = (
    "DONE",
    "FAILED",
    "SKIPPED",
    "NOT_RUN",
    "PENDING",
    "RUNNING",
    "SUBMITTED",
    "QC_PENDING",
)
_ALLOWED_COUNT_SET = frozenset(_ALLOWED_COUNT_KEYS)
_ALLOWED_INTAKE_CODES = frozenset({
    "OK",
    "COMPLETE",
    "ATTENTION",
    "INCOMPLETE",
    "AMBIGUOUS",
    "REFUSED",
    "FAILED",
    "PRODUCTION_HALT",
    "HALT_PENDING",
    "STALE_EPOCH",
    "PROVIDER_DAILY_EXCEEDED",
    "QUOTA_OUT",
    "NEEDS_LOGIN",
    "NO_ACCOUNT_LEASE",
    "BUDGET_EXCEEDED",
    "BUDGET_DAILY_EXCEEDED",
    "KF_CHECK_FAIL",
    "QC_UNVERIFIED",
})


class InvalidOutputTargetError(ValueError):
    """Raised when ``--json`` points inside the project directory or matches an input path."""


def _norm_str(p: Path) -> str:
    return os.path.normcase(str(p))


def _same_existing(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _is_same_path(candidate: Path, other: Path) -> bool:
    cand_abs = Path(os.path.abspath(candidate))
    other_abs = Path(os.path.abspath(other))
    if _norm_str(cand_abs) == _norm_str(other_abs):
        return True
    cand_res = cand_abs.resolve(strict=False)
    other_res = other_abs.resolve(strict=False)
    if _norm_str(cand_res) == _norm_str(other_res):
        return True
    return _same_existing(cand_abs, other_abs) or _same_existing(cand_res, other_res)


def _is_same_or_within(candidate: Path, directory: Path) -> bool:
    cand_abs = Path(os.path.abspath(candidate))
    dir_abs = Path(os.path.abspath(directory))
    cand_res = cand_abs.resolve(strict=False)
    dir_res = dir_abs.resolve(strict=False)

    for c_path, d_path in ((cand_abs, dir_abs), (cand_res, dir_res)):
        d_norm = _norm_str(d_path)
        if _norm_str(c_path) == d_norm or any(_norm_str(parent) == d_norm for parent in c_path.parents):
            return True

    if dir_abs.exists():
        for anc in (cand_abs, *cand_abs.parents, cand_res, *cand_res.parents):
            if _same_existing(anc, dir_abs):
                return True
    return False


def validate_json_output_path(
    json_out: Path,
    *,
    project: Path,
    logs: Optional[Path] = None,
    master_lock: Optional[Path] = None,
    input_files: Sequence[Path] = (),
) -> Path:
    """Validate ``--json`` target so it never writes into ``project`` or overwrites any input file/dir."""
    out = Path(json_out)
    proj = Path(project)
    if _is_same_or_within(out, proj):
        raise InvalidOutputTargetError(
            f"--json target {out} is inside the read-only project directory {proj}"
        )
    if logs is not None and _is_same_or_within(out, Path(logs)):
        raise InvalidOutputTargetError(
            f"--json target {out} is inside the --logs input directory {logs}"
        )
    if master_lock is not None and _is_same_path(out, Path(master_lock)):
        raise InvalidOutputTargetError(
            f"--json target {out} matches the master_lock input file {master_lock}"
        )
    for inp in input_files:
        if _is_same_path(out, Path(inp)):
            raise InvalidOutputTargetError(
                f"--json target {out} matches input file {inp}"
            )
    if out.exists() and out.is_dir():
        raise InvalidOutputTargetError(
            f"--json target {out} is an existing directory"
        )
    return out


def merge_spans(spans: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Merge overlapping/touching ``(start, end)`` spans into sorted disjoint intervals."""
    merged: List[List[float]] = []
    for a, b in sorted((float(x), float(y)) for x, y in spans if float(y) > float(x)):
        if not merged or a > merged[-1][1]:
            merged.append([a, b])
        else:
            merged[-1][1] = max(merged[-1][1], b)
    return [(seg[0], seg[1]) for seg in merged]


def subtract_spans(
    base: Sequence[Tuple[float, float]],
    cut: Sequence[Tuple[float, float]],
) -> List[Tuple[float, float]]:
    """Return disjoint intervals of ``base`` not covered by ``cut`` (`base \\ cut`)."""
    base_m = merge_spans(base)
    cut_m = merge_spans(cut)
    if not base_m or not cut_m:
        return base_m
    out: List[Tuple[float, float]] = []
    ci = 0
    n_cut = len(cut_m)
    for a, b in base_m:
        cur = a
        while ci < n_cut and cut_m[ci][1] <= cur:
            ci += 1
        j = ci
        while j < n_cut and cut_m[j][0] < b:
            ca, cb = cut_m[j]
            if ca > cur:
                out.append((cur, min(b, ca)))
            cur = max(cur, cb)
            if cur >= b:
                break
            j += 1
        if cur < b:
            out.append((cur, b))
    return out


def overlap_with_merged(span: Tuple[float, float], merged_disjoint: Sequence[Tuple[float, float]]) -> float:
    """Exact measure of ``span ∩ (⋃ merged_disjoint)`` where ``merged_disjoint`` is already disjoint."""
    s0, s1 = float(span[0]), float(span[1])
    if s1 <= s0 or not merged_disjoint:
        return 0.0
    tot = 0.0
    for a, b in merged_disjoint:
        if b <= s0:
            continue
        if a >= s1:
            break
        tot += max(0.0, min(s1, b) - max(s0, a))
    return tot


def _classify_stop_reason(raw: Any) -> str:
    """Map free-text ``stop_reason`` to a fixed enum so account IDs / wave names never leak."""
    if raw is None:
        return "NONE"
    low = str(raw).strip().lower()
    if not low or low == "none":
        return "NONE"
    if low in ("done", "ok", "completed", "complete"):
        return "DONE"
    if "halt" in low:
        return "HALTED"
    if "quota" in low or "daily_exceeded" in low or "provider_daily" in low:
        return "QUOTA_OUT"
    if "disk" in low or "low_disk" in low:
        return "LOW_DISK"
    if "outage" in low or "canary" in low:
        return "OUTAGE_CANARY"
    if "no account" in low or "all accounts" in low or "retired" in low:
        return "NO_ACCOUNTS"
    if "max_fail" in low or "failure" in low:
        return "MAX_FAILURES"
    if "stop" in low or "cancel" in low or "interrupt" in low:
        return "STOPPED"
    return "OTHER"


def sanitize_runner_states(logs: Optional[Path]) -> List[Dict[str, Any]]:
    """Convert ``bench_stages.runner_states(logs)`` into fixed enums and numeric counts only (zero free text)."""
    raw_runs = bench_stages.runner_states(logs)
    sanitized: List[Dict[str, Any]] = []
    for idx, r in enumerate(raw_runs, start=1):
        wall_val = bench_stages._num(r.get("wall_s"))
        accts_val = bench_stages._num(r.get("accounts"))
        busy_val = bench_stages._num(r.get("busy_s"))
        idle_val = bench_stages._num(r.get("idle_s"))
        idle_pct_val = bench_stages._num(r.get("idle_pct"))

        raw_counts = r.get("counts")
        clean_counts: Dict[str, int] = {}
        if isinstance(raw_counts, Mapping):
            by_upper: Dict[str, int] = {}
            for raw_k, raw_v in raw_counts.items():
                up_k = str(raw_k).strip().upper()
                if up_k not in _ALLOWED_COUNT_SET:
                    continue
                n = bench_stages._num(raw_v)
                if n is not None:
                    by_upper[up_k] = by_upper.get(up_k, 0) + int(n)
            for k in _ALLOWED_COUNT_KEYS:
                if k in by_upper:
                    clean_counts[k] = by_upper[k]

        raw_failed = r.get("waves_failed")
        waves_failed_count = len(raw_failed) if isinstance(raw_failed, list) else 0

        clean_codes_set = set()
        for code in r.get("intake_codes") or ():
            c_str = str(code or "").strip()
            if not c_str or c_str == "None":
                continue
            up = c_str.upper()
            clean_codes_set.add(up if up in _ALLOWED_INTAKE_CODES else "OTHER")

        sanitized.append({
            "run_index": idx,
            "wall_s": round(float(wall_val), 2) if wall_val is not None else None,
            "accounts": int(accts_val) if accts_val is not None else 0,
            "busy_s": round(float(busy_val), 1) if busy_val is not None else 0.0,
            "idle_s": round(float(idle_val), 1) if idle_val is not None else 0.0,
            "idle_pct": round(float(idle_pct_val), 1) if idle_pct_val is not None else 0.0,
            "stop_kind": _classify_stop_reason(r.get("stop_reason")),
            "waves_failed_count": int(waves_failed_count),
            "counts": clean_counts,
            "intake_codes": sorted(clean_codes_set),
        })
    return sanitized


def _timing_files(project: Path) -> List[Path]:
    """Root timings file (if any) followed by ``jobs/<job>/`` timings files in sorted path order.

    The lane producer writes its ``keyframes`` / ``videos`` / ``producer.*`` rows into the job dir, not the film root.
    """
    files: List[Path] = []
    try:
        files.append(bench_stages._timings_file(project))
    except SystemExit:
        pass
    jobs = Path(project) / "jobs"
    if jobs.is_dir():
        for jd in sorted(p for p in jobs.iterdir() if p.is_dir()):
            try:
                files.append(bench_stages._timings_file(jd))
            except SystemExit:
                continue
    return files


def _row_identity(r: Mapping[str, Any]) -> Tuple[Any, ...]:
    st, en = r.get("start"), r.get("end")
    if st is None and en is None:
        return (r.get("stage"), None, None, r.get("wall_s"))
    return (r.get("stage"), st, en)


def load_timing_rows(project: Path, since: Optional[str], until: Optional[str]) -> List[dict]:
    """Root ``timings.jsonl`` rows plus ``jobs/*/timings.jsonl`` rows; a job row identical to a root row counts once."""
    project = Path(project)
    files = _timing_files(project)
    if not files:
        bench_stages._timings_file(project)  # raises the standard "no timings" SystemExit
    rows: List[dict] = []
    seen_root: set = set()
    for f in files:
        is_root = f.parent == project
        part = bench_stages.load_rows(f.parent, since, until)
        for r in part:
            ident = _row_identity(r)
            if not is_root and ident in seen_root:
                continue
            rows.append(r)
            if is_root:
                seen_root.add(ident)
    return rows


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
    master_name = Path(str(doc.get("master_mp4") or "")).name
    loud_ok = doc.get("loudness_ok") if isinstance(doc.get("loudness_ok"), bool) else None
    stem_ok = doc.get("stem_ok") if isinstance(doc.get("stem_ok"), bool) else None
    meta = {
        "lock_file": str(lock_path),
        "master_mp4": master_name,
        "duration_s": round(float(dur), 3),
        "shots_in_master": len(shot_tl),
        "loudness_ok": loud_ok,
        "stem_ok": stem_ok,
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


def _filter_rows_strict_window(
    rows: Sequence[dict],
    since: Optional[str],
    until: Optional[str],
) -> List[dict]:
    """Enforce ``since`` / ``until`` even on rows missing ``start`` or ``end`` in ``bench_stages.load_rows``."""
    if not since and not until:
        return list(rows)
    lo = bench_stages._ts(since) if since else None
    hi = bench_stages._ts(until) if until else None
    kept: List[dict] = []
    for r in rows:
        span, _ = _row_span(r)
        if span is None:
            # Without timestamps, a row cannot be placed inside an explicit [since, until] window.
            continue
        if lo is not None and span[0] < lo:
            continue
        if hi is not None and span[1] > hi:
            continue
        kept.append(r)
    return kept


def classify_row(
    r: Mapping[str, Any],
    ledger_idx: Mapping[str, Mapping[str, bool]],
    state: Dict[str, Any],
) -> Tuple[str, str]:
    """Classify one timing row into ``('first_pass' | 'rework', source_field)``."""
    stage = str(r.get("stage") or "?").strip()
    wave_id = str(r.get("wave_id") or "").strip()
    batch_or_job = str(r.get("batch_id") or r.get("job") or "").strip()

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

    if stage in _REWORK_STAGE_EXACT or _REWORK_STAGE_RE.search(stage):
        return "rework", "row.stage"

    if take_num == 1 and (shot_ver in (None, 1)):
        return "first_pass", "row.take_index"

    # A runner retry of a failed stage keeps the same wave_id and writes no new ledger send, so the ledger still says
    # "take 1". Track failures before the ledger lookup so such a retry is rework, not first pass.
    fail_key = (stage, wave_id) if wave_id else (stage, "__singleton__")
    was_failed = state["failed_keys"].get(fail_key, False)
    if bench_stages.is_failure(dict(r)):
        if wave_id or not stage.startswith(("lane_", "intake_", "qc_")):
            state["failed_keys"][fail_key] = True

    by_batch = ledger_idx.get("by_batch") or {}
    by_wave = ledger_idx.get("by_wave") or {}
    batch_verdict = _match_batch_rework(batch_or_job, by_batch)
    if batch_verdict is not None:
        if not batch_verdict and was_failed:
            return "rework", "retry_after_failure"
        return ("rework" if batch_verdict else "first_pass"), "film_send_ledger.batch_id"
    if wave_id and wave_id in by_wave:
        if not by_wave[wave_id] and was_failed:
            return "rework", "retry_after_failure"
        return ("rework" if by_wave[wave_id] else "first_pass"), "film_send_ledger.wave_id"

    if wave_id and _REWORK_WAVE_RE.search(wave_id):
        return "rework", "row.wave_id"

    if stage in ("assemble", "deliver"):
        cnt = state["post_counts"].get(stage, 0) + 1
        state["post_counts"][stage] = cnt
        if cnt > 1:
            return "rework", f"repeat_{stage}"

    if was_failed:
        return "rework", "retry_after_failure"

    return "first_pass", "default_first_pass"


_SENSITIVE_STAGE_RE = re.compile(r"(?i)account|acc_|@|e-?mail|cookie|profile|token|lease")
REDACTED_STAGE = "note_redacted"


def _redact_stage(r: Mapping[str, Any]) -> Mapping[str, Any]:
    """Free-text stage names reach the report verbatim; replace any that name accounts or identities."""
    stage = str(r.get("stage") or "")
    if not _SENSITIVE_STAGE_RE.search(stage):
        return r
    out = dict(r)
    out["stage"] = REDACTED_STAGE
    return out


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
    raw_rows = load_timing_rows(project, since, until)
    rows = [_redact_stage(r) for r in _filter_rows_strict_window(raw_rows, since, until)]
    lock_path = find_master_lock(project, explicit=master_lock)
    accepted_s, lock_meta = read_accepted_screen_seconds(lock_path)
    # Same rule as `cmd_deliver`: only an explicit True passes each gate; a failed or missing gate is not delivery-ready.
    # Mirrors `MasterAssembler.delivery_gate_failures` (not imported: this tool runs without `src` on the path).
    gate_failures = [
        name
        for name, ok in (("loudness", lock_meta.get("loudness_ok")), ("stem null-sum", lock_meta.get("stem_ok")))
        if ok is not True
    ]
    delivery_ready = not gate_failures
    if not delivery_ready:
        accepted_s = 0.0
    ledger_idx = _load_ledger_rework_index(project)

    has_atomic_lane_rows = any(
        str(r.get("stage") or "").strip() != "lane_run"
        and str(r.get("stage") or "").strip().startswith("lane_")
        for r in rows
    )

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
    lane_run_entries: List[Tuple[dict, str, str, Optional[Tuple[float, float]], float]] = []
    rework_qc_parent_spans: List[Tuple[float, float]] = []
    measured_rows = 0

    for r in rows:
        stage = str(r.get("stage") or "?").strip()
        bucket, src = classify_row(r, ledger_idx, cls_state)
        span, extra_w = _row_span(r)
        if (span is not None and span[1] > span[0]) or extra_w > 0.0:
            measured_rows += 1

        if stage == "lane_run" and has_atomic_lane_rows:
            lane_run_entries.append((r, bucket, src, span, extra_w))
            continue

        atomic_rows.append(r)
        if bucket == "rework" and span is not None and stage in ("lane_qc_async", "intake_qc", "lane_intake"):
            rework_qc_parent_spans.append(span)
        preliminary.append((r, bucket, src, span, extra_w))

    # Union parent QC spans first so overlapping `lane_qc_async` + `intake_qc` never double-count overlap.
    merged_rework_qc_parents = merge_spans(rework_qc_parent_spans)

    def _inside_rework_qc_parent(sp: Tuple[float, float]) -> bool:
        dur = sp[1] - sp[0]
        if dur <= 0.0:
            return False
        ov = overlap_with_merged(sp, merged_rework_qc_parents)
        return (ov / dur) >= 0.5

    # Pre-merge parent `lane_intake` and `lane_producer` intervals so only the truly nested portion of
    # `intake_*` / `producer.*` substeps is excluded from `top_5_time_sinks`; standalone runs remain visible.
    parent_intake_spans = merge_spans(
        sp for r, _b, _s, sp, _ew in preliminary
        if sp is not None and str(r.get("stage") or "").strip() == "lane_intake"
    )
    parent_producer_spans = merge_spans(
        sp for r, _b, _s, sp, _ew in preliminary
        if sp is not None and str(r.get("stage") or "").strip() == "lane_producer"
    )
    has_unanchored_intake_parent = any(
        sp is None and ew > 0.0 and str(r.get("stage") or "").strip() == "lane_intake"
        for r, _b, _s, sp, ew in preliminary
    )
    has_unanchored_producer_parent = any(
        sp is None and ew > 0.0 and str(r.get("stage") or "").strip() == "lane_producer"
        for r, _b, _s, sp, ew in preliminary
    )

    atomic_lane_fp_spans: List[Tuple[float, float]] = []
    atomic_lane_rw_spans: List[Tuple[float, float]] = []

    for r, bucket, src, span, extra_w in preliminary:
        stage = str(r.get("stage") or "?").strip()
        if (
            stage == "qc_audit"
            and bucket == "first_pass"
            and src == "default_first_pass"
            and span is not None
            and merged_rework_qc_parents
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
                if stage.startswith("lane_"):
                    atomic_lane_fp_spans.append(span)
            else:
                rework_spans.append(span)
                stage_rw_spans[stage].append(span)
                if stage.startswith("lane_"):
                    atomic_lane_rw_spans.append(span)
        elif extra_w > 0.0:
            stage_unanchored[stage] += extra_w
            if bucket == "first_pass":
                unanchored_first_s += extra_w
                stage_fp_unanchored[stage] += extra_w
            else:
                unanchored_rework_s += extra_w
                stage_rw_unanchored[stage] += extra_w

        kind = str(r.get("kind") or "").strip().lower()
        sink_key = f"{stage}[{kind}]" if kind in _ALLOWED_SINK_KINDS and stage.startswith("lane_") else stage
        parent_for_substep: Optional[List[Tuple[float, float]]] = None
        has_unanchored_parent = False
        if stage.startswith("intake_"):
            parent_for_substep = parent_intake_spans
            has_unanchored_parent = has_unanchored_intake_parent
        elif stage.startswith("producer."):
            parent_for_substep = parent_producer_spans
            has_unanchored_parent = has_unanchored_producer_parent

        if parent_for_substep is not None:
            if span is not None:
                uncovered_sub = subtract_spans([span], parent_for_substep)
                uncovered_dur = sum(b - a for a, b in uncovered_sub)
                if uncovered_dur > 1e-6:
                    sink_counts[sink_key] += 1
                    if bench_stages.is_failure(r):
                        sink_failures[sink_key] += 1
                    sink_sum[sink_key] += uncovered_dur
                    sink_spans[sink_key].extend(uncovered_sub)
            elif extra_w > 0.0 and not has_unanchored_parent:
                sink_counts[sink_key] += 1
                if bench_stages.is_failure(r):
                    sink_failures[sink_key] += 1
                sink_sum[sink_key] += extra_w
                sink_unanchored[sink_key] += extra_w
        else:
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

    # Keep `lane_run` wrapper spans in the total wall union (THROUGHPUT_PLAN.md:156-157):
    # atomic rows only refine per-stage shares and never shrink total wall time.
    non_lr_fp_merged = merge_spans(first_pass_spans)
    non_lr_rw_merged = merge_spans(rework_spans)
    non_lr_all_merged = merge_spans(non_lr_fp_merged + non_lr_rw_merged)
    atomic_lane_all = merge_spans(atomic_lane_fp_spans + atomic_lane_rw_spans)
    atomic_lane_union_s = bench_stages.union_s(atomic_lane_all)

    for _r, lr_bucket, _lr_src, lr_span, lr_extra_w in lane_run_entries:
        if lr_span is not None:
            all_spans.append(lr_span)
            lr_st, lr_en = lr_span
            uncovered = subtract_spans([lr_span], non_lr_all_merged)
            if not uncovered:
                continue
            if lr_bucket == "rework":
                rework_spans.extend(uncovered)
            else:
                ov_fp = [sp for sp in non_lr_fp_merged if sp[0] < lr_en and sp[1] > lr_st]
                ov_rw = [sp for sp in non_lr_rw_merged if sp[0] < lr_en and sp[1] > lr_st]
                if not ov_rw:
                    first_pass_spans.extend(uncovered)
                elif not ov_fp:
                    rework_spans.extend(uncovered)
                else:
                    fp_phase_end = max(min(lr_en, sp[1]) for sp in ov_fp)
                    has_trailing_rw = any(sp[1] > fp_phase_end for sp in ov_rw)
                    for g_st, g_en in uncovered:
                        if has_trailing_rw and g_st >= fp_phase_end:
                            rework_spans.append((g_st, g_en))
                        elif has_trailing_rw and g_en > fp_phase_end:
                            first_pass_spans.append((g_st, fp_phase_end))
                            rework_spans.append((fp_phase_end, g_en))
                        else:
                            first_pass_spans.append((g_st, g_en))
        elif lr_extra_w > 0.0:
            uncovered_w = max(0.0, lr_extra_w - atomic_lane_union_s)
            if lr_bucket == "rework":
                unanchored_rework_s += uncovered_w
            else:
                unanchored_first_s += uncovered_w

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
    no_data = bool(len(rows) == 0 or measured_rows == 0 or total_wall_s <= 0.0)
    status_reason = ""
    if not delivery_ready:
        status = "MASTER_NOT_DELIVERY_READY"
        status_reason = (
            "master is not delivery-ready: " + " and ".join(gate_failures)
            + " gate failed or not checked (cmd_deliver would refuse it); accepted_screen_s counted as 0"
        )
    else:
        status = "NO_DATA" if no_data else "OK"

    if no_data or not delivery_ready:
        first_pass_ratio: Optional[float] = None
        rework_union_ratio: Optional[float] = None
        rework_added_ratio: Optional[float] = None
        total_ratio: Optional[float] = None
        meets_gate_15 = False
        meets_target_10 = False
    else:
        first_pass_ratio = round(first_pass_wall_s / accepted_s, 2)
        rework_union_ratio = round(rework_union_s / accepted_s, 2)
        rework_added_ratio = round(rework_added_s / accepted_s, 2)
        total_ratio = round(total_wall_s / accepted_s, 2)
        meets_gate_15 = bool((total_wall_s / accepted_s) <= PHASE5_GATE_INITIAL)
        meets_target_10 = bool((total_wall_s / accepted_s) <= TARGET_MAX_RATIO)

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
        "status": status,
        "status_reason": status_reason,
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
            "status": status,
            "first_pass": first_pass_ratio,
            "rework_union": rework_union_ratio,
            "rework_added": rework_added_ratio,
            "total": total_ratio,
            "target_range": [TARGET_MIN_RATIO, TARGET_MAX_RATIO],
            "phase5_gates": [PHASE5_GATE_INITIAL, PHASE5_GATE_FINAL],
            "meets_gate_15": meets_gate_15,
            "meets_target_10": meets_target_10,
        },
        "stage_shares": stage_shares,
        "top_5_time_sinks": top_5_sinks,
        "runs": sanitize_runner_states(logs),
    }


def format_report_text(rep: Mapping[str, Any]) -> str:
    wm = rep["wall_min"]
    ratio = rep["wall_min_per_film_min"]
    if rep.get("status") == "NO_DATA" or ratio.get("total") is None:
        gate_str = "NO_DATA" if rep.get("status") != "MASTER_NOT_DELIVERY_READY" else "MASTER_NOT_DELIVERY_READY"
        fp_str = "     n/a"
        rw_str = "     n/a"
        tot_str = "     n/a"
    else:
        gate_str = (
            "PASS <=10 target"
            if ratio["meets_target_10"]
            else ("PASS <=15 gate (above 5-10 target)" if ratio["meets_gate_15"] else "ABOVE 15 gate")
        )
        fp_str = f"  {ratio['first_pass']:6.2f}"
        rw_str = f" +{ratio['rework_added']:6.2f}"
        tot_str = f"  {ratio['total']:6.2f}"

    lines = [
        f"Project: {rep['project']}  [status: {rep.get('status', 'OK')}]",
        f"Accepted master: {rep['accepted_screen_s']:.2f} s ({rep['accepted_film_min']:.2f} film min)"
        f"  [lock: {rep['master_lock']['master_mp4'] or rep['master_lock']['lock_file']}]",
        f"Calendar span: {rep['calendar_span_s'] / 60.0:.2f} min  |  Union wall (preprod->delivery): {wm['total']:.2f} min",
        "",
        "Throughput (Owner metric — target 5-10 wall min / film min; Phase 5 gates 15 -> 10):",
        f"  First pass : {wm['first_pass']:8.2f} wall min  ->{fp_str} wall min / film min",
        f"  Rework     : {wm['rework_added']:8.2f} wall min  ->{rw_str} wall min / film min"
        f"  (rework union {wm['rework_union']:.2f} min)",
        f"  Total      : {wm['total']:8.2f} wall min  ->{tot_str} wall min / film min  [{gate_str}]",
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

    if args.json is not None:
        try:
            validate_json_output_path(
                args.json,
                project=args.project,
                logs=args.logs,
                master_lock=args.master_lock,
            )
        except InvalidOutputTargetError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        timings_paths = _timing_files(Path(args.project))
        if not timings_paths:
            bench_stages._timings_file(args.project)
        lock_path = find_master_lock(args.project, explicit=args.master_lock)
    except SystemExit:
        raise

    if args.json is not None:
        extra_inputs = [*timings_paths, lock_path]
        ledger_path = Path(args.project) / "film_send_ledger.json"
        if ledger_path.exists():
            extra_inputs.append(ledger_path)
        if args.logs is not None and Path(args.logs).is_dir():
            extra_inputs.extend(sorted(Path(args.logs).rglob("runner_state.json")))
        try:
            validate_json_output_path(
                args.json,
                project=args.project,
                logs=args.logs,
                master_lock=lock_path,
                input_files=extra_inputs,
            )
        except InvalidOutputTargetError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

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
        # P1-2: write a new file and replace the name, never write through it. An existing --json path can be a
        # hardlink / symlink alias of an asset the guard does not list; os.replace swaps the directory entry only.
        # The temp file is created exclusively (mkstemp, O_EXCL): never an existing entry or an alias planted there.
        fd, tmp_name = tempfile.mkstemp(dir=str(args.json.parent), prefix=f".{args.json.name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(rep, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, args.json)
        finally:
            tmp.unlink(missing_ok=True)   # ours (mkstemp made it); already gone after the replace
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
