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
    master_output_dir: Optional[Path] = None,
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
    master_dur_num: Optional[float] = None
    if "duration_s" in master_lock_doc:
        master_dur_num = _finite_num(master_lock_doc.get("duration_s"))
        if master_dur_num is None or master_dur_num <= 0.0:
            mismatches.append({
                "shot_id": exp_ids[0], "field": "master_duration_s",
                "reason": "INVALID_MASTER_DURATION", "actual": master_lock_doc.get("duration_s"),
            })
            master_dur_num = None

    expected_initial_start = 0.0
    has_ot_s = "opening_title_s" in master_lock_doc and master_lock_doc.get("opening_title_s") is not None
    has_ot_slate = "opening_title_slate" in master_lock_doc and master_lock_doc.get("opening_title_slate") is not None
    if has_ot_s or has_ot_slate:
        if master_dur_num is None and "duration_s" not in master_lock_doc:
            mismatches.append({
                "shot_id": exp_ids[0], "field": "master_duration_s",
                "reason": "MISSING_MASTER_DURATION",
            })
        slate = master_lock_doc.get("opening_title_slate")
        ot_num = _finite_num(master_lock_doc.get("opening_title_s")) if has_ot_s else None
        if not isinstance(slate, Mapping):
            mismatches.append({
                "shot_id": exp_ids[0], "field": "opening_title_slate",
                "reason": "OPENING_TITLE_UNVERIFIED", "actual": slate,
            })
        else:
            sl_name = str(slate.get("filename") or "").strip()
            sl_sha = str(slate.get("sha256") or "").strip()
            sl_dur = _finite_num(slate.get("duration_s"))
            sl_sha_ok = (
                isinstance(slate.get("sha256"), str)
                and slate["sha256"] == sl_sha.lower()
                and len(sl_sha) == 64
                and all(ch in "0123456789abcdef" for ch in sl_sha)
            )
            master_sha_l = str(master_lock_doc.get("sha256") or "").strip().lower()
            shot_shas = {
                str(r.get("clip_sha256") or "").strip().lower()
                for r in tl_rows
                if isinstance(r.get("clip_sha256"), str)
            }
            if (
                sl_name != "00_opening_title.mp4"
                or not sl_sha_ok
                or sl_dur is None
                or sl_dur <= 0.0
                or sl_dur > 6.0
                or (ot_num is not None and abs(ot_num - sl_dur) > 0.15)
                or (has_ot_s and ot_num is None)
            ):
                mismatches.append({
                    "shot_id": exp_ids[0], "field": "opening_title_s",
                    "reason": "INVALID_OPENING_TITLE_SLATE", "actual": dict(slate),
                })
            elif master_sha_l and sl_sha == master_sha_l:
                mismatches.append({
                    "shot_id": exp_ids[0], "field": "opening_title_slate",
                    "reason": "OPENING_TITLE_SLATE_ALIASES_MASTER",
                })
            elif sl_sha in shot_shas:
                mismatches.append({
                    "shot_id": exp_ids[0], "field": "opening_title_slate",
                    "reason": "OPENING_TITLE_SLATE_ALIASES_CLIP",
                })
            else:
                # R2-H07 / R3-M04: fail closed unless normalized_clips_dir is a trusted normalized_clips dir inside
                # the master output tree (when master_abs is known) and 00_opening_title.mp4 SHA-256 matches on disk!
                ncd_raw = master_lock_doc.get("normalized_clips_dir")
                slate_disk_ok = False
                if not isinstance(ncd_raw, str) or not ncd_raw.strip():
                    mismatches.append({
                        "shot_id": exp_ids[0], "field": "opening_title_slate",
                        "reason": "OPENING_TITLE_SLATE_UNVERIFIED",
                        "detail": "normalized_clips_dir missing from master_lock",
                    })
                else:
                    ncd_p = Path(ncd_raw)
                    m_abs_raw = master_lock_doc.get("master_abs")
                    untrusted_dir = ncd_p.name != "normalized_clips"
                    trusted_root: Optional[Path] = None
                    if master_output_dir is not None:
                        try:
                            trusted_root = Path(master_output_dir).resolve()
                        except (OSError, ValueError):
                            untrusted_dir = True
                        if not untrusted_dir and isinstance(m_abs_raw, str) and m_abs_raw.strip():
                            try:
                                if Path(m_abs_raw).resolve().parent != trusted_root:
                                    untrusted_dir = True
                            except (OSError, ValueError):
                                untrusted_dir = True
                    elif isinstance(m_abs_raw, str) and m_abs_raw.strip():
                        try:
                            trusted_root = Path(m_abs_raw).resolve().parent
                        except (OSError, ValueError):
                            untrusted_dir = True
                    else:
                        untrusted_dir = True
                    if not untrusted_dir and trusted_root is not None:
                        try:
                            if not ncd_p.resolve().is_relative_to(trusted_root):
                                untrusted_dir = True
                        except (OSError, ValueError):
                            untrusted_dir = True
                    if untrusted_dir:
                        mismatches.append({
                            "shot_id": exp_ids[0], "field": "opening_title_slate",
                            "reason": "OPENING_TITLE_SLATE_UNTRUSTED_DIR",
                            "path": str(ncd_p),
                        })
                    elif not ncd_p.is_dir():
                        mismatches.append({
                            "shot_id": exp_ids[0], "field": "opening_title_slate",
                            "reason": "OPENING_TITLE_SLATE_UNVERIFIED",
                            "path": str(ncd_p),
                            "detail": "normalized_clips_dir does not exist on disk",
                        })
                    else:
                        sl_p = ncd_p / sl_name
                        if not sl_p.is_file() or sl_p.stat().st_size <= 0:
                            mismatches.append({
                                "shot_id": exp_ids[0], "field": "opening_title_slate",
                                "reason": "OPENING_TITLE_SLATE_MISSING", "path": str(sl_p),
                            })
                        else:
                            act_sl_sha = _file_sha256(sl_p)
                            if not act_sl_sha or act_sl_sha.lower() != sl_sha:
                                mismatches.append({
                                    "shot_id": exp_ids[0], "field": "opening_title_slate",
                                    "reason": "OPENING_TITLE_SLATE_SHA_MISMATCH",
                                    "expected": sl_sha, "actual": act_sl_sha,
                                })
                            else:
                                slate_disk_ok = True
                if slate_disk_ok:
                    expected_initial_start = round(sl_dur, 3)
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

        # Timeline contiguity checks (R4-C02 / R5-C02: first shot starts at 0.0s or verified opening_title_s; later shots abut prev_end_s)
        if start_num is not None:
            if idx_r == 0 and abs(start_num - expected_initial_start) > tolerance_s:
                mismatches.append({"shot_id": sid, "field": "start_s", "reason": "NONZERO_INITIAL_START", "expected": expected_initial_start, "actual": start_num})
            elif idx_r > 0 and prev_end_s is not None:
                if start_num < prev_end_s - 1.5 or start_num > prev_end_s + tolerance_s:
                    mismatches.append({
                        "shot_id": sid, "field": "start_s", "reason": "TIMELINE_DISCONTINUITY",
                        "prev_end_s": round(prev_end_s, 3), "actual": start_num,
                    })
        if end_num is not None:
            if master_dur_num is not None and end_num > master_dur_num + tolerance_s:
                mismatches.append({
                    "shot_id": sid, "field": "end_s", "reason": "TIMELINE_EXCEEDS_MASTER_DURATION",
                    "master_duration_s": round(master_dur_num, 3), "actual_end_s": round(end_num, 3),
                })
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


