"""Deterministic EDL (Edit Decision List) lock & staleness checker (Audit G15).

Binds the exact ordered shot sequence, clip SHA-256 hashes, and trim windows `[trim_in_s, trim_out_s]`
into a single `edl_sha256` digest so recuts, re-orderings, trim shifts, or silent clip swaps
cannot pass under a stale dailies/scene/master review.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

EDL_LOCK_NAME = "edl_lock.json"
EDL_REVIEW_LOCK_NAME = "edl_review_lock.json"
EDL_SCHEMA_VERSION = 1


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _finite_num(val: Any) -> Optional[float]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def resolve_shot_trim(
    shot: Optional[Mapping[str, Any]],
    qc_rec: Optional[Mapping[str, Any]],
    *,
    master_dur: Optional[float] = None,
) -> Tuple[Optional[float], Optional[float], bool]:
    """Single source of truth for shot trim resolution matching MasterAssembler (R4-C04):
    1. metrics.trim_window (if present; non-dict/malformed/non-positive -> malformed=True)
    2. [0.0, target_trim_duration_s] (never shifted by recommended_trim when target_trim exists!)
    3. recommended_trim [t0, t1] (only when neither trim_window nor target_trim_duration_s is set)
    If master_dur is provided and > 0, caps trim_out_s at trim_in_s + master_dur."""
    shot_m = shot if isinstance(shot, Mapping) else {}
    rec_m = qc_rec if isinstance(qc_rec, Mapping) else {}
    metrics = rec_m.get("metrics") if isinstance(rec_m.get("metrics"), Mapping) else {}
    tw_raw = metrics.get("trim_window")
    t_in: Optional[float] = None
    t_out: Optional[float] = None
    malformed = False

    if tw_raw is not None:
        if not isinstance(tw_raw, Mapping):
            return None, None, True
        if "trim_out_s" in tw_raw or "trim_in_s" in tw_raw:
            raw_in = _finite_num(tw_raw.get("trim_in_s", 0.0))
            raw_out = _finite_num(tw_raw.get("trim_out_s"))
            if raw_in is None or raw_out is None or raw_in < 0.0 or raw_out <= raw_in:
                return None, None, True
            t_in, t_out = round(raw_in, 3), round(raw_out, 3)

    if t_in is None:
        tgt = _finite_num(shot_m.get("target_trim_duration_s"))
        if tgt is not None and tgt > 0.0:
            t_in, t_out = 0.0, round(tgt, 3)
        elif "recommended_trim" in rec_m and rec_m.get("recommended_trim") is not None:
            rt = rec_m.get("recommended_trim")
            if not isinstance(rt, (list, tuple)) or len(rt) != 2:
                return None, None, True
            rt0, rt1 = _finite_num(rt[0]), _finite_num(rt[1])
            if rt0 is None or rt1 is None or rt0 < 0.0 or rt1 <= rt0:
                return None, None, True
            t_in, t_out = round(rt0, 3), round(rt1, 3)

    md = _finite_num(master_dur)
    if md is not None and md > 0.0:
        if t_in is None:
            t_in, t_out = 0.0, round(md, 3)
        elif t_out is not None:
            t_out = round(min(t_out, t_in + md), 3)
            if t_out <= t_in:
                return None, None, True
    return t_in, t_out, malformed


def _extract_trim_window(
    shot: Mapping[str, Any],
    qc_rec: Optional[Mapping[str, Any]],
) -> tuple[Optional[float], Optional[float]]:
    """Mirror MasterAssembler.assemble_project trim precedence via resolve_shot_trim."""
    t_in, t_out, malformed = resolve_shot_trim(shot, qc_rec)
    if malformed:
        return None, None
    return t_in, t_out


def compute_edl(
    shots: Sequence[Mapping[str, Any]],
    clip_paths_by_shot: Mapping[str, Any],
    qc_reports: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute a deterministic EDL manifest and `edl_sha256` from ordered shots, clips, and trim windows."""
    qc_map = qc_reports if isinstance(qc_reports, Mapping) else {}
    entries: List[Dict[str, Any]] = []
    for idx, sh in enumerate(shots):
        if not isinstance(sh, Mapping):
            continue
        sid = str(sh.get("shot_id") or "").strip()
        if not sid:
            continue
        raw_p = clip_paths_by_shot.get(sid)
        clip_p = Path(raw_p) if raw_p else None
        clip_sha = _file_sha256(clip_p) if (clip_p and clip_p.is_file()) else None
        qc_rec = qc_map.get(sid) if isinstance(qc_map.get(sid), Mapping) else None
        t_in, t_out = _extract_trim_window(sh, qc_rec)
        tgt_raw = sh.get("target_trim_duration_s")
        tgt_val = round(float(tgt_raw), 3) if isinstance(tgt_raw, (int, float)) and not isinstance(tgt_raw, bool) else None
        sf_raw = sh.get("speed_factor")
        sf_val = round(float(sf_raw), 3) if isinstance(sf_raw, (int, float)) and not isinstance(sf_raw, bool) else 1.0
        entries.append({
            "order": idx + 1,
            "shot_id": sid,
            "scene_id": str(sh.get("scene_id") or ""),
            "location": str(sh.get("location") or ""),
            "clip_name": clip_p.name if clip_p else None,
            "clip_sha256": clip_sha,
            "trim_in_s": t_in,
            "trim_out_s": t_out,
            "target_trim_duration_s": tgt_val,
            "speed_factor": sf_val,
        })
    canonical = json.dumps(entries, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    edl_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "schema_version": EDL_SCHEMA_VERSION,
        "shot_count": len(entries),
        "edl_sha256": edl_sha,
        "entries": entries,
    }


