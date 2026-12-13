"""Dailies -> Selects -> Scene Recut Editorial Engine (`dailies_recut.py`).

Implements the post-generation editorial loop identified in the 2-round architecture & craft review:
1. `build_dailies_packet(project_dir)`:
   - Joins technical QC windows (`qc_audit_report.json`), ASR spoken word spans, performance cards, and measured
     adjacent-cut visual boundary metrics (tail-of-prev vs head-of-curr luma/color jump & framing step) into
     `<project>/dailies_packet.json` so an independent reviewer (`gpt-6-astra`) can judge acting, pacing, and cut
     compatibility across takes rather than automatically keeping the longest raw QC-passing window.
2. `apply_scene_recut(project_dir, selects_doc)`:
   - Validates reviewer selects (`selected_take`, `in_s`, `out_s`, `j_cut_prelap_s`, `l_cut_trail_s`,
     `sound_bridge_prelap_s`, `silence_pocket_s`, `pickup_needed`, `reason`) against hard technical eligibility:
     * Rejects any recut window escaping `[qc_trim_in_s, qc_trim_out_s]` unless `allow_qc_override` + `why` is set.
     * Rejects any recut window that truncates spoken ASR dialogue words (`RECUT_CLIPS_SPOKEN_DIALOGUE`).
   - Rebuilds the scene's `shots_manifest.json` timing/editorial fields and updates `qc_audit_report.json`
     `trim_window` (preserving `qc_max_trim_in_s` / `qc_max_trim_out_s` provenance) so `MasterAssembler` cuts to the
     exact editorial recut EDL, and emits `<project>/scene_recut_report.json` listing any missing coverage pickups.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy as np

from .native_audio import clip_speech

DAILIES_PACKET_FILE = "dailies_packet.json"
SCENE_RECUT_REPORT_FILE = "scene_recut_report.json"


def _sample_frame_stats(clip_path: Path, t_s: float) -> Optional[Dict[str, float]]:
    if not clip_path.is_file():
        return None
    cap = cv2.VideoCapture(str(clip_path))
    if not cap.isOpened():
        return None
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t_s)) * 1000.0)
        ok, frm = cap.read()
        if not ok or frm is None:
            return None
        sm = cv2.resize(frm, (160, 90), interpolation=cv2.INTER_AREA)
        ycrcb = cv2.cvtColor(sm, cv2.COLOR_BGR2YCrCb).astype(np.float32)
        return {
            "mean_luma": round(float(np.mean(ycrcb[:, :, 0])), 2),
            "mean_cr": round(float(np.mean(ycrcb[:, :, 1])), 2),
            "mean_cb": round(float(np.mean(ycrcb[:, :, 2])), 2),
        }
    finally:
        cap.release()


def _speech_bounds_from_metrics(metrics: Mapping[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    dqc = metrics.get("dialogue_qc") if isinstance(metrics.get("dialogue_qc"), Mapping) else {}
    words = dqc.get("words") if isinstance(dqc.get("words"), list) else []
    starts: List[float] = []
    ends: List[float] = []
    for w in words:
        if isinstance(w, Mapping):
            if w.get("start") is not None:
                starts.append(float(w["start"]))
            if w.get("end") is not None:
                ends.append(float(w["end"]))
    if starts and ends:
        return round(min(starts), 3), round(max(ends), 3)
    s_st = dqc.get("speech_start_s")
    s_en = dqc.get("speech_end_s")
    return (
        round(float(s_st), 3) if s_st is not None else None,
        round(float(s_en), 3) if s_en is not None else None,
    )


def build_dailies_packet(
    project_dir: Path | str,
    *,
    scene_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Assemble technical QC windows, candidate takes, speech spans, and adjacent-cut continuity into dailies_packet.json."""
    pdir = Path(project_dir)
    manifest = json.loads((pdir / "shots_manifest.json").read_text(encoding="utf-8"))
    qc_path = pdir / "qc_audit_report.json"
    qc_doc = json.loads(qc_path.read_text(encoding="utf-8")) if qc_path.is_file() else {}
    per_shot_qc = qc_doc.get("per_shot_qc") if isinstance(qc_doc.get("per_shot_qc"), Mapping) else {}
    passed_clips = qc_doc.get("passed_clips") if isinstance(qc_doc.get("passed_clips"), Mapping) else {}

    shots = [
        s for s in (manifest.get("shots") or [])
        if isinstance(s, Mapping) and (scene_id is None or str(s.get("scene_id") or "") == scene_id)
    ]

    entries: List[Dict[str, Any]] = []
    prev_tail_stats: Optional[Dict[str, float]] = None
    prev_scene = ""
    prev_sid = ""

    for sh in shots:
        sid = str(sh.get("shot_id") or "")
        sc_id = str(sh.get("scene_id") or "SC01")
        q_rec = per_shot_qc.get(sid) if isinstance(per_shot_qc.get(sid), Mapping) else {}
        metrics = q_rec.get("metrics") if isinstance(q_rec.get("metrics"), Mapping) else {}
        tw = metrics.get("trim_window") if isinstance(metrics.get("trim_window"), Mapping) else {}

        qc_in = float(tw.get("qc_max_trim_in_s", tw.get("trim_in_s", 0.0)))
        qc_out = float(tw.get("qc_max_trim_out_s", tw.get("trim_out_s", sh.get("target_trim_duration_s") or sh.get("duration_s") or 4.0)))
        sp_start, sp_end = _speech_bounds_from_metrics(metrics)

        clip_raw = passed_clips.get(sid) or (pdir / "verified_clips" / f"{sid}.mp4")
        clip_p = Path(str(clip_raw))
        if not clip_p.is_absolute():
            clip_p = (pdir / clip_p).resolve()

        head_stats = _sample_frame_stats(clip_p, qc_in + 0.08) if clip_p.is_file() else None
        tail_stats = _sample_frame_stats(clip_p, max(qc_in, qc_out - 0.08)) if clip_p.is_file() else None

        adj_cut: Optional[Dict[str, Any]] = None
        if prev_tail_stats is not None and head_stats is not None and prev_scene == sc_id:
            adj_cut = {
                "from_shot_id": prev_sid,
                "luma_delta": round(abs(head_stats["mean_luma"] - prev_tail_stats["mean_luma"]), 2),
                "chroma_delta": round(
                    float(np.hypot(head_stats["mean_cr"] - prev_tail_stats["mean_cr"], head_stats["mean_cb"] - prev_tail_stats["mean_cb"])),
                    2,
                ),
            }

        candidates_summary: List[Dict[str, Any]] = []
        for cand in (q_rec.get("candidates") or []):
            if not isinstance(cand, Mapping):
                continue
            cm = cand.get("metrics") if isinstance(cand.get("metrics"), Mapping) else {}
            ctw = cm.get("trim_window") if isinstance(cm.get("trim_window"), Mapping) else {}
            csp_s, csp_e = _speech_bounds_from_metrics(cm)
            candidates_summary.append({
                "take": cand.get("take"),
                "clip_path": cand.get("clip_path"),
                "passed": bool(cand.get("passed")),
                "quality_score": cand.get("quality_score"),
                "eligible_in_s": ctw.get("trim_in_s", 0.0),
                "eligible_out_s": ctw.get("trim_out_s"),
                "speech_start_s": csp_s,
                "speech_end_s": csp_e,
                "defects": cand.get("defects") or [],
            })

        # Editorial hint: notice when raw QC window is padded way past target_trim_duration_s (dead-air risk!)
        authored_trim = float(sh.get("target_trim_duration_s") or (qc_out - qc_in))
        qc_span = round(max(0.0, qc_out - qc_in), 3)
        dead_air_excess_s = round(max(0.0, qc_span - authored_trim), 3)

        entries.append({
            "shot_id": sid,
            "scene_id": sc_id,
            "view_id": sh.get("view_id"),
            "framing": sh.get("framing"),
            "lens_mm": sh.get("lens_mm"),
            "speaker": sh.get("speaker"),
            "dialogue": sh.get("dialogue"),
            "performance_card": sh.get("performance_card") or {},
            "editorial_sound": sh.get("editorial_sound") or {},
            "qc_passed": bool(q_rec.get("passed", clip_p.is_file())),
            "active_clip_path": str(clip_p) if clip_p.is_file() else None,
            "qc_strip_path": str(pdir / "qc_strips" / f"{sid}_strip.jpg") if (pdir / "qc_strips" / f"{sid}_strip.jpg").is_file() else None,
            "qc_eligible_window": {
                "in_s": round(qc_in, 3),
                "out_s": round(qc_out, 3),
                "span_s": qc_span,
                "speech_start_s": sp_start,
                "speech_end_s": sp_end,
            },
            "authored_target_trim_s": round(authored_trim, 3),
            "dead_air_excess_over_target_s": dead_air_excess_s,
            "adjacent_cut_from_prev": adj_cut,
            "candidates": candidates_summary,
        })

        prev_tail_stats = tail_stats
        prev_scene = sc_id
        prev_sid = sid

    packet = {
        "schema": "dailies_packet_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project_dir": str(pdir.resolve()),
        "scene_filter": scene_id,
        "shots_count": len(entries),
        "missing_or_failed_shots": [e["shot_id"] for e in entries if not e["qc_passed"]],
        "shots": entries,
    }
    out_p = pdir / DAILIES_PACKET_FILE
    out_p.write_text(json.dumps(packet, indent=2, ensure_ascii=False), encoding="utf-8")
    return packet


