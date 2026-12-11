"""Executable Director's Treatment Contract (`director_treatment_v1`) & Directing Craft Audit (`directing_craft_audit_v1`).

Opt-in professional directing intelligence (both flags default OFF; JSON ``true`` only in ``story_bible.world_rules``):

1. ``director_treatment_v1``:
   - Precedence loader: ``story_bible["director_treatment"]`` > ``<project>/treatment.json`` > fenced JSON inside
     ``<project>/treatment.md`` (reusing ``causal_state.read_treatment``).
   - Value-charge polarity alternation check across scenes (``+`` / ``-`` / ``+-``; flags flat runs of >=3 scenes
     unless ``flat_justified: true``).
   - Emotional intensity curve ``0..5`` continuity guard (flags unexplained jumps ``|delta| > 2`` between consecutive
     scenes lacking a ``jump_cause_beat``).
   - 3-stage Motif Ledger (``plant -> develop -> payoff``): HARD reject payoff without plant or out-of-order
     (``plant_scene >= payoff_scene``); WARN on missing development or orphaned plant.
   - Reserved-Device Hoarding contract (``first_closeup``, ``first_dolly_push_in``, ``first_silence``, etc.):
     HARD reject premature use of a reserved cinematic device before its designated scene.
   - Deterministic ``intensity (0..5)`` -> unset pacing / lens / color_mood / sound-spotting guidance resolver
     (never overwrites author-explicit beat fields).

2. ``directing_craft_audit_v1``:
   - Unfilmable internal-emotion / mind-reading prose linter (``feels deeply betrayed``, ``remembers``, ``secretly wishes``)
     paired with ``SUBTEXT_TO_BEHAVIOR`` observable micro-behavior suggestions.
   - Editorial duration-contrast / metronome slop detector (flags ``>= 5`` consecutive non-transition shots within
     ``±0.4s`` with zero pressure/breathing contrast).
   - Post-turn silent reaction / breathing-room check after major turning-point dialogue beats (``is_scene_turn`` or
     high intensity >= 4).

Strictly provider-neutral: contains no provider names or provider-specific clip caps.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "director_treatment_v1"
AUDIT_FLAG = "directing_craft_audit_v1"

VALID_CHARGES = frozenset({"+", "-", "+-", "-+"})

# Playable physical micro-behavior translations for common unfilmable internal states
SUBTEXT_TO_BEHAVIOR: Dict[str, str] = {
    "betrayed": "jaw tightens once, eyes lock onto the table for a beat before rising flatly without blinking",
    "devastated": "shoulders drop slightly, breath pauses mid-exhale, fingers go still against the surface",
    "angry": "nostrils flare subtly, knuckles whiten around the resting object, voice drops quieter and flatter",
    "furious": "jaw clenches visibly, posture squares rigidly upright, unblinking fixed gaze",
    "anxious": "thumb presses twice against palm, quick involuntary swallow, brief glance toward the exit",
    "nervous": "fingers tap once then stop, subtle swallow, eyes dart down then recover",
    "guilty": "gaze drops away from the partner's eyes for a beat, slow swallow, shoulders pull inward",
    "ashamed": "chin lowers slightly, eyes fix on the floor beside the partner, hands clasp still in lap",
    "suspicious": "eyes narrow faintly without tilting head, posture leans back two inches assessing the speaker",
    "relieved": "long quiet exhale through the nose, tension releases from shoulders, fingers uncurl",
    "shocked": "mid-motion hand freezes completely still, breath catches silently, eyes widen slightly",
    "grief": "eyes stay fixed on the resting object, slow measured blink, stillness with zero theatrical weeping",
    "resolved": "chin lifts subtly, both hands plant steadily flat, calm unhurried eye contact",
    "hesitant": "weight shifts slightly backward, hand hovers a beat before stopping short",
    "afraid": "breathing shallows visibly, eyes track the doorway edge, torso angles slightly away",
    "remember": "gaze drifts slightly off-axis toward the practical object or window, face holds quiet stillness",
    "realize": "eyelids pause mid-blink, slight intake of breath, eyes shift sharply from the object up to the partner",
    "wish": "quiet downward glance followed by a restrained closed-mouth exhale",
    "think": "still posture, steady unhurried gaze holding on the focal object for a silent beat",
    "hide": "composed neutral expression, hands fold deliberately still over the document/table",
}

# Unfilmable internal emotion / mind-reading prose patterns
_UNFILMABLE_INTERNAL_RE = re.compile(
    r"\b(?:"
    r"feels?\s+(?:deeply\s+|quietly\s+|secretly\s+|overwhelmingly\s+|suddenly\s+)?"
    r"(?:betrayed|devastated|hurt|angry|furious|guilty|ashamed|anxious|nervous|relieved|shocked|afraid|scared|empty|broken|trapped|helpless|proud|resolved|suspicious|conflicted|torn)"
    r"|secretly\s+(?:wishes?|thinks?|hopes?|fears?|knows?|wants?|hates?|suspects?|remembers?)"
    r"|internally\s+(?:seething|panicking|crying|screaming|breaking|conflicted|struggling|debating|realizing)"
    r"|seething\s+(?:inside|internally|with\s+(?:quiet\s+)?rage)"
    r"|remembers?\s+(?:his|her|their)\s+(?:past|childhood|father|mother|promise|mistake|youth)"
    r"|realizes?\s+(?:internally|in\s+(?:his|her|their)\s+mind|suddenly\s+that)"
    r"|thinks?\s+about\s+(?:his|her|their|the)\s+(?:past|future|consequences|mistake|choice)"
    r")\b",
    re.I,
)

# Observable physical-behavior verbs proving the prose already translates emotion into something the camera sees
_OBSERVABLE_BEHAVIOR_RE = re.compile(
    r"\b(?:jaw|swallow|blink|exhale|inhale|breath|gaze|eyes?\s+(?:drop|shift|narrow|widen|fix|dart|lift)|"
    r"shoulders?\s+(?:drop|square|stiffen|relax)|fingers?\s+(?:tighten|freeze|still|tap|uncurl|grip)|"
    r"knuckles?|chin\s+(?:lifts?|lowers?)|hands?\s+(?:plant|clasp|freeze|still|rest|grip)|"
    r"turns?\s+(?:head|away|toward)|leans?\s+(?:back|forward)|freezes?|pauses?\s+still|posture)\b",
    re.I,
)

# Deterministic intensity (0..5) -> cinema grammar defaults (used only for unset beat fields)
INTENSITY_GRAMMAR_TABLE: Dict[int, Dict[str, Any]] = {
    0: {"lens_mm": 35, "framing": "Wide Shot", "target_trim_duration_s": 4.5, "color_mood": "cinematic_neutral", "music_cue": "silent"},
    1: {"lens_mm": 35, "framing": "Medium Wide Shot", "target_trim_duration_s": 4.2, "color_mood": "cinematic_neutral", "music_cue": "hold"},
    2: {"lens_mm": 50, "framing": "Medium Shot", "target_trim_duration_s": 3.8, "color_mood": "cinematic_neutral", "music_cue": "hold"},
    3: {"lens_mm": 50, "framing": "Medium Shot", "target_trim_duration_s": 3.4, "color_mood": "chiaroscuro_contrast", "music_cue": "enter"},
    4: {"lens_mm": 65, "framing": "Medium Close-up", "target_trim_duration_s": 3.0, "color_mood": "chiaroscuro_contrast", "music_cue": "swell"},
    5: {"lens_mm": 85, "framing": "Close-Up", "target_trim_duration_s": 2.6, "color_mood": "chiaroscuro_contrast", "music_cue": "drop_to_silence"},
}


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """Return True strictly when ``world_rules.director_treatment_v1`` is JSON ``true``."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def audit_enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """Return True strictly when ``world_rules.directing_craft_audit_v1`` is JSON ``true``."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(AUDIT_FLAG) is True


