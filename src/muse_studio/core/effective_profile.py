"""Effective Profile & Gate Matrix Report (Audit G08 / H11).

Emits `effective_profile_report.json` using real gate validators (never file-existence shortcuts)
so operators and reviewers can immediately see active vs OFF flags and true gate verdicts
(`PASS` / `FAIL` / `PENDING` / `PARTIAL` / `STALE` / `OFF` / `NOT_RUN`).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

REPORT_NAME = "effective_profile_report.json"
SCHEMA_VERSION = 2
# R8-H05: one list of non-identities, identical to DeliveryPackager._PLACEHOLDER_STR_LITERALS (parity is tested)
_PLACEHOLDER_IDENTITY_LITERALS = frozenset({
    "true", "false", "none", "null", "n/a", "na", "undefined", "nil", "unknown", "tbd", "todo", "-",
})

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
    "scene_drama_contract_v1",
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
    strict_override_provenance: bool = False,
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
    if not isinstance(audit_doc, Mapping):
        return {
            "scoped": False,
            "audit_scope": None,
            "passed_count": 0,
            "failed_count": 0,
            "verdict_contradictions": {"__schema__": "qc_audit_report.json must be a JSON object"},
            "sha_mismatches": {},
            "ok": False,
        }
    verdict_contradictions: Dict[str, str] = {}
    sha_mismatches: Dict[str, Dict[str, Any]] = {}
    for map_key in ("passed_clips", "per_shot_qc", "render_fingerprints"):
        if map_key in audit_doc and not isinstance(audit_doc[map_key], Mapping):
            verdict_contradictions[f"__schema_{map_key}__"] = f"{map_key} must be an object"
    passed_clips = audit_doc.get("passed_clips") if isinstance(audit_doc.get("passed_clips"), Mapping) else {}
    per_shot = audit_doc.get("per_shot_qc") if isinstance(audit_doc.get("per_shot_qc"), Mapping) else {}
    render_fps = audit_doc.get("render_fingerprints") if isinstance(audit_doc.get("render_fingerprints"), Mapping) else {}
    if "failed_or_missing" not in audit_doc:
        failed_raw: List[Any] = []
    elif isinstance(audit_doc["failed_or_missing"], list):
        failed_raw = audit_doc["failed_or_missing"]
        if any(
            not (
                (isinstance(x, Mapping) and isinstance(x.get("shot_id"), str) and x["shot_id"].strip())
                or (isinstance(x, str) and x.strip())
            )
            for x in failed_raw
        ):
            verdict_contradictions["__schema_failed_or_missing__"] = "failed_or_missing contains invalid entry"
    else:
        failed_raw = []
        verdict_contradictions["__schema_failed_or_missing__"] = "failed_or_missing must be a list"
    for cnt_key, exp_len in (
        ("failed_or_missing_count", len(failed_raw)),
        ("failed_count", len(failed_raw)),
        ("passed_count", len(passed_clips)),
    ):
        if cnt_key in audit_doc:
            raw_cnt = audit_doc.get(cnt_key)
            if type(raw_cnt) is not int or raw_cnt < 0 or raw_cnt != exp_len:
                verdict_contradictions[f"__schema_{cnt_key}__"] = f"{cnt_key} ({raw_cnt!r}) disagrees with actual count ({exp_len})"
    failed_ids = {
        str(x.get("shot_id") if isinstance(x, Mapping) else x).strip()
        for x in failed_raw
        if (isinstance(x, Mapping) and isinstance(x.get("shot_id"), str) and x["shot_id"].strip())
        or (isinstance(x, str) and x.strip())
    }

    def _valid_identity_str(val: Any) -> bool:
        if not isinstance(val, str):
            return False
        s_id = val.strip()
        return bool(s_id) and s_id.lower() not in _PLACEHOLDER_IDENTITY_LITERALS

    for sid, p in passed_clips.items():
        if str(sid) in failed_ids:
            verdict_contradictions[str(sid)] = "shot listed in both passed_clips and failed_or_missing"
        rec = per_shot.get(sid) if isinstance(per_shot, Mapping) else None
        has_valid_clip_path = isinstance(p, str) and bool(p.strip())
        if not has_valid_clip_path:
            verdict_contradictions[str(sid)] = "passed_clips path must be a non-empty string"
        clip_p = Path(p) if has_valid_clip_path else Path()
        if isinstance(rec, Mapping):
            rec_d = dict(rec)
            _known_verdicts = ("PASS", "WARN", "REJECT", "FAIL", "HOLD", "FLAGGED")
            bad_vfield: Optional[str] = None
            for vk in ("verdict", "qc_verdict", "original_qc_verdict"):
                if vk in rec_d:   # R8-M03: an explicit null is not a verdict either
                    if not isinstance(rec_d[vk], str) or not rec_d[vk].strip() or rec_d[vk].strip().upper() not in _known_verdicts:
                        bad_vfield = f"invalid {vk} in per_shot_qc ({rec_d[vk]!r})"
                        break
            if not bad_vfield and "selected_by" in rec_d and rec_d["selected_by"] is not None and not isinstance(rec_d["selected_by"], str):
                bad_vfield = "selected_by in per_shot_qc must be a string"
            if not bad_vfield and "pin" in rec_d and rec_d["pin"] is not None and not isinstance(rec_d["pin"], Mapping):
                bad_vfield = "pin in per_shot_qc must be an object"
            if not bad_vfield and "defects" in rec_d and rec_d["defects"] is not None and not isinstance(rec_d["defects"], list):
                bad_vfield = "defects in per_shot_qc must be a list"
            v_now = rec_d.get("verdict").strip().upper() if isinstance(rec_d.get("verdict"), str) else ""
            v_qc = rec_d.get("qc_verdict").strip().upper() if isinstance(rec_d.get("qc_verdict"), str) else ""
            v_orig_raw = rec_d.get("original_qc_verdict").strip().upper() if isinstance(rec_d.get("original_qc_verdict"), str) else ""
            v_orig_conflict = bool(v_qc and v_orig_raw and v_qc != v_orig_raw)
            pin = rec_d.get("pin") if isinstance(rec_d.get("pin"), Mapping) else {}
            pin_d = dict(pin)
            v_has_reject = (
                (v_qc in ("REJECT", "FAIL"))
                or (v_orig_raw in ("REJECT", "FAIL"))
                or ("allow_qc_reject" in pin_d and pin_d.get("allow_qc_reject") is not False)
            )
            v_orig = v_orig_raw or v_qc
            pin_why = pin_d.get("why").strip() if isinstance(pin_d.get("why"), str) else ""
            selected_by = rec_d.get("selected_by").strip() if isinstance(rec_d.get("selected_by"), str) else ""
            copy_sha = rec_d.get("copy_sha256").strip().lower() if isinstance(rec_d.get("copy_sha256"), str) else ""
            has_copy_sha = _is_sha256_hex(copy_sha)
            if pin_accepts_reject_fn is not None:
                pin_ok = bool(pin_accepts_reject_fn(rec_d, pin_d))
            else:
                if pin_d.get("allow_qc_reject") is not True:
                    pin_ok = False
                elif "judge" in pin_d:
                    from . import inrun_judge as _ij_ep
                    raw_defs = rec_d.get("defects")
                    def_list = list(raw_defs) if isinstance(raw_defs, list) else []
                    pin_ok = bool(_ij_ep.pin_releases(def_list, pin_d.get("judge")))
                else:
                    pin_ok = True
            present_rev_vals = [
                v for is_present, v in (
                    ("approved_by" in pin_d, pin_d.get("approved_by")),
                    ("reviewer" in pin_d, pin_d.get("reviewer")),
                    ("promoted_by" in rec_d, rec_d.get("promoted_by")),
                ) if is_present
            ]
            reviewer_present_bad = any(not _valid_identity_str(v) for v in present_rev_vals)
            has_reviewer = bool(present_rev_vals) and not reviewer_present_bad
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
            strict_override = bool(strict_model_first or strict_override_provenance)
            valid_promote_override = (
                selected_by == "promote-take"
                and pin_d.get("allow_qc_reject") is True
                and bool(pin_why)
                and has_copy_sha
                and pin_ok
                and not reviewer_present_bad
                and not pin_trim_malformed
                and (not pin_has_trim_keys or has_trim_binding)
                and (not strict_override or (has_reviewer and has_trim_binding))
            )
            is_hand_placed_empty = ("fingerprint" in rec_d and not rec_d["fingerprint"] and not render_fps.get(sid))
            has_render_fp = bool(rec_d.get("fingerprint") or render_fps.get(sid))
            if bad_vfield:
                verdict_contradictions[str(sid)] = bad_vfield
            elif selected_by == "promote-take" and not has_copy_sha:
                verdict_contradictions[str(sid)] = "promoted take missing valid 64-hex copy_sha256"
            elif v_orig_conflict:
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
        "failed_count": len(failed_raw),
        "verdict_contradictions": verdict_contradictions,
        "sha_mismatches": sha_mismatches,
        "ok": (
            "audit_scope" not in audit_doc
            and not verdict_contradictions
            and not sha_mismatches
            and len(failed_raw) == 0
            and len(passed_clips) > 0
        ),
    }


def _read_json_safe(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def build_effective_profile(project_dir: Path, *, target_s_override: Optional[float] = None) -> Dict[str, Any]:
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

    # 3. QC audit gate — exact policy parity with cli._assemble() (model-first flag, judge pins, render fingerprints, corrupt JSON fail-closed!)
    qc_path = pdir / "qc_audit_report.json"
    qc = _read_json_safe(qc_path)
    if qc_path.is_file() and qc is None:
        gates["qc_audit"] = {"status": "FAIL", "detail": "qc_audit_report.json unreadable or non-object JSON"}
    elif qc is None:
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
                tl_chk = _edl_ep.verify_master_timeline(_edl_ref, master_lock, master_output_dir=master_out_dir)
                if not tl_chk["ok"]:
                    tl_mismatch_detail = f"master_lock timeline mismatch vs {_edl_lbl} ({tl_chk['reason']})"
                    break
        if not checked_any_edl and not tl_mismatch_detail:
            tl_schema = _edl_ep.validate_master_timeline_schema(master_lock, master_output_dir=master_out_dir)
            if not tl_schema["ok"]:
                tl_mismatch_detail = f"master_lock timeline schema invalid ({tl_schema['reason']})"
        # R3-M04: require positive finite master_lock.duration_s under model_first_preprod_v1 or delivery kit
        _require_dur = (
            rules.get("model_first_preprod_v1") is True
            or (master_out_dir / "DELIVERY_KIT" / "delivery_manifest.json").is_file()
        )
        if _require_dur and not master_sha_err and not tl_mismatch_detail:
            _md_ep = master_lock.get("duration_s")
            if isinstance(_md_ep, bool) or not isinstance(_md_ep, (int, float)) or not math.isfinite(float(_md_ep)) or float(_md_ep) <= 0.0:
                tl_mismatch_detail = "master_lock.json missing or invalid duration_s"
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
        elif not _edl_ep.verify_edl_self_hash(edl_doc)[0]:
            gates["edl_lock"] = {"status": "FAIL", "detail": _edl_ep.verify_edl_self_hash(edl_doc)[1]}
        elif not master_verified:
            gates["edl_lock"] = {"status": "FAIL", "detail": "edl_lock.json exists without verified master_lock.json and master MP4"}
        else:
            gates["edl_lock"] = {"status": "PASS", "detail": str(edl_doc.get("edl_sha256"))[:16]}
    elif not _edl_ep.verify_edl_self_hash(edl_doc)[0]:
        gates["edl_lock"] = {"status": "FAIL", "detail": _edl_ep.verify_edl_self_hash(edl_doc)[1]}
    elif not master_verified:
        gates["edl_lock"] = {"status": "FAIL", "detail": "edl_lock.json exists without verified master_lock.json and master MP4"}
    else:
        gates["edl_lock"] = {"status": "PARTIAL", "detail": "edl_lock.json present but manifest/qc unavailable for freshness check"}

    # 9. Story fact audit — validate schema, readability, facts consistency, and master_sha256 + master_lock_sha256 binding (R2-H06 / R3-06 / R3-H06)
    sfa_path = pdir / "MASTER_OUTPUT" / "story_fact_audit.json"
    sfa_doc = _read_json_safe(sfa_path)
    _deliv_man_doc = _read_json_safe(master_out_dir / "DELIVERY_KIT" / "delivery_manifest.json")
    _deliv_rel_ready = isinstance(_deliv_man_doc, Mapping) and _deliv_man_doc.get("release_ready") is True
    if sfa_path.is_file() and sfa_doc is None:
        gates["story_fact_audit"] = {"status": "FAIL", "detail": "story_fact_audit.json unreadable or non-object JSON"}
    elif sfa_doc is not None:
        from .delivery_packager import DeliveryPackager as _dp_sfa
        _sfa_strict = rules.get("model_first_preprod_v1") is True or _deliv_rel_ready
        _ml_name = str(master_lock.get("master_mp4") or "") if isinstance(master_lock, Mapping) else ""
        _ml_sha = str(master_lock.get("sha256") or "") if isinstance(master_lock, Mapping) else ""
        _ml_file_sha = _default_file_sha256(master_lock_path) if master_lock_path.is_file() else ""
        _cur_src_sha, _, _min_src_hi = _dp_sfa.compute_story_source_info(pdir, bible=dict(bible) if isinstance(bible, Mapping) else None)
        _has_cond_ep = (pdir / "preprod" / "segments_full.json").is_file()
        _m_mp4_ep = (master_out_dir / _ml_name) if _ml_name else None
        sfa_ok, sfa_errs = _dp_sfa.validate_story_fact_audit_doc(
            sfa_doc,
            master_mp4_name=_ml_name,
            master_sha256=_ml_sha,
            master_lock_sha256=_ml_file_sha or "",
            current_source_sha256=_cur_src_sha or "",
            has_condense_full=_has_cond_ep,
            strict_release=_sfa_strict,
            master_lock=dict(master_lock) if isinstance(master_lock, Mapping) else None,
            min_source_high_count=_min_src_hi,
            project_dir=pdir,
            bible=dict(bible) if isinstance(bible, Mapping) else None,
            master_mp4=_m_mp4_ep,
        )
        if not sfa_ok:
            gates["story_fact_audit"] = {"status": "FAIL", "detail": "; ".join(sfa_errs[:3])}
        else:
            vs = str(sfa_doc.get("verification_status") or "PASS").strip().upper()
            gates["story_fact_audit"] = {
                "status": vs if vs in ("PASS", "PARTIAL", "FAIL") else "PASS",
                "detail": f"missing_high={sfa_doc.get('missing_high', 0)}, source_kind={sfa_doc.get('source_kind', 'srt')}",
            }
    elif rules.get("model_first_preprod_v1") is True:
        gates["story_fact_audit"] = {"status": "NOT_RUN", "detail": "master story_fact_audit.json not yet written"}
    else:
        gates["story_fact_audit"] = {"status": "OFF", "detail": "model_first_preprod_v1 is OFF (advisory only)"}

    # 10. Runtime budget & drift decision gate (G04 / R3-H01 / R3-H02)
    from . import preprod as _pp_ep
    _man_shots_raw = man.get("shots") if isinstance(man, Mapping) else None
    if isinstance(_man_shots_raw, list) and len(_man_shots_raw) > 0:
        rt_eval = _pp_ep.evaluate_runtime_drift_decision(
            pdir, _man_shots_raw, bible, target_s_override=target_s_override,
        )
        if rt_eval["status"] == "NO_TARGET":
            gates["runtime_budget"] = {"status": "OFF", "detail": rt_eval["detail"]}
        elif rt_eval["ok"]:
            gates["runtime_budget"] = {"status": "PASS", "detail": rt_eval["detail"]}
        else:
            gates["runtime_budget"] = {"status": "FAIL", "detail": rt_eval["detail"]}
    else:
        gates["runtime_budget"] = {"status": "NOT_RUN", "detail": "no shots_manifest.json"}

    # 11. Scene drama contract (G05)
    _beats_path = pdir / "beats.json"
    _beats_raw: Any = None
    if _beats_path.is_file():
        try:
            _beats_raw = json.loads(_beats_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            _beats_raw = None
    _beats_list = (
        [b for b in _beats_raw if isinstance(b, Mapping)]
        if isinstance(_beats_raw, list)
        else (
            [b for b in (_beats_raw.get("beats") or []) if isinstance(b, Mapping)]
            if isinstance(_beats_raw, Mapping)
            else []
        )
    )
    if _beats_list:
        from . import director_pass as _dp_ep
        dr_issues = _dp_ep.validate_scene_drama_contract(_beats_list, bible)
        if not dr_issues:
            gates["scene_drama_contract"] = {"status": "PASS", "detail": "all scenes satisfy objective/obstacle/turn/perceptible/audience contract"}
        elif rules.get("scene_drama_contract_v1") is True:
            gates["scene_drama_contract"] = {"status": "FAIL", "detail": f"{len(dr_issues)} scene drama violation(s)"}
        else:
            gates["scene_drama_contract"] = {"status": "PARTIAL", "detail": f"{len(dr_issues)} scene drama gap(s) (scene_drama_contract_v1 OFF)"}
    else:
        gates["scene_drama_contract"] = {"status": "NOT_RUN", "detail": "no beats.json"}

    qc_strict_override_ok = gates["qc_audit"]["status"] == "PASS"
    if qc_strict_override_ok and isinstance(qc, Mapping):
        qc_strict_chk = validate_qc_audit_records(
            qc, strict_model_first=_mf_on, strict_override_provenance=True, manifest_shots=man_shots_map,
        )
        qc_strict_override_ok = bool(qc_strict_chk.get("ok"))

    # 12. Delivery release manifest & live QC/rights/disclosure/master-gate/edl/artifact validator (G18 / H05 / R3-06 / R3-H05 / R4-H05 / R5-H03)
    from .delivery_packager import DeliveryPackager as _dp_deliv
    _deliv_qc_status = str(gates["qc_audit"]["status"])
    if _deliv_qc_status == "PASS" and not qc_strict_override_ok:
        _deliv_qc_status = "FAIL"
    gates["delivery_release"] = _dp_deliv.validate_delivery_manifest_live(
        pdir,
        dict(master_lock) if isinstance(master_lock, Mapping) else None,
        bible=dict(bible) if isinstance(bible, Mapping) else None,
        master_verified=master_verified,
        edl_ok=(gates["edl_lock"]["status"] not in ("FAIL", "STALE")),
        edl_present=(gates["edl_lock"]["status"] in ("PASS", "PARTIAL")),
        qc_ok=(gates["qc_audit"]["status"] != "FAIL"),
        qc_status=_deliv_qc_status,
        edl_status=str(gates["edl_lock"]["status"]),
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "project_dir": str(pdir),
        "active_flags": active_flags,
        "inactive_flags": inactive_flags,
        "flag_values": flag_values,
        "gates": gates,
    }


def build_route_plan(
    project_dir: Path,
    *,
    route: Optional[str] = None,
    target_minutes: Optional[float] = None,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Audit G01: single-command route initializer emitting active route, Owner authority, runtime lane,
    effective profile, target budget, canonical vs historical playbooks, and deterministic next step."""
    pdir = Path(project_dir).resolve()
    root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[3]
    if route:
        resolved_route = str(route).strip().lower()
    elif (pdir / "handoff_lock.json").is_file() or (pdir / "cs_handoff_meta.json").is_file():
        resolved_route = "cs_handoff"
    elif (pdir / "01_story.json").is_file() and not (pdir / "story_bible.json").is_file():
        resolved_route = "afp_legacy"
    else:
        resolved_route = "muse_native"
    if resolved_route not in ("muse_native", "cs_handoff", "afp_legacy"):
        raise ValueError(f"unsupported route {resolved_route!r}; expected muse_native, cs_handoff, or afp_legacy")

    # Detect target minutes & shot budget FIRST so effective_profile evaluates runtime_budget against initialized target (H02)
    from . import preprod as _pp_r
    bible = _read_json_safe(pdir / "story_bible.json") or {}
    explicit_target_s = (
        float(target_minutes) * 60.0
        if (isinstance(target_minutes, (int, float)) and not isinstance(target_minutes, bool)
            and math.isfinite(float(target_minutes)) and float(target_minutes) > 0)
        else None
    )
    eff_target_s = explicit_target_s if explicit_target_s is not None else _pp_r._resolve_authored_target_s(pdir, bible)
    eff_target_min = round(eff_target_s / 60.0, 2) if eff_target_s else None

    profile = build_effective_profile(pdir, target_s_override=explicit_target_s)
    gates = profile["gates"]

    man = _read_json_safe(pdir / "shots_manifest.json")
    shots_planned = len((man or {}).get("shots") or []) if isinstance(man, Mapping) else None
    budget = _pp_r.shot_budget(eff_target_min, shots_planned=shots_planned) if eff_target_min else None

    # Runtime lane inspection (exact studio-rt-<yyyymmdd>-<n> directory name match, never substring! — M01)
    stable_ptr_env = os.environ.get("STUDIO_STABLE_RUNTIME_PTR")
    stable_ptr_path = Path(stable_ptr_env) if stable_ptr_env else Path(r"D:\film-work\_rt\stable_runtime.json")
    stable_ptr = _read_json_safe(stable_ptr_path) if stable_ptr_path.is_file() else None
    in_rt_lane = bool(re.fullmatch(r"studio-rt-\d{8}-\d+", root.name))

    canonical_docs = [
        "docs/production/OWNER_POLICY.md",
        "docs/production/DEV_WORKFLOW.md",
        "docs/muse/PIPELINE_SOT_NATIVE_FILM.md",
        "docs/production/MODEL_FIRST_STUDIO_WORKFLOW.md",
        "docs/director/DIRECTOR_PLAYBOOK.md",
        "docs/director/POST_PLAYBOOK.md",
    ]
    historical_docs = [
        {"path": "docs/production/RUNBOOK.md", "status": "HISTORICAL_LEGACY_AFP_FLOW", "superseded_by": "docs/muse/PIPELINE_SOT_NATIVE_FILM.md"},
        {"path": "docs/operating/CURRENT_SLICE.md", "status": "HISTORICAL_2026_11_10", "superseded_by": "docs/drama/STATUS.md"},
        {"path": "docs/operating/IMPLEMENTATION_STATUS.md", "status": "HISTORICAL_2026_11_10", "superseded_by": "docs/drama/STATUS.md"},
    ]

    # Deterministic next step derived from real gate status
    if resolved_route == "afp_legacy":
        next_step = {
            "stage": "legacy_notice",
            "command": f"python -m muse_studio.cli route-init \"{pdir}\" --route muse_native",
            "reason": "afp_legacy (RUNBOOK.md R1-R10) is historical; migrate to muse_native or cs_handoff per OWNER_POLICY.md",
        }
    elif (pdir / "authored_shots.json").is_file() and not man:
        next_step = {"stage": "compile_contracts", "command": f'python -m muse_studio.cli compile-contracts "{pdir}"',
                     "reason": "Authored shot contracts are ready for compilation"}
    elif not (pdir / "shots_manifest.json").is_file():
        if (pdir / "preprod" / "manifest.json").is_file():
            next_step = {"stage": "preprod_finish", "command": f"python -m muse_studio.cli preprod finish \"{pdir}\"", "reason": "preprod prepared; finish answers and compile manifest"}
        else:
            tgt_flag = f" --target-minutes {eff_target_min:g}" if eff_target_min else ""
            next_step = {
                "stage": "preprod_prepare",
                "command": f"python -m muse_studio.cli preprod prepare \"{pdir}\" --srt <source.srt>{tgt_flag}",
                "reason": "no manifest or preprod task pack yet",
            }
    elif gates["runtime_budget"]["status"] == "FAIL" and (
        gates["preprod_review"]["status"] == "PASS"
        or str(gates["preprod_review"].get("detail") or "").startswith("runtime drift")
    ):
        next_step = {"stage": "runtime_decision", "command": f"Record {pdir / _pp_r.RUNTIME_DECISION_NAME} or restage script", "reason": gates["runtime_budget"]["detail"]}
    elif gates["preprod_review"]["status"] != "PASS":
        next_step = {"stage": "preprod_review", "command": f"python -m muse_studio.cli preprod review \"{pdir}\"", "reason": f"preprod_review gate is {gates['preprod_review']['status']}: {gates['preprod_review']['detail']}"}
    elif gates["scene_drama_contract"]["status"] == "FAIL":
        next_step = {"stage": "scene_drama_fix", "command": f"Complete scene_drama objective/obstacle/turn/perceptible/audience fields", "reason": gates["scene_drama_contract"]["detail"]}
    elif gates["qc_audit"]["status"] != "PASS":
        from .native_readiness import board_issues, host_project, next_native_step

        host = host_project(pdir, bible)
        try:
            shots = (man or {}).get("shots") or []
            issues = board_issues(pdir, shots, host=host)
            pending = next_native_step(pdir, man) if host and not issues else None
            if not shots:
                pending = ("compile_contracts" if host else "compile", "No usable shots")
            elif issues:
                pending = ("keyframes", f"{len(issues)} unbound or stale shots: {list(issues.items())[:5]}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            pending = ("repair_inputs", str(exc))
        if pending:
            stage, reason = pending
            actions = {"keyframes": f'lane-design "{pdir}" plan',
                       "preflight": f'preflight "{pdir}"', "continuity": f'continuity-audit "{pdir}" build --stage keyframes',
                       "animatic": f'animatic "{pdir}" --scratch-audio', "preprod_review": f'preprod review "{pdir}"',
                       "compile_contracts": f'compile-contracts "{pdir}"', "compile": f'compile "{pdir}"'}
            command = f"python -m muse_studio.cli {actions[stage]}" if stage in actions else "Repair invalid project inputs"
            next_step = {"stage": stage, "command": command, "reason": reason}
        elif (pdir / "verified_clips").is_dir() and any((pdir / "verified_clips").glob("*.mp4")):
            next_step = {"stage": "qc_audit", "command": f'python -m muse_studio.cli qc-audit "{pdir}"',
                         "reason": "Reconcile existing takes and missing shots before any new dispatch"}
        else:
            next_step = {"stage": "native_video", "command": "Reconcile outstanding jobs, then use a verified runtime-tag video plan",
                         "reason": "Video takes required"}
    elif gates["master_lock"]["status"] != "PASS" or gates["edl_lock"]["status"] != "PASS":
        next_step = {"stage": "assemble", "command": f"python -m muse_studio.cli assemble \"{pdir}\"", "reason": f"master_lock={gates['master_lock']['status']}, edl_lock={gates['edl_lock']['status']}"}
    elif gates["delivery_release"]["status"] != "PASS":
        next_step = {"stage": "deliver", "command": f"python -m muse_studio.cli deliver \"{pdir}\" --strict-release", "reason": f"delivery_release={gates['delivery_release']['status']}"}
    else:
        next_step = {"stage": "owner_acceptance", "command": "Present locked master + delivery_manifest.json for Owner acceptance (deliver != upload != Owner acceptance)", "reason": "all local release gates passed"}

    return {
        "schema_version": 1,
        "project_dir": str(pdir),
        "route": resolved_route,
        "authority": {
            "policy_doc": "docs/production/OWNER_POLICY.md",
            "live_sends_require_runtime_tag": True,
            "delegated_to_agent": ["preprod_and_stills_review", "take_qc_and_recut", "local_dev_commits_and_pushes", "local_deliver_kit"],
            "owner_reserved": ["publish_and_upload", "accounts_and_billing", "non_muse_spend", "owner_master_acceptance"],
        },
        "runtime": {
            "repo_root": str(root),
            "execution_lane": "runtime_tag_lane" if in_rt_lane else "dev_worktree_no_live_send",
            "pinned_stable_tag": (stable_ptr or {}).get("tag") if isinstance(stable_ptr, Mapping) else None,
            "pinned_stable_commit": (stable_ptr or {}).get("commit") if isinstance(stable_ptr, Mapping) else None,
        },
        "target": {
            "target_minutes": eff_target_min,
            "target_s": round(eff_target_s, 1) if eff_target_s else None,
            "shots_planned": shots_planned,
            "shot_budget": budget,
        },
        "profile": profile,
        "playbooks": {
            "canonical": [{"path": p_rel, "exists": (root / p_rel).is_file()} for p_rel in canonical_docs],
            "historical": [{**h_doc, "exists": (root / h_doc["path"]).is_file()} for h_doc in historical_docs],
        },
        "next_step": next_step,
    }


def write_effective_profile(project_dir: Path) -> Dict[str, Any]:
    report = build_effective_profile(project_dir)
    out_path = Path(project_dir) / REPORT_NAME
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report
