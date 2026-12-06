"""L69b: measure the approved keyframe still itself before any video send.

The take gate (``studio_face.face_identity``) judges the lead's face in every sampled frame of a take. A keyframe
whose lead face is tiny, missing or off the anchor makes the take fail 4-7 sends in a row (farmer25 L69), and the text
rules of ``kf_staging`` catch only part of those. This module runs the SAME detector, embedder, candidate rule and
thresholds (``studio_face.face_identity``: ``judge_keyframe_face`` reuses ``FACE_ID_MIN``, ``SMALL_FACE_HR``,
``FACE_MIN_HEIGHT``) on the keyframe and reports ``KF_LEAD_FACE_WEAK`` (WARN; ``strict`` makes it HARD). WP1: a small
lead face that matches the anchor at ``KF_SMALL_FACE_WAIVE_COS`` or better is not WEAK for size (medium / two-shot keys).

Read-only: it reads the keyframe and the anchor images, never writes. No models -> an explicit ``skipped`` summary,
never a silent pass.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from . import framing_gate, kf_staging
except ImportError:  # script-style import (see cli.py)
    from core import framing_gate, kf_staging

CODE = "KF_LEAD_FACE_WEAK"
FIX = ("re-key the shot: the lead's face must be frontal-ish, clear and >= ~12% of the frame height (medium or "
       "closer, or a second angle), or smaller but a clear identity match (cos to anchor >= 0.55), before a video "
       "send; do not resend the take with the same keyframe")


def _finding(shot: Dict[str, Any], rep: Dict[str, Any], severity: str) -> Dict[str, Any]:
    bits = []
    if rep.get("hr") is not None:
        bits.append(f"face height {rep['hr'] * 100:.1f}% of frame")
    if rep.get("cos") is not None:
        bits.append(f"cos to anchor {rep['cos']:.2f}")
    if rep.get("yaw") is not None:
        bits.append(f"yaw {rep['yaw']:+.2f}")
    return {"source": "kf_face_check", "class": CODE, "severity": severity, "beat_id": shot.get("beat_id"),
            "shot_id": shot.get("shot_id"), "reasons": rep.get("reasons"),
            "finding": f"the lead's face in the keyframe would fail the take face gate ({', '.join(rep.get('reasons') or [])}"
                       + (f"; {', '.join(bits)}" if bits else "") + ")",
            "fix": FIX}


CHAIN_FRAME_DIR = ("assets", "chain")   # take_chaining.CHAIN_DIR: where a previous take's extracted frame is stored


def is_chain_frame(project_dir: Path, first_frame: str) -> bool:
    """True when ``first_frame`` is a frame taken from the previous take (``assets/chain/<prev>__<sha12>__t<ms>.png``, the
    content-addressed file ``take_chaining`` writes). Provenance is the file's location, never a flag on the shot: a
    designed keyframe (``assets/setups`` ...) stays strict whether or not take chaining is on. A shot that chains
    continues the previous take's picture; the lead looking down or small there is what the take did, not a keyframe
    the planner can re-key, so the face is advisory (a large off-identity face is still a finding)."""
    try:
        parts = Path(first_frame).resolve().relative_to(Path(project_dir).resolve()).parts
    except (OSError, ValueError):
        return False
    # exact spelling: a case-sensitive directory can hold assets/CHAIN beside assets/chain
    return len(parts) > len(CHAIN_FRAME_DIR) and parts[:len(CHAIN_FRAME_DIR)] == CHAIN_FRAME_DIR


def unverified(summary: Dict[str, Any]) -> bool:
    """True when the check could not measure every lead shot for a reason that matters: models / OpenCV missing, a
    crash, a lead shot whose anchor gave no face embedding or whose keyframe is missing. ``NO_LEAD`` (nothing to check)
    is not one. ``--strict-face`` treats it as a block: never a silent pass."""
    skipped = summary.get("skipped")
    return (bool(skipped) and skipped != "NO_LEAD") or bool(summary.get("unmeasured"))


def why_unverified(summary: Dict[str, Any]) -> str:
    um = summary.get("unmeasured") or []
    return str(summary.get("skipped") or "") or (f"not measured: {', '.join(um[:6])}" + (" ..." if len(um) > 6 else ""))


def check_shots(shots: Sequence[Dict[str, Any]], bible: Dict[str, Any], project_dir: Path, *, strict: bool = False,
                only_ids: Optional[Sequence[str]] = None,
                faces_fn: Optional[Callable[[Path], List[Dict[str, Any]]]] = None,
                refs_fn: Optional[Callable[[Dict[str, List[str]]], Dict[str, List[List[float]]]]] = None
                ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """``(findings, summary)`` for every non-insert shot that features the lead and has an existing keyframe still,
    Shots marked ``lead_face_required: false`` (on the shot or its beat; T2 framing gate) are listed in
    ``summary["not_required"]`` and checked advisory: a missing still is not "unmeasured", and only a large
    (>= ``SMALL_FACE_HR``) off-identity lead face is a finding.
    ``faces_fn(path)`` / ``refs_fn({cid: [anchor paths]})`` are injectable for tests (default: the take gate's
    ``real_faces`` / ``reference_embeddings_from_paths``). ``only_ids`` limits the shots (the rest are not counted)."""
    from studio_face import face_identity as fi
    from studio_face.characters import human_counts, lead_character, shot_lead
    from studio_face.design_exempt import UNVERIFIED_BY_DESIGN
    summary: Dict[str, Any] = {"checked": 0, "weak": 0, "skipped": None, "unmeasured": [], "rows": [],
                               "not_required": [], "unverified_by_design": []}
    shots = [s for s in shots if isinstance(s, dict)]
    chars = [c for c in (bible or {}).get("characters") or [] if isinstance(c, dict)]
    lead = lead_character(shots, chars, bible=bible)
    counts = human_counts(shots, chars)
    if not lead:
        summary["skipped"] = "NO_LEAD"
        return [], summary
    if faces_fn is None or refs_fn is None:
        try:
            import cv2  # noqa: F401
            from studio_face.backend import models_available
            if not models_available():
                summary["skipped"] = "MODELS_MISSING"
                return [], summary
        except ImportError as exc:
            summary["skipped"] = f"OPENCV_MISSING: {exc}"[:120]
            return [], summary
    if faces_fn is None:
        def faces_fn(path: Path) -> List[Dict[str, Any]]:  # noqa: E306 - the take gate's own detector on the still
            res = fi.cached_image_faces(path, allow_none=False)
            return list(res) if res else []
    refs_fn = refs_fn or fi.reference_embeddings_from_paths
    anchors_dir = Path(project_dir) / "assets" / "anchors"
    pack_v2 = fi.ref_pack_v2_for_project(Path(project_dir))
    ref_cache: Dict[str, List[List[float]]] = {}
    keep = set(only_ids) if only_ids is not None else None
    beats = framing_gate.load_beats(Path(project_dir))   # the compiler drops lead_face_required: read it from the beat
    out: List[Dict[str, Any]] = []
    for shot in shots:
        sid = str(shot.get("shot_id") or "")
        if keep is not None and sid not in keep:
            continue
        slead = shot_lead(shot, chars, lead, counts)   # the shot's own lead: a Jaylen-led shot is checked on Jaylen
        if slead is None or kf_staging.is_insert_item(shot):
            continue
        # T2: off-face by design -> advisory: measured when a still exists, but only a large off-identity lead face
        # (a wrong person, not a small / turned one) is a finding; never "unmeasured"
        if slead == str(shot.get("ots_shoulder_cid") or "").strip():
            summary["unverified_by_design"].append(sid)
            summary["rows"].append({"shot_id": sid, "status": UNVERIFIED_BY_DESIGN,
                                    "reason": "ots_foreground_back_of_shoulder"})
            continue
        ctx = fi.build_context(shot, chars, anchors_dir, lead=lead, ref_pack_v2=pack_v2, lead_counts=counts)
        if slead in (ctx.get("unverified_by_design") or {}):
            # opening_state puts this face back-to-camera / down / cut by the frame edge: recorded, never PASS or WEAK
            summary["unverified_by_design"].append(sid)
            summary["rows"].append({"shot_id": sid, "status": UNVERIFIED_BY_DESIGN,
                                    "reason": ctx["unverified_by_design"][slead]})
            continue
        lip_mode = str(shot.get("dialogue_lip_mode") or "").strip().lower()
        lip_vis = str(shot.get("lip_visibility") or "").strip().lower()
        off_lip_distant = lip_mode == "elevated_spatial_geography" or lip_vis == "distant_wide"
        advisory = off_lip_distant or not framing_gate.lead_face_required(shot, beats.get(str(shot.get("beat_id"))))
        if advisory:
            summary["not_required"].append(sid)
        ff = str(shot.get("first_frame_path") or "")
        chain_frame = bool(ff) and is_chain_frame(project_dir, ff)
        if chain_frame:   # WP S (ii): the previous take's frame is continuity: advisory, recorded
            advisory = True
            summary.setdefault("chain_frame", []).append(sid)
        if not ff or not Path(ff).is_file():
            if not advisory:
                summary["unmeasured"].append(f"{sid}:NO_KEYFRAME")   # strict refuses it; preflight's KEYFRAME_MISSING may too
            continue
        for cid, lst in (ctx.get("anchors") or {}).items():
            if cid not in ref_cache:
                ref_cache[cid] = (refs_fn({cid: [p for p, _ in lst]}) or {}).get(cid, [])
        refs = {cid: ref_cache[cid] for cid in (ctx.get("anchors") or {}) if ref_cache.get(cid)}
        rep = fi.judge_keyframe_face(faces_fn(Path(ff)), refs, slead)
        if rep["status"] == fi.NOT_RUN:
            summary["rows"].append({"shot_id": sid, **{k: rep.get(k) for k in ("status", "reason")},
                                    **({"advisory": True} if advisory else {})})
            if not advisory:
                summary["unmeasured"].append(f"{sid}:{rep.get('reason')}")
            continue
        summary["checked"] += 1
        if advisory and rep["status"] == "WEAK" and not (
                "OFF_IDENTITY" in (rep.get("reasons") or []) and rep.get("hr") is not None
                and float(rep["hr"]) >= fi.SMALL_FACE_HR):
            rep = {**rep, "status": "ADVISORY"}     # small / missing / turned lead face: recorded, not a finding
        summary["rows"].append({"shot_id": sid, **{k: rep.get(k) for k in ("status", "reasons", "hr", "cos", "yaw")},
                                **({"advisory": True} if advisory else {}),
                                **({"chain_frame": True} if chain_frame else {}),
                                **({"small_face_waived": True} if rep.get("small_face_waived") else {})})
        if rep["status"] == "WEAK":
            summary["weak"] += 1
            out.append(_finding(shot, rep, "HARD" if strict else "WARN"))
    return out, summary
