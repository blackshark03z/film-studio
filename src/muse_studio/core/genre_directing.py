"""genre_directing_v1: genre-aware directing, editorial rhythm & prompt compilation (default OFF).

Activated strictly when ``bible['world_rules']['genre_directing_v1'] is True``.
Provides structured, inspectable cinematography, performance restraint, combat micro-grammar,
editing cadence, color mood, and anti-slop negative guards for:
- ``psychological_drama``
- ``martial_arts_action``
- ``tactical_suspense``
- ``intimate_grief``
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from muse_studio.core.director_pass import size_class

FLAG = "genre_directing_v1"

GENRE_ALIASES: Dict[str, str] = {
    "psychological_drama": "psychological_drama",
    "psych_drama": "psychological_drama",
    "human_drama": "psychological_drama",
    "vn_psych_drama": "psychological_drama",
    "us_human_drama": "psychological_drama",
    "drama": "psychological_drama",
    "martial_arts_action": "martial_arts_action",
    "martial_arts": "martial_arts_action",
    "action_combat": "martial_arts_action",
    "kung_fu": "martial_arts_action",
    "kungfu": "martial_arts_action",
    "wuxia": "martial_arts_action",
    "action": "martial_arts_action",
    "tactical_suspense": "tactical_suspense",
    "suspense": "tactical_suspense",
    "thriller": "tactical_suspense",
    "noir": "tactical_suspense",
    "intimate_grief": "intimate_grief",
    "family_drama": "intimate_grief",
    "melodrama": "intimate_grief",
    "grief": "intimate_grief",
}

_SORTED_GENRE_ALIASES: List[Tuple[str, str]] = sorted(
    GENRE_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True
)

_MARTIAL_COMBO_RE = re.compile(
    r"\b(exchange[sd]?\s+blows?|flurry|combo|combination|parr(?:y|ies|ied)|counter[- ]?strike|"
    r"roundhouse|spin\w*\s+kick|flying\s+kick|martial\s+arts|sparr?\w*|grappl\w*|wrestl\w*|"
    r"disarm\w*|block(?:s|ed)?\s+and\s+(?:strike|kick|punch)\w*|hand[- ]to[- ]hand|"
    r"dodge[sd]?\s+and\s+strike[sd]?|strikes?\s+twice|rapid\s+punches)\b",
    re.I,
)
_EXPLICIT_MARTIAL_NOUN_RE = re.compile(
    r"\b(martial\s+arts|kung\s*fu|wuxia|dojo|kata|sparr\w*|roundhouse|flying\s+kick|"
    r"spin\w*\s+kick|hand[- ]to[- ]hand|karate|taekwondo|judo)\b",
    re.I,
)
_COMBAT_STRIKE_TOKEN_RE = re.compile(
    r"\b(kick(?:s|ed|ing)?|punch(?:es|ed|ing)?|parr(?:y|ies|ied)|dodge[sd]?|uppercut|jab(?:s|bed)?|duel(?:s|ing)?)\b",
    re.I,
)
_AVERSION_SUBTEXT_RE = re.compile(
    r"\b(look(?:s|ing)?\s+away|avert\w*|refuse[sd]?\s+to\s+meet|eyes?\s+(?:drop|down|fix\w*)|"
    r"hesitat\w*|withhold\w*|suppress\w*|swallow\w*|clench\w*|lie[sd]?|conceal\w*|guilt|shame)\b",
    re.I,
)
_POWER_DOMINANCE_RE = re.compile(
    r"\b(loom\w*\s+over|stand\w*\s+over|tower\w*\s+over|cornered|interrogat\w*|blackmail\w*|"
    r"accuse[sd]?|ultimatum|trap(?:ped|s)?|forces?\s+\w+\s+to)\b",
    re.I,
)

_NON_DLG_MICRO_DROP_KEYS = (
    "narration",
    "voiceover_text",
    "voiceover_utt_ids",
    "offscreen_narrator",
    "dialogue_utterances",
    "pre_action",
    "pre_action_s",
    "speaker",
    "speaker_id",
    "addressee",
    "listener_anchor",
    "listener_side",
    "on_camera_listener",
    "ots_shoulder_cid",
    "lip_visibility",
)


@dataclass(frozen=True)
class GenreDirectingProfile:
    genre: str
    default_color_mood: str
    lighting_style: str
    compact_lighting: str
    lens_grammar: str
    performance_rule: str
    compact_performance: str
    camera_restraint: str
    negative_guards: str
    compact_negatives: str
    audio_rhythm_hint: str
    hoard_tight_cu_for_turns: bool = False
    prefer_static_dialogue: bool = True


GENRE_PROFILES: Dict[str, GenreDirectingProfile] = {
    "psychological_drama": GenreDirectingProfile(
        genre="psychological_drama",
        default_color_mood="chiaroscuro_contrast",
        lighting_style="4.5:1 chiaroscuro key-to-fill split, practical warmth balanced against cool ambient shadow",
        compact_lighting="4.5:1 chiaroscuro split lighting",
        lens_grammar="50mm natural perspective compressing smoothly to 85mm shallow-DOF isolation on dramatic turns",
        performance_rule="restrained internal stillness, subtle micro-tension in jaw and brow, unspoken subtext without outward theatrics",
        compact_performance="restrained internal stillness, subtle micro-tension",
        camera_restraint="locked-off tripod composure holding framing steady",
        negative_guards="zero theatrical weeping, zero exaggerated head nodding or shaking, zero sudden melodramatic gasps",
        compact_negatives="zero theatrical weeping or melodramatic gasps",
        audio_rhythm_hint="pensive_lingering",
        hoard_tight_cu_for_turns=True,
        prefer_static_dialogue=True,
    ),
    "martial_arts_action": GenreDirectingProfile(
        genre="martial_arts_action",
        default_color_mood="action_kinetic",
        lighting_style="crisp high-contrast directional rim backlight separating agile silhouettes and flying dust from dark negative space",
        compact_lighting="crisp high-contrast rim backlight",
        lens_grammar="35mm spatial tracking for approach/recovery arcs paired with 50mm-85mm tight single-vector impact inserts",
        performance_rule="coiled athletic weight distribution, razor-sharp focus, committed single-vector kinetic follow-through",
        compact_performance="coiled athletic weight and committed single-vector follow-through",
        camera_restraint="conserve horizontal momentum direction across cuts without chaotic multi-axis whip spins",
        negative_guards="zero entangled extra limbs, zero rubber-arm warping, zero slow-motion jelly morphing, zero mid-air limb cloning",
        compact_negatives="zero entangled extra limbs or rubber-arm warping",
        audio_rhythm_hint="staccato_impact",
        hoard_tight_cu_for_turns=False,
        prefer_static_dialogue=False,
    ),
    "tactical_suspense": GenreDirectingProfile(
        genre="tactical_suspense",
        default_color_mood="cold_thriller",
        lighting_style="steely low-key practical illumination with crisp architectural edge shadows and cool slate negative fill",
        compact_lighting="steely low-key practical rim shadows",
        lens_grammar="35mm deep architectural parallax geometry keeping foreground cover and mid-ground threat legible",
        performance_rule="alert stillness, controlled breathing, guarded peripheral scanning without frantic motion",
        compact_performance="alert stillness and controlled breathing",
        camera_restraint="disciplined measured glide on locked level horizon",
        negative_guards="zero shaky handheld jitter, zero spontaneous flashlight flicker distortions, zero unmotivated zoom snaps",
        compact_negatives="zero shaky jitter or abrupt zoom snaps",
        audio_rhythm_hint="tense_restrained",
        hoard_tight_cu_for_turns=True,
        prefer_static_dialogue=True,
    ),
    "intimate_grief": GenreDirectingProfile(
        genre="intimate_grief",
        default_color_mood="warm",
        lighting_style="soft diffused side-window natural key falling across weathered texture with gentle warm ochre falloff",
        compact_lighting="soft warm side-window key with ochre falloff",
        lens_grammar="85mm telephoto shallow depth of field layering foreground subject against soft-focus memory background",
        performance_rule="quiet unforced breath, still shoulders, understated vulnerability held in silence",
        compact_performance="quiet unforced breath and understated stillness",
        camera_restraint="unobtrusive motionless tripod witness allowing stillness to breathe",
        negative_guards="zero exaggerated sobbing contortions, zero synthetic glowing tear streaks on wide shots",
        compact_negatives="zero exaggerated sobbing contortions",
        audio_rhythm_hint="gentle_tail",
        hoard_tight_cu_for_turns=True,
        prefer_static_dialogue=True,
    ),
}


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """True strictly when ``bible['world_rules']['genre_directing_v1'] is True``."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def _normalize_genre_token(raw: Any) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    # Strip production-medium prefix `live_action` so `live_action_thriller` never matches `action`.
    s = re.sub(r"(?:^|_)live_action(?=_|$)", "", s).strip("_")
    return re.sub(r"_+", "_", s)