def check_edl_staleness(
    recorded_edl: Optional[Mapping[str, Any]],
    current_edl: Mapping[str, Any],
) -> Dict[str, Any]:
    """Compare a previously reviewed/locked EDL against the current EDL and report exact drift."""
    cur_sha = str(current_edl.get("edl_sha256") or "")
    if not isinstance(recorded_edl, Mapping) or not recorded_edl.get("edl_sha256"):
        return {
            "stale": True,
            "reason": "NO_RECORDED_EDL",
            "recorded_sha256": None,
            "current_sha256": cur_sha,
            "changed_shots": [],
        }
    rec_sha = str(recorded_edl.get("edl_sha256") or "")
    if rec_sha == cur_sha:
        return {
            "stale": False,
            "reason": "MATCH",
            "recorded_sha256": rec_sha,
            "current_sha256": cur_sha,
            "changed_shots": [],
        }
    rec_by_sid = {
        str(e.get("shot_id")): e
        for e in (recorded_edl.get("entries") or [])
        if isinstance(e, Mapping) and e.get("shot_id")
    }
    cur_by_sid = {
        str(e.get("shot_id")): e
        for e in (current_edl.get("entries") or [])
        if isinstance(e, Mapping) and e.get("shot_id")
    }
    changed = sorted(
        sid for sid in (set(rec_by_sid) | set(cur_by_sid))
        if rec_by_sid.get(sid) != cur_by_sid.get(sid)
    )
    return {
        "stale": True,
        "reason": "EDL_MODIFIED",
        "recorded_sha256": rec_sha,
        "current_sha256": cur_sha,
        "changed_shots": changed,
    }


