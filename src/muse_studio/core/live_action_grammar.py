"""Live-Action Cinema Grammar (`live_action_grammar_v1`).

Distilled empirically from multi-episode live-action thriller/drama telemetry
(5 episodes, 15 continuous sequences, 80 calibrated shots; see
`docs/director/LIVE_ACTION_CINEMA_GRAMMAR.md` and `tools/cinema_reference_analyzer.py`).

Solves four gaps between synthetic YouTube/workshop defaults and theatrical live-action cinema:
1. Silent action / tactical beats misrouted to faceless `pillow_atmospheric_cutaway`.
2. Unmotivated `push_in` zoom spam (~50%+) instead of live-action tripod lock-off discipline
   (~48-52% static lock-off during high-stakes speech/listening; `push_in` <= 8% reserved for turns).
3. Missing vertical power geometry (standing vs seated OTS), short-sided entrapment framing,
   telephoto Z-stacking, and sculpted chiaroscuro / warm-vs-cold spatial contrast directives.
4. Multi-limb / small-prop RED action beats left in one long clip instead of decomposed into
   100% AI-generable single-vector micro-beats + tactile prop inserts + reaction landing holds.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "live_action_grammar_v1"

LIVE_ACTION_CRAFTS: Tuple[str, ...] = (
    "kinetic_pursuit_tracking",
    "action_impact_micro_cut",
    "tactical_perimeter_silhouette",
    "tactical_prop_isolation_insert",
    "reaction_landing_hold",
    "asymmetric_vertical_power_ots",
    "short_sided_entrapment_single",
    "telephoto_z_stack_single",
    "ots_listener_reaction",
    "elevated_spatial_geography",
)

# Empirically measured archetype targets from the 80-shot live-action reference corpus
LIVE_ACTION_ARCHETYPE_PROFILES: Dict[str, Dict[str, Any]] = {
    "action_combat_or_chase": {
        "target_asl_s": 1.65,
        "asl_range_s": (0.8, 2.8),
        "max_closeup_ratio": 0.48,
        "lock_off_target_ratio": 0.38,
        "max_push_in_ratio": 0.08,
        "dirty_ots_target_ratio": 0.24,
        "silent_reaction_target_ratio": 0.16,
        "lighting_default": "dramatic split-contrast with warm tungsten/sodium or headlight rim separation (contrast ~3.5:1)",
    },
    "tactical_suspense_or_stalking": {
        "target_asl_s": 1.85,
        "asl_range_s": (1.2, 3.5),
        "max_closeup_ratio": 0.35,
        "lock_off_target_ratio": 0.46,
        "max_push_in_ratio": 0.06,
        "dirty_ots_target_ratio": 0.33,
        "silent_reaction_target_ratio": 0.19,
        "lighting_default": "low-key tactical shadow with cold cyan steel vs warm practical spotlight contrast (contrast ~3.9:1)",
    },
    "dialogue_power_confrontation": {
        "target_asl_s": 2.75,
        "asl_range_s": (1.8, 6.0),
        "max_closeup_ratio": 0.62,
        "lock_off_target_ratio": 0.52,
        "max_push_in_ratio": 0.05,
        "dirty_ots_target_ratio": 0.52,
        "silent_reaction_target_ratio": 0.22,
        "lighting_default": "sculpted low-key chiaroscuro three-quarter key light with deep shadow falloff (contrast ~4.5:1)",
    },
    "intimate_parting_or_grief": {
        "target_asl_s": 3.80,
        "asl_range_s": (2.2, 6.8),
        "max_closeup_ratio": 0.70,
        "lock_off_target_ratio": 0.60,
        "max_push_in_ratio": 0.12,
        "dirty_ots_target_ratio": 0.45,
        "silent_reaction_target_ratio": 0.35,
        "lighting_default": "soft directional window key with shallow telephoto Z-depth bokeh separation",
    },
    "dialogue_exchange": {
        "target_asl_s": 2.40,
        "asl_range_s": (1.5, 4.5),
        "max_closeup_ratio": 0.30,
        "lock_off_target_ratio": 0.50,
        "max_push_in_ratio": 0.06,
        "dirty_ots_target_ratio": 0.30,
        "silent_reaction_target_ratio": 0.18,
        "lighting_default": "natural motivated mid-key with clean skin-tone separation (contrast ~2.6:1)",
    },
}

# Skin-protected per-scene emotional color script (`scene_grade_v1` look family per live-action archetype)
ARCHETYPE_COLOR_MOODS: Dict[str, str] = {
    "action_combat_or_chase": "cold_thriller",
    "tactical_suspense_or_stalking": "cold_thriller",
    "dialogue_power_confrontation": "chiaroscuro_contrast",
    "intimate_parting_or_grief": "warm",
    "dialogue_exchange": "cinematic_neutral",
}

_ACTION_CHASE_RE = re.compile(
    r"\b(sprint\w*|flee\w*|chase[sd]?|chasing|pursu\w*|run(?:s|ning)?\s+(?:down|across|through|away|past)|"
    r"lunge[sd]?|shove[sd]?|tackle[sd]?|strike[sd]?|punch\w*|kick\w*|fight\w*|grappl\w*|dodge[sd]?|"
    r"slam(?:s|med|ming)?|crash\w*|speed(?:s|ing)?|getaway|checkpoint|swerve[sd]?|leap[sd]?)\b",
    re.I,
)
_TACTICAL_COVERT_RE = re.compile(
    r"\b(tactical|operative\w*|guard\w*|patrol\w*|flashlight\w*|perimeter|covert\w*|stalk\w*|crouch\w*|"
    r"retriev\w*|hidden|conceal\w*|holster\w*|earpiece|surveillance|raid|deploy\w*|van\s+door|headlights?)\b",
    re.I,
)
_RED_MULTI_LIMB_RE = re.compile(
    r"\b(grappl\w*|wrestl\w*|straddl\w*|tackle[sd]?|shove[sd]?\s+\w+\s+(?:onto|into|against|down)|"
    r"punch\w*\s+and\s+|disarm\w*|scuffl\w*|brawl\w*|hand[- ]to[- ]hand|spin\w*\s+and\s+strike\w*)\b",
    re.I,
)
_SMALL_PROP_TACTILE_RE = re.compile(
    r"\b(coins?|phone\s+screen|video\s+call|keycard|usb|chip|pill|syringe|ring|trigger|pin|hidden\s+device|"
    r"loudspeaker|pa\s+speaker|splint|bandage|remote|watch|earpiece|slot)\b",
    re.I,
)
_VERTICAL_POWER_RE = re.compile(
    r"\b(loom\w*\s+over|stand\w*\s+over|tower\w*\s+over|seated\s+while\s+\w+\s+stands?|across\s+the\s+desk|"
    r"interrogat\w*|kneel\w*|bow(?:s|ed|ing)?)\b",
    re.I,
)
_ENTRAPMENT_DECEPTION_RE = re.compile(
    r"\b(cornered|trapped|blackmail\w*|deceiv\w*|lie[sd]?\s+on\s+the\s+phone|hostage|no\s+choice|"
    r"silent\w*\s+absorbs?|clench\w*|swallow\w*\s+hard|watches?\s+warily)\b",
    re.I,
)
_PARTING_GRIEF_RE = re.compile(
    r"\b(farewell|parting|goodbye|grief|mourn\w*|corpse|wistful\w*|bittersweet|tears?|heartbroken|"
    r"another\s+life|better\s+time)\b",
    re.I,
)
_SETTLE_BLOCKING_RE = re.compile(
    r"\b(sits?\s+down|settles?\s+onto|stands?\s+up|rises?\s+from|steps?\s+out|turns?\s+toward)\b",
    re.I,
)


def _human_name(cid: str, char_names: Optional[Mapping[str, str]] = None) -> str:
    raw = str(cid or "").strip()
    if not raw:
        return "the subject"
    if isinstance(char_names, Mapping) and char_names.get(raw):
        return str(char_names[raw]).strip()
    if raw.upper().startswith("CHAR_"):
        cleaned = raw[5:].replace("_", " ").strip().title()
        return cleaned or "the subject"
    return raw


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """True strictly when `bible['world_rules']['live_action_grammar_v1'] is True`."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def classify_beat_live_archetype(beat: Mapping[str, Any]) -> str:
    """Classify a beat into one of the 5 empirical live-action cinema archetypes."""
    explicit = str(beat.get("live_archetype") or "").strip()
    if explicit in LIVE_ACTION_ARCHETYPE_PROFILES:
        return explicit

    act = str(beat.get("action_summary") or "")
    dlg = str(beat.get("dialogue") or "")
    vo = str(beat.get("voiceover_text") or "")
    blob = f"{act} {dlg} {vo}"

    try:
        raw_int = beat.get("dramatic_intensity")
        intensity = float(raw_int) if isinstance(raw_int, (int, float)) and not isinstance(raw_int, bool) else 2.0
        if 0.0 < intensity <= 1.0:
            intensity *= 5.0
    except (TypeError, ValueError):
        intensity = 2.0

    if _ACTION_CHASE_RE.search(act):
        return "action_combat_or_chase"
    if _TACTICAL_COVERT_RE.search(blob) and not dlg.strip():
        return "tactical_suspense_or_stalking"
    if _PARTING_GRIEF_RE.search(blob):
        return "intimate_parting_or_grief"
    if dlg.strip() and (intensity >= 3.5 or _VERTICAL_POWER_RE.search(blob) or _ENTRAPMENT_DECEPTION_RE.search(blob)):
        return "dialogue_power_confrontation"
    if _TACTICAL_COVERT_RE.search(blob):
        return "tactical_suspense_or_stalking"
    if intensity >= 4.0:
        return "dialogue_power_confrontation"
    return "dialogue_exchange"


