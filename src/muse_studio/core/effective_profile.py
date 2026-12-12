"""Effective Profile & Gate Matrix Report (Audit G08 / H11).

Emits `effective_profile_report.json` using real gate validators (never file-existence shortcuts)
so operators and reviewers can immediately see active vs OFF flags and true gate verdicts
(`PASS` / `FAIL` / `PENDING` / `PARTIAL` / `STALE` / `OFF` / `NOT_RUN`).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

REPORT_NAME = "effective_profile_report.json"
SCHEMA_VERSION = 2

KNOWN_PRODUCTION_FLAGS: tuple[str, ...] = (
    "model_first_preprod_v1",
    "review_s1_v1",
    "sequence_continuity_v1",
    "cinema_staging_v2",
    "blocking_v1",
    "addressee_v1",
    "presence_edge_v1",
    "prop_holder_v1",
    "craft_s2_v1",
    "gap_g7_v1",
    "gap_g9_v1",
    "scene_row_review_v1",
    "take_verdict_v1",
    "take_drift_gate_v1",
    "trim_by_quality_v1",
    "readable_insert_v1",
    "long_shots",
    "muse_request_10s",
    "inrun_handoff_v1",
)


def _is_sha256_hex(val: Any) -> bool:
    return isinstance(val, str) and len(val) == 64 and all(c in "0123456789abcdef" for c in val.lower())


def _default_file_sha256(path: Path) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def validate_qc_audit_records(
    audit_doc: Mapping[str, Any],
    *,
    strict_model_first: bool = False,
    hash_fn: Optional[Callable[[Path], Optional[str]]] = None,
    pin_accepts_reject_fn: Optional[Callable[[Dict[str, Any], Dict[str, Any]], bool]] = None,
) -> Dict[str, Any]:
    """Single source of truth for G13/G08 QC audit integrity (shared by cli._assemble and effective_profile).

    Enforces:
    - No wave-scoped partial audit (`audit_scope` present)
    - Every `passed_clips` entry must have `per_shot_qc[sid].verdict == 'PASS'`
    - A `verdict != 'PASS'` record NEVER passes in `passed_clips` (even with a manual pin)
    - An overridden engine reject (`qc_verdict` or `original_qc_verdict` in REJECT/FAIL) requires:
        selected_by == 'promote-take' + pin.allow_qc_reject is True + non-empty pin.why
        + valid 64-hex copy_sha256 + pin_accepts_reject_fn(rec, pin)
    - On-disk clip bytes MUST hash cleanly (`CLIP_HASH_UNREADABLE` if None) and match `copy_sha256`/`sha256`
    - In `strict_model_first` mode, missing per_shot_qc record, missing verdict, or missing 64-hex clip hash ALWAYS fails.
    """
    _hash = hash_fn or _default_file_sha256
    passed_clips = audit_doc.get("passed_clips") if isinstance(audit_doc.get("passed_clips"), Mapping) else {}
    per_shot = audit_doc.get("per_shot_qc") if isinstance(audit_doc.get("per_shot_qc"), Mapping) else {}
    verdict_contradictions: Dict[str, str] = {}
    sha_mismatches: Dict[str, Dict[str, Any]] = {}

    for sid, p in passed_clips.items():
        rec = per_shot.get(sid) if isinstance(per_shot, Mapping) else None
        clip_p = Path(p) if p else Path()
        if isinstance(rec, Mapping):
            rec_d = dict(rec)
            v_now = str(rec_d.get("verdict") or "").strip().upper()
            v_orig = str(rec_d.get("qc_verdict") or rec_d.get("original_qc_verdict") or "").strip().upper()
            pin = rec_d.get("pin") if isinstance(rec_d.get("pin"), Mapping) else {}
            pin_d = dict(pin)
            pin_why = str(pin_d.get("why") or "").strip()
            selected_by = str(rec_d.get("selected_by") or "").strip()
            copy_sha = str(rec_d.get("copy_sha256") or "").strip().lower()
            has_copy_sha = _is_sha256_hex(copy_sha)
            if pin_accepts_reject_fn is not None:
                pin_ok = bool(pin_accepts_reject_fn(rec_d, pin_d))
            else:
                pin_ok = bool(pin_d.get("allow_qc_reject") is True)
            valid_promote_override = (
                selected_by == "promote-take"
                and pin_d.get("allow_qc_reject") is True
                and bool(pin_why)
                and has_copy_sha
                and pin_ok
            )
            if selected_by == "promote-take" and not has_copy_sha:
                verdict_contradictions[str(sid)] = "promoted take missing valid 64-hex copy_sha256"
            if v_now and v_now != "PASS":
                verdict_contradictions[str(sid)] = (
                    f"verdict={v_now} contradicts passed_clips (use promote-take to produce a verified PASS override)"
                )
            elif not v_now and (strict_model_first or v_orig or pin_d or selected_by):
                verdict_contradictions[str(sid)] = "missing per_shot_qc verdict"
            elif v_orig in ("REJECT", "FAIL") and not valid_promote_override:
                verdict_contradictions[str(sid)] = (
                    f"original qc_verdict={v_orig} without verified promote-take override (selected_by, allow_qc_reject, why, copy_sha256)"
                )

            exp_sha = copy_sha if has_copy_sha else str(rec_d.get("sha256") or "").strip().lower()
            if _is_sha256_hex(exp_sha) and clip_p.is_file():
                raw_act_sha = _hash(clip_p)
                if not raw_act_sha:
                    sha_mismatches[str(sid)] = {"expected": exp_sha, "actual": None, "reason": "CLIP_HASH_UNREADABLE"}
                elif raw_act_sha.lower() != exp_sha:
                    sha_mismatches[str(sid)] = {"expected": exp_sha, "actual": raw_act_sha.lower()}
            elif strict_model_first:
                sha_mismatches[str(sid)] = {"expected": exp_sha or None, "actual": None, "reason": "MISSING_CLIP_SHA256"}
        elif strict_model_first:
            verdict_contradictions[str(sid)] = "passed_clips entry has no per_shot_qc record"

    return {
        "scoped": "audit_scope" in audit_doc,
        "audit_scope": audit_doc.get("audit_scope"),
        "passed_count": len(passed_clips),
        "failed_count": len(audit_doc.get("failed_or_missing") or []),
        "verdict_contradictions": verdict_contradictions,
        "sha_mismatches": sha_mismatches,
        "ok": (
            "audit_scope" not in audit_doc
            and not verdict_contradictions
            and not sha_mismatches
            and len(audit_doc.get("failed_or_missing") or []) == 0
            and len(passed_clips) > 0
        ),
    }


def _read_json_safe(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def build_effective_profile(project_dir: Path) -> Dict[str, Any]:
    """Inspect `project_dir` (read-only) with real gate validators and build the effective flags + gate matrix."""
    pdir = Path(project_dir)
    bible = _read_json_safe(pdir / "story_bible.json") or {}
    rules = bible.get("world_rules") if isinstance(bible.get("world_rules"), Mapping) else {}
    man = _read_json_safe(pdir / "shots_manifest.json")

    active_flags: List[str] = []
    inactive_flags: List[str] = []
    flag_values: Dict[str, Any] = {}
    all_flag_names = list(KNOWN_PRODUCTION_FLAGS) + sorted(
        k for k in rules.keys() if k not in KNOWN_PRODUCTION_FLAGS and isinstance(rules.get(k), bool)
    )
    for flag in all_flag_names:
        val = rules.get(flag)
        flag_values[flag] = val
        if val is True:
            active_flags.append(flag)
        else:
            inactive_flags.append(flag)

    gates: Dict[str, Dict[str, Any]] = {}

    # 1. Preprod review gate — delegate directly to real `preprod_review.keyframes_block()`!
    pr = _read_json_safe(pdir / "PREPROD_REVIEW.json")
    if pr is None:
        gates["preprod_review"] = {"status": "NOT_RUN", "detail": "PREPROD_REVIEW.json missing"}
    else:
        from . import preprod_review as _rv_ep
        blk_reason = _rv_ep.keyframes_block(pdir)
        if blk_reason:
            st_pr = "PENDING" if "pending" in blk_reason.lower() else "FAIL"
            gates["preprod_review"] = {"status": st_pr, "detail": blk_reason}
        elif pr.get("lenses_verified") is True and pr.get("exit_code") == 0:
            gates["preprod_review"] = {"status": "PASS", "detail": "full lens review verified and hashes fresh"}
        else:
            gates["preprod_review"] = {
                "status": "PARTIAL",
                "detail": "PREPROD_REVIEW.json unblocked but missing lenses_verified=True / exit_code=0",
            }

    # 2. Sequence continuity gate
    if rules.get("sequence_continuity_v1") is True or rules.get("cinema_staging_v2") is True:
        gates["sequence_continuity"] = {
            "status": "ACTIVE" if man else "NOT_RUN",
            "detail": f"{len(man.get('shots') or [])} shots in manifest" if man else "shots_manifest.json missing",
        }
    else:
        gates["sequence_continuity"] = {"status": "OFF", "detail": "sequence_continuity_v1 and cinema_staging_v2 are OFF"}

    # 3. QC audit gate — delegate directly to shared `validate_qc_audit_records()` (strict parity with cli._assemble!)
    qc = _read_json_safe(pdir / "qc_audit_report.json")
    if qc is None:
        gates["qc_audit"] = {"status": "NOT_RUN", "detail": "qc_audit_report.json missing"}
    else:
        _mf_on = rules.get("model_first_preprod_v1") is True
        qc_chk = validate_qc_audit_records(qc, strict_model_first=True)
        if qc_chk["verdict_contradictions"]:
            gates["qc_audit"] = {
                "status": "FAIL",
                "detail": f"verdict/provenance failure on {sorted(qc_chk['verdict_contradictions'])}",
            }
        elif qc_chk["sha_mismatches"]:
            gates["qc_audit"] = {
                "status": "FAIL",
                "detail": f"clip hash failure on {sorted(qc_chk['sha_mismatches'])}",
            }
        elif qc_chk["scoped"]:
            gates["qc_audit"] = {"status": "PARTIAL", "detail": f"scoped audit ({qc_chk['audit_scope']})"}
        elif qc_chk["failed_count"] > 0:
            gates["qc_audit"] = {
                "status": "FAIL",
                "detail": f"passed={qc_chk['passed_count']}, failed_or_missing={qc_chk['failed_count']}",
            }
        elif qc_chk["passed_count"] > 0:
            gates["qc_audit"] = {"status": "PASS", "detail": f"passed={qc_chk['passed_count']}, failed_or_missing=0"}
        else:
            gates["qc_audit"] = {"status": "NO_DATA", "detail": "0 passed clips"}

    # 4. Scene review gate — inspect real verdicts inside scene_review.json (RESTAGE/unsettled -> FAIL/PENDING!)
    if rules.get("scene_row_review_v1") is True:
        sr_path = pdir / "scene_review.json"
        sr = _read_json_safe(sr_path)
        if sr is None:
            gates["scene_review"] = {"status": "NOT_RUN", "detail": "scene_review.json missing"}
        else:
            raw_v = sr.get("scenes") if isinstance(sr.get("scenes"), Mapping) else sr
            verdicts = [
                (k, str((v.get("verdict") if isinstance(v, Mapping) else v) or "").strip().upper())
                for k, v in raw_v.items()
                if k not in ("schema", "schema_version", "updated_at", "project_dir")
            ]
            restage = [k for k, v in verdicts if v == "RESTAGE"]
            bad_or_pending = [k for k, v in verdicts if v not in ("PASS", "CUT", "RESTAGE")]
            if restage:
                gates["scene_review"] = {"status": "FAIL", "detail": f"RESTAGE open on {sorted(restage)}"}
            elif not verdicts or bad_or_pending:
                gates["scene_review"] = {"status": "PENDING", "detail": f"unsettled scenes: {sorted(bad_or_pending) or 'empty'}"}
            else:
                gates["scene_review"] = {"status": "PASS", "detail": f"{len(verdicts)} scene(s) settled (PASS/CUT)"}
    else:
        gates["scene_review"] = {"status": "OFF", "detail": "scene_row_review_v1 is OFF"}

    # 5. Take verdict gate
    if rules.get("take_verdict_v1") is True:
        tv_dir = pdir / "take_verdicts"
        tv_files = list(tv_dir.glob("*.json")) if tv_dir.is_dir() else []
        gates["take_verdict"] = {
            "status": "ACTIVE" if tv_files else "NOT_RUN",
            "detail": f"{len(tv_files)} verdict file(s) on disk",
        }
    else:
        gates["take_verdict"] = {"status": "OFF", "detail": "take_verdict_v1 is OFF"}

    # 6. Take drift gate
    if rules.get("take_drift_gate_v1") is True:
        gates["take_drift"] = {"status": "ACTIVE", "detail": "take_drift_gate_v1 is ON"}
    else:
        gates["take_drift"] = {"status": "OFF", "detail": "take_drift_gate_v1 is OFF"}

    # 7. Temporal objects (G9) gate
    if rules.get("gap_g9_v1") is True:
        gates["temporal_objects"] = {"status": "ACTIVE", "detail": "gap_g9_v1 is ON"}
    else:
        gates["temporal_objects"] = {"status": "OFF", "detail": "gap_g9_v1 is OFF"}

    # 8. Master & EDL lock — verify EDL staleness against live manifest/clips/qc when possible!
    master_lock = _read_json_safe(pdir / "MASTER_OUTPUT" / "master_lock.json")
    edl_doc = _read_json_safe(pdir / "MASTER_OUTPUT" / "edl_lock.json")
    gates["master_lock"] = {
        "status": "PASS" if master_lock and master_lock.get("sha256") and master_lock.get("shot_timeline") else (
            "PARTIAL" if master_lock and master_lock.get("sha256") else "NOT_RUN"
        ),
        "detail": master_lock.get("master_mp4") if master_lock else "no master_lock.json",
    }
    if edl_doc is None or not edl_doc.get("edl_sha256"):
        gates["edl_lock"] = {"status": "NOT_RUN", "detail": "no edl_lock.json"}
    elif man and qc and isinstance(qc.get("passed_clips"), Mapping):
        from . import edl_lock as _edl_ep
        live_edl = _edl_ep.compute_edl(
            [s for s in (man.get("shots") or []) if isinstance(s, Mapping) and str(s.get("shot_id")) in qc["passed_clips"]],
            qc["passed_clips"],
            qc.get("per_shot_qc") if isinstance(qc.get("per_shot_qc"), Mapping) else {},
        )
        stale_info = _edl_ep.check_edl_staleness(edl_doc, live_edl)
        if stale_info["stale"]:
            gates["edl_lock"] = {"status": "STALE", "detail": f"EDL drifted on {stale_info['changed_shots']}"}
        else:
            gates["edl_lock"] = {"status": "PASS", "detail": str(edl_doc.get("edl_sha256"))[:16]}
    else:
        gates["edl_lock"] = {"status": "PARTIAL", "detail": "edl_lock.json present but manifest/qc unavailable for freshness check"}

    # 9. Story fact audit
    sfa_doc = _read_json_safe(pdir / "MASTER_OUTPUT" / "story_fact_audit.json")
    if sfa_doc is not None:
        vs = str(sfa_doc.get("verification_status") or ("FAIL" if sfa_doc.get("missing_high") else "PARTIAL"))
        gates["story_fact_audit"] = {
            "status": vs,
            "detail": f"missing_high={sfa_doc.get('missing_high', 0)}, source_kind={sfa_doc.get('source_kind', 'srt')}",
        }
    elif rules.get("model_first_preprod_v1") is True:
        gates["story_fact_audit"] = {"status": "NOT_RUN", "detail": "master story_fact_audit.json not yet written"}
    else:
        gates["story_fact_audit"] = {"status": "OFF", "detail": "model_first_preprod_v1 is OFF (advisory only)"}

    return {
        "schema_version": SCHEMA_VERSION,
        "project_dir": str(pdir),
        "active_flags": active_flags,
        "inactive_flags": inactive_flags,
        "flag_values": flag_values,
        "gates": gates,
    }


def write_effective_profile(project_dir: Path) -> Dict[str, Any]:
    report = build_effective_profile(project_dir)
    out_path = Path(project_dir) / REPORT_NAME
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report
