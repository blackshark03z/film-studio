"""Opt-in Static-First Cinematography & Camera Grammar v3 (`world_rules.cinema_camera_craft_v3`).

Adds authored, constrained professional camera profiles on top of `cinema_staging_v2` without relaxing any
continuity, zero-zoom, barrier-topology, furniture-inventory, or identity-safety guarantees:

Phase 1 (static-first) profiles:
1. ``environment_static`` — zero-person atmospheric / pillow cutaway (``<= 4.0s``, zero cast refs).
2. ``high_diagonal_35_static`` — 35-degree downward elevated diagonal master (``<= 4.0s``, roll ``0 deg``,
   dedicated elevated view plate, preserves Bank L/R order, barrier slots, and sole-armchair inventory).
3. ``authority_low_static`` — restrained ``+10 deg`` upward medium/MCU angle (face visible in Frame 0,
   ``<= 6.0s`` silent / ``<= 8.0s`` with spoken dialogue).
4. ``footwear_detail_static`` — locked low-height (``0.20m``) shoes/lower-shins actor detail (``<= 2.5s``,
   retains footwear continuity, forbids face prose; pairs cleanly with an ordinary anchored face shot).

All profiles keep ``allow_post_zoom = False``, ``post_camera_motion = "static"``, ``subpixel_move = "static"``,
and ``motion = "static"``. Single-clip face-blind reveals (e.g. shoes-to-face tilt-up) fail closed even when
``force_native_camera_motion=True``.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import production_design as _pd
from . import sequence_continuity as _seq

FLAG = "cinema_camera_craft_v3"
SCHEMA_VERSION = 3

_SPECIALTY_RATIO_CAP = 0.20
_WINDOW_TOL_S = 0.01

_STATIC_MOTION_WORDS = frozenset({"", "static", "locked", "locked-off", "none"})

_UNSAFE_FACE_BLIND_TECHNIQUES = frozenset({
    "shoes_to_face",
    "feet_to_face",
    "boots_to_face",
    "footstep_tilt_up",
    "footsteps_tilt_up",
    "footstep_tilt_up_reveal",
    "low_footstep_tilt_up",
    "face_blind_reveal",
    "silhouette_to_face_reveal",
})

_UNSAFE_FACE_BLIND_RE = re.compile(
    r"(?:\b(?:tilt(?:ing|s)?[- ]?up|pedestal[- ]?up|pan(?:ning)?[- ]?up|crane[- ]?up|move(?:s|ing)?\s+up)\b"
    r"[^.;]{0,70}\b(?:feet|footsteps?|shoes?|boots?|ankles?)\b[^.;]{0,70}"
    r"(?<!without\s)(?<!never\s)(?<!zero\s)(?<!no\s)\b(?:face|eyes?|head|portrait)\b)"
    r"|(?:\b(?:from|starting\s+on)\s+(?:the\s+|his\s+|her\s+|their\s+)?(?:feet|footsteps?|shoes?|boots?|ankles?)\b"
    r"[^.;]{0,70}(?<!without\s)(?<!never\s)(?<!not\s)\b(?:up\s+to|revealing|tilts?\s+up\s+to)\b[^.;]{0,50}"
    r"(?<!without\s)(?<!never\s)(?<!zero\s)(?<!no\s)\b(?:face|eyes?|head)\b)"
    r"|(?:\b(?:shoes|feet|boots)[-_ ]to[-_ ]face\b)",
    re.I,
)

_FACE_PROSE_FORBIDDEN_RE = re.compile(
    r"(?<!\bno\s)(?<!\bwithout\s)(?<!\bzero\s)\b("
    r"eyes\s+open|eye\s+contact|facial\s+expression|jaw\s+tension|mouth\s+closed|"
    r"lips\s+closed|close[- ]up\s+portrait|sharp\s+focus\s+on\s+[\w\s']{0,24}\bface\b|"
    r"readable\s+exposure\s+on\s+faces|five\s+distinct\s+fingers|hand\s+anatomy|"
    r"looking\s+screen-(?:left|right)"
    r")\b",
    re.I,
)

_PROMPT_MOTION_LEAK_RE = re.compile(
    r"\b(?:zoom[- ]in|dolly\s+push-in|push[- ]in|tilt[- ]?up|tilt[- ]?down|pedestal[- ]?up|"
    r"tracking\s+shot|camera\s+tracks?|handheld\s+camera|orbiting\s+camera|whip\s+pan)\b",
    re.I,
)

_SLIDER_FORBIDDEN_MOTION_RE = re.compile(
    r"(?<!\bno\s)(?<!\bzero\s)(?<!\bwithout\s)\b(?:zoom[- ]in|dolly\s+push-in|push[- ]in|"
    r"tilt[- ]?up|tilt[- ]?down|pedestal[- ]?up|handheld\s+camera|orbiting\s+camera|whip\s+pan)\b",
    re.I,
)

_DOLLY_FORBIDDEN_MOTION_RE = re.compile(
    r"(?<!\bno\s)(?<!\bzero\s)(?<!\bwithout\s)\b(?:tilt[- ]?up|tilt[- ]?down|pedestal[- ]?up|"
    r"handheld\s+camera|orbiting\s+camera|whip\s+pan|lateral\s+slider)\b",
    re.I,
)

_FACE_ONLY_FORBIDDEN_RE = re.compile(
    r"(?<!\bno\s)(?<!\bwithout\s)(?<!\bzero\s)\b("
    r"eyes\s+open|eye\s+contact|facial\s+expression|jaw\s+tension|mouth\s+closed|"
    r"lips\s+closed|close[- ]up\s+portrait|sharp\s+focus\s+on\s+[\w\s']{0,24}\bface\b|"
    r"readable\s+exposure\s+on\s+faces|looking\s+screen-(?:left|right)"
    r")\b",
    re.I,
)

_TILT_UP_FORBIDDEN_MOTION_RE = re.compile(
    r"(?<!\bno\s)(?<!\bzero\s)(?<!\bwithout\s)\b(?:zoom[- ]in|dolly\s+push-in|push[- ]in|"
    r"dolly\s+back|pull[- ]back|handheld\s+camera|orbiting\s+camera|whip\s+pan|lateral\s+slider)\b",
    re.I,
)

_SLIDER_DIRECTIONS = frozenset({"left", "right"})
_RACK_FOCUS_DIRECTIONS = frozenset({"fg_to_bg", "bg_to_fg"})


@dataclass(frozen=True)
class CraftProfileSpec:
    technique: str
    shot_class: str
    continuity_role: str
    lens_mm: int
    height_m: float
    pitch_deg: int
    roll_deg: int
    azimuth_deg: int
    motion: str
    faces: str
    max_keep_s: float
    max_dialogue_keep_s: float
    max_source_end_s: float
    default_framing: str
    plate_kind: str
    allow_native_motion: bool = False


CRAFT_PROFILES_V3: Dict[str, CraftProfileSpec] = {
    "environment_static": CraftProfileSpec(
        technique="environment_static",
        shot_class="environment",
        continuity_role="v3_environment_cutaway",
        lens_mm=35,
        height_m=1.4,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="static",
        faces="forbidden",
        max_keep_s=4.0,
        max_dialogue_keep_s=4.0,
        max_source_end_s=4.0,
        default_framing="Wide Shot",
        plate_kind="detail",
        allow_native_motion=False,
    ),
    "environment_lateral_slider": CraftProfileSpec(
        technique="environment_lateral_slider",
        shot_class="environment",
        continuity_role="v3_environment_slider",
        lens_mm=35,
        height_m=1.4,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="lateral_slider",
        faces="forbidden",
        max_keep_s=4.0,
        max_dialogue_keep_s=4.0,
        max_source_end_s=4.0,
        default_framing="Wide Shot",
        plate_kind="detail",
        allow_native_motion=True,
    ),
    "high_diagonal_35_static": CraftProfileSpec(
        technique="high_diagonal_35_static",
        shot_class="elevated_master",
        continuity_role="v3_high_diagonal",
        lens_mm=28,
        height_m=3.0,
        pitch_deg=-35,
        roll_deg=0,
        azimuth_deg=35,
        motion="static",
        faces="secondary",
        max_keep_s=4.0,
        max_dialogue_keep_s=4.0,
        max_source_end_s=4.0,
        default_framing="Wide Shot",
        plate_kind="elev_diag_35",
        allow_native_motion=False,
    ),
    "authority_low_static": CraftProfileSpec(
        technique="authority_low_static",
        shot_class="authority_angle",
        continuity_role="v3_authority_low",
        lens_mm=50,
        height_m=1.25,
        pitch_deg=10,
        roll_deg=0,
        azimuth_deg=0,
        motion="static",
        faces="required",
        max_keep_s=6.0,
        max_dialogue_keep_s=8.0,
        max_source_end_s=8.0,
        default_framing="Medium Shot",
        plate_kind="bank_side",
        allow_native_motion=False,
    ),
    "footwear_detail_static": CraftProfileSpec(
        technique="footwear_detail_static",
        shot_class="actor_detail",
        continuity_role="v3_footwear_detail",
        lens_mm=50,
        height_m=0.20,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="static",
        faces="forbidden",
        max_keep_s=2.5,
        max_dialogue_keep_s=2.5,
        max_source_end_s=2.5,
        default_framing="Close-up Detail",
        plate_kind="detail",
        allow_native_motion=False,
    ),
    "arrival_tilt_feet_to_hand": CraftProfileSpec(
        technique="arrival_tilt_feet_to_hand",
        shot_class="actor_detail_motion",
        continuity_role="v3_arrival_tilt_feet_to_hand",
        lens_mm=50,
        height_m=0.25,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="vertical_tilt_up",
        faces="forbidden",
        max_keep_s=3.4,
        max_dialogue_keep_s=3.4,
        max_source_end_s=3.4,
        default_framing="Close-up Detail",
        plate_kind="detail",
        allow_native_motion=True,
    ),
    "dolly_push_in_slow": CraftProfileSpec(
        technique="dolly_push_in_slow",
        shot_class="motivated_dolly",
        continuity_role="v3_dolly_push_in",
        lens_mm=50,
        height_m=1.45,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="dolly_push_in",
        faces="required",
        max_keep_s=4.5,
        max_dialogue_keep_s=4.5,
        max_source_end_s=4.5,
        default_framing="Medium Close-up",
        plate_kind="bank_side",
        allow_native_motion=True,
    ),
    "rack_focus_static": CraftProfileSpec(
        technique="rack_focus_static",
        shot_class="optical_focus",
        continuity_role="v3_rack_focus",
        lens_mm=85,
        height_m=1.45,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="rack_focus",
        faces="required",
        max_keep_s=4.0,
        max_dialogue_keep_s=6.0,
        max_source_end_s=6.0,
        default_framing="Medium Close-up",
        plate_kind="bank_side",
        allow_native_motion=False,
    ),
    "frame_within_frame_static": CraftProfileSpec(
        technique="frame_within_frame_static",
        shot_class="architectural_framing",
        continuity_role="v3_frame_within_frame",
        lens_mm=50,
        height_m=1.45,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="static",
        faces="required",
        max_keep_s=5.0,
        max_dialogue_keep_s=6.0,
        max_source_end_s=6.0,
        default_framing="Medium Shot",
        plate_kind="bank_side",
        allow_native_motion=False,
    ),
    "short_sided_tension_static": CraftProfileSpec(
        technique="short_sided_tension_static",
        shot_class="negative_space_framing",
        continuity_role="v3_short_sided_tension",
        lens_mm=65,
        height_m=1.45,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="static",
        faces="required",
        max_keep_s=5.5,
        max_dialogue_keep_s=6.5,
        max_source_end_s=6.5,
        default_framing="Medium Close-up",
        plate_kind="bank_side",
        allow_native_motion=False,
    ),
    "depth_layer_two_shot_static": CraftProfileSpec(
        technique="depth_layer_two_shot_static",
        shot_class="deep_staging",
        continuity_role="v3_depth_layer_two_shot",
        lens_mm=50,
        height_m=1.45,
        pitch_deg=0,
        roll_deg=0,
        azimuth_deg=0,
        motion="static",
        faces="required",
        max_keep_s=5.5,
        max_dialogue_keep_s=7.0,
        max_source_end_s=7.0,
        default_framing="Medium Two-Shot",
        plate_kind="bank_side",
        allow_native_motion=False,
    ),
}


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """Return True strictly when ``story_bible.world_rules.cinema_camera_craft_v3`` is literal JSON ``true``."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def cs2_dependency_satisfied(bible: Optional[Mapping[str, Any]]) -> bool:
    """True when ``cinema_staging_v2`` is explicitly JSON ``true`` (required safety host for v3 craft)."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get("cinema_staging_v2") is True


def has_craft_request(beat_or_shot: Mapping[str, Any]) -> bool:
    return isinstance(beat_or_shot.get("camera_craft"), Mapping) or isinstance(
        beat_or_shot.get("resolved_camera_craft"), Mapping
    )


def get_resolved_craft(beat_or_shot: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    rc = beat_or_shot.get("resolved_camera_craft")
    return rc if isinstance(rc, Mapping) and rc.get("version") == SCHEMA_VERSION else None


def is_footwear_detail(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "footwear_detail_static")


def is_arrival_tilt(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "arrival_tilt_feet_to_hand")


def is_environment_cutaway(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") in ("environment_static", "environment_lateral_slider"))


def is_environment_slider(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "environment_lateral_slider")


def is_moving_craft(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    if not rc:
        return False
    prof = CRAFT_PROFILES_V3.get(str(rc.get("technique") or ""))
    return bool(prof and prof.allow_native_motion)


def is_dolly_push_in(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "dolly_push_in_slow")


def is_rack_focus(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "rack_focus_static")


def is_high_diagonal(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "high_diagonal_35_static")


def is_authority_low(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "authority_low_static")


def is_frame_within_frame(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "frame_within_frame_static")


def is_short_sided_tension(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "short_sided_tension_static")


def is_depth_layer_two_shot(beat_or_shot: Mapping[str, Any]) -> bool:
    rc = get_resolved_craft(beat_or_shot)
    return bool(rc and rc.get("technique") == "depth_layer_two_shot_static")


_TECH_SHORT_TAG: Dict[str, str] = {
    "environment_static": "ENV",
    "environment_lateral_slider": "ENVSL",
    "high_diagonal_35_static": "HD35",
    "authority_low_static": "AUTH",
    "footwear_detail_static": "FW",
    "arrival_tilt_feet_to_hand": "ARVTILT",
    "dolly_push_in_slow": "DOLLY",
    "rack_focus_static": "RACK",
    "frame_within_frame_static": "FWF",
    "short_sided_tension_static": "SHORT",
    "depth_layer_two_shot_static": "DEPTH2",
}


def trajectory_contract_for(beat_or_shot: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the Motion-Aware QC trajectory & visibility contract for an open `camera_contract` or resolved v3 shot."""
    if isinstance(beat_or_shot, Mapping) and isinstance(beat_or_shot.get("camera_contract"), Mapping):
        try:
            from muse_studio.core import model_first_contracts as _mfc_tr
        except ImportError:
            from core import model_first_contracts as _mfc_tr  # type: ignore[no-redef]
        comp_tr = _mfc_tr.resolve_compositional_trajectory_contract(beat_or_shot)
        if comp_tr is not None:
            return comp_tr
    rc = get_resolved_craft(beat_or_shot)
    if rc is None:
        return None
    tech = str(rc.get("technique") or "")
    if tech == "environment_lateral_slider":
        direction = str(rc.get("direction") or "right").strip().lower()
        # Camera sliding right makes background features move screen-left (negative tx), and vice versa.
        expected_tx_sign = -1 if direction == "right" else 1
        return {
            "kind": "lateral_slider",
            "direction": direction,
            "expected_tx_sign": expected_tx_sign,
            "min_tx_px": 8.0,
            "max_ty_ratio": 0.45,
            "max_zoom_pct": 6.5,
            "max_roll_deg": 2.5,
            "min_monotonicity": 0.65,
            "max_bg_residual_l1": 18.0,
            "forbid_faces": True,
            "require_face_continuous": False,
            "check_focus_shift": False,
        }
    if tech == "dolly_push_in_slow":
        return {
            "kind": "dolly_push_in",
            "direction": "forward",
            "min_scale_pct": 2.0,
            "max_scale_pct": 22.0,
            "max_lateral_drift_px": 42.0,
            "max_roll_deg": 2.5,
            "min_monotonicity": 0.60,
            "max_bg_residual_l1": 20.0,
            "forbid_faces": False,
            "require_face_continuous": True,
            "check_focus_shift": False,
        }
    if tech == "rack_focus_static":
        return {
            "kind": "rack_focus",
            "focus_direction": str(rc.get("focus_direction") or "fg_to_bg"),
            "max_drift_px": 18.0,
            "max_zoom_pct": 5.0,
            "max_roll_deg": 1.8,
            "forbid_faces": False,
            "require_face_continuous": False,
            "check_focus_shift": True,
        }
    if tech == "arrival_tilt_feet_to_hand":
        # Tilting/pedestaling camera UP shifts stationary floor/door features DOWN in image (+Y).
        return {
            "kind": "vertical_tilt_up_face_free",
            "technique": tech,
            "direction": "up",
            "expected_ty_sign": 1,
            "min_ty_px": 10.0,
            "max_tx_ratio": 0.65,
            "max_zoom_pct": 18.0,
            "max_roll_deg": 2.5,
            "min_monotonicity": 0.60,
            "max_bg_residual_l1": 22.0,
            "forbid_faces": True,
            "require_face_continuous": False,
            "check_focus_shift": False,
        }
    if tech in ("environment_static", "footwear_detail_static"):
        return {
            "kind": "static_face_free",
            "technique": tech,
            "forbid_faces": True,
            "require_face_continuous": False,
            "check_focus_shift": False,
        }
    return None