def decompose_red_action_to_generable_shots(
    beat: Mapping[str, Any],
    *,
    char_names: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Decompose a complex multi-limb / small-prop live-action beat into atomic AI-generable micro-shots.

    Mirrors real live-action editing in *The K2*:
    - Multi-limb grapple/takedown (`ep01_s2 f12..16`) -> [1.5s approach vector] + [1.0s tight impact] + [1.8s reaction landing].
    - Chase/getaway + small prop (`ep01_s1 f13..16`, `ep15_s2 f07..16`) -> [2.0s single-vector move] + [1.5s clean static prop insert].
    """
    act = str(beat.get("action_summary") or "").strip()
    base_id = str(beat.get("beat_id") or "B01")
    cast = [str(c).strip() for c in (beat.get("characters_present") or []) if str(c).strip()]
    lead = cast[0] if cast else str(beat.get("speaker_id") or "CHAR_LEAD")
    second = cast[1] if len(cast) >= 2 else ""
    lead_nm = _human_name(lead, char_names)

    has_multi_limb = bool(_RED_MULTI_LIMB_RE.search(act))
    prop_match = _SMALL_PROP_TACTILE_RE.search(act)

    if not has_multi_limb and not (prop_match and _ACTION_CHASE_RE.search(act)):
        single = copy.deepcopy(dict(beat))
        single.setdefault("ai_generability_tier", "GREEN")
        return [single]

    orig_sid = str(beat.get("shot_id") or "").strip()

    def _clean_micro(src_b: Mapping[str, Any], suf: str, cast_ids: List[str], keep_dlg: bool = False) -> Dict[str, Any]:
        d = copy.deepcopy(dict(src_b))
        d["beat_id"] = f"{base_id}_{suf}"
        if orig_sid:
            d["shot_id"] = f"{orig_sid}_{suf}"
        else:
            d.pop("shot_id", None)
        d["characters_present"] = list(cast_ids)
        for k_drop in ("staging", "staging_plan", "generability"):
            d.pop(k_drop, None)
        if isinstance(d.get("blocking"), Mapping):
            d["blocking"] = {"in_frame": list(cast_ids)}
        if not keep_dlg:
            d["dialogue"] = ""
            for k_drop in ("narration", "voiceover_text", "voiceover_utt_ids", "offscreen_narrator", "pre_action", "pre_action_s"):
                d.pop(k_drop, None)
        return d

    micro_shots: List[Dict[str, Any]] = []
    if has_multi_limb:
        # Beat A: Single-vector commitment / lunge (no tangled limbs; 4s veo_lite request trimmed to 1.5s)
        s1 = _clean_micro(beat, "A", [lead], keep_dlg=False)
        s1["framing"] = "Medium Close-up"
        s1["shot_craft"] = "kinetic_pursuit_tracking"
        s1["camera_move"] = "pan_right"
        s1["duration_s"] = 4
        s1["flow_model_hint"] = "veo_lite"
        s1["target_trim_duration_s"] = 1.5
        s1["needed_duration_s"] = 1.4
        s1["action_summary"] = f"{lead_nm} steps forward decisively along a single clean forward vector with shoulders squared."
        s1["ai_generability_tier"] = "GREEN"
        s1["decomposed_from"] = base_id
        micro_shots.append(s1)

        # Beat B: Tight kinetic impact / whip pass (avoids full-body physics entanglement; 4s request trimmed to 1.0s)
        s2 = _clean_micro(beat, "B", [lead], keep_dlg=False)
        s2["framing"] = "Close-up"
        s2["shot_craft"] = "action_impact_micro_cut"
        s2["camera_move"] = "pan_left"
        s2["duration_s"] = 4
        s2["flow_model_hint"] = "veo_lite"
        s2["target_trim_duration_s"] = 1.0
        s2["needed_duration_s"] = 0.9
        s2["action_summary"] = f"Tight kinetic shoulder-and-forearm momentum surge from {lead_nm} across frame on impact."
        s2["ai_generability_tier"] = "GREEN"
        s2["decomposed_from"] = base_id
        micro_shots.append(s2)

        # Beat C: Clean single reaction landing hold (carries the physical consequence)
        target = second or lead
        target_nm = _human_name(target, char_names)
        has_dlg = bool(str(beat.get("dialogue") or "").strip())
        s3 = _clean_micro(beat, "C", [target], keep_dlg=has_dlg)
        s3["framing"] = "Medium Close-up"
        s3["shot_craft"] = "reaction_landing_hold"
        s3["camera_move"] = "static"
        s3["lock_static_camera"] = True
        s3["duration_s"] = 6 if has_dlg else 4
        s3["flow_model_hint"] = "veo_lite"
        s3["target_trim_duration_s"] = 2.4 if has_dlg else 1.8
        s3["needed_duration_s"] = 2.2 if has_dlg else 1.5
        s3["action_summary"] = f"{target_nm} absorbs the momentum, chest heaving, eyes locking sharply off-frame."
        s3["ai_generability_tier"] = "GREEN"
        s3["decomposed_from"] = base_id
        micro_shots.append(s3)
        return micro_shots

    # Action + small tactile prop -> separate body stride from clean faceless macro prop insert (0-cr still insert eligible)
    prop_name = prop_match.group(1) if prop_match else "object"
    s1 = _clean_micro(beat, "A", [lead], keep_dlg=False)
    s1["framing"] = "Medium Shot"
    s1["shot_craft"] = "kinetic_pursuit_tracking"
    s1["camera_move"] = "pan_right"
    s1["duration_s"] = 4
    s1["flow_model_hint"] = "veo_lite"
    s1["target_trim_duration_s"] = 2.2
    s1["needed_duration_s"] = 2.2
    s1["action_summary"] = f"{lead_nm} moves purposefully into position and reaches down toward the {prop_name} off-frame."
    s1["ai_generability_tier"] = "GREEN"
    s1["decomposed_from"] = base_id

    s2 = _clean_micro(beat, "B", [], keep_dlg=bool(str(beat.get("dialogue") or "").strip()))
    s2["framing"] = "Static Prop Insert"
    s2["shot_craft"] = "tactical_prop_isolation_insert"
    s2["camera_move"] = "static"
    s2["lock_static_camera"] = True
    s2["lead_face_required"] = False
    s2["still_prop_insert_v1"] = True
    s2["duration_s"] = 4
    s2["flow_model_hint"] = "veo_lite"
    s2["target_trim_duration_s"] = 1.6
    s2["needed_duration_s"] = 1.6
    s2["action_summary"] = f"100mm macro static close-up of the {prop_name} resting clearly on the surface under directional light."
    s2["ai_generability_tier"] = "GREEN"
    s2["decomposed_from"] = base_id
    return [s1, s2]


def assign_live_action_camera_move(
    beat_or_shot: Mapping[str, Any],
    *,
    idx: int = 0,
    push_in_used_ratio: float = 0.0,
) -> str:
    """Assign live-action camera rig motion obeying tripod lock-off discipline and push-in scarcity (`<= 8%`)."""
    if bool(beat_or_shot.get("lock_static_camera")):
        return "static"

    arch = classify_beat_live_archetype(beat_or_shot)
    profile = LIVE_ACTION_ARCHETYPE_PROFILES.get(arch, LIVE_ACTION_ARCHETYPE_PROFILES["dialogue_exchange"])
    max_push = float(profile["max_push_in_ratio"])

    act = str(beat_or_shot.get("action_summary") or "")
    dlg = str(beat_or_shot.get("dialogue") or "")
    craft = str(beat_or_shot.get("shot_craft") or "").strip().lower()
    is_turn = bool(beat_or_shot.get("is_scene_turn") or beat_or_shot.get("is_climax_closeup"))

    try:
        raw_int = beat_or_shot.get("dramatic_intensity")
        intensity = float(raw_int) if isinstance(raw_int, (int, float)) and not isinstance(raw_int, bool) else 2.0
        if 0.0 < intensity <= 1.0:
            intensity *= 5.0
    except (TypeError, ValueError):
        intensity = 2.0

    # 1) Earned scene turn / grief realization gets rare slow dolly push_in ONLY while under push_in scarcity cap
    if is_turn and push_in_used_ratio < max_push:
        return "push_in"

    # 2) Tactile prop inserts, elevated spatial geography & silent listener reaction holds stay rock-steady on sticks (0.00%/s)
    if craft in (
        "macro_prop_insert",
        "overhead_90_tabletop",
        "tactical_prop_isolation_insert",
        "reaction_landing_hold",
        "short_sided_entrapment_single",
        "offscreen_speaker_reaction",
        "ots_listener_reaction",
        "elevated_spatial_geography",
    ):
        return "static"

    # 2b) Genre directing preference: lock tripod on non-turn spoken dialogue when prefer_static_dialogue is active
    if dlg.strip() and not is_turn and beat_or_shot.get("genre_prefer_static_dialogue") is True:
        return "static"

    # 3) High-stakes power speech (`intensity >= 4` with dialogue): real cinema locks the tripod so micro-expressions read!
    if arch in ("dialogue_power_confrontation", "intimate_parting_or_grief") and dlg.strip() and intensity >= 4.0:
        return "static" if (idx % 3 != 2) else ("pan_right" if idx % 2 == 0 else "pan_left")

    # 4) Blocking settle (actor sitting/rising/stepping out) -> gentle vertical/lateral settle
    if _SETTLE_BLOCKING_RE.search(act):
        return "tilt_down" if "sit" in act.lower() or "settle" in act.lower() else "tilt_up"

    # 5) Kinetic chase / tactical pursuit -> lateral tracking pan or vertical reveal, never constant zoom
    if arch in ("action_combat_or_chase", "tactical_suspense_or_stalking"):
        kinetic_cycle = ("pan_right", "pan_left", "static", "tilt_up", "tilt_down")
        return kinetic_cycle[idx % len(kinetic_cycle)]

    # 6) Balanced dialogue exchange (~50% static sticks, ~50% subtle lateral parallax)
    dlg_cycle = ("static", "pan_right", "static", "pan_left")
    return dlg_cycle[idx % len(dlg_cycle)]


def apply_live_action_cinematography_pass(
    beats: List[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
    *,
    char_names: Optional[Mapping[str, str]] = None,
) -> None:
    """Upgrade planned beats in-place with live-action blocking, camera rig discipline, and lighting contrast."""
    if not enabled(bible) or not beats:
        return

    from muse_studio.core import genre_directing as _gd

    if _gd.enabled(bible):
        _gd.apply_genre_directing_pass(beats, bible, char_names=char_names)

    bible_loc_blob: Dict[str, str] = {}
    if isinstance(bible, Mapping):
        for loc_b in bible.get("locations") or []:
            if isinstance(loc_b, Mapping) and loc_b.get("id"):
                lid = str(loc_b["id"]).strip()
                bible_loc_blob[lid] = " ".join(
                    str(loc_b.get(k) or "")
                    for k in ("id", "name", "environment_type", "setting_type", "description", "look_verbatim", "visual_dna")
                )

    _EXT_RE = re.compile(
        r"\b(?:ext\.?|exterior|outside|outdoor|highway|milepost|road\w*|street|forest|woods|ditch|"
        r"snowbank|field|farmyard|yard|dock|pier|parking|bridge|river\w*|trail|sidewalk|alley|"
        r"porch|veranda|stoop|driveway|courtyard|patio|loading[\s_-]*bay|lot)\b",
        re.I,
    )
    _INT_RE = re.compile(
        r"\b(?:int\.?|interior|indoor|kitchen|dining|diner|cafe|restaurant|bar|tavern|classroom|office|"
        r"bedroom|hallway|courtroom|cabin|workshop|garage|warehouse|lobby|vestibule|floor|room|studio|shop|store)\b",
        re.I,
    )
    _DEPARTURE_RE = re.compile(
        r"\b(?:exit\w*|leav\w*|walk\w*\s+(?:out|away|toward\s+the\s+door)|step\w*\s+out|head\w*\s+(?:out|away)|"
        r"turn\w*\s+to\s+leave|driv\w*\s+(?:off|away)|pull\w*\s+away|depart\w*)\b",
        re.I,
    )

    n_total = len(beats)
    push_in_count = 0
    prev_scene_key: Optional[str] = None
    on_lip_streak = 0
    relief_counter = 0

    for idx, b in enumerate(beats):
        arch = classify_beat_live_archetype(b)
        profile = LIVE_ACTION_ARCHETYPE_PROFILES[arch]
        b["live_archetype"] = arch
        b["target_asl_s"] = profile["target_asl_s"]
        b.setdefault("lighting_directive", profile["lighting_default"])
        if not bool(b.get("is_flashback")):
            cur_mood = str(b.get("color_mood") or "").strip().lower()
            if cur_mood in ("", "cinematic_neutral"):
                from muse_studio.core import genre_directing as _gd_mood

                gd_prof = _gd_mood.get_profile(b, bible) if _gd_mood.enabled(bible) else None
                b["color_mood"] = (
                    gd_prof.default_color_mood
                    if gd_prof is not None
                    else ARCHETYPE_COLOR_MOODS.get(arch, "cinematic_neutral")
                )

        act = str(b.get("action_summary") or "")
        dlg = str(b.get("dialogue") or "")
        blob = f"{act} {dlg}"
        cids = [str(c).strip() for c in (b.get("characters_present") or []) if str(c).strip()]
        craft = str(b.get("shot_craft") or "").strip().lower()
        frm_low = str(b.get("framing") or "").strip().lower()
        sc_key = str(b.get("scene_id") or f"{b.get('chapter_id')}|{b.get('location')}").strip()
        loc_id_cur = str(b.get("location") or b.get("location_id") or "").strip()
        loc_blob_cur = f"{loc_id_cur} {b.get('location_name') or ''} {bible_loc_blob.get(loc_id_cur, '')}"
        is_ext_live = bool(_EXT_RE.search(loc_blob_cur) and not _INT_RE.search(loc_blob_cur))
        nxt_b = beats[idx + 1] if idx + 1 < n_total else None
        nxt_sc_key = (
            str(nxt_b.get("scene_id") or f"{nxt_b.get('chapter_id')}|{nxt_b.get('location')}").strip()
            if nxt_b is not None
            else None
        )
        is_scene_last_beat = nxt_b is not None and nxt_sc_key != sc_key
        is_new_scene = sc_key != prev_scene_key
        if is_new_scene:
            prev_scene_key = sc_key
            on_lip_streak = 0

        # Scene-entry arrival / ongoing-task motivation: prevent characters from standing frozen in a vacuum on cut-in
        if is_new_scene and cids and "insert" not in frm_low and craft not in ("macro_prop_insert", "overhead_90_tabletop", "tactical_prop_isolation_insert"):
            lead_nm_open = _human_name(cids[0], char_names)
            if not str(b.get("scene_entry_motivate") or "").strip():
                if re.search(r"\b(enter\w*|step\w*\s+(?:in|into|through)|walk\w*\s+(?:in|into|up|across)|approach\w*|push\w*\s+open|arriv\w*)\b", act, re.I):
                    b["scene_entry_motivate"] = (
                        f"{lead_nm_open} is already in physical motion approaching along the outdoor path as the scene cuts in"
                        if is_ext_live
                        else f"{lead_nm_open} is already in physical motion crossing the room threshold as the scene cuts in"
                    )
                else:
                    b["scene_entry_motivate"] = (
                        f"{lead_nm_open} is already physically engaged in an ongoing outdoor task in place before speaking"
                        if is_ext_live
                        else f"{lead_nm_open} is already physically engaged in an ongoing room task in place before speaking"
                    )
            if not str(b.get("opening_state") or "").strip():
                b["opening_state"] = b["scene_entry_motivate"]

        # Scene-exit departure / transition motivation: prevent abrupt scene-end cuts when cast relocates or exits
        if is_scene_last_beat and cids and "insert" not in frm_low and not str(b.get("scene_exit_motivate") or "").strip():
            nxt_cids = {str(c).strip() for c in (nxt_b.get("characters_present") or []) if str(c).strip()} if nxt_b else set()
            nxt_loc = str(nxt_b.get("location") or nxt_b.get("location_id") or "").strip() if nxt_b else ""
            shared_relocated = bool(nxt_loc and loc_id_cur and nxt_loc != loc_id_cur and (set(cids) & nxt_cids))
            if _DEPARTURE_RE.search(act) or shared_relocated:
                dep_cid = next((c for c in cids if c in nxt_cids), cids[0])
                dep_nm = _human_name(dep_cid, char_names)
                b["scene_exit_motivate"] = (
                    f"{dep_nm} orienting body and eyeline toward the {'outdoor departure path' if is_ext_live else 'exit threshold'} to bridge the cut to the next location"
                )
                b.setdefault("continuity_link_out", f"departure_bridge_to_{nxt_loc.lower() or 'next_scene'}")

        # Fix 1: Rescue silent action/tactical beats with cast that fell into faceless `pillow_atmospheric_cutaway`
        if craft == "pillow_atmospheric_cutaway" and cids and arch in (
            "action_combat_or_chase",
            "tactical_suspense_or_stalking",
        ):
            lead = cids[0]
            lead_nm = _human_name(lead, char_names)
            blk = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            sc_present = list(blk.get("present") or blk.get("scene_cast") or b.get("scene_cast") or cids)
            if arch == "action_combat_or_chase":
                blk["in_frame"] = [lead]
                blk.setdefault("z_depth", {lead: "mid"})
                b["shot_craft"] = "kinetic_pursuit_tracking"
                b["framing"] = "Medium Shot"
                b["camera_angle"] = (
                    f"35mm dynamic low-slung tracking angle following {lead_nm} along a single clear motion vector "
                    "past foreground architectural depth"
                )
            else:
                co_vis = list(dict.fromkeys([lead, *[c for c in sc_present if c != lead]]))[:2]
                blk["in_frame"] = co_vis
                blk["z_depth"] = {co_vis[0]: "mid", **({co_vis[1]: "bg"} if len(co_vis) >= 2 else {})}
                b["shot_craft"] = "tactical_perimeter_silhouette"
                b["framing"] = "Medium Wide Shot"
                b["camera_angle"] = (
                    f"35mm low-key tactical corridor/perimeter angle framing {lead_nm} against practical rim backlight"
                )
            blk["foreground_element"] = "foreground structural pillar or vehicle edge creating 3D parallax wipe"
            b["blocking"] = blk
            b["lead_face_required"] = True

        # Fix 2: Vertical power geometry (standing dominant vs seated subordinate) -> bind explicit ots_shoulder_cid!
        elif arch == "dialogue_power_confrontation" and len(cids) >= 2 and _VERTICAL_POWER_RE.search(blob):
            spk_v = str(b.get("speaker_id") or cids[0]).strip()
            if spk_v not in cids:
                spk_v = cids[0]
            partners_v = [c for c in cids if c != spk_v]
            addr_v = str(b.get("addressee") or "").strip()
            shd_v = addr_v if (addr_v and addr_v in partners_v) else (partners_v[0] if partners_v else cids[-1])
            shd_nm = _human_name(shd_v, char_names)
            spk_nm = _human_name(spk_v, char_names)
            b["shot_craft"] = "asymmetric_vertical_power_ots"
            b["framing"] = "Over-the-Shoulder"
            b["ots_shoulder_cid"] = shd_v
            blk_vp = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            blk_vp["tier"] = "ots"
            blk_vp["in_frame"] = [spk_v, shd_v]
            blk_vp["ots_shoulder_cid"] = shd_v
            if isinstance(blk_vp.get("present"), list):
                blk_vp["off_frame"] = [c for c in blk_vp["present"] if c not in blk_vp["in_frame"]]
            if "zero stray off-screen hair or shoulder" in str(blk_vp.get("spatial_anchor") or ""):
                blk_vp.pop("spatial_anchor", None)
            z_vp = dict(blk_vp.get("z_depth") or {}) if isinstance(blk_vp.get("z_depth"), Mapping) else {}
            z_vp[spk_v] = "mid"
            z_vp[shd_v] = "fore"
            blk_vp["z_depth"] = z_vp
            b["blocking"] = blk_vp
            b["foreground_element"] = f"soft-focus foreground shoulder of {shd_nm} (seen strictly from behind)"
            b["camera_angle"] = (
                f"50mm asymmetric vertical-power dirty over-the-shoulder setup tilting past {shd_nm}'s foreground shoulder "
                f"toward {spk_nm} to emphasize standing-over-seated height dominance"
            )

        # Fix 3: Short-sided psychological entrapment on cornered/deceived silent beats
        # (skip narrowing to 1-person if the previous 2 beats in the same scene were already 1-person solo shots in a >=2-person room)
        elif _ENTRAPMENT_DECEPTION_RE.search(blob) and len(cids) >= 1 and not dlg.strip():
            blk_ss = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            sc_pres_ss = list(blk_ss.get("present") or blk_ss.get("scene_cast") or b.get("scene_cast") or cids)
            prev2_solo = (
                len(sc_pres_ss) >= 2
                and idx >= 2
                and all(
                    str(beats[idx - k].get("scene_id") or f"{beats[idx - k].get('chapter_id')}|{beats[idx - k].get('location')}").strip() == sc_key
                    and len(((beats[idx - k].get("blocking") or {}).get("in_frame") or beats[idx - k].get("characters_present") or [])) == 1
                    for k in (1, 2)
                )
            )
            if not prev2_solo:
                b["shot_craft"] = "short_sided_entrapment_single"
                b["framing"] = "Medium Close-up"
                b["look_room_grammar"] = "short_sided_tension"
                b["lock_static_camera"] = True
                b.pop("ots_shoulder_cid", None)
                if "foreground shoulder" in str(b.get("foreground_element") or "").lower():
                    b.pop("foreground_element", None)
                sp_map = blk_ss.get("screen_positions") if isinstance(blk_ss.get("screen_positions"), Mapping) else {}
                marks_ss = blk_ss.get("marks") if isinstance(blk_ss.get("marks"), Mapping) else {}
                raw_side_ss = str(
                    sp_map.get(cids[0])
                    or ((marks_ss.get(cids[0]) or {}).get("side") if isinstance(marks_ss.get(cids[0]), Mapping) else "")
                    or "screen-left"
                ).lower()
                blk_ss["in_frame"] = [cids[0]]
                blk_ss.pop("ots_shoulder_cid", None)
                if isinstance(blk_ss.get("present"), list):
                    blk_ss["off_frame"] = [c for c in blk_ss["present"] if c not in blk_ss["in_frame"]]
                b["blocking"] = blk_ss
                # Short-siding faces the actor TOWARD the near frame edge (leaving 60%+ negative shadow space behind)
                b["gaze"] = "looking screen-right" if "right" in raw_side_ss else "looking screen-left"
                b["camera_angle"] = (
                    "85mm locked short-sided close-up placing subject near the looked-at frame edge with 60%+ low-key "
                    "negative shadow space behind"
                )

        # Fix 4: Intimate parting / grief telephoto Z-stacking (`ep15_s1`), unless CU hoarding held the scale back
        elif (
            arch == "intimate_parting_or_grief"
            and len(cids) >= 2
            and idx % 2 == 1
            and not b.get("cu_hoarded_downgrade")
            and not (
                _gd.enabled(bible)
                and (_gd.get_profile(b, bible) is not None)
                and _gd.get_profile(b, bible).hoard_tight_cu_for_turns  # type: ignore[union-attr]
                and not bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))
                and _gd._parse_intensity(b) < 4.5
            )
        ):
            b["shot_craft"] = "telephoto_z_stack_single"
            b["framing"] = "Close-up"
            b["lock_static_camera"] = True
            b.pop("ots_shoulder_cid", None)
            if "foreground shoulder" in str(b.get("foreground_element") or "").lower():
                b.pop("foreground_element", None)
            blk_tz = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            blk_tz["in_frame"] = list(cids[:2])
            blk_tz.pop("ots_shoulder_cid", None)
            if isinstance(blk_tz.get("present"), list):
                blk_tz["off_frame"] = [c for c in blk_tz["present"] if c not in blk_tz["in_frame"]]
            blk_tz["z_depth"] = {cids[0]: "fore", cids[1]: "bg"}
            b["blocking"] = blk_tz
            b["camera_angle"] = (
                "85mm shallow-DOF choker close-up holding sharp focus on foreground eyes while the second figure "
                "stands offset in soft rear bokeh"
            )

        # Fix 4b: Break monotonous >=4 consecutive on-lip talking-head runs in multi-person dialogue scenes with
        # non-lip-sync coverage: alternating Dirty OTS Listener Reaction and Elevated 35mm Spatial Geography!
        cur_lip = str(b.get("lip_visibility") or "on_camera").strip().lower()
        is_turn_b = bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))
        if dlg.strip() and cur_lip == "on_camera" and not b.get("on_camera_listener") and not b.get("ots_shoulder_cid"):
            on_lip_streak += 1
        else:
            on_lip_streak = 0

        if (
            on_lip_streak >= 4
            and len(cids) >= 2
            and not is_turn_b
            and str(b.get("shot_craft") or "").strip().lower() not in (
                "asymmetric_vertical_power_ots",
                "telephoto_z_stack_single",
                "ots_listener_reaction",
                "elevated_spatial_geography",
            )
        ):
            spk_cid = str(b.get("speaker_id") or cids[0]).strip()
            partner_cids = [c for c in cids if c != spk_cid]
            lst_cid = str(b.get("addressee") or (partner_cids[0] if partner_cids else cids[-1])).strip()
            if lst_cid == spk_cid and partner_cids:
                lst_cid = partner_cids[0]
            spk_nm = _human_name(spk_cid, char_names)
            lst_nm = _human_name(lst_cid, char_names)
            blk_rel = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            if relief_counter % 2 == 0 and lst_cid != spk_cid:
                b["shot_craft"] = "ots_listener_reaction"
                b["framing"] = "Over-the-Shoulder"
                b["lip_visibility"] = "offscreen_speaker"
                b["ots_shoulder_cid"] = spk_cid
                b["on_camera_listener"] = lst_cid
                b["primary_character_id"] = lst_cid
                blk_rel["tier"] = "ots"
                blk_rel["in_frame"] = [lst_cid, spk_cid]
                blk_rel["ots_shoulder_cid"] = spk_cid
                if isinstance(blk_rel.get("present"), list):
                    blk_rel["off_frame"] = [c for c in blk_rel["present"] if c not in blk_rel["in_frame"]]
                if "zero stray off-screen hair or shoulder" in str(blk_rel.get("spatial_anchor") or ""):
                    blk_rel.pop("spatial_anchor", None)
                z_rel = dict(blk_rel.get("z_depth") or {}) if isinstance(blk_rel.get("z_depth"), Mapping) else {}
                z_rel[lst_cid] = "mid"
                z_rel[spk_cid] = "fore"
                blk_rel["z_depth"] = z_rel
                b["blocking"] = blk_rel
                b["foreground_element"] = f"soft-focus foreground shoulder of {spk_nm} (seen strictly from behind)"
                b["lock_static_camera"] = True
                b["camera_angle"] = (
                    f"50mm dirty over-the-shoulder past {spk_nm}'s soft blurred foreground shoulder holding sharp focus "
                    f"on {lst_nm}'s silent listening reaction"
                )
            else:
                b["shot_craft"] = "elevated_spatial_geography"
                b["framing"] = "Medium Wide Shot"
                b["lip_visibility"] = "distant_wide"
                blk_rel["tier"] = "wide"
                blk_rel["in_frame"] = list(dict.fromkeys([spk_cid, lst_cid]))
                b["blocking"] = blk_rel
                b["lock_static_camera"] = True
                b["camera_angle"] = (
                    f"35mm elevated high-angle three-quarter spatial geography view looking down across {spk_nm} and "
                    f"{lst_nm} within the {'outdoor terrain' if is_ext_live else 'room architecture'}"
                )
            relief_counter += 1
            on_lip_streak = 0

        # Fix 5: Calibrate subpixel / post_camera_motion with real tripod lock-off discipline & push-in scarcity
        if not bool(b.get("force_native_camera_motion")):
            push_ratio = push_in_count / max(1, n_total)
            mv = assign_live_action_camera_move(b, idx=idx, push_in_used_ratio=push_ratio)
            if mv == "push_in":
                push_in_count += 1
            b["camera_move"] = mv
            b["subpixel_move"] = mv
            b["post_camera_motion"] = mv
            if mv == "static":
                b.pop("allow_post_zoom", None)
            else:
                b["allow_post_zoom"] = True

        prov = list(b.get("camera_angle_provenance") or []) if isinstance(b.get("camera_angle_provenance"), list) else []
        prov.append(
            {
                "pass": FLAG,
                "angle": str(b.get("camera_angle") or ""),
                "reason": f"archetype={arch}; craft={b.get('shot_craft')}; move={b.get('post_camera_motion', b.get('camera_motion'))}",
            }
        )
        b["camera_angle_provenance"] = prov


def audit_live_action_grammar(
    beats: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Measure planned beats against live-action cinema benchmarks (returns advisory WARN rows)."""
    if not beats:
        return []
    if bible is not None and not enabled(bible):
        return []

    findings: List[Dict[str, Any]] = []
    n = len(beats)
    push_ins = [
        str(b.get("beat_id") or f"#{i+1}")
        for i, b in enumerate(beats)
        if str(b.get("camera_move") or b.get("subpixel_move") or "").lower() in ("push_in", "push_in_slow", "dolly_in", "zoom_in")
    ]
    if n >= 5 and (len(push_ins) / n) > 0.14:
        findings.append(
            {
                "class": "LIVE_PUSH_IN_OVERUSE",
                "severity": "WARN",
                "beat_id": push_ins[0],
                "text": (
                    f"push_in used on {len(push_ins)}/{n} shots ({len(push_ins)/n:.0%}); live-action cinema reserves "
                    "push_in for <= 8-12% earned realization turns and holds tripod lock-off on high-stakes speech."
                ),
            }
        )

    # Group contiguous scene runs to audit scene-opening spatial motivation and on-lip dialogue monotony
    scene_groups: List[List[Tuple[int, Mapping[str, Any]]]] = []
    for i, b in enumerate(beats):
        act = str(b.get("action_summary") or "")
        bid = str(b.get("beat_id") or f"#{i+1}")
        if _RED_MULTI_LIMB_RE.search(act) and not b.get("decomposed_from"):
            findings.append(
                {
                    "class": "LIVE_RED_MULTI_LIMB_UNDECOMPOSED",
                    "severity": "WARN",
                    "beat_id": bid,
                    "text": (
                        f"Beat {bid} contains multi-limb grappling/impact action in one clip; decompose into "
                        "[single-vector approach] + [tight micro-impact] + [clean reaction landing hold]."
                    ),
                }
            )
        sk = str(b.get("scene_id") or f"{b.get('chapter_id')}|{b.get('location')}").strip()
        if scene_groups and str(scene_groups[-1][0][1].get("scene_id") or f"{scene_groups[-1][0][1].get('chapter_id')}|{scene_groups[-1][0][1].get('location')}").strip() == sk:
            scene_groups[-1].append((i, b))
        else:
            scene_groups.append([(i, b)])

    for grp in scene_groups:
        if len(grp) >= 4:
            first_two = [x[1] for x in grp[:2]]
            has_wide_or_entry = any(
                "wide" in str(fb.get("framing") or "").lower()
                or "establish" in str(fb.get("framing") or "").lower()
                or "elevated" in str(fb.get("camera_angle") or "").lower()
                or bool(str(fb.get("scene_entry_motivate") or fb.get("opening_state") or "").strip())
                for fb in first_two
            )
            b0 = grp[0][1]
            f0 = str(b0.get("framing") or "").lower()
            if not has_wide_or_entry and ("close-up" in f0 or "closeup" in f0):
                findings.append(
                    {
                        "class": "LIVE_SCENE_UNMOTIVATED_COLD_TALKING_HEAD",
                        "severity": "WARN",
                        "beat_id": str(b0.get("beat_id") or f"#{grp[0][0]+1}"),
                        "text": (
                            "Scene opens cold on a tight close-up talking head without wide/elevated geography or "
                            "threshold/task arrival motivation (`scene_entry_motivate` / `opening_state`)."
                        ),
                    }
                )

        run_bids: List[str] = []
        for idx_g, bg in grp:
            dlg_g = str(bg.get("dialogue") or "").strip()
            cids_g = bg.get("characters_present") or []
            lip_g = str(bg.get("lip_visibility") or "on_camera").strip().lower()
            is_on_lip = (
                bool(dlg_g)
                and isinstance(cids_g, (list, tuple))
                and len(cids_g) >= 2
                and lip_g == "on_camera"
                and not bg.get("on_camera_listener")
                and not bg.get("ots_shoulder_cid")
            )
            if is_on_lip:
                run_bids.append(str(bg.get("beat_id") or f"#{idx_g+1}"))
                if len(run_bids) == 5:
                    findings.append(
                        {
                            "class": "LIVE_ALL_ON_LIP_DIALOGUE_RUN",
                            "severity": "WARN",
                            "beat_id": run_bids[0],
                            "text": (
                                f"5+ consecutive multi-character dialogue shots ({run_bids[0]}..{run_bids[-1]}) show "
                                "on-camera lip-sync without Dirty OTS listener reaction or elevated spatial geography relief."
                            ),
                        }
                    )
            else:
                run_bids.clear()
    from muse_studio.core import genre_directing as _gd

    if _gd.enabled(bible):
        findings.extend(_gd.audit_genre_craft(beats, bible))
    return findings