def load_director_treatment(
    bible: Optional[Mapping[str, Any]],
    project_dir: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    """Load structured treatment contract with strict precedence:
    1. ``story_bible["director_treatment"]`` (in-memory dict)
    2. ``<project_dir>/treatment.json``
    3. Fenced JSON block inside ``<project_dir>/treatment.md`` (via ``causal_state.read_treatment``)
    """
    if isinstance(bible, Mapping) and isinstance(bible.get("director_treatment"), Mapping):
        return dict(bible["director_treatment"])
    if project_dir is not None:
        pdir = Path(project_dir)
        t_json = pdir / "treatment.json"
        if t_json.is_file():
            try:
                raw = json.loads(t_json.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    return dict(raw)
            except (OSError, ValueError):
                pass
        t_md = pdir / "treatment.md"
        if t_md.is_file():
            try:
                md_txt = t_md.read_text(encoding="utf-8")
                m_js = re.search(r"```json\s*(\{.*?\})\s*```", md_txt, re.S | re.I)
                if m_js:
                    parsed = json.loads(m_js.group(1))
                    if isinstance(parsed, Mapping):
                        return dict(parsed)
            except (OSError, ValueError):
                pass
        try:
            from . import causal_state as _cs
            md_tr = _cs.read_treatment(pdir)
            if isinstance(md_tr, Mapping) and md_tr:
                return dict(md_tr)
        except Exception:
            pass
    return None


def _scene_list(treatment: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = treatment.get("scenes")
    if isinstance(raw, list):
        return [dict(s) for s in raw if isinstance(s, Mapping)]
    if isinstance(raw, Mapping):
        out: List[Dict[str, Any]] = []
        for sid, val in raw.items():
            if isinstance(val, Mapping):
                row = dict(val)
                row.setdefault("scene_id", str(sid))
                out.append(row)
        return out
    return []


def _scene_id_of(scene_row: Mapping[str, Any]) -> str:
    return str(scene_row.get("scene_id") or scene_row.get("id") or "").strip()


def _scene_intensity_endpoints(scene_row: Mapping[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    """Return (start_intensity, end_intensity) on 0..5 scale from scene row."""
    if "intensity" in scene_row and not isinstance(scene_row["intensity"], (dict, list, bool)):
        try:
            v = float(scene_row["intensity"])
            return v, v
        except (TypeError, ValueError):
            pass
    iv_s = scene_row.get("intensity_start")
    iv_e = scene_row.get("intensity_end")
    if iv_s is not None or iv_e is not None:
        try:
            s_v = float(iv_s) if iv_s is not None else float(iv_e)
            e_v = float(iv_e) if iv_e is not None else float(iv_s)
            return s_v, e_v
        except (TypeError, ValueError):
            pass
    curve = scene_row.get("curve") or scene_row.get("emotional_curve")
    if isinstance(curve, Mapping):
        starts: List[float] = []
        ends: List[float] = []
        for val in curve.values():
            if isinstance(val, Mapping):
                try:
                    if val.get("start") is not None:
                        starts.append(float(val["start"]))
                    if val.get("end") is not None:
                        ends.append(float(val["end"]))
                except (TypeError, ValueError):
                    pass
            elif isinstance(val, (list, tuple)) and len(val) >= 2:
                try:
                    starts.append(float(val[0]))
                    ends.append(float(val[-1]))
                except (TypeError, ValueError):
                    pass
        if starts or ends:
            return (max(starts) if starts else max(ends), max(ends) if ends else max(starts))
    return None, None


def _shot_uses_reserved_device(shot: Mapping[str, Any], device_name: str) -> bool:
    dev = str(device_name or "").strip().lower()
    framing = str(shot.get("framing") or "").strip().lower()
    lens_v = float(shot.get("lens_mm") or 0)
    rc = shot.get("resolved_camera_craft") if isinstance(shot.get("resolved_camera_craft"), Mapping) else {}
    raw_c = shot.get("camera_craft") if isinstance(shot.get("camera_craft"), Mapping) else {}
    tech = str(rc.get("technique") or raw_c.get("technique") or "").strip().lower()
    if dev in ("first_closeup", "first_tight_closeup", "closeup"):
        is_cu_framing = ("close-up" in framing or "closeup" in framing or framing in ("cu", "ecu")) and "medium" not in framing
        return is_cu_framing or (lens_v >= 85 and tech != "rack_focus_static")
    if dev in ("first_dolly_push_in", "first_push", "dolly_push_in_slow"):
        return tech == "dolly_push_in_slow" or "dolly_push" in str(shot.get("camera_motion") or "").lower()
    if dev in ("first_silence", "first_silence_drop", "silence"):
        cue = str(shot.get("music_cue") or "").strip().lower()
        return bool(shot.get("is_silence") or shot.get("silent_score") or cue in ("drop_to_silence", "silent") or float(shot.get("silence_pocket_s") or 0.0) > 0.0)
    if dev in ("first_high_diagonal", "high_diagonal_35_static"):
        return tech == "high_diagonal_35_static"
    if dev in ("first_short_sided", "short_sided_tension_static"):
        return tech == "short_sided_tension_static" or str(shot.get("look_room_grammar") or "").strip().lower() == "short_sided_tension"
    return tech == dev


def audit_director_treatment(
    treatment: Mapping[str, Any],
    shots: Sequence[Mapping[str, Any]] = (),
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Validate treatment contract: value-charge alternation, 0..5 intensity jumps, 3-stage motifs, reserved devices."""
    findings: List[Dict[str, Any]] = []
    scenes = _scene_list(treatment)
    scene_order: Dict[str, int] = {}
    for idx, sc in enumerate(scenes):
        sid = _scene_id_of(sc) or f"S{idx + 1:02d}"
        scene_order[sid] = idx

    # 1. Value-charge polarity alternation check
    flat_run = 0
    prev_charge = ""
    for idx, sc in enumerate(scenes):
        sid = _scene_id_of(sc) or f"S{idx + 1:02d}"
        charge = str(sc.get("value_charge") or sc.get("charge") or "").strip()
        if charge:
            if charge not in VALID_CHARGES:
                findings.append(
                    {
                        "code": "TREATMENT_INVALID_VALUE_CHARGE",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Scene {sid} value_charge={charge!r} must be one of {sorted(VALID_CHARGES)}.",
                    }
                )
            elif charge == prev_charge:
                flat_run += 1
                if flat_run >= 3 and not sc.get("flat_justified"):
                    findings.append(
                        {
                            "code": "TREATMENT_FLAT_VALUE_CHARGE",
                            "severity": "WARN",
                            "shot_id": sid,
                            "detail": (
                                f"Scene {sid} extends a flat run of {flat_run} consecutive scenes with value_charge={charge!r}; "
                                "introduce a turning polarity shift or mark flat_justified=true with a dramatic reason."
                            ),
                        }
                    )
            else:
                flat_run = 1
                prev_charge = charge

    # 2. Emotional intensity curve (0..5) continuity guard
    prev_end_int: Optional[float] = None
    prev_sid = ""
    for idx, sc in enumerate(scenes):
        sid = _scene_id_of(sc) or f"S{idx + 1:02d}"
        st_i, en_i = _scene_intensity_endpoints(sc)
        for label, iv in (("start", st_i), ("end", en_i)):
            if iv is not None and not (0.0 <= iv <= 5.0):
                findings.append(
                    {
                        "code": "TREATMENT_INTENSITY_OUT_OF_RANGE",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Scene {sid} intensity {label}={iv} is outside valid 0..5 range.",
                    }
                )
        if prev_end_int is not None and st_i is not None:
            delta = abs(st_i - prev_end_int)
            has_cause = bool(str(sc.get("jump_cause_beat") or "").strip())
            if delta > 2.0 and not has_cause:
                findings.append(
                    {
                        "code": "TREATMENT_UNMOTIVATED_INTENSITY_JUMP",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Emotional intensity jumps by {delta:.1f} (> 2.0) from {prev_sid} ({prev_end_int:.1f}) "
                            f"to {sid} ({st_i:.1f}) without a visible jump_cause_beat."
                        ),
                    }
                )
        if en_i is not None:
            prev_end_int = en_i
            prev_sid = sid

    # 3. 3-stage Motif Ledger (plant -> develop -> payoff)
    motifs = treatment.get("motifs")
    if not isinstance(motifs, list) and isinstance(bible, Mapping):
        motifs = bible.get("motifs")
    if isinstance(motifs, list):
        for m in motifs:
            if not isinstance(m, Mapping):
                continue
            mid = str(m.get("id") or m.get("name") or "MOTIF").strip()
            plant_sc = str(m.get("plant_scene") or m.get("plant") or "").strip()
            payoff_sc = str(m.get("payoff_scene") or m.get("payoff") or "").strip()
            dev_raw = m.get("development_scenes") or m.get("develop_scenes") or m.get("develop_scene") or m.get("develop") or []
            dev_list = [str(x).strip() for x in (dev_raw if isinstance(dev_raw, list) else [dev_raw]) if str(x).strip()]
            if payoff_sc and not plant_sc:
                findings.append(
                    {
                        "code": "TREATMENT_MOTIF_PAYOFF_WITHOUT_PLANT",
                        "severity": "HARD",
                        "shot_id": payoff_sc,
                        "detail": f"Motif {mid!r} has payoff at {payoff_sc!r} with no earlier plant_scene.",
                    }
                )
            elif plant_sc and not payoff_sc:
                findings.append(
                    {
                        "code": "TREATMENT_MOTIF_ORPHAN_PLANT",
                        "severity": "WARN",
                        "shot_id": plant_sc,
                        "detail": f"Motif {mid!r} is planted in {plant_sc!r} without a designated payoff_scene.",
                    }
                )
            elif plant_sc and payoff_sc:
                if scene_order:
                    motif_refs = [("plant_scene", plant_sc), ("payoff_scene", payoff_sc)] + [
                        ("develop_scene", d_sc) for d_sc in dev_list
                    ]
                    for tag_sc, sc_val in motif_refs:
                        if sc_val not in scene_order:
                            findings.append(
                                {
                                    "code": "TREATMENT_MOTIF_UNKNOWN_SCENE",
                                    "severity": "WARN",
                                    "shot_id": sc_val,
                                    "detail": f"Motif {mid!r} references {tag_sc}={sc_val!r} not found in treatment scenes.",
                                }
                            )
                if plant_sc in scene_order and payoff_sc in scene_order:
                    p_idx, pay_idx = scene_order[plant_sc], scene_order[payoff_sc]
                    if p_idx >= pay_idx:
                        findings.append(
                            {
                                "code": "TREATMENT_MOTIF_ORDER_INVALID",
                                "severity": "HARD",
                                "shot_id": payoff_sc,
                                "detail": f"Motif {mid!r} plant_scene ({plant_sc}) must precede payoff_scene ({payoff_sc}).",
                            }
                        )
                    elif (pay_idx - p_idx) >= 2 and not dev_list:
                        findings.append(
                            {
                                "code": "TREATMENT_MOTIF_MISSING_DEVELOP",
                                "severity": "WARN",
                                "shot_id": payoff_sc,
                                "detail": (
                                    f"Motif {mid!r} spans {plant_sc} -> {payoff_sc} across {pay_idx - p_idx} scenes "
                                    "without an intermediate development_scenes entry."
                                ),
                            }
                        )
                    for d_sc in dev_list:
                        if d_sc in scene_order and not (p_idx < scene_order[d_sc] < pay_idx):
                            findings.append(
                                {
                                    "code": "TREATMENT_MOTIF_ORDER_INVALID",
                                    "severity": "HARD",
                                    "shot_id": d_sc,
                                    "detail": f"Motif {mid!r} develop scene ({d_sc}) must sit strictly between plant ({plant_sc}) and payoff ({payoff_sc}).",
                                }
                            )

    # 4. Reserved-Device Hoarding check across actual compiled shots
    reserved = treatment.get("reserved_devices")
    if isinstance(reserved, Mapping) and shots:
        # Build scene order from shots fallback when treatment didn't enumerate all scenes
        shot_scene_ord = dict(scene_order)
        for sh in shots:
            sc_k = str(sh.get("scene_id") or "").strip()
            if sc_k and sc_k not in shot_scene_ord:
                shot_scene_ord[sc_k] = len(shot_scene_ord)
        for dev_name, rule in reserved.items():
            target_sc = str(rule.get("scene_id") or rule.get("reserved_scene") or "").strip() if isinstance(rule, Mapping) else str(rule or "").strip()
            if not target_sc or target_sc not in shot_scene_ord:
                continue
            target_idx = shot_scene_ord[target_sc]
            for sh in shots:
                sc_k = str(sh.get("scene_id") or "").strip()
                if not sc_k or sc_k not in shot_scene_ord:
                    continue
                if shot_scene_ord[sc_k] < target_idx and _shot_uses_reserved_device(sh, str(dev_name)):
                    sid = str(sh.get("shot_id") or sh.get("beat_id") or sc_k)
                    findings.append(
                        {
                            "code": "TREATMENT_RESERVED_DEVICE_USED_EARLY",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Reserved device {dev_name!r} is saved for scene {target_sc!r} "
                                f"but consumed early in scene {sc_k!r} ({sid})."
                            ),
                        }
                    )

    return findings


def apply_treatment_guidance(
    beats: Sequence[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]],
    *,
    project_dir: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Deterministically apply treatment intensity/color/sound defaults onto unset beat fields (never overrides authored fields)."""
    if not enabled(bible):
        return {"applied": False, "updated_beats": 0}
    tr = load_director_treatment(bible, project_dir=project_dir)
    if not tr:
        return {"applied": False, "updated_beats": 0}

    scene_meta: Dict[str, Dict[str, Any]] = {}
    for sc in _scene_list(tr):
        sid = _scene_id_of(sc)
        if sid:
            scene_meta[sid] = sc

    updated = 0
    for b in beats:
        if not isinstance(b, dict):
            continue
        sc_id = str(b.get("scene_id") or "").strip()
        sc = scene_meta.get(sc_id)
        if not sc:
            continue
        st_i, en_i = _scene_intensity_endpoints(sc)
        peak_i = en_i if (b.get("is_scene_turn") and en_i is not None) else (st_i if st_i is not None else en_i)
        if peak_i is None:
            continue
        band = max(0, min(5, int(round(peak_i))))
        spec = INTENSITY_GRAMMAR_TABLE[band]
        touched = False

        if b.get("dramatic_intensity") is None:
            b["dramatic_intensity"] = round(float(peak_i), 2)
            touched = True
        if not b.get("color_mood"):
            cm = str(sc.get("color_mood") or spec["color_mood"]).strip()
            if cm:
                b["color_mood"] = cm
                touched = True
        has_craft = bool(b.get("camera_craft") or b.get("resolved_camera_craft"))
        has_spoken = bool(
            str(b.get("dialogue") or b.get("dialogue_text") or b.get("narration") or b.get("voiceover_text") or "").strip()
        )
        if not b.get("lens_mm") and not has_craft:
            b["lens_mm"] = int(spec["lens_mm"])
            touched = True
        if not b.get("framing") and not has_craft:
            b["framing"] = str(spec["framing"])
            touched = True
        if not b.get("target_trim_duration_s") and not has_spoken:
            b["target_trim_duration_s"] = float(spec["target_trim_duration_s"])
            touched = True
        if not b.get("music_cue"):
            sc_cue = str(sc.get("music_cue") or "").strip().lower()
            if b.get("is_scene_turn") and band >= 4:
                b["music_cue"] = "drop_to_silence"
                b.setdefault("silence_pocket_s", 1.2)
            elif sc_cue:
                b["music_cue"] = sc_cue
            else:
                b["music_cue"] = str(spec["music_cue"])
            touched = True
        if sc.get("sound_bridge_prelap_s") is not None and b.get("sound_bridge_prelap_s") is None:
            b["sound_bridge_prelap_s"] = float(sc["sound_bridge_prelap_s"])
            touched = True
        if touched:
            updated += 1
    return {"applied": True, "updated_beats": updated}


def suggest_playable_behavior(text: str) -> str:
    """Map an unfilmable internal emotion / mind-reading phrase to a concrete playable physical micro-behavior."""
    low = str(text or "").lower()
    for key, cue in SUBTEXT_TO_BEHAVIOR.items():
        if key in low:
            return cue
    return "hold quiet physical stillness, one measured breath, and a deliberate gaze shift toward the focal partner or prop"


def audit_performance_prose(shots: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Flag unfilmable internal-emotion/mind-reading prose lacking observable physical behavior verbs (WARN)."""
    findings: List[Dict[str, Any]] = []
    for sh in shots:
        if not isinstance(sh, Mapping):
            continue
        sid = str(sh.get("shot_id") or sh.get("beat_id") or "UNKNOWN")
        text = " ".join(str(sh.get(k) or "") for k in ("opening_state", "action_summary")).strip()
        if not text:
            continue
        m = _UNFILMABLE_INTERNAL_RE.search(text)
        if m and not _OBSERVABLE_BEHAVIOR_RE.search(text):
            sug = suggest_playable_behavior(m.group(0))
            findings.append(
                {
                    "code": "CRAFT_UNFILMABLE_INTERNAL_PROSE",
                    "severity": "WARN",
                    "shot_id": sid,
                    "matched": m.group(0),
                    "suggestion": sug,
                    "detail": (
                        f"Unfilmable internal state ({m.group(0)!r}) without observable camera-visible behavior; "
                        f"replace with playable cue (e.g. {sug!r})."
                    ),
                }
            )
    return findings


def audit_editorial_rhythm(shots: Sequence[Mapping[str, Any]], *, min_run: int = 5, tol_s: float = 0.4) -> List[Dict[str, Any]]:
    """Flag monotonous metronome editing (>= `min_run` consecutive non-transition shots within ±`tol_s`)."""
    findings: List[Dict[str, Any]] = []
    run: List[Tuple[str, float]] = []
    transition_roles = frozenset({"character_entrance", "character_cross", "character_exit", "occupant_turn_reaction"})

    def _flush() -> None:
        if len(run) >= max(3, int(min_run)):
            durs = [d for _, d in run]
            if (max(durs) - min(durs)) <= float(tol_s) * 2.0 + 1e-6:
                findings.append(
                    {
                        "code": "CRAFT_EDITORIAL_METRONOME",
                        "severity": "WARN",
                        "shot_id": run[-1][0],
                        "run_shot_ids": [s for s, _ in run],
                        "detail": (
                            f"{len(run)} consecutive shots ({run[0][0]}..{run[-1][0]}) share nearly identical "
                            f"duration ({min(durs):.2f}s..{max(durs):.2f}s); vary cadence between pressure cuts "
                            "and earned stillness holds."
                        ),
                    }
                )

    for sh in shots:
        if not isinstance(sh, Mapping):
            continue
        sid = str(sh.get("shot_id") or sh.get("beat_id") or "UNKNOWN")
        role = str(sh.get("continuity_role") or "").strip().lower()
        raw_d = sh.get("target_trim_duration_s") or sh.get("needed_duration_s") or sh.get("duration_s")
        try:
            dur = float(raw_d) if raw_d is not None else 0.0
        except (TypeError, ValueError):
            dur = 0.0
        if dur <= 0.0 or role in transition_roles:
            _flush()
            run = []
            continue
        if not run:
            run = [(sid, dur)]
            continue
        durs_try = [d for _, d in run] + [dur]
        if (max(durs_try) - min(durs_try)) <= float(tol_s) * 2.0 + 1e-6:
            run.append((sid, dur))
        else:
            _flush()
            run = [(sid, dur)]
    _flush()
    return findings


def audit_post_turn_reactions(shots: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Flag major turning-point dialogue beats that immediately cut to another speaking line with zero reaction landing."""
    findings: List[Dict[str, Any]] = []
    n = len(shots)
    for i, sh in enumerate(shots):
        if not isinstance(sh, Mapping) or i + 1 >= n:
            continue
        dlg = str(sh.get("dialogue") or "").strip()
        if not dlg:
            continue
        raw_int = sh.get("dramatic_intensity")
        try:
            int_v = float(raw_int) if raw_int is not None and not isinstance(raw_int, bool) else 0.0
        except (TypeError, ValueError):
            int_v = 0.0
        is_turn = bool(sh.get("is_scene_turn")) or int_v >= 4.0
        if not is_turn:
            continue
        nxt = shots[i + 1]
        if not isinstance(nxt, Mapping):
            continue
        # Same scene check
        if str(sh.get("scene_id") or "") != str(nxt.get("scene_id") or ""):
            continue
        nxt_dlg = str(nxt.get("dialogue") or "").strip()
        nxt_role = str(nxt.get("continuity_role") or "").strip().lower()
        has_reaction_hold = float(sh.get("reaction_hold_s") or 0.0) >= 0.8 or float(nxt.get("pre_action_s") or 0.0) >= 0.8
        if nxt_dlg and not has_reaction_hold and "reaction" not in nxt_role:
            sid = str(sh.get("shot_id") or sh.get("beat_id") or f"SHOT_{i + 1}")
            findings.append(
                {
                    "code": "CRAFT_MISSING_POST_TURN_REACTION",
                    "severity": "WARN",
                    "shot_id": sid,
                    "detail": (
                        f"Turning-point dialogue shot {sid} cuts directly into spoken {nxt.get('shot_id') or nxt.get('beat_id')} "
                        "without a silent listener reaction shot or dedicated reaction hold."
                    ),
                }
            )
    return findings


def audit_manifest_and_treatment(
    shots: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
    *,
    project_dir: Optional[Path | str] = None,
) -> List[Dict[str, Any]]:
    """Unified opt-in preflight entrypoint for `director_treatment_v1` and `directing_craft_audit_v1`."""
    findings: List[Dict[str, Any]] = []
    if enabled(bible):
        tr = load_director_treatment(bible, project_dir=project_dir)
        if tr is not None:
            findings.extend(audit_director_treatment(tr, shots=shots, bible=bible))
    if audit_enabled(bible):
        findings.extend(audit_performance_prose(shots))
        findings.extend(audit_editorial_rhythm(shots))
        findings.extend(audit_post_turn_reactions(shots))
    return findings