def craft_key_fragment(resolved: Mapping[str, Any]) -> str:
    """Compact deterministic key fragment (Windows MAX_PATH-safe) folded into canonical and compiler keyframe keys."""
    tech_raw = str(resolved.get("technique") or "").strip().lower()
    short_tag = _TECH_SHORT_TAG.get(tech_raw) or re.sub(r"[^A-Z0-9]+", "", tech_raw.upper())[:8] or "CRAFT"
    view_raw = str(resolved.get("view_id") or "DEFAULT").strip().upper()
    dir_raw = str(resolved.get("direction") or resolved.get("focus_direction") or "").strip().upper()
    sig = f"{tech_raw}|{view_raw}" if not dir_raw else f"{tech_raw}|{view_raw}|{dir_raw}"
    digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:8].upper()
    return f"V3_{short_tag}_{digest}"


def _detect_unsafe_face_blind_reveal(beat_or_shot: Mapping[str, Any]) -> Optional[str]:
    req = beat_or_shot.get("camera_craft") if isinstance(beat_or_shot.get("camera_craft"), Mapping) else {}
    tech = str(req.get("technique") or "").strip().lower()
    if tech in _UNSAFE_FACE_BLIND_TECHNIQUES:
        return f"technique={tech!r} requests a face-blind shoes/silhouette-to-face reveal"
    for mk in ("camera_motion", "camera_move"):
        mv = str(beat_or_shot.get(mk) or "").strip().lower()
        if mv in _UNSAFE_FACE_BLIND_TECHNIQUES:
            return f"{mk}={mv!r} requests a face-blind shoes/silhouette-to-face reveal"
    req_motion = str(req.get("motion") or "").strip().lower()
    if req_motion and req_motion not in _STATIC_MOTION_WORDS:
        if tech == "arrival_tilt_feet_to_hand" and req_motion in ("vertical_tilt_up", "tilt_up", "pedestal_up"):
            pass  # Permitted face-free feet->hand tilt-up; _UNSAFE_FACE_BLIND_RE below still bans any face reveal prose
        elif tech == "footwear_detail_static" or "tilt" in req_motion or "reveal" in req_motion:
            return f"camera_craft.motion={req_motion!r} requests an unanchored reveal/motion on {tech or 'shot'}"
    probe_parts = [
        str(beat_or_shot.get("camera_motion") or ""),
        str(beat_or_shot.get("camera_move") or ""),
        str(beat_or_shot.get("camera_angle") or ""),
        str(beat_or_shot.get("action_summary") or ""),
        str(beat_or_shot.get("opening_state") or ""),
        str(req.get("motivation") or ""),
    ]
    probe = " ".join(p for p in probe_parts if p)
    m = _UNSAFE_FACE_BLIND_RE.search(probe)
    if m:
        return f"prose requests face-blind feet-to-face tilt/reveal ({m.group(0)[:60]!r})"
    return None