def resolve_genre(beat_or_shot: Optional[Mapping[str, Any]], bible: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """Resolve canonical genre key from beat, bible metadata, or unambiguous martial-arts cues."""
    candidates: List[str] = []
    if isinstance(beat_or_shot, Mapping):
        for k in ("genre_resolved", "genre", "story_genre", "directing_genre"):
            v = _normalize_genre_token(beat_or_shot.get(k))
            if v:
                candidates.append(v)
    if isinstance(bible, Mapping):
        for k in ("genre", "story_genre", "tone_genre"):
            v = _normalize_genre_token(bible.get(k))
            if v:
                candidates.append(v)
        wr = bible.get("world_rules")
        if isinstance(wr, Mapping):
            v = _normalize_genre_token(wr.get("genre"))
            if v:
                candidates.append(v)

    for cand in candidates:
        if cand in GENRE_ALIASES:
            return GENRE_ALIASES[cand]
        for alias, target in _SORTED_GENRE_ALIASES:
            if re.search(rf"(?:^|_){re.escape(alias)}(?:_|$)", cand):
                return target

    if isinstance(beat_or_shot, Mapping):
        act = str(beat_or_shot.get("action_summary") or "")
        if _MARTIAL_COMBO_RE.search(act) or _EXPLICIT_MARTIAL_NOUN_RE.search(act):
            return "martial_arts_action"
        combat_roots = {m.group(0).lower()[:4] for m in _COMBAT_STRIKE_TOKEN_RE.finditer(act)}
        if len(combat_roots) >= 2:
            return "martial_arts_action"
    return None


def get_profile(beat_or_shot: Optional[Mapping[str, Any]], bible: Optional[Mapping[str, Any]] = None) -> Optional[GenreDirectingProfile]:
    """Return the typed ``GenreDirectingProfile`` if a supported genre applies."""
    g = resolve_genre(beat_or_shot, bible)
    return GENRE_PROFILES.get(g or "")


def _human_label(cid: str, char_names: Optional[Mapping[str, str]] = None) -> str:
    raw = str(cid or "").strip()
    if not raw:
        return "the fighter"
    if isinstance(char_names, Mapping) and char_names.get(raw):
        return str(char_names[raw]).strip()
    if raw.upper().startswith("CHAR_"):
        return raw[5:].replace("_", " ").strip().title() or "the fighter"
    return raw


def _parse_intensity(beat: Mapping[str, Any]) -> float:
    raw = beat.get("dramatic_intensity")
    try:
        val = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 2.5
        if 0.0 < val <= 1.0:
            val *= 5.0
        return val
    except (TypeError, ValueError):
        return 2.5


def _is_tight_cu(framing: str) -> bool:
    low = (framing or "").strip().lower()
    if not low or "insert" in low or "macro" in low:
        return False
    return size_class(framing) in ("CU", "ECU")


def _is_hoardable_character_cu(beat: Mapping[str, Any]) -> bool:
    """True only for on-face character close-ups (never prop/hand detail ECUs or cutaways)."""
    if beat.get("lead_face_required") is False or beat.get("empty_scene"):
        return False
    if beat.get("cutaway_type") or (beat.get("staging") or {}).get("kind") in ("state_insert", "source_action"):
        return False
    if str(beat.get("shot_role") or "").strip().lower() in ("insert", "cutaway"):
        return False
    if not [c for c in (beat.get("characters_present") or []) if str(c).strip()]:
        return False
    return _is_tight_cu(str(beat.get("framing") or ""))


def _prepare_micro_beat(
    beat: Mapping[str, Any],
    *,
    beat_id: str,
    suffix: str,
    cast: Sequence[str],
    keep_dialogue: bool = False,
) -> Dict[str, Any]:
    """Clone a beat into a clean micro-shot without colliding `shot_id` or leaking stale staging/blocking/VO."""
    m = copy.deepcopy(dict(beat))
    m["beat_id"] = beat_id
    m["characters_present"] = list(cast)
    orig_sid = str(beat.get("shot_id") or "").strip()
    if orig_sid:
        m["shot_id"] = f"{orig_sid}_{suffix}"
    else:
        m.pop("shot_id", None)

    for k in ("staging", "staging_plan", "generability"):
        m.pop(k, None)

    if isinstance(m.get("blocking"), Mapping):
        m["blocking"] = {"in_frame": list(cast)}

    if not keep_dialogue:
        m["dialogue"] = ""
        for k in _NON_DLG_MICRO_DROP_KEYS:
            m.pop(k, None)
    return m


def decompose_martial_arts_beat(
    beat: Mapping[str, Any],
    *,
    attack_direction: str = "screen-left -> screen-right",
    char_names: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Split a dense martial-arts / action flurry beat into 4 AI-safe single-vector micro-shots:

    1. Coiled Stance Anticipation (MWS, locked horizon, cleared silhouette)
    2. Single-Vector Strike Trajectory (MS, pan following attack vector, single actor)
    3. Tight Impact / Block Recoil Insert (CU, conserved recoil vector, zero tangled double-face grappling)
    4. Accordion Breathing Standoff Reset (MWS, two separated silhouettes regaining balance)
    """
    act = str(beat.get("action_summary") or "").strip()
    if not _MARTIAL_COMBO_RE.search(act):
        single = copy.deepcopy(dict(beat))
        single.setdefault("ai_generability_tier", "GREEN")
        return [single]

    base_id = str(beat.get("beat_id") or "B01")
    cast = [str(c).strip() for c in (beat.get("characters_present") or []) if str(c).strip()]
    attacker = cast[0] if cast else str(beat.get("speaker_id") or "CHAR_FIGHTER_A")
    defender = cast[1] if len(cast) >= 2 else ""
    att_nm = _human_label(attacker, char_names)
    def_nm = _human_label(defender, char_names) if defender else att_nm
    vec_right = "right" in attack_direction.lower().split("->")[-1]
    pan_move = "pan_right" if vec_right else "pan_left"
    att_gaze = "looking screen-right" if vec_right else "looking screen-left"
    def_gaze = "looking screen-left" if vec_right else "looking screen-right"
    vec_phrase = "screen-left toward screen-right" if vec_right else "screen-right toward screen-left"
    dlg = str(beat.get("dialogue") or "").strip()

    s1 = _prepare_micro_beat(beat, beat_id=f"{base_id}_K1", suffix="K1", cast=[attacker], keep_dialogue=False)
    s1.update({
        "framing": "Medium Wide Shot",
        "shot_craft": "combat_coiled_anticipation",
        "camera_move": "static",
        "lock_static_camera": True,
        "action_vector": attack_direction,
        "gaze": att_gaze,
        "lead_face_required": False,
        "genre": "martial_arts_action",
        "ai_generability_tier": "GREEN",
        "decomposed_from": base_id,
        "opening_state": f"{att_nm} holds a low balanced martial stance in clean silhouette against rim light, weight coiled back.",
        "action_summary": f"{att_nm} drops center of gravity and pivots rear hip silently to coil energy toward {vec_phrase}.",
    })

    s2 = _prepare_micro_beat(beat, beat_id=f"{base_id}_K2", suffix="K2", cast=[attacker], keep_dialogue=False)
    s2.update({
        "framing": "Medium Shot",
        "shot_craft": "combat_single_vector_strike",
        "camera_move": pan_move,
        "action_vector": attack_direction,
        "gaze": att_gaze,
        "lead_face_required": False,
        "genre": "martial_arts_action",
        "ai_generability_tier": "GREEN",
        "decomposed_from": base_id,
        "opening_state": f"{att_nm} initiates forward drive in clean profile under crisp backlight.",
        "action_summary": f"{att_nm} drives one decisive strike along a clean unbroken {vec_phrase} vector with crisp fabric snap and dust trail.",
    })

    target_cid = defender or attacker
    s3 = _prepare_micro_beat(beat, beat_id=f"{base_id}_K3", suffix="K3", cast=[target_cid], keep_dialogue=False)
    s3.update({
        "framing": "Close-up",
        "shot_craft": "combat_impact_recoil_insert",
        "camera_move": "static",
        "lock_static_camera": True,
        "action_vector": attack_direction,
        "gaze": def_gaze,
        "lead_face_required": True,
        "genre": "martial_arts_action",
        "ai_generability_tier": "GREEN",
        "decomposed_from": base_id,
        "opening_state": f"{def_nm} braced tight in sharp close profile against directional rim light.",
        "action_summary": f"{def_nm} snaps back defensively with absorbed kinetic recoil along {vec_phrase}, crisp sweat and dust burst in rim light.",
    })

    s4_cast = [attacker, defender] if defender else [attacker]
    s4 = _prepare_micro_beat(
        beat,
        beat_id=f"{base_id}_K4",
        suffix="K4",
        cast=s4_cast,
        keep_dialogue=bool(dlg or beat.get("narration") or beat.get("voiceover_text")),
    )
    s4.update({
        "dialogue": dlg if dlg else "",
        "framing": "Medium Wide Shot" if defender else "Medium Shot",
        "shot_craft": "combat_standoff_breather",
        "camera_move": "static",
        "lock_static_camera": True,
        "action_vector": attack_direction,
        "lead_face_required": bool(dlg),
        "genre": "martial_arts_action",
        "ai_generability_tier": "GREEN",
        "decomposed_from": base_id,
        "opening_state": (
            f"{att_nm} and {def_nm} stand separated in clear dual silhouettes across dusty space."
            if defender
            else f"{att_nm} settles back into grounded martial balance in dusty rim light."
        ),
        "action_summary": (
            f"{att_nm} and {def_nm} hold clean balanced distance breathing hard in backlit mist before the next exchange."
            if defender
            else f"{att_nm} steadies breathing and resets stance on locked horizon."
        ),
    })
    return [s1, s2, s3, s4]


def apply_genre_directing_pass(
    beats: Sequence[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]],
    *,
    char_names: Optional[Mapping[str, str]] = None,
) -> None:
    """Apply in-place, idempotent genre directing refinements when ``world_rules.genre_directing_v1 is True``."""
    if not beats or not enabled(bible):
        return

    combat_vector_flipped = False
    for b in beats:
        profile = get_profile(b, bible)
        if profile is None:
            continue

        b["genre_resolved"] = profile.genre
        b["audio_rhythm_hint"] = b.get("audio_rhythm_hint") or profile.audio_rhythm_hint
        b["genre_prefer_static_dialogue"] = profile.prefer_static_dialogue
        b.setdefault("lighting_directive", profile.lighting_style)
        if not bool(b.get("is_flashback")):
            cur_mood = str(b.get("color_mood") or "").strip().lower()
            if cur_mood in ("", "cinematic_neutral"):
                b["color_mood"] = profile.default_color_mood

        act = str(b.get("action_summary") or "")
        dlg = str(b.get("dialogue") or "")
        blob = f"{act} {dlg} {b.get('subtext') or ''}"
        frm = str(b.get("framing") or "").strip()
        is_turn = bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))
        intensity = _parse_intensity(b)
        cids = [str(c).strip() for c in (b.get("characters_present") or []) if str(c).strip()]

        if profile.genre == "psychological_drama":
            if (
                profile.hoard_tight_cu_for_turns
                and _is_hoardable_character_cu(b)
                and not is_turn
                and intensity < 4.5
            ):
                b["framing"] = "Medium Close-up" if (dlg.strip() or len(cids) == 1) else "Medium Shot"
                b["cu_hoarded_downgrade"] = True
                if str(b.get("shot_craft") or "").strip().lower() == "telephoto_z_stack_single":
                    b["shot_craft"] = "subtext_aversion_study"
                if "close-up" in str(b.get("camera_angle") or "").lower() or "choker" in str(b.get("camera_angle") or "").lower():
                    b.pop("camera_angle", None)

            if _AVERSION_SUBTEXT_RE.search(blob) and not b.get("look_room_grammar"):
                b["look_room_grammar"] = "off_axis_aversion"
                b.setdefault("shot_craft", "subtext_aversion_study")
            elif _POWER_DOMINANCE_RE.search(blob) and len(cids) >= 2 and not b.get("shot_craft"):
                b["shot_craft"] = "asymmetric_vertical_power_ots"

            if is_turn and not dlg.strip():
                b.setdefault("silence_before_snap", True)

        elif profile.genre == "martial_arts_action":
            if not b.get("action_vector"):
                vec = "screen-left -> screen-right" if not combat_vector_flipped else "screen-right -> screen-left"
                b["action_vector"] = vec
                if str(b.get("shot_craft") or "") == "combat_standoff_breather":
                    combat_vector_flipped = not combat_vector_flipped
            if _MARTIAL_COMBO_RE.search(act) and not b.get("decomposed_from"):
                b.setdefault("genre_warning_hint", "MARTIAL_COMBO_NEEDS_DECOMPOSITION")


def compile_prompt_clauses(
    beat: Mapping[str, Any],
    bible: Optional[Mapping[str, Any]],
    *,
    no_face: bool = False,
    empty_scene: bool = False,
    compact: bool = False,
) -> Dict[str, str]:
    """Return structured prompt augmentation clauses for ``ScreenplayCompiler`` under ``genre_directing_v1``.

    Keys: ``camera_clause``, ``performance_clause``, ``negative_guard``.
    Suppresses all face/gaze/eyeline/body wording when ``no_face`` or ``empty_scene`` is active.
    """
    if not enabled(bible):
        return {}
    profile = get_profile(beat, bible)
    if profile is None:
        return {}

    is_empty = bool(empty_scene or beat.get("empty_scene"))
    if no_face or is_empty:
        light = profile.compact_lighting if compact else profile.lighting_style
        return {
            "camera_clause": f"Genre lighting ({profile.genre}): {light}.",
            "performance_clause": "",
            "negative_guard": "",
        }

    if compact:
        cam_parts = [f"Genre ({profile.genre}): {profile.compact_lighting}."]
        if beat.get("look_room_grammar") == "off_axis_aversion":
            cam_parts.append("Restrained off-axis gaze.")
        if beat.get("action_vector") and profile.genre == "martial_arts_action":
            cam_parts.append(f"Vector: {beat['action_vector']}.")
        existing_perf = str(beat.get("performance") or "").lower()
        perf_clause = (
            ""
            if profile.compact_performance.lower() in existing_perf or profile.performance_rule.lower() in existing_perf
            else f"Genre performance: {profile.compact_performance}."
        )
        return {
            "camera_clause": " ".join(cam_parts),
            "performance_clause": perf_clause,
            "negative_guard": f"Prohibited: {profile.compact_negatives}.",
        }

    camera_parts: List[str] = [f"Genre visual grammar ({profile.genre}): {profile.lighting_style}."]
    if beat.get("look_room_grammar") == "off_axis_aversion":
        camera_parts.append("Eyeline choreography: subject avoids direct axis contact, holding restrained off-axis gaze.")
    if beat.get("action_vector") and profile.genre == "martial_arts_action":
        camera_parts.append(f"Conserved momentum vector across cut: {beat['action_vector']}.")
    camera_parts.append(f"Optic & discipline: {profile.lens_grammar}; {profile.camera_restraint}.")

    existing_perf = str(beat.get("performance") or "").lower()
    perf_clause = (
        ""
        if profile.performance_rule.lower() in existing_perf
        else f"Genre behavioral containment: {profile.performance_rule}."
    )
    neg = f"Prohibited artifacts: {profile.negative_guards}."
    return {
        "camera_clause": " ".join(camera_parts),
        "performance_clause": perf_clause,
        "negative_guard": neg,
    }


def audit_genre_craft(
    beats: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Audit sequence craft against genre-specific directing and editorial discipline rules."""
    if not beats or not enabled(bible):
        return []

    findings: List[Dict[str, Any]] = []
    psych_tight_cu = 0
    psych_beats = 0
    prev_combat_vec: Optional[str] = None
    psych_dlg_streak = 0

    for idx, b in enumerate(beats):
        profile = get_profile(b, bible)
        if profile is None:
            continue
        bid = str(b.get("beat_id") or f"#{idx + 1}")
        act = str(b.get("action_summary") or "")
        dlg = str(b.get("dialogue") or "").strip()
        frm = str(b.get("framing") or "")
        is_turn = bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))

        if profile.genre == "psychological_drama":
            psych_beats += 1
            if _is_hoardable_character_cu(b):
                psych_tight_cu += 1
                if not is_turn and _parse_intensity(b) < 4.5:
                    findings.append({
                        "class": "PSYCH_CU_INFLATION",
                        "severity": "WARN",
                        "beat_id": bid,
                        "text": (
                            f"Psychological drama beat {bid} spends a tight Close-up before an earned emotional turn; "
                            "hold Medium/MCU/Dirty-OTS and reserve tight Close-ups for revelation snaps."
                        ),
                    })
            if dlg:
                psych_dlg_streak += 1
                if psych_dlg_streak >= 5:
                    findings.append({
                        "class": "PSYCH_MISSING_SILENCE_BREATH",
                        "severity": "WARN",
                        "beat_id": bid,
                        "text": (
                            f"5+ consecutive spoken psychological drama beats ending at {bid} lack a silent "
                            "listener reaction or eye-line aversion breathing hold."
                        ),
                    })
            else:
                psych_dlg_streak = 0

        elif profile.genre == "martial_arts_action":
            psych_dlg_streak = 0
            if _MARTIAL_COMBO_RE.search(act) and not b.get("decomposed_from"):
                findings.append({
                    "class": "ACTION_COMBO_UNDECOMPOSED",
                    "severity": "WARN",
                    "beat_id": bid,
                    "text": (
                        f"Martial-arts beat {bid} contains entangled multi-limb choreography; split via "
                        "decompose_martial_arts_beat into coiled stance + single-vector strike + recoil insert + standoff."
                    ),
                })
            vec = str(b.get("action_vector") or "").strip()
            craft = str(b.get("shot_craft") or "")
            if vec and craft == "combat_impact_recoil_insert" and prev_combat_vec and vec != prev_combat_vec:
                findings.append({
                    "class": "ACTION_VECTOR_FLIP",
                    "severity": "WARN",
                    "beat_id": bid,
                    "text": (
                        f"Impact recoil {bid} reverses momentum direction ({vec}) against preceding strike ({prev_combat_vec}); "
                        "conserve strike-to-recoil vector across the cut."
                    ),
                })
            if vec and craft in ("combat_single_vector_strike", "combat_coiled_anticipation"):
                prev_combat_vec = vec

    if psych_beats >= 5 and (psych_tight_cu / psych_beats) > 0.35:
        findings.append({
            "class": "PSYCH_OVERUSE_CLOSEUP_RATIO",
            "severity": "WARN",
            "beat_id": str(beats[0].get("beat_id") or "#1"),
            "text": (
                f"Psychological drama tight Close-up share is {psych_tight_cu}/{psych_beats} (>35%); "
                "hoard Close-ups for climax turns to preserve claustrophobic punch."
            ),
        })
    return findings