def verify_edl_self_hash(edl_doc: Any) -> Tuple[bool, str]:
    """Verify that an on-disk `edl_lock.json` carries a canonical lowercase 64-hex `edl_sha256` matching the
    exact canonical JSON digest of its non-empty `entries` list (R3-06)."""
    if not isinstance(edl_doc, Mapping):
        return False, "edl_lock must be a JSON object"
    rec_sha = edl_doc.get("edl_sha256")
    if not (
        isinstance(rec_sha, str)
        and len(rec_sha) == 64
        and rec_sha == rec_sha.lower()
        and all(ch in "0123456789abcdef" for ch in rec_sha)
    ):
        return False, f"edl_lock invalid edl_sha256 ({rec_sha!r})"
    entries = edl_doc.get("entries")
    if not isinstance(entries, list) or not entries or not all(isinstance(e, Mapping) for e in entries):
        return False, "edl_lock entries must be a non-empty list of objects"
    canonical = json.dumps(list(entries), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    actual_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if actual_sha != rec_sha:
        return False, "edl_lock edl_sha256 does not match entries digest"
    return True, ""


def verify_live_edl_for_master(
    project_dir: Path,
    master_mp4: Path,
    master_lock: Mapping[str, Any],
    manifest: Optional[Mapping[str, Any]] = None,
    qc_doc: Optional[Mapping[str, Any]] = None,
    *,
    strict_release: bool = False,
) -> Dict[str, Any]:
    """Shared EDL freshness & self-hash validator for CLI `cmd_deliver` and `effective_profile` (R3-H05):
    verifies `edl_lock.json` (mandatory in strict_release), live EDL built from current manifest+QC clips,
    and any reviewed EDL lock against `master_lock.json`."""
    pdir = Path(project_dir)
    m_out_dir = Path(master_mp4).parent
    edl_p = m_out_dir / EDL_LOCK_NAME
    edl_doc: Optional[Dict[str, Any]] = None
    if edl_p.is_file():
        try:
            raw_e = json.loads(edl_p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "reason": f"edl_lock.json unreadable ({type(exc).__name__})"}
        self_ok, self_err = verify_edl_self_hash(raw_e)
        if not self_ok:
            return {"ok": False, "reason": f"edl_lock.json invalid self-hash ({self_err})"}
        edl_doc = dict(raw_e)
        tl_edl = verify_master_timeline(edl_doc, master_lock, master_output_dir=m_out_dir)
        if not tl_edl.get("ok"):
            return {"ok": False, "reason": f"master_lock timeline disagrees with edl_lock.json ({tl_edl.get('reason')})"}
    elif strict_release:
        return {"ok": False, "reason": "edl_lock.json missing (required for strict release delivery)"}

    live_edl: Optional[Dict[str, Any]] = None
    if (
        isinstance(manifest, Mapping)
        and isinstance(qc_doc, Mapping)
        and isinstance(qc_doc.get("passed_clips"), Mapping)
        and qc_doc["passed_clips"]
    ):
        live_edl = compute_edl(
            [s for s in (manifest.get("shots") or []) if isinstance(s, Mapping) and str(s.get("shot_id")) in qc_doc["passed_clips"]],
            qc_doc["passed_clips"],
            qc_doc.get("per_shot_qc") if isinstance(qc_doc.get("per_shot_qc"), Mapping) else {},
        )
    if live_edl is not None:
        tl_live = verify_master_timeline(live_edl, master_lock, master_output_dir=m_out_dir)
        if not tl_live.get("ok"):
            return {"ok": False, "reason": f"master_lock timeline mismatch vs live_edl ({tl_live.get('reason')})"}
        if edl_doc is not None:
            st_live = check_edl_staleness(edl_doc, live_edl)
            if st_live.get("stale"):
                return {"ok": False, "reason": f"edl_lock.json stale vs live clips/QC ({st_live.get('changed_shots')})"}

    try:
        rev_edl = load_reviewed_edl(pdir)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": f"reviewed EDL unreadable ({type(exc).__name__})"}
    if rev_edl is not None:
        tl_rev = verify_master_timeline(rev_edl, master_lock, master_output_dir=m_out_dir)
        if not tl_rev.get("ok"):
            return {"ok": False, "reason": f"master_lock timeline disagrees with reviewed EDL ({tl_rev.get('reason')})"}
        if live_edl is not None and check_edl_staleness(rev_edl, live_edl).get("stale"):
            return {"ok": False, "reason": "reviewed EDL stale vs live clips/QC"}

    return {"ok": True, "reason": "MATCH", "edl_present": edl_doc is not None}


def validate_master_timeline_schema(
    master_lock: Mapping[str, Any],
    tolerance_s: float = 0.35,
    *,
    master_output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate canonical 7-field shot_timeline schema even when no EDL is available (R6-C01 / R6-C02 / R4-H08)."""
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
    return verify_master_timeline(
        {"entries": synth_entries}, master_lock, tolerance_s=tolerance_s, master_output_dir=master_output_dir,
    )
