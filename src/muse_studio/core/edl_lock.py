"""Deterministic EDL (Edit Decision List) lock & staleness checker (Audit G15).

Binds the exact ordered shot sequence, clip SHA-256 hashes, and trim windows `[trim_in_s, trim_out_s]`
into a single `edl_sha256` digest so recuts, re-orderings, trim shifts, or silent clip swaps
cannot pass under a stale dailies/scene/master review.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

EDL_LOCK_NAME = "edl_lock.json"
EDL_REVIEW_LOCK_NAME = "edl_review_lock.json"
EDL_SCHEMA_VERSION = 1


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_trim_window(
    shot: Mapping[str, Any],
    qc_rec: Optional[Mapping[str, Any]],
) -> tuple[Optional[float], Optional[float]]:
    """Mirror MasterAssembler.assemble_project trim precedence: metrics.trim_window -> target_trim_duration_s -> recommended_trim."""
    if isinstance(qc_rec, Mapping):
        metrics = qc_rec.get("metrics") if isinstance(qc_rec.get("metrics"), Mapping) else {}
        tw = metrics.get("trim_window") if isinstance(metrics.get("trim_window"), Mapping) else None
        if isinstance(tw, Mapping) and "trim_out_s" in tw:
            try:
                t_in = round(float(tw.get("trim_in_s", 0.0)), 3)
                t_out = round(float(tw["trim_out_s"]), 3)
                return t_in, t_out
            except (TypeError, ValueError):
                pass
    tgt = shot.get("target_trim_duration_s")
    if isinstance(tgt, (int, float)) and not isinstance(tgt, bool):
        return 0.0, round(float(tgt), 3)
    if isinstance(qc_rec, Mapping):
        rec_trim = qc_rec.get("recommended_trim")
        if isinstance(rec_trim, (list, tuple)) and len(rec_trim) == 2:
            try:
                return round(float(rec_trim[0]), 3), round(float(rec_trim[1]), 3)
            except (TypeError, ValueError):
                pass
    return None, None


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


def verify_master_timeline(edl_doc: Mapping[str, Any], master_lock_doc: Mapping[str, Any]) -> Dict[str, Any]:
    """Compare expected EDL shot order against delivered master_lock.json shot_timeline (H08)."""
    exp_ids = [str(e.get("shot_id")) for e in (edl_doc.get("entries") or []) if isinstance(e, Mapping) and e.get("shot_id")]
    tl = master_lock_doc.get("shot_timeline") if isinstance(master_lock_doc, Mapping) else None
    if not isinstance(tl, list):
        return {"ok": False, "reason": "NO_MASTER_TIMELINE", "expected_ids": exp_ids, "actual_ids": []}
    act_ids = [str(r.get("shot_id")) for r in tl if isinstance(r, Mapping) and r.get("shot_id")]
    if exp_ids != act_ids:
        return {"ok": False, "reason": "TIMELINE_MISMATCH", "expected_ids": exp_ids, "actual_ids": act_ids}
    return {"ok": True, "reason": "MATCH", "expected_ids": exp_ids, "actual_ids": act_ids}