def apply_scene_recut(
    project_dir: Path | str,
    selects_doc: Mapping[str, Any],
) -> Dict[str, Any]:
    """Apply independent Dailies Selects & Scene Recut EDL while enforcing QC & speech-completeness bounds."""
    pdir = Path(project_dir)
    man_p = pdir / "shots_manifest.json"
    qc_p = pdir / "qc_audit_report.json"
    manifest = json.loads(man_p.read_text(encoding="utf-8"))
    qc_doc = json.loads(qc_p.read_text(encoding="utf-8")) if qc_p.is_file() else {"per_shot_qc": {}, "passed_clips": {}}

    reviewer = str(selects_doc.get("reviewer") or "").strip()
    if not reviewer:
        raise ValueError("selects_doc must specify 'reviewer' (e.g. 'agent:gpt-6-astra').")

    decisions_raw = selects_doc.get("selects") if isinstance(selects_doc.get("selects"), Mapping) else {}
    if isinstance(selects_doc.get("selects"), list):
        decisions_raw = {str(x.get("shot_id")): x for x in selects_doc["selects"] if isinstance(x, Mapping) and x.get("shot_id")}

    per_shot_qc = qc_doc.setdefault("per_shot_qc", {})
    passed_clips = qc_doc.setdefault("passed_clips", {})

    applied: List[Dict[str, Any]] = []
    pickups_needed: List[Dict[str, Any]] = []
    errors: List[str] = []

    shots_by_id = {str(s.get("shot_id")): s for s in (manifest.get("shots") or []) if isinstance(s, dict) and s.get("shot_id")}

    for sid, dec in decisions_raw.items():
        if not isinstance(dec, Mapping):
            continue
        sh = shots_by_id.get(sid)
        if sh is None:
            errors.append(f"UNKNOWN_SHOT ({sid}): not in shots_manifest.json")
            continue

        if bool(dec.get("pickup_needed")):
            pickups_needed.append({
                "shot_id": sid,
                "reason": str(dec.get("reason") or "reviewer_requested_pickup"),
                "restage_note": str(dec.get("restage_note") or ""),
            })
            continue

        q_rec = per_shot_qc.get(sid) if isinstance(per_shot_qc.get(sid), dict) else {}
        allow_ovr = bool(dec.get("allow_qc_override"))
        ovr_why = str(dec.get("why") or dec.get("override_reason") or "").strip()
        if allow_ovr and not ovr_why:
            errors.append(f"RECUT_OVERRIDE_MISSING_WHY ({sid}): allow_qc_override=true requires a non-empty 'why'.")
            continue

        # Optional alternate candidate take promotion
        sel_take = dec.get("selected_take")
        if sel_take is not None and isinstance(q_rec.get("candidates"), list):
            matched_cand = next(
                (c for c in q_rec["candidates"] if isinstance(c, dict) and str(c.get("take")) == str(sel_take)),
                None,
            )
            if matched_cand is None:
                errors.append(f"TAKE_NOT_FOUND ({sid}): take={sel_take!r} not in qc_audit_report candidates.")
                continue
            if not matched_cand.get("passed") and not allow_ovr:
                errors.append(f"TAKE_NOT_QC_ELIGIBLE ({sid}): take={sel_take!r} failed technical QC.")
                continue
            raw_c_path = str(matched_cand.get("clip_path") or "").strip()
            if not raw_c_path:
                errors.append(f"TAKE_CLIP_MISSING ({sid}): take={sel_take!r} has empty clip_path.")
                continue
            c_path = Path(raw_c_path)
            if not c_path.is_absolute():
                c_path = (pdir / c_path).resolve()
            else:
                c_path = c_path.resolve()
            if not c_path.is_file():
                errors.append(f"TAKE_CLIP_MISSING ({sid}): take={sel_take!r} clip not found at {c_path}.")
                continue
            ver_dir = pdir / "verified_clips"
            ver_dir.mkdir(parents=True, exist_ok=True)
            dst_clip = (ver_dir / f"{sid}.mp4").resolve()
            if c_path != dst_clip:
                shutil.copy2(c_path, dst_clip)
            passed_clips[sid] = str(dst_clip)
            q_rec["metrics"] = dict(matched_cand.get("metrics") or {})
            q_rec["selected_take"] = sel_take
            q_rec["passed"] = True
            if allow_ovr:
                q_rec["qc_override_why"] = ovr_why
            per_shot_qc[sid] = q_rec

        metrics = q_rec.setdefault("metrics", {})
        tw = metrics.setdefault("trim_window", {})
        qc_max_in = float(tw.get("qc_max_trim_in_s", tw.get("trim_in_s", 0.0)))
        qc_max_out = float(tw.get("qc_max_trim_out_s", tw.get("trim_out_s", sh.get("duration_s") or 5.0)))

        new_in = float(dec.get("in_s") if dec.get("in_s") is not None else qc_max_in)
        new_out = float(dec.get("out_s") if dec.get("out_s") is not None else min(qc_max_out, new_in + float(sh.get("target_trim_duration_s") or (qc_max_out - new_in))))

        if new_in < 0.0:
            errors.append(f"RECUT_NEGATIVE_IN_POINT ({sid}): in_s={new_in:.2f} < 0.0.")
            continue
        if new_out <= new_in + 0.45:
            errors.append(f"RECUT_WINDOW_TOO_SHORT ({sid}): [{new_in:.2f}, {new_out:.2f}] <= 0.45s.")
            continue
        if not allow_ovr:
            if new_in < qc_max_in - 0.03 or new_out > qc_max_out + 0.03:
                errors.append(
                    f"RECUT_ESCAPES_QC_ELIGIBLE_WINDOW ({sid}): requested [{new_in:.2f}, {new_out:.2f}] "
                    f"outside QC-verified [{qc_max_in:.2f}, {qc_max_out:.2f}]."
                )
                continue
        else:
            q_rec["passed"] = True
            q_rec["qc_override_why"] = ovr_why
            per_shot_qc[sid] = q_rec

        # Protect the generated clip's full speech span, including native offscreen narration.
        sp_start, sp_end = _speech_bounds_from_metrics(metrics)
        _, spoken_text = clip_speech(sh)
        if spoken_text and sp_start is not None and sp_end is not None:
            if new_in > sp_start + 0.06 or new_out < sp_end - 0.06:
                errors.append(
                    f"RECUT_CLIPS_SPOKEN_DIALOGUE ({sid}): requested [{new_in:.2f}, {new_out:.2f}] "
                    f"cuts across spoken ASR span [{sp_start:.2f}, {sp_end:.2f}]."
                )
                continue

        tw["qc_max_trim_in_s"] = round(qc_max_in, 3)
        tw["qc_max_trim_out_s"] = round(qc_max_out, 3)
        tw["trim_in_s"] = round(new_in, 3)
        tw["trim_out_s"] = round(new_out, 3)
        tw["trimmed_duration_s"] = round(new_out - new_in, 3)
        tw["recut_applied"] = True
        tw["recut_reviewer"] = reviewer
        tw["recut_reason"] = str(dec.get("reason") or "editorial_pacing_and_cut_match")

        sh["target_trim_duration_s"] = round(new_out - new_in, 3)
        for ed_key in ("j_cut_prelap_s", "l_cut_trail_s", "sound_bridge_prelap_s", "silence_pocket_s"):
            if dec.get(ed_key) is not None:
                val_f = round(float(dec[ed_key]), 3)
                sh[ed_key] = val_f
                if isinstance(sh.get("editorial_sound"), dict):
                    sh["editorial_sound"][ed_key] = val_f
        if dec.get("music_cue"):
            sh["music_cue"] = str(dec["music_cue"])
            if isinstance(sh.get("editorial_sound"), dict):
                sh["editorial_sound"]["music_cue"] = str(dec["music_cue"])

        applied.append({
            "shot_id": sid,
            "selected_take": sel_take,
            "qc_window": [round(qc_max_in, 3), round(qc_max_out, 3)],
            "recut_window": [round(new_in, 3), round(new_out, 3)],
            "kept_duration_s": round(new_out - new_in, 3),
            "reason": tw["recut_reason"],
        })

    if errors:
        raise ValueError("SCENE_RECUT_REJECTED: " + "; ".join(errors))

    manifest["target_duration_s"] = round(
        sum(float(s.get("target_trim_duration_s") or s.get("duration_s") or 0.0) for s in (manifest.get("shots") or []) if isinstance(s, dict)),
        2,
    )
    man_p.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    if qc_p.is_file() or per_shot_qc:
        qc_p.write_text(json.dumps(qc_doc, indent=2, ensure_ascii=False), encoding="utf-8")

    recut_rep = {
        "schema": "scene_recut_report_v1",
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "reviewer": reviewer,
        "applied_count": len(applied),
        "pickups_needed_count": len(pickups_needed),
        "new_target_duration_s": manifest["target_duration_s"],
        "applied": applied,
        "pickups_needed": pickups_needed,
    }
    (pdir / SCENE_RECUT_REPORT_FILE).write_text(json.dumps(recut_rep, indent=2, ensure_ascii=False), encoding="utf-8")
    return recut_rep
