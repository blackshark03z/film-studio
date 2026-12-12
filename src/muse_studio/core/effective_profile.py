"""Effective Profile & Gate Matrix Report (Audit G08 / H11).

Emits `effective_profile_report.json` using real gate validators (never file-existence shortcuts)
so operators and reviewers can immediately see active vs OFF flags and true gate verdicts
(`PASS` / `FAIL` / `PENDING` / `PARTIAL` / `STALE` / `OFF` / `NOT_RUN`).
"""
from __future__ import annotations

import hashlib
import json
import math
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


def _valid_trim_pair(obj: Any) -> Optional[tuple[float, float]]:
    if not isinstance(obj, Mapping):
        return None
    if "trim_in_s" not in obj or "trim_out_s" not in obj:
        return None
    ti, to = obj.get("trim_in_s"), obj.get("trim_out_s")
    if isinstance(ti, bool) or isinstance(to, bool) or not isinstance(ti, (int, float)) or not isinstance(to, (int, float)):
        return None
    tif, tof = float(ti), float(to)
    if not (math.isfinite(tif) and math.isfinite(tof)) or tif < 0.0 or tof <= tif:
        return None
    return (tif, tof)


def validate_qc_audit_records(
    audit_doc: Mapping[str, Any],
    *,
    strict_model_first: bool = False,
    hash_fn: Optional[Callable[[Path], Optional[str]]] = None,
    pin_accepts_reject_fn: Optional[Callable[[Dict[str, Any], Dict[str, Any]], bool]] = None,
    manifest_shots: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Single source of truth for G13/G08 QC audit integrity (shared by cli._assemble and effective_profile).

    Enforces:
    - No wave-scoped partial audit (`audit_scope` present)
    - No shot listed simultaneously in `passed_clips` and `failed_or_missing` (R4-H03)
    - Every `passed_clips` entry must have `per_shot_qc[sid].verdict == 'PASS'`
    - A `verdict != 'PASS'` record NEVER passes in `passed_clips` (even with a manual pin)
    - An overridden engine reject (`qc_verdict` or `original_qc_verdict` in REJECT/FAIL) requires:
        selected_by == 'promote-take' + pin.allow_qc_reject is True + non-empty pin.why
        + valid 64-hex copy_sha256 + pin_accepts_reject_fn(rec, pin)
        + in strict_model_first: explicit reviewer identity AND numeric pin trim_in_s/trim_out_s
          matching the assembled trim window (R4-H02)
    - On-disk clip bytes MUST hash cleanly (`CLIP_HASH_UNREADABLE` if None) and match `copy_sha256`/`sha256`
    - In `strict_model_first` mode, missing per_shot_qc record, missing verdict, or missing 64-hex clip hash ALWAYS fails.
    """
    _hash = hash_fn or _default_file_sha256
    passed_clips = audit_doc.get("passed_clips") if isinstance(audit_doc.get("passed_clips"), Mapping) else {}
    per_shot = audit_doc.get("per_shot_qc") if isinstance(audit_doc.get("per_shot_qc"), Mapping) else {}
    render_fps = audit_doc.get("render_fingerprints") if isinstance(audit_doc.get("render_fingerprints"), Mapping) else {}
    failed_raw = audit_doc.get("failed_or_missing") or []
    failed_ids = {
        str(x.get("shot_id") if isinstance(x, Mapping) else x).strip()
        for x in failed_raw
        if (isinstance(x, Mapping) and x.get("shot_id")) or (isinstance(x, str) and x.strip())
    }
    verdict_contradictions: Dict[str, str] = {}
    sha_mismatches: Dict[str, Dict[str, Any]] = {}

    for sid, p in passed_clips.items():
        if str(sid) in failed_ids:
            verdict_contradictions[str(sid)] = "shot listed in both passed_clips and failed_or_missing"
        rec = per_shot.get(sid) if isinstance(per_shot, Mapping) else None
        clip_p = Path(p) if p else Path()
        if isinstance(rec, Mapping):
            rec_d = dict(rec)
            v_now = str(rec_d.get("verdict") or "").strip().upper()
            v_qc = str(rec_d.get("qc_verdict") or "").strip().upper()
            v_orig_raw = str(rec_d.get("original_qc_verdict") or "").strip().upper()
            v_orig_conflict = bool(v_qc and v_orig_raw and v_qc != v_orig_raw)
            v_has_reject = (v_qc in ("REJECT", "FAIL")) or (v_orig_raw in ("REJECT", "FAIL"))
            v_orig = v_orig_raw or v_qc
            pin = rec_d.get("pin") if isinstance(rec_d.get("pin"), Mapping) else {}
            pin_d = dict(pin)
            pin_why = str(pin_d.get("why") or "").strip()
            selected_by = str(rec_d.get("selected_by") or "").strip()
            copy_sha = str(rec_d.get("copy_sha256") or "").strip().lower()
            has_copy_sha = _is_sha256_hex(copy_sha)
            if pin_accepts_reject_fn is not None:
                pin_ok = bool(pin_accepts_reject_fn(rec_d, pin_d))
            else:
                if pin_d.get("allow_qc_reject") is not True:
                    pin_ok = False
                elif "judge" in pin_d:
                    from . import inrun_judge as _ij_ep
                    pin_ok = bool(_ij_ep.pin_releases(list(rec_d.get("defects") or []), pin_d.get("judge")))
                else:
                    pin_ok = True
            has_reviewer = bool(
                str(pin_d.get("approved_by") or pin_d.get("reviewer") or rec_d.get("promoted_by") or "").strip()
            )
            _m_rec = rec_d.get("metrics") if isinstance(rec_d.get("metrics"), Mapping) else {}
            _tw_rec = _m_rec.get("trim_window") if isinstance(_m_rec.get("trim_window"), Mapping) else {}
            pin_has_trim_keys = ("trim_in_s" in pin_d) or ("trim_out_s" in pin_d)
            pin_trim = _valid_trim_pair(pin_d)
            # R5-C03: compare reviewer pin trim against the ACTUAL resolved trim window (not just metrics.trim_window!)
            from . import edl_lock as _edl_qc
            _sh_meta = manifest_shots.get(str(sid)) if isinstance(manifest_shots, Mapping) else None
            _eff_in, _eff_out, _eff_bad = _edl_qc.resolve_shot_trim(_sh_meta, rec_d)
            effective_trim = (
                (float(_eff_in), float(_eff_out))
                if (not _eff_bad and _eff_in is not None and _eff_out is not None)
                else _valid_trim_pair(_tw_rec)
            )
            pin_trim_malformed = pin_has_trim_keys and pin_trim is None
            pin_trim_matches_effective = (
                pin_trim is not None
                and effective_trim is not None
                and abs(pin_trim[0] - effective_trim[0]) <= 0.15
                and abs(pin_trim[1] - effective_trim[1]) <= 0.15
            )
            has_trim_binding = (pin_trim is not None) and (
                pin_trim_matches_effective
                if (effective_trim is not None or manifest_shots is not None)
                else True
            )
            valid_promote_override = (
                selected_by == "promote-take"
                and pin_d.get("allow_qc_reject") is True
                and bool(pin_why)
                and has_copy_sha
                and pin_ok
                and not pin_trim_malformed
                and (not pin_has_trim_keys or has_trim_binding)
                and (not strict_model_first or (has_reviewer and has_trim_binding))
            )
            is_hand_placed_empty = ("fingerprint" in rec_d and not rec_d["fingerprint"] and not render_fps.get(sid))
            has_render_fp = bool(rec_d.get("fingerprint") or render_fps.get(sid))
            if selected_by == "promote-take" and not has_copy_sha:
                verdict_contradictions[str(sid)] = "promoted take missing valid 64-hex copy_sha256"
            if v_orig_conflict:
                verdict_contradictions[str(sid)] = (
                    f"conflicting qc_verdict={v_qc} vs original_qc_verdict={v_orig_raw}"
                )
            elif v_now and v_now != "PASS":
                verdict_contradictions[str(sid)] = (
                    f"verdict={v_now} contradicts passed_clips (use promote-take to produce a verified PASS override)"
                )
            elif not v_now and (
                strict_model_first
                or v_orig
                or pin_d
                or selected_by
                or (has_render_fp and not is_hand_placed_empty)
            ):
                verdict_contradictions[str(sid)] = "missing per_shot_qc verdict"
            elif v_has_reject and not valid_promote_override:
                verdict_contradictions[str(sid)] = (
                    f"original qc_verdict={v_orig} without verified promote-take override (selected_by, allow_qc_reject, why, copy_sha256, reviewer, trim binding)"
                )
            elif pin_trim_malformed or (pin_trim is not None and not has_trim_binding):
                verdict_contradictions[str(sid)] = "pin trim_in_s/trim_out_s malformed or disagrees with resolved assembled trim"

            has_sha_key = "sha256" in rec_d
            has_copy_key = "copy_sha256" in rec_d
            raw_sha_val = rec_d.get("sha256") if has_sha_key else None
            raw_copy_val = rec_d.get("copy_sha256") if has_copy_key else None
            # R8-H01: enforce canonical lowercase 64-hex with no surrounding whitespace so CLI, batch_packager, and effective_profile stay in exact parity
            def _is_canon_sha(v: Any) -> bool:
                return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)
            sha_clean = raw_sha_val if _is_canon_sha(raw_sha_val) else ""
            copy_clean = raw_copy_val if _is_canon_sha(raw_copy_val) else ""
            if not clip_p.is_file():
                sha_mismatches[str(sid)] = {
                    "expected": sha_clean or copy_clean or None,
                    "actual": None,
                    "reason": "CLIP_FILE_MISSING",
                }
            else:
                bad_hash_fields: Dict[str, Any] = {}
                if has_sha_key and not _is_canon_sha(raw_sha_val):
                    bad_hash_fields["sha256"] = raw_sha_val
                if has_copy_key and not _is_canon_sha(raw_copy_val):
                    bad_hash_fields["copy_sha256"] = raw_copy_val
                if bad_hash_fields:
                    sha_mismatches[str(sid)] = {
                        "expected": bad_hash_fields,
                        "actual": None,
                        "reason": "INVALID_CLIP_SHA256",
                    }
                elif has_sha_key and has_copy_key and sha_clean != copy_clean:
                    sha_mismatches[str(sid)] = {
                        "expected": {"sha256": sha_clean, "copy_sha256": copy_clean},
                        "actual": None,
                        "reason": "CONFLICTING_CLIP_SHA256",
                    }
                elif strict_model_first and not has_sha_key:
                    sha_mismatches[str(sid)] = {
                        "expected": None,
                        "actual": None,
                        "reason": "MISSING_CLIP_SHA256",
                    }
                elif has_sha_key or has_copy_key:
                    exp_sha = sha_clean if has_sha_key else copy_clean
                    raw_act_sha = _hash(clip_p)
                    if not raw_act_sha:
                        sha_mismatches[str(sid)] = {"expected": exp_sha, "actual": None, "reason": "CLIP_HASH_UNREADABLE"}
                    elif raw_act_sha.lower() != exp_sha:
                        sha_mismatches[str(sid)] = {"expected": exp_sha, "actual": raw_act_sha.lower()}
                elif strict_model_first:
                    sha_mismatches[str(sid)] = {"expected": None, "actual": None, "reason": "MISSING_CLIP_SHA256"}
        elif rec is not None:
            verdict_contradictions[str(sid)] = "malformed non-object per_shot_qc record"
        elif strict_model_first or bool(render_fps.get(sid)):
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

    # 3. QC audit gate — exact policy parity with cli._assemble() (model-first flag, judge pins, render fingerprints!)
    qc = _read_json_safe(pdir / "qc_audit_report.json")
    if qc is None:
        gates["qc_audit"] = {"status": "NOT_RUN", "detail": "qc_audit_report.json missing"}
    else:
        _mf_on = rules.get("model_first_preprod_v1") is True
        man_shots_map = (
            {str(s.get("shot_id")): s for s in (man.get("shots") or []) if isinstance(s, Mapping) and s.get("shot_id")}
            if man
            else None
        )
        qc_chk = validate_qc_audit_records(qc, strict_model_first=_mf_on, manifest_shots=man_shots_map)
        stale_fp: Dict[str, str] = {}
        if man and isinstance(qc.get("passed_clips"), Mapping) and qc["passed_clips"]:
            try:
                from .autoprod_orchestrator import NO_FINGERPRINT as _NO_FP, stale_audit_shots as _stale_fp
                man_shots = {str(s.get("shot_id")): s for s in (man.get("shots") or []) if isinstance(s, Mapping) and s.get("shot_id")}
                per_shot_map = qc.get("per_shot_qc") if isinstance(qc.get("per_shot_qc"), Mapping) else {}
                raw_stale = {sid: why for sid, why in _stale_fp(qc, man_shots, None, film=pdir).items() if sid in qc["passed_clips"]}
                if not _mf_on:
                    hand_p = {
                        sid for sid, why in raw_stale.items()
                        if why == _NO_FP and isinstance(per_shot_map.get(sid), Mapping)
                        and "fingerprint" in per_shot_map[sid] and not per_shot_map[sid]["fingerprint"]
                    }
                    raw_stale = {sid: why for sid, why in raw_stale.items() if sid not in hand_p}
                stale_fp = raw_stale
            except Exception:
                stale_fp = {}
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
        elif stale_fp:
            gates["qc_audit"] = {
                "status": "FAIL",
                "detail": f"stale/missing render fingerprint on {sorted(stale_fp)}",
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

    # 8. Master & EDL lock — verify reviewed EDL, live EDL staleness, AND master_lock shot_timeline agreement (P0-B / R3-C03)!
    master_out_dir = pdir / "MASTER_OUTPUT"
    master_lock_path = master_out_dir / "master_lock.json"
    edl_lock_path = master_out_dir / "edl_lock.json"
    master_lock_exists = master_lock_path.is_file()
    edl_lock_exists = edl_lock_path.is_file()
    master_lock = _read_json_safe(master_lock_path)
    edl_doc = _read_json_safe(edl_lock_path)
    from . import edl_lock as _edl_ep
    live_edl: Optional[Dict[str, Any]] = None
    if man and qc and isinstance(qc.get("passed_clips"), Mapping) and qc["passed_clips"]:
        live_edl = _edl_ep.compute_edl(
            [s for s in (man.get("shots") or []) if isinstance(s, Mapping) and str(s.get("shot_id")) in qc["passed_clips"]],
            qc["passed_clips"],
            qc.get("per_shot_qc") if isinstance(qc.get("per_shot_qc"), Mapping) else {},
        )
    rev_edl: Optional[Dict[str, Any]] = None
    rev_edl_err: Optional[str] = None
    try:
        rev_edl = _edl_ep.load_reviewed_edl(pdir)
    except (OSError, ValueError) as exc:
        rev_edl_err = f"reviewed EDL unreadable ({type(exc).__name__})"
    tl_mismatch_detail: Optional[str] = None
    master_sha_err: Optional[str] = None
    master_verified = False
    if master_lock_exists and (master_lock is None or not isinstance(master_lock, Mapping) or not master_lock):
        master_sha_err = "master_lock.json empty, malformed, or unreadable"
    elif isinstance(master_lock, Mapping) and master_lock:
        m_sha = str(master_lock.get("sha256") or "").strip().lower()
        m_name = master_lock.get("master_mp4")
        if not _is_sha256_hex(m_sha):
            master_sha_err = "master_lock.json missing or invalid sha256"
        elif not (isinstance(m_name, str) and m_name.strip()):
            master_sha_err = "master_lock.json missing master_mp4 filename"
        elif Path(m_name.strip()).name != m_name.strip() or "/" in m_name or "\\" in m_name:
            master_sha_err = f"master_lock.json invalid master_mp4 filename ({m_name!r})"
        elif not m_name.strip().lower().endswith(".mp4"):
            master_sha_err = f"master_lock.json master_mp4 must be an .mp4 file ({m_name.strip()!r})"
        else:
            m_mp4 = master_out_dir / m_name.strip()
            if not m_mp4.is_file():
                master_sha_err = f"locked master MP4 missing ({m_mp4.name})"
            elif m_mp4.stat().st_size <= 0:
                master_sha_err = f"locked master MP4 is empty ({m_mp4.name})"
            else:
                cur_m_sha = _default_file_sha256(m_mp4)
                if not cur_m_sha or cur_m_sha.lower() != m_sha:
                    master_sha_err = f"master MP4 sha256 mismatch vs master_lock.json ({m_mp4.name})"
        checked_any_edl = False
        for _edl_lbl, _edl_ref in (("edl_lock", edl_doc), ("live_edl", live_edl), ("reviewed_edl", rev_edl)):
            if _edl_ref and _edl_ref.get("edl_sha256"):
                checked_any_edl = True
                tl_chk = _edl_ep.verify_master_timeline(_edl_ref, master_lock)
                if not tl_chk["ok"]:
                    tl_mismatch_detail = f"master_lock timeline mismatch vs {_edl_lbl} ({tl_chk['reason']})"
                    break
        if not checked_any_edl and not tl_mismatch_detail:
            tl_schema = _edl_ep.validate_master_timeline_schema(master_lock)
            if not tl_schema["ok"]:
                tl_mismatch_detail = f"master_lock timeline schema invalid ({tl_schema['reason']})"
        if not master_sha_err and not tl_mismatch_detail and master_lock.get("shot_timeline"):
            master_verified = True
    has_untracked_master_mp4 = (not master_lock_exists) and master_out_dir.is_dir() and any(master_out_dir.glob("*.mp4"))
    has_edl_without_master = edl_lock_exists and not master_lock_exists
    if has_untracked_master_mp4:
        gates["master_lock"] = {"status": "FAIL", "detail": "master MP4 exists without master_lock.json"}
    elif master_sha_err:
        gates["master_lock"] = {"status": "FAIL", "detail": master_sha_err}
    elif tl_mismatch_detail:
        gates["master_lock"] = {"status": "FAIL", "detail": tl_mismatch_detail}
    elif master_lock_exists and not (isinstance(master_lock, Mapping) and master_lock.get("shot_timeline")):
        gates["master_lock"] = {"status": "FAIL", "detail": "master_lock.json missing shot_timeline"}
    elif has_edl_without_master:
        gates["master_lock"] = {"status": "FAIL", "detail": "edl_lock.json exists without master_lock.json"}
    elif master_verified:
        gates["master_lock"] = {"status": "PASS", "detail": str(master_lock.get("master_mp4"))}
    else:
        gates["master_lock"] = {"status": "NOT_RUN", "detail": "no master_lock.json"}
    if rev_edl_err:
        gates["edl_lock"] = {"status": "FAIL", "detail": rev_edl_err}
    elif has_untracked_master_mp4:
        gates["edl_lock"] = {"status": "FAIL", "detail": "master MP4 exists without master_lock.json"}
    elif master_sha_err:
        gates["edl_lock"] = {"status": "FAIL", "detail": master_sha_err}
    elif tl_mismatch_detail:
        gates["edl_lock"] = {"status": "FAIL", "detail": tl_mismatch_detail}
    elif master_lock_exists and not master_verified:
        gates["edl_lock"] = {"status": "FAIL", "detail": "master_lock.json unverified"}
    elif rev_edl and live_edl and _edl_ep.check_edl_staleness(rev_edl, live_edl)["stale"]:
        st_rev = _edl_ep.check_edl_staleness(rev_edl, live_edl)
        gates["edl_lock"] = {"status": "STALE", "detail": f"reviewed EDL drifted on {st_rev['changed_shots']}"}
    elif edl_lock_exists and (edl_doc is None or not edl_doc.get("edl_sha256")):
        gates["edl_lock"] = {"status": "FAIL", "detail": "edl_lock.json empty, malformed, or unreadable"}
    elif not edl_lock_exists:
        gates["edl_lock"] = {"status": "NOT_RUN", "detail": "no edl_lock.json"}
    elif live_edl is not None:
        stale_info = _edl_ep.check_edl_staleness(edl_doc, live_edl)
        if stale_info["stale"]:
            gates["edl_lock"] = {"status": "STALE", "detail": f"EDL drifted on {stale_info['changed_shots']}"}
        elif not master_verified:
            gates["edl_lock"] = {"status": "FAIL", "detail": "edl_lock.json exists without verified master_lock.json and master MP4"}
        else:
            gates["edl_lock"] = {"status": "PASS", "detail": str(edl_doc.get("edl_sha256"))[:16]}
    elif not master_verified:
        gates["edl_lock"] = {"status": "FAIL", "detail": "edl_lock.json exists without verified master_lock.json and master MP4"}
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