def write_edl_lock(out_dir: Path, edl_doc: Mapping[str, Any]) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / EDL_LOCK_NAME
    p.write_text(json.dumps(dict(edl_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def load_reviewed_edl(project_dir: Path) -> Optional[Dict[str, Any]]:
    """Load an approved/reviewed EDL lock if present. Fail closed (raise ValueError) on non-object JSON."""
    pdir = Path(project_dir)
    for cand in (pdir / EDL_REVIEW_LOCK_NAME, pdir / "MASTER_OUTPUT" / EDL_REVIEW_LOCK_NAME):
        if cand.is_file():
            doc = json.loads(cand.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError(f"Reviewed EDL lock {cand.name} must be a JSON object, got {type(doc).__name__}")
            return doc
    return None


def verify_master_timeline(
    edl_doc: Mapping[str, Any],
    master_lock_doc: Mapping[str, Any],
    *,
    tolerance_s: float = 0.35,
) -> Dict[str, Any]:
    """Compare expected EDL shot order, resolved durations, start/end contiguity, trim windows, speed, and clip hashes
    against master_lock.json strictly (P0-B / R4-C02: missing/malformed duration or metadata fails closed)."""
    edl_entries = [e for e in (edl_doc.get("entries") or []) if isinstance(e, Mapping) and e.get("shot_id")]
    exp_ids = [str(e["shot_id"]) for e in edl_entries]
    tl = master_lock_doc.get("shot_timeline") if isinstance(master_lock_doc, Mapping) else None
    if not isinstance(tl, list) or not tl:
        return {"ok": False, "reason": "NO_MASTER_TIMELINE", "expected_ids": exp_ids, "actual_ids": []}
    if any(not isinstance(r, Mapping) or not r.get("shot_id") for r in tl):
        return {"ok": False, "reason": "MALFORMED_TIMELINE_ROW", "expected_ids": exp_ids, "actual_ids": []}
    tl_rows = list(tl)
    act_ids = [str(r["shot_id"]) for r in tl_rows]
    if exp_ids != act_ids:
        return {"ok": False, "reason": "TIMELINE_MISMATCH", "expected_ids": exp_ids, "actual_ids": act_ids}
    mismatches: List[Dict[str, Any]] = []
    prev_end_s: Optional[float] = None
    for idx_r, (e, r) in enumerate(zip(edl_entries, tl_rows)):
        sid = str(e["shot_id"])
        t_in, t_out = _finite_num(e.get("trim_in_s")), _finite_num(e.get("trim_out_s"))
        sf_raw = _finite_num(e.get("speed_factor"))
        sf_val = sf_raw if (sf_raw is not None and sf_raw >= 1.0) else 1.0
        exp_dur: Optional[float] = None
        if t_in is not None and t_out is not None and t_out > t_in:
            exp_dur = round((t_out - t_in) / sf_val, 3)
        else:
            tgt_v = _finite_num(e.get("target_trim_duration_s"))
            if tgt_v is not None and tgt_v > 0.0:
                exp_dur = round(tgt_v / sf_val, 3)

        dur_num: Optional[float] = None
        if "duration_s" not in r:
            mismatches.append({"shot_id": sid, "field": "duration_s", "reason": "MISSING_DURATION"})
        else:
            dur_num = _finite_num(r.get("duration_s"))
            if dur_num is None or dur_num <= 0.0:
                mismatches.append({"shot_id": sid, "field": "duration_s", "reason": "INVALID_DURATION", "actual": r.get("duration_s")})
        start_num: Optional[float] = None
        if "start_s" not in r:
            mismatches.append({"shot_id": sid, "field": "start_s", "reason": "MISSING_START_S"})
        else:
            start_num = _finite_num(r.get("start_s"))
            if start_num is None or start_num < 0.0:
                mismatches.append({"shot_id": sid, "field": "start_s", "reason": "INVALID_START_S", "actual": r.get("start_s")})
        end_num: Optional[float] = None
        if "end_s" not in r:
            mismatches.append({"shot_id": sid, "field": "end_s", "reason": "MISSING_END_S"})
        else:
            end_num = _finite_num(r.get("end_s"))
            if end_num is None or end_num <= 0.0:
                mismatches.append({"shot_id": sid, "field": "end_s", "reason": "INVALID_END_S", "actual": r.get("end_s")})
        span_dur: Optional[float] = None
        if start_num is not None and end_num is not None:
            if end_num <= start_num:
                mismatches.append({"shot_id": sid, "field": "start_end", "reason": "NON_POSITIVE_SPAN", "start_s": start_num, "end_s": end_num})
            else:
                span_dur = round(end_num - start_num, 3)
                if dur_num is not None and abs(span_dur - dur_num) > tolerance_s:
                    mismatches.append({
                        "shot_id": sid, "field": "duration_s", "reason": "START_END_DURATION_CONFLICT",
                        "duration_s": round(dur_num, 3), "span_s": span_dur,
                    })
        act_dur = round(dur_num, 3) if (dur_num is not None and dur_num > 0.0) else span_dur
        if act_dur is not None and exp_dur is not None and abs(act_dur - exp_dur) > tolerance_s:
            mismatches.append({"shot_id": sid, "field": "duration_s", "expected": exp_dur, "actual": act_dur})

        # Timeline contiguity checks (R4-C02 / R5-C02: first shot must start at ~0s; later shots must abut previous end_s)
        if start_num is not None:
            if idx_r == 0 and abs(start_num - 0.0) > tolerance_s:
                mismatches.append({"shot_id": sid, "field": "start_s", "reason": "NONZERO_INITIAL_START", "expected": 0.0, "actual": start_num})
            elif idx_r > 0 and prev_end_s is not None:
                if start_num < prev_end_s - 1.5 or start_num > prev_end_s + tolerance_s:
                    mismatches.append({
                        "shot_id": sid, "field": "start_s", "reason": "TIMELINE_DISCONTINUITY",
                        "prev_end_s": round(prev_end_s, 3), "actual": start_num,
                    })
        if end_num is not None:
            prev_end_s = end_num
        elif start_num is not None and act_dur is not None:
            prev_end_s = start_num + act_dur
        elif prev_end_s is not None and act_dur is not None:
            prev_end_s = prev_end_s + act_dur
        else:
            prev_end_s = None

        # Verify canonical 7-field timeline schema independently of EDL metadata availability (R5-C02 / R6-C01):
        # clip_sha256 (canonical key only, never sha256 alias), trim_in_s, trim_out_s (with trim_out_s > trim_in_s), speed_factor.
        exp_sha = str(e.get("clip_sha256") or "").strip().lower()
        if "clip_sha256" not in r:
            mismatches.append({"shot_id": sid, "field": "clip_sha256", "reason": "MISSING_CLIP_SHA256", "expected": exp_sha or None})
        else:
            raw_sha = r.get("clip_sha256")
            if not (isinstance(raw_sha, str) and len(raw_sha.strip()) == 64 and all(c in "0123456789abcdef" for c in raw_sha.strip().lower())):
                mismatches.append({"shot_id": sid, "field": "clip_sha256", "reason": "INVALID_CLIP_SHA256", "actual": raw_sha})
            elif exp_sha and raw_sha.strip().lower() != exp_sha:
                mismatches.append({"shot_id": sid, "field": "clip_sha256", "expected": exp_sha, "actual": raw_sha.strip().lower()})
        row_meta_vals: Dict[str, Optional[float]] = {}
        for fld in ("trim_in_s", "trim_out_s", "speed_factor"):
            ev = _finite_num(e.get(fld))
            if fld not in r:
                mismatches.append({"shot_id": sid, "field": fld, "reason": "MISSING_META_FIELD", "expected": ev})
            else:
                rv = _finite_num(r.get(fld))
                if rv is None or (fld == "speed_factor" and rv <= 0.0) or (fld != "speed_factor" and rv < 0.0):
                    mismatches.append({"shot_id": sid, "field": fld, "reason": "INVALID_META_TYPE", "actual": r.get(fld)})
                else:
                    row_meta_vals[fld] = rv
                    if ev is not None and abs(rv - ev) > 0.15:
                        mismatches.append({"shot_id": sid, "field": fld, "expected": ev, "actual": rv})
        _r_tin, _r_tout = row_meta_vals.get("trim_in_s"), row_meta_vals.get("trim_out_s")
        _r_sf = row_meta_vals.get("speed_factor")
        if _r_tin is not None and _r_tout is not None:
            if _r_tout <= _r_tin:
                mismatches.append({
                    "shot_id": sid, "field": "trim_window", "reason": "NON_POSITIVE_TRIM_WINDOW",
                    "trim_in_s": _r_tin, "trim_out_s": _r_tout,
                })
            elif _r_sf is not None and act_dur is not None:
                _trim_scaled_dur = (_r_tout - _r_tin) / _r_sf
                if abs(_trim_scaled_dur - act_dur) > max(tolerance_s, 0.5):
                    mismatches.append({
                        "shot_id": sid, "field": "trim_window", "reason": "TRIM_SPEED_DURATION_CONFLICT",
                        "trim_in_s": _r_tin, "trim_out_s": _r_tout, "speed_factor": _r_sf,
                        "expected_dur_s": round(_trim_scaled_dur, 3), "actual_dur_s": act_dur,
                    })
    if mismatches:
        return {
            "ok": False,
            "reason": "TIMELINE_DURATION_OR_META_MISMATCH",
            "expected_ids": exp_ids,
            "actual_ids": act_ids,
            "mismatches": mismatches,
        }
    return {"ok": True, "reason": "MATCH", "expected_ids": exp_ids, "actual_ids": act_ids}


def validate_master_timeline_schema(master_lock: Mapping[str, Any], tolerance_s: float = 0.35) -> Dict[str, Any]:
    """Validate canonical 7-field shot_timeline schema even when no EDL is available (R6-C01 / R6-C02)."""
    tl = master_lock.get("shot_timeline") if isinstance(master_lock, Mapping) else None
    if not isinstance(tl, list) or not tl:
        return {"ok": False, "reason": "MASTER_TIMELINE_MISSING"}
    synth_entries = [
        {"shot_id": str(r.get("shot_id") or "")}
        for r in tl
        if isinstance(r, Mapping) and str(r.get("shot_id") or "")
    ]
    if len(synth_entries) != len(tl):
        return {"ok": False, "reason": "MASTER_TIMELINE_MALFORMED_ROW"}
    return verify_master_timeline({"entries": synth_entries}, master_lock, tolerance_s=tolerance_s)