def _detect_contradictory_raw_motion(
    beat_or_shot: Mapping[str, Any],
    prof: Optional[CraftProfileSpec] = None,
) -> List[str]:
    issues: List[str] = []
    req = beat_or_shot.get("camera_craft") if isinstance(beat_or_shot.get("camera_craft"), Mapping) else {}
    rc = get_resolved_craft(beat_or_shot)
    if prof is None:
        tech_guess = str((rc or req).get("technique") or "").strip()
        prof = CRAFT_PROFILES_V3.get(tech_guess)

    allow_native = bool(prof and prof.allow_native_motion)
    req_motion = str(req.get("motion") or "").strip().lower()
    if not allow_native:
        allowed_req_motions = _STATIC_MOTION_WORDS | ({prof.motion} if (prof and prof.motion == "rack_focus") else set())
        if req_motion and req_motion not in allowed_req_motions:
            issues.append(f"camera_craft.motion={req_motion!r} is not permitted in static v3 profile {prof.technique if prof else ''!r}")
        for k in ("camera_motion", "camera_move", "post_camera_motion", "subpixel_move"):
            v = str(beat_or_shot.get(k) or "").strip().lower()
            if v and v not in _STATIC_MOTION_WORDS:
                issues.append(f"{k}={v!r} contradicts static v3 profile")
        if beat_or_shot.get("allow_post_zoom") is True:
            issues.append("allow_post_zoom=True is forbidden under cinema_camera_craft_v3")
        if beat_or_shot.get("force_native_camera_motion") is True:
            issues.append("force_native_camera_motion=True contradicts static v3 profile")
        icm = beat_or_shot.get("intentional_camera_motion")
        if isinstance(icm, Mapping) and icm.get("native_3d") is True:
            issues.append("intentional_camera_motion.native_3d=True contradicts static v3 profile")
        return issues

    # Moving Phase 2A profile (`environment_lateral_slider` or `dolly_push_in_slow`):
    # Post 2D crop/zoom remains strictly forbidden, and raw motion may only match this profile's single axis.
    if beat_or_shot.get("allow_post_zoom") is True:
        issues.append("allow_post_zoom=True is forbidden under cinema_camera_craft_v3")
    for pk in ("post_camera_motion", "subpixel_move"):
        pv = str(beat_or_shot.get(pk) or "").strip().lower()
        if pv and pv not in _STATIC_MOTION_WORDS:
            issues.append(f"{pk}={pv!r} (post 2D virtual move) is forbidden on native v3 profile {prof.technique!r}")

    if prof is not None and prof.technique == "environment_lateral_slider":
        ok_tokens = _STATIC_MOTION_WORDS | {"lateral_slider", "slider", "slider_left", "slider_right", "truck_left", "truck_right"}
        if req_motion and req_motion not in ok_tokens:
            issues.append(f"camera_craft.motion={req_motion!r} contradicts environment_lateral_slider")
        for mk in ("camera_motion", "camera_move"):
            mv = str(beat_or_shot.get(mk) or "").strip().lower()
            if mv and mv not in ok_tokens and "horizontal camera slider" not in mv and "lateral slider" not in mv:
                issues.append(f"{mk}={mv!r} contradicts environment_lateral_slider")
    elif prof is not None and prof.technique == "dolly_push_in_slow":
        ok_tokens = _STATIC_MOTION_WORDS | {"dolly_push_in", "dolly_in", "dolly_push_in_slow", "slow_dolly_in"}
        if req_motion and req_motion not in ok_tokens:
            issues.append(f"camera_craft.motion={req_motion!r} contradicts dolly_push_in_slow")
        for mk in ("camera_motion", "camera_move"):
            mv = str(beat_or_shot.get(mk) or "").strip().lower()
            if mv and mv not in ok_tokens and "dolly push-in" not in mv:
                issues.append(f"{mk}={mv!r} contradicts dolly_push_in_slow")
    elif prof is not None and prof.technique == "arrival_tilt_feet_to_hand":
        ok_tokens = _STATIC_MOTION_WORDS | {"vertical_tilt_up", "tilt_up", "pedestal_up", "arrival_tilt_feet_to_hand"}
        if req_motion and req_motion not in ok_tokens:
            issues.append(f"camera_craft.motion={req_motion!r} contradicts arrival_tilt_feet_to_hand")
        for mk in ("camera_motion", "camera_move"):
            mv = str(beat_or_shot.get(mk) or "").strip().lower()
            if mv and mv not in ok_tokens and "vertical tilt" not in mv and "tilt-up" not in mv:
                issues.append(f"{mk}={mv!r} contradicts arrival_tilt_feet_to_hand")
    return issues


def effective_window_caps(beat_or_shot: Mapping[str, Any]) -> Optional[Tuple[float, float]]:
    """Return ``(max_keep_s, max_source_end_s)`` for a resolved v3 specialty shot, else ``None``."""
    rc = get_resolved_craft(beat_or_shot)
    if rc is None:
        return None
    tech = str(rc.get("technique") or "")
    prof = CRAFT_PROFILES_V3.get(tech)
    if prof is None:
        return None
    has_spoken = bool(str(beat_or_shot.get("dialogue") or "").strip()) and not bool(
        beat_or_shot.get("offscreen_narrator")
    )
    max_keep = prof.max_dialogue_keep_s if has_spoken else prof.max_keep_s
    if rc.get("max_keep_s") is not None:
        try:
            max_keep = min(max_keep, float(rc["max_keep_s"]))
        except (TypeError, ValueError):
            pass
    max_end = prof.max_source_end_s
    if rc.get("max_source_end_s") is not None:
        try:
            max_end = min(max_end, float(rc["max_source_end_s"]))
        except (TypeError, ValueError):
            pass
    return (round(max_keep, 3), round(max_end, 3))


def validate_specialty_window(
    beat_or_shot: Mapping[str, Any],
    start_s: float,
    end_s: float,
) -> List[str]:
    """Return failure reasons when ``[start_s, end_s]`` violates a v3 specialty shot's duration or source-end cap."""
    caps = effective_window_caps(beat_or_shot)
    if caps is None:
        return []
    max_keep_s, max_source_end_s = caps
    probs: List[str] = []
    dur = float(end_s) - float(start_s)
    if dur > max_keep_s + _WINDOW_TOL_S:
        probs.append(
            f"specialty window duration {dur:.2f}s exceeds max_keep_s={max_keep_s:.2f}s"
        )
    if float(end_s) > max_source_end_s + _WINDOW_TOL_S:
        probs.append(
            f"specialty window end {float(end_s):.2f}s exceeds max_source_end_s={max_source_end_s:.2f}s"
        )
    return probs


def validate_and_resolve_craft_request(
    beat: Mapping[str, Any],
    loc_obj: Optional[Mapping[str, Any]],
    slots: Optional[Mapping[str, _pd.BarrierSlot]] = None,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Validate authored ``beat['camera_craft']`` and resolve concrete camera/view parameters.

    Returns ``(resolved_dict_or_None, errors)``. Any unsafe reveal, unknown profile, missing motivation,
    unsupported view/archetype, or contradictory motion fails closed by returning structured errors.
    """
    errors: List[Dict[str, Any]] = []
    unsafe_reason = _detect_unsafe_face_blind_reveal(beat)
    if unsafe_reason:
        errors.append(
            {
                "code": "CGV3_UNSAFE_FACE_BLIND_REVEAL",
                "severity": "HARD",
                "detail": unsafe_reason,
            }
        )

    req = beat.get("camera_craft")
    if not isinstance(req, Mapping):
        return None, errors

    ver = req.get("version")
    if ver != SCHEMA_VERSION:
        errors.append(
            {
                "code": "CGV3_INVALID_CRAFT_REQUEST",
                "severity": "HARD",
                "detail": f"camera_craft.version must be {SCHEMA_VERSION}, got {ver!r}.",
            }
        )

    tech = str(req.get("technique") or "").strip()
    prof = CRAFT_PROFILES_V3.get(tech)
    if prof is None:
        errors.append(
            {
                "code": "CGV3_INVALID_CRAFT_REQUEST",
                "severity": "HARD",
                "detail": f"Unknown camera_craft.technique={tech!r}; allowed={sorted(CRAFT_PROFILES_V3)}.",
            }
        )

    motivation = str(req.get("motivation") or "").strip()
    if len(motivation) < 6:
        errors.append(
            {
                "code": "CGV3_INVALID_CRAFT_REQUEST",
                "severity": "HARD",
                "detail": "camera_craft.motivation is required (non-empty rationale why baseline coverage is insufficient).",
            }
        )

    for cm_issue in _detect_contradictory_raw_motion(beat, prof):
        errors.append(
            {
                "code": "CGV3_CONTRADICTORY_CAMERA_MOTION",
                "severity": "HARD",
                "detail": cm_issue,
            }
        )

    if prof is None:
        return None, errors

    direction = ""
    focus_direction = ""
    motion_prompt = ""
    if prof.technique == "environment_lateral_slider":
        direction = str(req.get("direction") or "right").strip().lower()
        if direction not in _SLIDER_DIRECTIONS:
            errors.append(
                {
                    "code": "CGV3_INVALID_CRAFT_REQUEST",
                    "severity": "HARD",
                    "detail": f"environment_lateral_slider direction must be 'left' or 'right', got {direction!r}.",
                }
            )
            direction = "right"
        motion_prompt = (
            f"slow steady horizontal camera slider gliding smoothly {direction} across the unoccupied space "
            "past a subtle foreground architectural edge at constant 35mm focal length with natural 3D depth parallax, "
            "zero optical zoom, zero tilt, and zero roll"
        )
    elif prof.technique == "dolly_push_in_slow":
        dlg_words = len(str(beat.get("dialogue") or "").strip().split())
        if dlg_words > 12 and not bool(beat.get("offscreen_narrator")):
            errors.append(
                {
                    "code": "CGV3_DOLLY_SUBJECT_CONTRACT",
                    "severity": "HARD",
                    "detail": (
                        f"dolly_push_in_slow is reserved for silent realization or short single-line beats (<= 12 words), "
                        f"got {dlg_words} spoken words."
                    ),
                }
            )
        motion_prompt = (
            "slow, imperceptibly steady physical 50mm dolly push-in creeping forward toward the subject with "
            "subtle background depth parallax, constant lens perspective, zero abrupt optical zoom, zero lateral pan, and zero roll"
        )
    elif prof.technique == "arrival_tilt_feet_to_hand":
        direction = str(req.get("direction") or "left").strip().lower()
        if direction not in _SLIDER_DIRECTIONS:
            errors.append(
                {
                    "code": "CGV3_INVALID_CRAFT_REQUEST",
                    "severity": "HARD",
                    "detail": f"arrival_tilt_feet_to_hand direction (door_side) must be 'left' or 'right', got {direction!r}.",
                }
            )
            direction = "left"
        motion_prompt = (
            "single smooth controlled vertical tilt-up from 0.25m floor-level footwear stopping at the door threshold "
            "up to 1.05m waist-level hand gently pushing the unlatched wooden door panel slightly ajar (stopping strictly "
            "below chest and shoulders so NO face, head, or eyes ever enter frame; zero camera pullback, zero zoom, zero roll)"
        )
    elif prof.technique == "rack_focus_static":
        focus_direction = str(req.get("focus_direction") or "fg_to_bg").strip().lower()
        if focus_direction not in _RACK_FOCUS_DIRECTIONS:
            errors.append(
                {
                    "code": "CGV3_INVALID_CRAFT_REQUEST",
                    "severity": "HARD",
                    "detail": f"rack_focus_static focus_direction must be 'fg_to_bg' or 'bg_to_fg', got {focus_direction!r}.",
                }
            )
            focus_direction = "fg_to_bg"

    req_view_id = str(req.get("view_id") or "").strip()
    view_res = _pd.resolve_craft_camera_view(loc_obj, tech, req_view_id, slots or {})
    if not view_res.get("supported"):
        errors.append(
            {
                "code": "CGV3_INVALID_CRAFT_REQUEST",
                "severity": "HARD",
                "detail": str(view_res.get("error") or f"Unsupported view_id={req_view_id!r} for {tech}."),
            }
        )

    has_spoken = bool(str(beat.get("dialogue") or "").strip()) and not bool(beat.get("offscreen_narrator"))
    max_keep = prof.max_dialogue_keep_s if has_spoken else prof.max_keep_s
    resolved: Dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "technique": prof.technique,
        "shot_class": prof.shot_class,
        "continuity_role": prof.continuity_role,
        "view_id": str(view_res.get("view_id") or req_view_id or "DEFAULT"),
        "archetype": str(view_res.get("archetype") or ""),
        "plate_suffix": str(view_res.get("plate_suffix") or prof.plate_kind),
        "lens_mm": int(view_res.get("lens_mm") or prof.lens_mm),
        "height_m": float(prof.height_m),
        "pitch_deg": int(prof.pitch_deg),
        "roll_deg": int(prof.roll_deg),
        "azimuth_deg": int(prof.azimuth_deg),
        "motion": prof.motion,
        "allow_native_motion": bool(prof.allow_native_motion),
        **({"direction": direction} if direction else {}),
        **({"focus_direction": focus_direction} if focus_direction else {}),
        **({"motion_prompt": motion_prompt} if motion_prompt else {}),
        "faces": prof.faces,
        "max_keep_s": float(max_keep),
        "max_source_end_s": float(prof.max_source_end_s),
        "motivation": motivation,
        "source_beat_id": str(req.get("source_beat_id") or beat.get("beat_id") or ""),
        "ordinary_fallback": str(req.get("ordinary_fallback") or "eye-level static coverage on locked marks"),
        "camera_clause": str(view_res.get("camera_clause") or ""),
        "topology_lock": str(view_res.get("topology_lock") or ""),
        "setting_clause": str(view_res.get("setting_clause") or ""),
    }
    return resolved, errors


def audit_cinema_grammar_v3(
    shots: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Run all mechanical Phase 1 safety, duration, visibility, lifecycle, and restraint-budget gates for v3."""
    if not enabled(bible):
        return []

    findings: List[Dict[str, Any]] = []
    if not cs2_dependency_satisfied(bible):
        findings.append(
            {
                "code": "CGV3_MISSING_CS2_DEPENDENCY",
                "severity": "HARD",
                "shot_id": "STORY_BIBLE",
                "detail": "world_rules.cinema_camera_craft_v3 requires world_rules.cinema_staging_v2=true.",
            }
        )
        return findings

    if not shots:
        return findings

    bible_loc_map: Dict[str, Mapping[str, Any]] = {
        str(l.get("id")): l
        for l in ((bible or {}).get("locations") or [])
        if isinstance(l, Mapping) and l.get("id")
    }
    def _norm_anchor_basename(raw_p: Any) -> str:
        return str(raw_p or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()

    bible_char_anchors = set()
    for c in ((bible or {}).get("characters") or []):
        if not isinstance(c, Mapping):
            continue
        cand_vals: List[Any] = [c.get("anchor_image")]
        if isinstance(c.get("view_anchors"), Mapping):
            cand_vals.extend(c["view_anchors"].values())
        for val in cand_vals:
            bn = _norm_anchor_basename(val)
            if bn:
                bible_char_anchors.add(bn)
    bible_char_names = [
        str(c.get("name") or "").strip()
        for c in ((bible or {}).get("characters") or [])
        if isinstance(c, Mapping) and str(c.get("name") or "").strip()
    ]

    def _is_anchor_ref(ref_str: str) -> bool:
        bname = _norm_anchor_basename(ref_str)
        return bool(bname and bname in bible_char_anchors)

    specialty_indices: List[int] = []
    for idx, sh in enumerate(shots):
        sid = str(sh.get("shot_id") or sh.get("beat_id") or f"SHOT_{idx + 1}")
        blk = sh.get("blocking") if isinstance(sh.get("blocking"), Mapping) else {}
        in_now = [str(c) for c in (blk.get("in_frame") or []) if c]

        # Always reject unsafe face-blind feet-to-face reveals across ALL shots when v3 is enabled
        unsafe_fb = _detect_unsafe_face_blind_reveal(sh)
        if unsafe_fb:
            findings.append(
                {
                    "code": "CGV3_UNSAFE_FACE_BLIND_REVEAL",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": unsafe_fb,
                }
            )

        # Surface recorded staging/compile validation errors verbatim (fail closed)
        for rec_err in (sh.get("camera_craft_errors") or []):
            if isinstance(rec_err, Mapping):
                findings.append(
                    {
                        "code": str(rec_err.get("code") or "CGV3_INVALID_CRAFT_REQUEST"),
                        "severity": str(rec_err.get("severity") or "HARD"),
                        "shot_id": sid,
                        "detail": str(rec_err.get("detail") or "Invalid camera_craft request."),
                    }
                )

        rc = get_resolved_craft(sh)
        raw_req = sh.get("camera_craft") if isinstance(sh.get("camera_craft"), Mapping) else None
        if raw_req is not None and rc is None and not sh.get("camera_craft_errors"):
            _, val_errs = validate_and_resolve_craft_request(sh, bible_loc_map.get(str(sh.get("location") or "")))
            for ve in val_errs:
                findings.append({**ve, "shot_id": sid})

        if rc is None:
            continue

        specialty_indices.append(idx)
        tech = str(rc.get("technique") or "")
        prof = CRAFT_PROFILES_V3.get(tech)
        if prof is None:
            findings.append(
                {
                    "code": "CGV3_INVALID_CRAFT_REQUEST",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"Resolved unknown v3 technique {tech!r}.",
                }
            )
            continue

        # Contradictory camera motion on resolved v3 shot
        for cm_issue in _detect_contradictory_raw_motion(sh, prof):
            findings.append(
                {
                    "code": "CGV3_CONTRADICTORY_CAMERA_MOTION",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": cm_issue,
                }
            )
        cp = str(sh.get("compiled_prompt") or "")
        if cp:
            if not prof.allow_native_motion and _PROMPT_MOTION_LEAK_RE.search(cp):
                findings.append(
                    {
                        "code": "CGV3_CONTRADICTORY_CAMERA_MOTION",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "compiled_prompt contains camera movement wording forbidden by static v3 profile.",
                    }
                )
            elif tech == "environment_lateral_slider" and _SLIDER_FORBIDDEN_MOTION_RE.search(cp):
                findings.append(
                    {
                        "code": "CGV3_CONTRADICTORY_CAMERA_MOTION",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "compiled_prompt on environment_lateral_slider contains off-axis or zoom motion wording.",
                    }
                )
            elif tech == "dolly_push_in_slow" and _DOLLY_FORBIDDEN_MOTION_RE.search(cp):
                findings.append(
                    {
                        "code": "CGV3_CONTRADICTORY_CAMERA_MOTION",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "compiled_prompt on dolly_push_in_slow contains off-axis compound motion wording.",
                    }
                )
            elif tech == "arrival_tilt_feet_to_hand" and _TILT_UP_FORBIDDEN_MOTION_RE.search(cp):
                findings.append(
                    {
                        "code": "CGV3_CONTRADICTORY_CAMERA_MOTION",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "compiled_prompt on arrival_tilt_feet_to_hand contains off-axis pullback/zoom/pan motion wording.",
                    }
                )

        # Duration cap enforcement
        caps = effective_window_caps(sh)
        if caps is not None:
            max_keep_s, _ = caps
            trim_v = sh.get("target_trim_duration_s")
            if trim_v is not None:
                try:
                    if float(trim_v) > max_keep_s + _WINDOW_TOL_S:
                        findings.append(
                            {
                                "code": "CGV3_SPECIALTY_DURATION_EXCEEDED",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"{tech} target_trim_duration_s={float(trim_v):.2f}s exceeds max_keep_s={max_keep_s:.2f}s.",
                            }
                        )
                except (TypeError, ValueError):
                    pass

        # Profile-specific visibility & reference checks
        if tech in ("environment_static", "environment_lateral_slider"):
            extra_refs = [str(r or "") for r in (sh.get("extra_refs") or [])]
            ff_ref = str(sh.get("first_frame_path") or "")
            has_cast_ref = _is_anchor_ref(ff_ref) or any(_is_anchor_ref(r) for r in extra_refs)
            env_prose = f"{sh.get('action_summary') or ''} {cp}"
            leaked_char_name = next(
                (
                    nm for nm in bible_char_names
                    if any(
                        len(tok) >= 3 and re.search(rf"\b{re.escape(tok)}\b", env_prose, re.I)
                        for tok in nm.split()[:1]
                    )
                ),
                None,
            )
            if (
                in_now
                or (sh.get("characters_present") or [])
                or sh.get("empty_scene") is not True
                or has_cast_ref
                or leaked_char_name
            ):
                findings.append(
                    {
                        "code": "CGV3_ENVIRONMENT_CONTAMINATION",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"{tech} must stay empty_scene=True with zero in_frame/cast refs/character prose "
                            f"(in_frame={in_now}, characters_present={sh.get('characters_present')}, "
                            f"has_cast_ref={has_cast_ref}, leaked_name={leaked_char_name!r})."
                        ),
                    }
                )
        elif tech == "dolly_push_in_slow":
            if len(in_now) != 1 or sh.get("lead_face_required") is not True or sh.get("empty_scene") is True:
                findings.append(
                    {
                        "code": "CGV3_DOLLY_SUBJECT_CONTRACT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"dolly_push_in_slow requires exactly 1 face-anchored subject in Frame 0 "
                            f"(in_frame={in_now}, lead_face_required={sh.get('lead_face_required')})."
                        ),
                    }
                )
            dlg_words_d = len(str(sh.get("dialogue") or "").strip().split())
            if dlg_words_d > 12 and not bool(sh.get("offscreen_narrator")):
                findings.append(
                    {
                        "code": "CGV3_DOLLY_SUBJECT_CONTRACT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"dolly_push_in_slow spoken dialogue ({dlg_words_d} words) exceeds 12-word limit.",
                    }
                )
        elif tech == "footwear_detail_static":
            extra_refs_fw = [str(r or "") for r in (sh.get("extra_refs") or [])]
            ff_ref_fw = str(sh.get("first_frame_path") or "")
            if _is_anchor_ref(ff_ref_fw) or any(_is_anchor_ref(r) for r in extra_refs_fw):
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"footwear_detail_static retains character portrait anchor in first_frame/extra_refs ({ff_ref_fw!r}).",
                    }
                )
            if not in_now:
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "footwear_detail_static is an actor detail shot and must name its actor in blocking.in_frame.",
                    }
                )
            if sh.get("lead_face_required") is True:
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "footwear_detail_static must set lead_face_required=False.",
                    }
                )
            probe_face = f"{sh.get('opening_state') or ''} {cp}"
            m_face = _FACE_PROSE_FORBIDDEN_RE.search(probe_face)
            if m_face:
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"footwear_detail_static contains forbidden face/gaze prose ({m_face.group(0)!r}).",
                    }
                )
            # Lifecycle check: actor inside non-corridor room must already be present in scene
            pres_set = {str(c) for c in (blk.get("present") or []) if c}
            loc_arch = _pd.detect_location_archetype(bible_loc_map.get(str(sh.get("location") or "")))
            if pres_set and loc_arch != _pd.ARCHETYPE_HOSPITAL_CORRIDOR and any(c not in pres_set for c in in_now):
                findings.append(
                    {
                        "code": "CGV3_LIFECYCLE_INTERRUPTION",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"footwear_detail_static stages unentered actor {in_now} absent from blocking.present {sorted(pres_set)}.",
                    }
                )
        elif tech == "arrival_tilt_feet_to_hand":
            extra_refs_at = [str(r or "") for r in (sh.get("extra_refs") or [])]
            ff_ref_at = str(sh.get("first_frame_path") or "")
            if _is_anchor_ref(ff_ref_at) or any(_is_anchor_ref(r) for r in extra_refs_at):
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"arrival_tilt_feet_to_hand retains character portrait anchor in first_frame/extra_refs ({ff_ref_at!r}).",
                    }
                )
            if not in_now:
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "arrival_tilt_feet_to_hand must name its arriving actor in blocking.in_frame.",
                    }
                )
            if sh.get("lead_face_required") is True:
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "arrival_tilt_feet_to_hand must set lead_face_required=False (stops at hand pushing door, never face).",
                    }
                )
            probe_face_at = f"{sh.get('opening_state') or ''} {cp}"
            m_face_at = _FACE_ONLY_FORBIDDEN_RE.search(probe_face_at)
            if m_face_at:
                findings.append(
                    {
                        "code": "CGV3_FOOTWEAR_FACE_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"arrival_tilt_feet_to_hand contains forbidden face/gaze prose ({m_face_at.group(0)!r}).",
                    }
                )
        elif tech in (
            "high_diagonal_35_static",
            "frame_within_frame_static",
            "short_sided_tension_static",
            "depth_layer_two_shot_static",
        ):
            view_check = _pd.resolve_craft_camera_view(
                bible_loc_map.get(str(sh.get("location") or "")),
                tech,
                str(rc.get("view_id") or ""),
                {},
            )
            if not view_check.get("supported"):
                findings.append(
                    {
                        "code": "CGV3_INVALID_CRAFT_REQUEST",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": str(view_check.get("error") or "Unsupported elevated view for location archetype."),
                    }
                )

        # Lifecycle interruption: no specialty cutaway may split character_entrance -> mandatory character_cross
        if idx > 0 and str(shots[idx - 1].get("continuity_role") or "") == "character_entrance":
            prev_ent = shots[idx - 1]
            prev_blk = prev_ent.get("blocking") if isinstance(prev_ent.get("blocking"), Mapping) else {}
            door_s = str(prev_blk.get("door_side") or "")
            in_ent = _seq._shot_in_frame(prev_ent)
            marks_ent = prev_blk.get("marks") if isinstance(prev_blk.get("marks"), Mapping) else {}
            pres_ent = [str(c) for c in (prev_blk.get("present") or []) if c]
            if in_ent and door_s in ("left", "right"):
                lead_e = in_ent[0]
                tgt_s = str(((marks_ent.get(lead_e) or {}) if isinstance(marks_ent.get(lead_e), Mapping) else {}).get("side") or "")
                dest_occ = [
                    c for c in pres_ent
                    if c not in in_ent
                    and str(((marks_ent.get(c) or {}) if isinstance(marks_ent.get(c), Mapping) else {}).get("side") or "") == tgt_s
                ]
                if tgt_s and tgt_s != door_s and dest_occ:
                    findings.append(
                        {
                            "code": "CGV3_LIFECYCLE_INTERRUPTION",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"Specialty shot {tech} interrupts mandatory character_entrance -> character_cross transition.",
                        }
                    )

        # No adjacent specialty shots on the final expanded timeline
        if idx > 0 and get_resolved_craft(shots[idx - 1]) is not None:
            findings.append(
                {
                    "code": "CGV3_ADJACENT_SPECIALTY_SHOTS",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"Consecutive v3 specialty shots ({shots[idx - 1].get('shot_id')} -> {sid}) violate restraint spacing.",
                }
            )

    # Unconditional hard <= 20% specialty ratio ceiling on the final expanded timeline
    if shots and specialty_indices:
        ratio = len(specialty_indices) / float(len(shots))
        if ratio > _SPECIALTY_RATIO_CAP + 1e-9:
            findings.append(
                {
                    "code": "CGV3_SPECIALTY_BUDGET_EXCEEDED",
                    "severity": "HARD",
                    "shot_id": "ALL",
                    "detail": (
                        f"v3 specialty shots = {len(specialty_indices)}/{len(shots)} ({ratio:.0%}) "
                        f"exceeds hard ceiling {int(_SPECIALTY_RATIO_CAP * 100)}%."
                    ),
                }
            )

    return findings
