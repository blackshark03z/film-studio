"""Unified 2-Bank Scene Floorplan, Character Lifecycle, Zero-Zoom & Prop-at-Rest Directing Engine (`cinema_staging_v2`).

Implements first-principles cinema continuity across multi-person scenes:
1. **Zero Zoom-In (`0%` native or post-production digital zoom)**:
   Locks `camera_motion`, `post_camera_motion`, and `subpixel_move` to `"static"` (`optzoom=0:zoom=0`).
2. **Prop-at-Rest Physics Lock (Zero Self-Moving Objects)**:
   Rewrites dynamic hand-prop manipulation verbs in character/dialogue beats into grounded at-rest poise and caps
   0-actor static prop inserts before late-tail I2V camera drift.
3. **2-Bank Max-Cut Spatial Floorplan (`Bank L` vs `Bank R`)**:
   Partitions scene cast into two opposing spatial banks across the 180-degree line (`sequence_continuity`),
   eliminating combinatorial 2-person pair-shuffling and axial foreground-swap jump cuts.
4. **Formal Presence Lifecycle (`UNENTERED -> ENTERING -> ON_STAGE -> EXITING -> DEPARTED`)**:
   Emits dedicated silent threshold `character_entrance` and `character_exit` shots so actors never teleport into
   or vanish out of a room mid-scene.
5. **Bank-Scoped Plates & Multi-Camera Canonical Setup Reuse**:
   Binds single-bank shots (`OTS`, `same_bank_cluster` 2-ally shots, and tight singles) to `side_left` / `side_right`
   spatial crops whenever opposite-bank occupants are `ON_STAGE`, ensuring full-room `master` plates never expose
   empty furniture behind active dialogue.
"""
from __future__ import annotations

import copy
import hashlib
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import cinema_grammar_v3 as _cg3
from . import production_design as _pd
from . import sequence_continuity as _seq
from . import spatial_continuity as _spatial

FLAG = "cinema_staging_v2"
STATIC_INSERT_WINDOW = 2.85
MAX_KEYFRAME_REUSE_PER_SCENE = 2

PROP_AT_REST_VIDEO_CLAUSE = (
    "All furniture, rolling trays, binders, folders, walkers, and background objects remain completely "
    "stationary at rest throughout the shot; zero unattended object movement."
)

_ZOOM_OR_DRIFT_ANGLE_RE = re.compile(
    r"\b(?:subtle\s+slow\s+|slow,?\s+inexorable\s+|native\s+3d\s+)?(?:dolly\s+push-in|push-in|zoom-in|pull-back|sweeping\s+3d|panoramic\s+reveal\s+gliding)\b",
    re.I,
)

# General grammatical prop-manipulation verb rewrites (zero script-specific nouns)
_PROP_NOUN_CLASS = (
    r"(?:tray|folder|packet|binder|clipboard|walker|envelope|cardholder|wallet|notebook|ledger|pen|file|chart|"
    r"basket|sheet|blotter|tablet|phone|dossier|document|box|case|cup|glass|mug|bag|briefcase)"
)
_PROP_MOTION_REWRITES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(rf",?\s*rolling\s+the\s+(?:[\w-]+\s+){{0,2}}{_PROP_NOUN_CLASS}[^.;]*", re.I),
        " beside the stationary tabletop surface",
    ),
    (
        re.compile(rf"\bleans?\s+over\s+the\s+(?:[\w-]+\s+){{0,2}}{_PROP_NOUN_CLASS}\s+beside\s+(a|an|the)\s+([^.;]+)", re.I),
        r"leans slightly forward on mark beside the stationary surface where \1 \2 rests",
    ),
    (
        re.compile(
            rf"\b([A-Z][a-z]+)\s+closes\s+the\s+([^.;]*?{_PROP_NOUN_CLASS})\s+[^.;]*?\band\s+extends\s+it[^.;]*\.?"
            rf"\s*(?:[A-Z][a-z]+\s+hesitates\s+before\s+taking\s+the\s+\w+[^.;]*\.?)?",
            re.I,
        ),
        r"\1 stands firm beside the stationary \2 resting on the surface while holding unwavering eye contact.",
    ),
    (
        re.compile(
            rf"\b(?:slides|pushes|pulls|hands|passes|extends|flips\s+open|snaps\s+shut|picks\s+up|sets\s+down|"
            rf"nudges|taps|squares|lifts|closes|opens)\s+(?:the|a|an|his|her|their|beside\s+the)\s+"
            rf"(?:[\w-]+\s+){{0,5}}{_PROP_NOUN_CLASS}\b[^.;]*",
            re.I,
        ),
        "maintains grounded occupational poise beside the stationary surface prop",
    ),
    (
        re.compile(r"\bdrapes\s+(?:his|her|their)\s+stethoscope[^.;]*", re.I),
        "stands composed on mark with stethoscope settled securely around the collar",
    ),
)

_NIGHT_CUE_RE = re.compile(
    r"\b(?:night|nighttime|night-shift|midnight|late[- ]night|10:\d\d\s*pm|11:\d\d\s*pm|\d+\s*pm|evening|after\s+hours|amber\s+bedside)\b",
    re.I,
)
_DAY_CUE_RE = re.compile(
    r"\b(?:dawn|day|daylight|daytime|morning|sunlit|sunrise|first\s+light|morning\s+sun|bright\s+sunlight|sunny\s+afternoon|midday|noon)\b",
    re.I,
)
_HAIR_EXTRACT_RE = re.compile(
    r"\b((?:neat\s+|close-cropped\s+|short\s+|shoulder-length\s+|sharp\s+|trim\s+|long\s+|wavy\s+|curly\s+|braided\s+|graying\s+|silver\s+|white\s+|dark\s+|blonde\s+|black\s+|salt-and-pepper\s+){1,4}"
    r"(?:twists(?:\s+gathered\s+into\s+a\s+low\s+(?:scrub\s+)?bun)?|haircut|hair|bob|bun|fade|curls|braids|waves|afro|ponytail))\b",
    re.I,
)
_DEMO_EXTRACT_RE = re.compile(
    r"^(\d{2}-year-old\s+(?:[\w-]+\s+){0,3}?(?:Black|white|Latino|Latina|Asian|Korean|Hispanic|American|male|female|man|woman|physician|nurse)(?:\s+(?:American|man|woman|male|female|physician|nurse)){0,2})",
    re.I,
)

_CAMERA_BREAKING_LOCOMOTION_RE = re.compile(
    r"\b(?:walks?\s+(?:down|quietly|away|out|into|across|back)|doors?\s+swing\s+shut|steps?\s+(?:forward|calmly|cleanly|out|into|across|through)|"
    r"gestures?\s+toward\s+the\s+[\w\s-]*?(?:schedule|board|door|corridor|hallway)|turning\s+toward\s+the\s+elevator|"
    r"heading\s+to\s+[\w\s]+call)\b",
    re.I,
)


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """True when `world_rules.cinema_staging_v2` or `world_rules.sequence_continuity_v1` is JSON `true`."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and (wr.get(FLAG) is True or wr.get(_seq.SEQ_FLAG) is True)


def sanitize_character_shot_prop_physics(text: str) -> str:
    """Rewrite high-risk prop-moving verbs in character/dialogue prose so props remain stationary at rest."""
    out = str(text or "").strip()
    if not out:
        return ""
    for pat, repl in _PROP_MOTION_REWRITES:
        out = pat.sub(repl, out)
    return re.sub(r"\s{2,}", " ", out).strip()


_NAME_TITLE_WORDS = frozenset({
    "dr", "mr", "mrs", "ms", "miss", "nurse", "doctor", "prof", "professor",
    "detective", "officer", "judge", "saint", "st", "uncle", "aunt",
})
_STAGED_ACTOR_VERB_RE_STR = (
    r"(?:is\s+seen|steps|enters|walks|stands|sits|leans|turns|crosses|holds|waits)"
)


def _name_identity_tokens(
    cid: str,
    bible_char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]] = None,
) -> Tuple[List[str], List[str]]:
    """Return `(full_phrases, single_tokens)` identifying character `cid`."""
    c_obj = bible_char_map.get(cid) or {}
    full = str(c_obj.get("name") or (char_names.get(cid) if char_names else "") or "").strip()
    phrases: List[str] = []
    singles: List[str] = []
    if full:
        cleaned_full = re.sub(r"\s+", " ", full).strip()
        words = [w.strip(".,;:'\"()") for w in cleaned_full.split() if w.strip(".,;:'\"()")]
        content_words = [w for w in words if len(w) >= 3 and w.lower() not in _NAME_TITLE_WORDS]
        if len(content_words) >= 2:
            phrases.append(" ".join(content_words))
            if cleaned_full.lower() != " ".join(content_words).lower():
                phrases.append(cleaned_full)
        singles.extend(content_words)
    for al in (c_obj.get("aliases") or []):
        al_s = re.sub(r"\s+", " ", str(al or "").strip())
        if len(al_s) < 3:
            continue
        al_words = [w.strip(".,;:'\"()") for w in al_s.split() if w.strip(".,;:'\"()")]
        al_content = [w for w in al_words if len(w) >= 3 and w.lower() not in _NAME_TITLE_WORDS]
        if len(al_content) >= 2:
            phrases.append(al_s)
        singles.extend(al_content)
    return phrases, singles


def _unambiguous_off_frame_terms(
    off_cid: str,
    in_frame: Sequence[str],
    bible_char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]] = None,
) -> List[str]:
    """Return full names and unambiguous tokens for `off_cid`, excluding any token shared with an `in_frame` character."""
    in_tokens: Set[str] = set()
    for icid in in_frame:
        if not icid:
            continue
        _, i_singles = _name_identity_tokens(str(icid), bible_char_map, char_names)
        in_tokens.update(t.lower() for t in i_singles)
    phrases, singles = _name_identity_tokens(off_cid, bible_char_map, char_names)
    terms: List[str] = list(phrases)
    for tok in singles:
        if tok.lower() not in in_tokens:
            terms.append(tok)
    return sorted({t for t in terms if t}, key=len, reverse=True)


def _find_off_frame_actor_in_opening_state(
    opening_state: str,
    in_frame: Sequence[str],
    candidate_cids: Sequence[str],
    bible_char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]] = None,
) -> Optional[Tuple[str, str]]:
    """Return `(off_cid, char_name)` if `opening_state` physically stages an off-frame actor, else `None`.

    Matches full names or unambiguous single-word aliases; shared surnames (e.g. 'Walter Mercer' in frame vs
    'Gavin Mercer' off-frame) never trigger false positives.
    """
    if not opening_state or not in_frame:
        return None
    in_set = {str(c) for c in in_frame if c}
    for cid_chk in candidate_cids:
        cid_s = str(cid_chk or "").strip()
        if not cid_s or cid_s in in_set:
            continue
        terms = _unambiguous_off_frame_terms(cid_s, in_frame, bible_char_map, char_names)
        for term in terms:
            tail = r"" if " " in term else r"(?:\s+[A-Z][a-z]+)?"
            if re.search(rf"\b{re.escape(term)}\b{tail}\s+{_STAGED_ACTOR_VERB_RE_STR}\b", opening_state, re.I):
                c_meta = bible_char_map.get(cid_s) or {}
                c_nm = str(c_meta.get("name") or (char_names.get(cid_s) if char_names else "") or cid_s).strip()
                return cid_s, c_nm
    return None


def sanitize_video_action_for_in_frame(
    action_text: str,
    *,
    in_frame: Sequence[str],
    all_scene_cast: Sequence[str],
    bible_char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
    primary_cid: str,
    postures: Mapping[str, str],
    allow_threshold_step: bool = False,
) -> str:
    """Ensure video motion prose only references characters physically in `in_frame` and uses stationary marks."""
    raw = str(action_text or "").strip() if allow_threshold_step else sanitize_character_shot_prop_physics(action_text)
    if not raw:
        return ""
    in_set = {str(c) for c in in_frame if c}
    off_cids = [str(c) for c in all_scene_cast if c and str(c) not in in_set]

    off_tokens: List[str] = []
    for ocid in off_cids:
        off_tokens.extend(_unambiguous_off_frame_terms(ocid, in_frame, bible_char_map, char_names))
    off_pat: Optional[re.Pattern[str]] = None
    if off_tokens:
        uniq = sorted({t for t in off_tokens if t}, key=len, reverse=True)
        off_pat = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in uniq) + r")\b", re.I)

    kept_sentences: List[str] = []
    for sent in re.split(r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bSt)(?<=[.!?])\s+", raw):
        s = sent.strip()
        if not s:
            continue
        if off_pat is not None and off_pat.search(s):
            s_trimmed = re.sub(
                r",?\s*\b(?:as|while|past|toward|towards|to|beside|between)\b[^.!?]*",
                lambda m: "" if (off_pat and off_pat.search(m.group(0))) else m.group(0),
                s,
                flags=re.I,
            ).strip()
            if s_trimmed and not s_trimmed.endswith((".", "!", "?")):
                s_trimmed += "."
            if not s_trimmed or len(s_trimmed.split()) < 4 or off_pat.search(s_trimmed):
                continue
            s = s_trimmed
        if not allow_threshold_step and (
            _CAMERA_BREAKING_LOCOMOTION_RE.search(s)
            or re.search(r"\b(?:buttons?|unbuttons?|zips?|unzips?|threshold|doorway|sits?\s+down)\b", s, re.I)
        ):
            continue
        kept_sentences.append(s)

    prim_nm = _human_label(primary_cid or (in_frame[0] if in_frame else ""), char_names)
    is_seated = postures.get(primary_cid) == _spatial.POSTURE_SEATED
    grounded_fallback = (
        f"{prim_nm} sits upright and composed in the armchair on mark, holding steady eye contact with natural subtle facial expression."
        if is_seated
        else f"{prim_nm} stands composed on mark holding steady eye contact and grounded upper-body stillness."
    )
    if not kept_sentences:
        return grounded_fallback
    return re.sub(r"\s{2,}", " ", " ".join(kept_sentences)).strip()


def extract_ots_back_signature(char_info: Optional[Mapping[str, Any]], wardrobe: str = "") -> str:
    """Build an unmistakable back-of-head + hair + outer-garment descriptor for an OTS foreground shoulder."""
    if not isinstance(char_info, Mapping):
        return f"foreground partner seen strictly from behind ({wardrobe or 'matching scene wardrobe'})"
    look = str(char_info.get("look_verbatim") or "").strip()
    demo = ""
    m_demo = _DEMO_EXTRACT_RE.search(look)
    if m_demo:
        demo = m_demo.group(1).strip()
    hair = ""
    m_hair = _HAIR_EXTRACT_RE.search(look)
    if m_hair:
        hair = m_hair.group(1).strip()
    cloth = str(wardrobe or "").strip()
    if not cloth:
        wbc = char_info.get("wardrobe_by_chapter")
        if isinstance(wbc, Mapping) and wbc:
            cloth = str(next(iter(wbc.values())) or "").strip()
    if cloth:
        upper_parts = [
            p.strip()
            for p in cloth.split(",")
            if not re.search(
                r"\b(?:shoes?|boots?|sneakers?|clogs?|loafers?|oxfords?|sandals?|slippers?|heels?|footwear|pumps?|socks?|slacks|trousers|skirt|pants|glasses|lanyard|keycard|badge|pin|reel)\b",
                p,
                re.I,
            )
        ]
        cloth = ", ".join(upper_parts[:2]) if upper_parts else ""
    bits: List[str] = []
    if demo:
        bits.append(demo)
    if hair:
        bits.append(f"back of head showing {hair}")
    if cloth:
        bits.append(
            f"wearing {cloth} (strictly preserve this exact upper-shoulder garment color with zero color bleed from the midground character; upper shoulder & back of head ONLY — strictly no lower body, footwear, hands, or lap objects in frame)"
        )
    if not bits:
        nm = str(char_info.get("name") or char_info.get("id") or "partner").strip()
        return f"{nm} seen strictly from behind, matching scene hair and upper garment"
    return "; ".join(bits)


def infer_location_time_of_day_lock(
    loc: Mapping[str, Any],
    bible: Mapping[str, Any],
    manifest: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return an explicit NIGHT or DAY architectural window/lighting lock for location plates and scene keyframes."""
    loc_id = str(loc.get("id") or "").strip()
    blobs: List[str] = [
        str(loc.get("name") or ""),
        str(loc.get("lighting_mood") or ""),
        str(loc.get("look_verbatim") or ""),
        " ".join(str(x) for x in (loc.get("set_facts") or [])),
    ]
    if isinstance(manifest, Mapping):
        for sh in manifest.get("shots") or []:
            if isinstance(sh, Mapping) and str(sh.get("location") or "").strip() == loc_id:
                blobs.append(str(sh.get("scene_card_overlay") or ""))
                blobs.append(str(sh.get("time_of_day") or ""))
                blobs.append(str(sh.get("action_summary") or "")[:160])
    joined = " ".join(blobs)
    if _NIGHT_CUE_RE.search(joined) and not _DAY_CUE_RE.search(joined):
        return (
            "Nighttime lighting lock: pitch-dark rain-washed night glass at any exterior windows showing dark night "
            "trees/sky outside (strictly NO daylight, NO bright overcast daytime sky outside windows), illuminated "
            "indoors by warm amber practical bedside/desk lamps and soft recessed night-shift fixtures."
        )
    return ""


def resolve_shot_time_of_day(shot: Mapping[str, Any], manifest: Optional[Mapping[str, Any]] = None) -> str:
    """Resolve `CONTINUOUS` / blank `time_of_day` from the closest preceding explicit scene `time_of_day` (`L079`)."""
    tod = str(shot.get("time_of_day") or "").strip().upper()
    if tod and tod not in ("CONTINUOUS", "SAME", "LATER"):
        return tod
    if isinstance(manifest, Mapping):
        sid = str(shot.get("shot_id") or "")
        last_explicit = ""
        for sh in manifest.get("shots") or []:
            if not isinstance(sh, Mapping):
                continue
            t_cur = str(sh.get("time_of_day") or "").strip().upper()
            if t_cur and t_cur not in ("CONTINUOUS", "SAME", "LATER"):
                last_explicit = t_cur
            if sid and str(sh.get("shot_id") or "") == sid:
                break
        if last_explicit:
            return last_explicit
    return tod


def infer_shot_time_of_day_lock(
    shot: Mapping[str, Any],
    loc: Mapping[str, Any],
    story_bible: Optional[Mapping[str, Any]] = None,
    manifest: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return shot-specific NIGHT, DAWN, or DAY lighting lock so multi-chapter locations transition cleanly (`L079`)."""
    tod = resolve_shot_time_of_day(shot, manifest)
    if tod in ("DAWN", "EARLY_MORNING", "SUNRISE"):
        return (
            "Early-dawn lighting lock: pale cool blue-and-soft-gold early-dawn sky visible through any exterior windows "
            "mingling indoors with warm low-glare practical lamps (strictly NO pitch-black midnight glass and NO harsh midday glare)."
        )
    if tod in ("DAY", "DAYTIME", "MORNING", "AFTERNOON", "NOON"):
        return (
            "Daytime morning sunlight lock: bright natural morning daylight streaming cleanly through exterior courtyard "
            "windows onto warm interior surfaces (strictly NO dark nighttime windows and NO dim midnight lighting)."
        )
    if tod in ("NIGHT", "LATE_NIGHT", "MIDNIGHT", "EVENING"):
        return (
            "Nighttime lighting lock: pitch-dark rain-washed night glass at any exterior windows showing dark night "
            "trees/sky outside (strictly NO daylight, NO bright overcast daytime sky outside windows), illuminated "
            "indoors by warm amber practical bedside/desk lamps and soft recessed fixtures."
        )
    return infer_location_time_of_day_lock(loc, story_bible, manifest)


def _human_label(cid: str, char_names: Optional[Mapping[str, str]] = None) -> str:
    raw = str(cid or "").strip()
    if not raw:
        return "subject"
    if isinstance(char_names, Mapping) and char_names.get(raw):
        return str(char_names[raw]).strip()
    if raw.upper().startswith("CHAR_"):
        return raw[5:].replace("_", " ").strip().title()
    return raw


def _clean_static_angle_text(angle: str) -> str:
    txt = str(angle or "").strip()
    if not txt:
        return "locked-off 50mm three-quarter cinema setup on the viewer side of the 180-degree axis"
    txt = _ZOOM_OR_DRIFT_ANGLE_RE.sub("locked-off static three-quarter", txt)
    return re.sub(r"\s{2,}", " ", txt).strip()


def _build_canonical_kf_override(
    *,
    loc_id: str,
    scene_id: str,
    slot_name: str,
    in_frame: Sequence[str],
    postures: Mapping[str, str],
    bible_char_map: Mapping[str, Mapping[str, Any]],
    chapter_id: str,
    plate: str = "master",
    on_stage_cast: Optional[Sequence[str]] = None,
) -> str:
    raw_slug = re.sub(r"[^a-z0-9]+", "_", slot_name.lower()).strip("_")
    slot_slug = raw_slug[:44]
    pw_bits: List[str] = [f"plate:{plate}"]
    if len(raw_slug) > 44:
        pw_bits.append(f"slot:{raw_slug}")
    if on_stage_cast:
        pw_bits.append("stage:" + ",".join(sorted(str(c) for c in on_stage_cast if c)))
    for cid in in_frame:
        p = str(postures.get(cid) or "standing")
        c_obj = bible_char_map.get(cid) or {}
        wbc = c_obj.get("wardrobe_by_chapter") if isinstance(c_obj.get("wardrobe_by_chapter"), Mapping) else {}
        w = str((wbc or {}).get(chapter_id) or "")[:24]
        pw_bits.append(f"{cid}:{p}:{w}")
    pw_hash = hashlib.sha256("|".join(pw_bits).encode("utf-8")).hexdigest()[:8]
    sc_slug = re.sub(r"[^a-z0-9]+", "_", (scene_id or chapter_id or "sc").lower()).strip("_")[:10]
    return f"{loc_id}__cam2_{sc_slug}__{slot_slug}__{pw_hash}"


def _stage_bank_cluster_shot(
    b: Dict[str, Any],
    blk: Dict[str, Any],
    *,
    bank_cids: Sequence[str],
    bank_side: str,
    primary_cid: str,
    postures: Mapping[str, str],
    char_names: Optional[Mapping[str, str]],
    lip_visibility: str,
    on_camera_listener: Optional[str] = None,
    barrier_slots: Optional[Mapping[str, _pd.BarrierSlot]] = None,
    gaze_override: Optional[str] = None,
    intra_bank_partner: Optional[str] = None,
    tier_variant: int = 0,
) -> Tuple[List[str], str]:
    """Configure `b` and `blk` as a `same_bank_cluster` 2-ally (or 1-person bank) shot on `side_<bank_side>`."""
    cids = list(bank_cids[:2])
    opp_side = _spatial.opposite_side(bank_side)
    plate = f"side_{bank_side}"
    blk["plate"] = plate
    blk["bank_side"] = bank_side
    b["ots_shoulder_cid"] = ""
    b.pop("foreground_element", None)
    if on_camera_listener:
        b["on_camera_listener"] = on_camera_listener
    else:
        b.pop("on_camera_listener", None)
    b["lip_visibility"] = lip_visibility
    lead_cid = primary_cid if primary_cid in cids else cids[0]
    b["primary_character_id"] = lead_cid
    b["gaze"] = gaze_override or f"looking screen-{opp_side}"

    if len(cids) >= 2:
        ordered = sorted(cids, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
        base_slot = f"BANK_{bank_side.upper()}_CLUSTER_{'_'.join(ordered)}"
        # L119b: Keep co-bank intra-bank exchanges inside the `BANK_<SIDE>_CLUSTER_<ORDERED>` family
        # while giving the 50mm facing-each-other variant a distinct keyframe identity so KeyframeComposer
        # plans its own composition anchored on the verified parent 35mm bank setup.
        if intra_bank_partner:
            slot = f"{base_slot}_INTRA50_{lead_cid}_TO_{intra_bank_partner}"
        elif tier_variant == 1:
            slot = f"{base_slot}_T50_{lead_cid}"
        elif tier_variant >= 2:
            slot = f"{base_slot}_T50V{tier_variant}_{lead_cid}"
        else:
            slot = base_slot

        use_tight_50 = bool(intra_bank_partner or tier_variant >= 1)
        b["framing"] = "Medium Two-Shot"
        b["shot_craft"] = (
            "ots_listener_reaction"
            if lip_visibility == "offscreen_speaker"
            else ("intra_bank_ally_exchange" if intra_bank_partner else "same_bank_two_shot")
        )
        b["camera_craft_v4"] = "establishing_wide_master"
        b["continuity_role"] = "intra_bank_dialogue" if intra_bank_partner else "same_bank_cluster"
        b["lens_mm"] = 50 if use_tight_50 else 35
        b["lead_face_required"] = False
        blk["tier"] = "two"
        blk["same_bank_cluster"] = True
        blk["in_frame"] = list(cids)
        blk["z_depth"] = {cids[0]: "mid", cids[1]: "mid"}

        desc_parts: List[str] = []
        armchair_claimed = False
        for c in ordered:
            sl_c = (barrier_slots or {}).get(c)
            if sl_c is not None:
                desc_parts.append(f"{_human_label(c, char_names)} ({sl_c.landmark_phrase}; {sl_c.posture_anchor})")
                if "armchair" in f"{sl_c.landmark_phrase} {sl_c.posture_anchor}".lower():
                    armchair_claimed = True
            elif postures.get(c) == _spatial.POSTURE_SEATED:
                if not armchair_claimed:
                    desc_parts.append(f"{_human_label(c, char_names)} seated upright in the armchair")
                    armchair_claimed = True
                else:
                    desc_parts.append(f"{_human_label(c, char_names)} seated upright on the side seat")
            else:
                desc_parts.append(f"{_human_label(c, char_names)} standing beside on mark")
        lead_nm = _human_label(lead_cid, char_names)
        if intra_bank_partner:
            part_nm = _human_label(intra_bank_partner, char_names)
            b["camera_angle"] = (
                f"50mm locked-off chest-up angled two-shot on the screen-{bank_side} zone framing "
                f"{' and '.join(_human_label(c, char_names) for c in ordered)} side-by-side as {lead_nm} turns "
                f"toward co-bank partner {part_nm} standing immediately beside"
            )
            b["opening_state"] = (
                f"On the screen-{bank_side} zone: {'; '.join(desc_parts)}; {lead_nm} turns head toward {part_nm} "
                f"beside them ({b['gaze']}), mouths naturally closed at the start."
            )
        elif use_tight_50:
            b["camera_angle"] = (
                f"50mm locked-off chest-up angled medium-close two-shot on the screen-{bank_side} zone favoring "
                f"{lead_nm} alongside {' and '.join(_human_label(c, char_names) for c in ordered if c != lead_cid)}, "
                f"both {b['gaze']} across the room"
            )
            b["opening_state"] = (
                f"Chest-up 50mm two-shot on the screen-{bank_side} zone: {'; '.join(desc_parts)}, "
                f"both {b['gaze']}, mouths closed."
            )
        else:
            b["camera_angle"] = (
                f"35mm locked-off waist-up medium two-shot on the screen-{bank_side} zone framing "
                f"{' and '.join(_human_label(c, char_names) for c in ordered)} side-by-side on their locked 3D marks, "
                f"both {b['gaze']} across the room toward their interlocutors"
            )
            b["opening_state"] = (
                f"On the screen-{bank_side} half of the room: {'; '.join(desc_parts)}, "
                f"both {b['gaze']}, mouths closed."
            )
        return cids, slot

    sole = cids[0]
    is_seat = postures.get(sole) == _spatial.POSTURE_SEATED
    base_single = f"SINGLE_50MM_{sole}_{bank_side.upper()}"
    slot = base_single if tier_variant == 0 else f"{base_single}_V{tier_variant}"
    b["framing"] = "Medium Shot" if (is_seat and tier_variant == 0) else "Medium Close-up"
    b["shot_craft"] = "reaction_landing_hold" if lip_visibility != "on_camera" else "tight_single_clean_wall_anchor"
    b["camera_craft_v4"] = "tight_single_clean_wall_anchor"
    b["continuity_role"] = "bank_single"
    b["lens_mm"] = 50
    b["lead_face_required"] = True
    blk["tier"] = "medium" if (is_seat and tier_variant == 0) else "tight"
    blk["same_bank_cluster"] = False
    blk["in_frame"] = [sole]
    blk["z_depth"] = {sole: "mid"}
    nm = _human_label(sole, char_names)
    sl_s = (barrier_slots or {}).get(sole)
    p_clause = (
        f"{sl_s.landmark_phrase} with {sl_s.posture_anchor}"
        if sl_s is not None
        else ("seated upright in the padded armchair" if is_seat else "standing poised on mark")
    )
    b["camera_angle"] = (
        f"50mm locked-off {'chest-up ' if tier_variant >= 1 else ''}medium portrait on the screen-{bank_side} zone "
        f"framing {nm} ({p_clause}), {b['gaze']} across the axis"
    )
    b["opening_state"] = f"{nm} is {p_clause}, {b['gaze']}, mouth closed."
    return [sole], slot


def _stage_tight_closeup_shot(
    b: Dict[str, Any],
    blk: Dict[str, Any],
    *,
    target_cid: str,
    bank_side: str,
    postures: Mapping[str, str],
    char_names: Optional[Mapping[str, str]],
    lip_visibility: str,
    on_camera_listener: Optional[str] = None,
    gaze_override: Optional[str] = None,
    tier_variant: int = 0,
) -> Tuple[List[str], str]:
    """Configure `b` and `blk` as an 85mm f/1.8 tight indoor-wall-anchored Close-up (zero outdoor street-light bokeh)."""
    _ = postures
    opp_side = _spatial.opposite_side(bank_side)
    base_cu = f"CLOSEUP_85MM_{target_cid}_{bank_side.upper()}"
    slot = base_cu if tier_variant == 0 else f"{base_cu}_V{tier_variant}"
    nm = _human_label(target_cid, char_names)

    b["framing"] = "Close-up"
    b["lens_mm"] = 85
    b["continuity_role"] = "tight_closeup"
    b["shot_craft"] = "reaction_landing_hold" if lip_visibility != "on_camera" else "tight_single_clean_wall_anchor"
    b["camera_craft_v4"] = "tight_single_clean_wall_anchor"
    b["lead_face_required"] = True
    b["primary_character_id"] = target_cid
    b["ots_shoulder_cid"] = ""
    b.pop("foreground_element", None)
    if on_camera_listener:
        b["on_camera_listener"] = on_camera_listener
    else:
        b.pop("on_camera_listener", None)
    b["lip_visibility"] = lip_visibility
    b["gaze"] = gaze_override or f"looking screen-{opp_side}"
    b["camera_angle"] = (
        f"85mm f/1.8 locked-off tight cinema close-up isolating {nm}'s face and upper collar against a softly blurred "
        f"matte indoor room wall under warm practical interior light, {b['gaze']}"
    )
    b["opening_state"] = (
        f"{nm} framed in a tight 85mm head-and-collar portrait against an out-of-focus matte indoor wall (strictly "
        f"no outdoor street lights or furniture), {b['gaze']}, mouth closed."
    )

    blk["plate"] = "detail"
    blk["bank_side"] = bank_side
    blk["tier"] = "tight"
    blk["same_bank_cluster"] = False
    blk["in_frame"] = [target_cid]
    blk["z_depth"] = {target_cid: "mid"}
    return [target_cid], slot


def _stage_ots_shot(
    b: Dict[str, Any],
    blk: Dict[str, Any],
    *,
    target_cid: str,
    shoulder_cid: str,
    side_by_cid: Mapping[str, str],
    postures: Mapping[str, str],
    char_names: Optional[Mapping[str, str]],
    lip_visibility: str,
    on_camera_listener: Optional[str] = None,
    barrier_slots: Optional[Mapping[str, _pd.BarrierSlot]] = None,
    gaze_override: Optional[str] = None,
    tier_variant: int = 0,
) -> Tuple[List[str], str]:
    """Configure `b` and `blk` as a 50mm Dirty OTS shot bound to `side_<target_bank>`."""
    t_side = side_by_cid.get(target_cid, "left")
    s_side = _spatial.opposite_side(t_side)
    tgt_p = postures.get(target_cid, _spatial.POSTURE_STANDING)
    shd_p = postures.get(shoulder_cid, _spatial.POSTURE_STANDING)
    t_nm = _human_label(target_cid, char_names)
    s_nm = _human_label(shoulder_cid, char_names)

    b["framing"] = "Over-the-Shoulder"
    b["lens_mm"] = 50
    b["primary_character_id"] = target_cid
    b["ots_shoulder_cid"] = shoulder_cid
    b["lip_visibility"] = lip_visibility
    if on_camera_listener:
        b["on_camera_listener"] = on_camera_listener
        b["lead_face_required"] = False
        b["shot_craft"] = "ots_listener_reaction"
    else:
        b.pop("on_camera_listener", None)
        b["shot_craft"] = "dirty_ots_axis_pair"
    b["camera_craft_v4"] = "dirty_ots_axis_pair"
    b["gaze"] = gaze_override or f"looking screen-{s_side}"

    blk["tier"] = "ots"
    blk["same_bank_cluster"] = False
    blk["in_frame"] = [target_cid, shoulder_cid]
    blk["ots_shoulder_cid"] = shoulder_cid
    blk["plate"] = f"side_{t_side}"
    blk["bank_side"] = t_side
    blk["z_depth"] = {target_cid: "mid", shoulder_cid: "fore"}
    blk.pop("spatial_anchor", None)

    b["foreground_element"] = (
        f"soft-focus foreground back shoulder and head of {s_nm} anchored on screen-{s_side} (seen strictly from behind)"
    )
    tight_tag = "tight chest-up " if tier_variant >= 1 else ""
    if tgt_p == _spatial.POSTURE_SEATED and shd_p != _spatial.POSTURE_SEATED:
        b["camera_angle"] = (
            f"50mm locked-off 15-degree high-angle {tight_tag}dirty over-the-shoulder setup looking down past standing {s_nm}'s "
            f"screen-{s_side} shoulder onto {t_nm} seated upright in the padded armchair on screen-{t_side}"
        )
    elif tgt_p != _spatial.POSTURE_SEATED and shd_p == _spatial.POSTURE_SEATED:
        b["camera_angle"] = (
            f"50mm locked-off 12-degree low-angle {tight_tag}dirty over-the-shoulder setup looking up past seated {s_nm}'s "
            f"lower screen-{s_side} shoulder toward standing {t_nm} on screen-{t_side}"
        )
    else:
        b["camera_angle"] = (
            f"50mm locked-off 180-degree axis {tight_tag}dirty over-the-shoulder setup past {s_nm}'s screen-{s_side} shoulder "
            f"toward {t_nm} on screen-{t_side}"
        )
    sl_t = (barrier_slots or {}).get(target_cid)
    t_p_lbl = (
        f"{sl_t.landmark_phrase} with {sl_t.posture_anchor}"
        if sl_t is not None
        else ("seated upright in the armchair" if tgt_p == _spatial.POSTURE_SEATED else "standing poised")
    )
    b["opening_state"] = (
        f"{t_nm} ({t_p_lbl}) in sharp focus on screen-{t_side} facing across the axis ({b['gaze']}) past {s_nm}'s "
        f"soft-focus foreground back shoulder on screen-{s_side}, mouth naturally closed."
    )
    base_ots = f"OTS_{target_cid}_OVER_{shoulder_cid}"
    slot = base_ots if tier_variant == 0 else f"{base_ots}_T{tier_variant}"
    return [target_cid, shoulder_cid], slot


def apply_cinema_staging_v2_pass(
    beats: List[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
    *,
    char_names: Optional[Mapping[str, str]] = None,
) -> None:
    """Upgrade `beats` in-place with 3D Barrier Topology, 3-Phase Causal Locomotion, Set-Dressing & Addressee Continuity."""
    if not enabled(bible) or not beats:
        return

    v3_on = _cg3.enabled(bible)

    if isinstance(bible, dict):
        _pd.enrich_story_bible_production_design(bible)
        _pd.attach_clinical_readable_inserts_to_beats(bible, beats)

    bible_char_map: Dict[str, Mapping[str, Any]] = {}
    bible_loc_map: Dict[str, Mapping[str, Any]] = {}
    props_ledger_all: List[Mapping[str, Any]] = []
    if isinstance(bible, Mapping):
        for c in bible.get("characters") or []:
            if isinstance(c, Mapping) and c.get("id"):
                bible_char_map[str(c["id"])] = c
        for loc_it in bible.get("locations") or []:
            if isinstance(loc_it, Mapping) and loc_it.get("id"):
                bible_loc_map[str(loc_it["id"])] = loc_it
        for p_it in bible.get("props_ledger") or []:
            if isinstance(p_it, Mapping):
                props_ledger_all.append(p_it)

    scene_ranges: List[List[int]] = []
    for i, b in enumerate(beats):
        sk = str(b.get("scene_id") or f"{b.get('chapter_id')}|{b.get('location')}").strip()
        if scene_ranges:
            prev_b = beats[scene_ranges[-1][0]]
            prev_sk = str(prev_b.get("scene_id") or f"{prev_b.get('chapter_id')}|{prev_b.get('location')}").strip()
            if sk == prev_sk:
                scene_ranges[-1].append(i)
                continue
        scene_ranges.append([i])

    expanded_beats: List[Dict[str, Any]] = []
    scene_blocking_out: Dict[str, Dict[str, Any]] = {}
    prev_sc_loc_id = ""
    prev_sc_chapter_id = ""
    prev_sc_sides: Dict[str, str] = {}

    for sc_indices in scene_ranges:
        sc_beats = [beats[i] for i in sc_indices]
        if not sc_beats:
            continue

        sc_key = str(sc_beats[0].get("scene_id") or sc_beats[0].get("beat_id") or "S01").strip()
        loc_id_sc = str(sc_beats[0].get("location") or "LOC_SET").strip()
        loc_obj_sc = bible_loc_map.get(loc_id_sc)
        chapter_id_sc = str(sc_beats[0].get("chapter_id") or "CH01").strip()

        # Track postures across scene beats and partition into 2 opposing spatial banks
        raw_sc_cids: List[str] = []
        for b_scan in sc_beats:
            for src_c in (b_scan.get("characters_present") or [], b_scan.get("scene_cast") or []):
                for c_id in src_c:
                    cs_id = str(c_id or "").strip()
                    if cs_id and cs_id not in raw_sc_cids:
                        raw_sc_cids.append(cs_id)
        disp_names_sc = {
            cid_d: _human_label(cid_d, char_names)
            for cid_d in raw_sc_cids
        }
        postures_per_beat = _spatial.track_scene_postures(sc_beats, raw_sc_cids, disp_names_sc)
        floorplan = _seq.partition_scene_banks(sc_beats, bible, postures_per_beat, scene_key=sc_key)
        # L084: Preserve bank polarity across continuous same-location scenes (e.g. S12 -> S13 in LOC_CONF_ROOM)
        if (
            loc_id_sc == prev_sc_loc_id
            and chapter_id_sc == prev_sc_chapter_id
            and prev_sc_sides
            and _pd.detect_location_archetype(loc_obj_sc) not in (_pd.ARCHETYPE_NURSES_STATION, _pd.ARCHETYPE_PATIENT_ROOM)
        ):
            shared_c = [c for c in floorplan.side_by_cid if c in prev_sc_sides]
            keep_matches = sum(1 for c in shared_c if floorplan.side_by_cid[c] == prev_sc_sides[c])
            flip_matches = sum(1 for c in shared_c if floorplan.side_by_cid[c] != prev_sc_sides[c])
            if flip_matches > keep_matches:
                import dataclasses as _dc

                flipped_sides = {c: ("right" if s == "left" else "left") for c, s in floorplan.side_by_cid.items()}
                floorplan = _dc.replace(
                    floorplan,
                    bank_left=list(floorplan.bank_right),
                    bank_right=list(floorplan.bank_left),
                    side_by_cid=flipped_sides,
                )
        prev_sc_loc_id = loc_id_sc
        prev_sc_chapter_id = chapter_id_sc
        prev_sc_sides = dict(floorplan.side_by_cid)
        all_sc_cast = [*floorplan.bank_left, *floorplan.bank_right]
        screen_sides = dict(floorplan.side_by_cid)
        seated_cids = list(floorplan.seated_cids)

        init_postures: Dict[str, str] = dict(postures_per_beat[0]) if postures_per_beat else {}
        for sc_s in seated_cids:
            init_postures[sc_s] = _spatial.POSTURE_SEATED
        scene_barrier_slots = _pd.build_scene_3d_slots(
            loc_obj_sc,
            floorplan.bank_left,
            floorplan.bank_right,
            init_postures,
            bible_char_map,
            props_ledger_all,
            sc_beats[0],
        )

        # Compute deterministic Entrance and Exit lifecycle schedules
        deferred_arrivals = _seq.detect_deferred_opening_arrivals(sc_beats, all_sc_cast, bible_char_map, char_names)
        arrivals_at_idx: Dict[int, List[str]] = {}
        for cid_arr, arr_idx in deferred_arrivals.items():
            arrivals_at_idx.setdefault(arr_idx, []).append(cid_arr)

        departures_at_idx = _seq.detect_scene_departures(sc_beats, all_sc_cast)

        initial_on_stage = [c for c in all_sc_cast if c not in deferred_arrivals]
        if not initial_on_stage and all_sc_cast:
            first_c = all_sc_cast[0]
            initial_on_stage = [first_c]
            for k_arr, lst_arr in list(arrivals_at_idx.items()):
                if first_c in lst_arr:
                    lst_arr.remove(first_c)

        # Record authoritative initial `scene_blocking` + 3D barrier topology
        init_marks: Dict[str, Dict[str, str]] = {}
        for c_m in all_sc_cast:
            s_m = screen_sides.get(c_m, "left")
            same_s_idx = (floorplan.bank_left if s_m == "left" else floorplan.bank_right).index(c_m)
            sl_m = scene_barrier_slots.get(c_m)
            init_marks[c_m] = {
                "side": s_m,
                "depth": ("front" if same_s_idx == 0 else "mid"),
                "barrier_id": sl_m.barrier_id if sl_m else "room_axis",
                "barrier_relation": sl_m.barrier_relation if sl_m else f"{s_m}_bank_zone",
            }
        scene_blocking_out[sc_key] = {
            "present": list(initial_on_stage),
            "marks": copy.deepcopy(init_marks),
        }

        on_stage: List[str] = list(initial_on_stage)
        departed_cids: Set[str] = set()
        prev_canon_slot = ""
        prev_kf_override = ""
        prev_target_cid = ""
        prev_ots_shd = ""
        on_lip_run = 0
        spoken_on_camera_in_scene: Set[str] = set()
        dlg_turn_idx = 0
        rx_inserted_in_scene = 0
        max_rx_per_scene = 2 if len(sc_beats) >= 8 else 1
        slot_use_counts: Dict[str, int] = {}
        kf_use_counts: Dict[str, int] = {}
        just_crossed_cids: Set[str] = set()

        def _next_tier_for_base(base_slot_key: str, *, min_tier: int = 0) -> int:
            used = slot_use_counts.get(base_slot_key, 0)
            return max(min_tier, used // MAX_KEYFRAME_REUSE_PER_SCENE)

        def _finalize_and_append(
            beat_obj: Dict[str, Any],
            slot_name: str,
            postures_map: Mapping[str, str],
            *,
            allow_step: bool = False,
            base_slot_family: Optional[str] = None,
        ) -> None:
            nonlocal prev_canon_slot, prev_kf_override, prev_target_cid, prev_ots_shd, on_lip_run
            blk_f = dict(beat_obj.get("blocking") or {}) if isinstance(beat_obj.get("blocking"), Mapping) else {}
            in_f = [str(c) for c in (blk_f.get("in_frame") or beat_obj.get("characters_present") or []) if c]
            plate_f = str(blk_f.get("plate") or "master")
            blk_f["present"] = list(on_stage)
            blk_f["scene_cast"] = list(on_stage)
            blk_f["marks"] = {c: copy.deepcopy(init_marks[c]) for c in on_stage if c in init_marks}
            for c_in in in_f:
                if c_in in init_marks and c_in not in blk_f["marks"]:
                    blk_f["marks"][c_in] = copy.deepcopy(init_marks[c_in])
            blk_f["screen_positions"] = {c: f"screen-{screen_sides.get(c, 'left')}" for c in all_sc_cast}
            blk_f["postures"] = dict(postures_map)
            blk_f["barrier_slots"] = {
                c_b: {
                    "side": scene_barrier_slots[c_b].side,
                    "barrier_id": scene_barrier_slots[c_b].barrier_id,
                    "barrier_relation": scene_barrier_slots[c_b].barrier_relation,
                    "landmark_phrase": scene_barrier_slots[c_b].landmark_phrase,
                }
                for c_b in in_f
                if c_b in scene_barrier_slots
            }
            blk_f.pop("spatial_anchor", None)
            if not allow_step:
                for _walk_k in ("enters", "enter_side", "exits", "exit_side"):
                    blk_f.pop(_walk_k, None)
            if beat_obj.get("ots_shoulder_cid"):
                blk_f["ots_shoulder_cid"] = str(beat_obj["ots_shoulder_cid"])
            else:
                blk_f.pop("ots_shoulder_cid", None)

            is_v3_env_f = v3_on and _cg3.is_environment_cutaway(beat_obj)
            is_v3_fw_f = v3_on and (_cg3.is_footwear_detail(beat_obj) or _cg3.is_arrival_tilt(beat_obj))
            is_v3_moving_f = v3_on and _cg3.is_moving_craft(beat_obj)
            rc_v3_f = _cg3.get_resolved_craft(beat_obj) if v3_on else None
            if is_v3_env_f:
                in_f = []
                blk_f["in_frame"] = []
                beat_obj["empty_scene"] = True
                beat_obj["primary_character_id"] = ""
            beat_obj["post_camera_motion"] = "static"
            beat_obj["subpixel_move"] = "static"
            beat_obj.pop("allow_post_zoom", None)
            if is_v3_moving_f and rc_v3_f is not None:
                mv_prompt = str(rc_v3_f.get("motion_prompt") or rc_v3_f.get("motion") or "controlled camera motion")
                beat_obj["camera_motion"] = mv_prompt
                beat_obj["camera_move"] = str(rc_v3_f.get("motion") or "static")
                beat_obj["lock_static_camera"] = False
                beat_obj["force_native_camera_motion"] = True
                beat_obj["allow_camera_motion"] = True
                beat_obj["intentional_camera_motion"] = {
                    "kind": str(rc_v3_f.get("technique") or ""),
                    "native_3d": True,
                    "v3_contract": True,
                }
            else:
                beat_obj["camera_motion"] = "static"
                beat_obj["camera_move"] = "static"
                beat_obj["lock_static_camera"] = True
                beat_obj["force_native_camera_motion"] = False
                beat_obj["allow_camera_motion"] = False
                beat_obj.pop("intentional_camera_motion", None)
                beat_obj["camera_angle"] = _clean_static_angle_text(str(beat_obj.get("camera_angle") or ""))
            beat_obj["scene_cast"] = list(on_stage)
            beat_obj["characters_present"] = list(in_f)

            is_ins_f = "insert" in str(beat_obj.get("framing") or "").lower() or beat_obj.get("cutaway_type") == "prop_insert"
            if is_v3_env_f:
                eff_slot = slot_name
                cand_kf = _build_canonical_kf_override(
                    loc_id=str(beat_obj.get("location") or loc_id_sc),
                    scene_id=sc_key,
                    slot_name=eff_slot,
                    in_frame=[],
                    postures=postures_map,
                    bible_char_map=bible_char_map,
                    chapter_id=str(beat_obj.get("chapter_id") or chapter_id_sc),
                    plate=plate_f,
                    on_stage_cast=None,
                )
                kf_use_counts[cand_kf] = kf_use_counts.get(cand_kf, 0) + 1
                beat_obj["canonical_setup_slot"] = eff_slot
                beat_obj["canonical_kf_override"] = cand_kf
                prev_canon_slot = eff_slot
                prev_kf_override = cand_kf
                prev_ots_shd = ""
            elif not is_ins_f and in_f:
                if str(beat_obj.get("primary_character_id") or "") not in in_f:
                    beat_obj["primary_character_id"] = in_f[0]
                spk_f_chk = str(beat_obj.get("speaker_id") or "").strip()
                has_sp_chk = bool(str(beat_obj.get("dialogue") or "").strip()) and not bool(beat_obj.get("offscreen_narrator"))
                if has_sp_chk and spk_f_chk and spk_f_chk.upper() not in ("NARRATOR", "OFFSCREEN_NARRATOR") and spk_f_chk not in in_f:
                    beat_obj["on_camera_listener"] = str(beat_obj["primary_character_id"])
                    beat_obj["lip_visibility"] = "offscreen_speaker"
                    beat_obj["speaker_in_frame"] = False
                fam_key = base_slot_family or slot_name
                slot_use_counts[fam_key] = slot_use_counts.get(fam_key, 0) + 1

                # Guarantee keyframe fatigue cap (<= 2 uses per scene, 0 back-to-back)
                eff_slot = slot_name
                cand_kf = _build_canonical_kf_override(
                    loc_id=str(beat_obj.get("location") or loc_id_sc),
                    scene_id=sc_key,
                    slot_name=eff_slot,
                    in_frame=in_f,
                    postures=postures_map,
                    bible_char_map=bible_char_map,
                    chapter_id=str(beat_obj.get("chapter_id") or chapter_id_sc),
                    plate=plate_f,
                    on_stage_cast=(on_stage if plate_f == "master" else None),
                )
                v_bump = 1
                while (
                    cand_kf == prev_kf_override or kf_use_counts.get(cand_kf, 0) >= MAX_KEYFRAME_REUSE_PER_SCENE
                ) and v_bump <= 32:
                    eff_slot = f"{slot_name}_P{v_bump}"
                    cand_kf = _build_canonical_kf_override(
                        loc_id=str(beat_obj.get("location") or loc_id_sc),
                        scene_id=sc_key,
                        slot_name=eff_slot,
                        in_frame=in_f,
                        postures=postures_map,
                        bible_char_map=bible_char_map,
                        chapter_id=str(beat_obj.get("chapter_id") or chapter_id_sc),
                        plate=plate_f,
                        on_stage_cast=(on_stage if plate_f == "master" else None),
                    )
                    v_bump += 1
                kf_use_counts[cand_kf] = kf_use_counts.get(cand_kf, 0) + 1

                beat_obj["canonical_setup_slot"] = eff_slot
                beat_obj["canonical_kf_override"] = cand_kf
                beat_slots_now = _pd.build_scene_3d_slots(
                    loc_obj_sc,
                    floorplan.bank_left,
                    floorplan.bank_right,
                    postures_map,
                    bible_char_map,
                    props_ledger_all,
                    beat_obj,
                )
                role_f = str(beat_obj.get("continuity_role") or "")
                if role_f not in ("character_exit", "v3_footwear_detail", "v3_arrival_tilt_feet_to_hand"):
                    beat_obj["anchored_prop_context"] = _pd.compose_anchored_prop_context(
                        in_f,
                        beat_slots_now,
                        loc_obj_sc,
                        plate_f,
                        props_ledger_all,
                        disp_names_sc,
                        ots_shoulder_cid=str(beat_obj.get("ots_shoulder_cid") or ""),
                        continuity_role=role_f,
                        primary_cid=str(beat_obj.get("primary_character_id") or ""),
                    )

                has_sp_dlg = bool(str(beat_obj.get("dialogue") or "").strip()) and not bool(beat_obj.get("offscreen_narrator"))
                has_vo_f = bool(str(beat_obj.get("voiceover_text") or "").strip()) or bool(beat_obj.get("offscreen_narrator"))
                prim_f_cid = str(beat_obj.get("primary_character_id") or in_f[0])
                if is_v3_fw_f:
                    beat_obj.pop("anchored_prop_context", None)
                elif role_f == "scene_establish" and not has_sp_dlg:
                    beat_obj["action_summary"] = (
                        "All visible characters hold grounded, lived-in poise on their established 3D room marks "
                        "under steady practical lighting — every standing character remains upright on both feet "
                        "(strictly zero sitting down onto beds or chairs) while every seated character remains seated."
                    )
                else:
                    san_act = sanitize_video_action_for_in_frame(
                        str(beat_obj.get("action_summary") or ""),
                        in_frame=in_f,
                        all_scene_cast=all_sc_cast,
                        bible_char_map=bible_char_map,
                        char_names=char_names,
                        primary_cid=prim_f_cid,
                        postures=postures_map,
                        allow_threshold_step=allow_step,
                    )
                    san_act = _pd.sanitize_fixture_affordances(
                        san_act,
                        allow_portal_door=(role_f in ("character_entrance", "character_exit")),
                    )
                    is_solo_or_aftermath = (
                        not has_sp_dlg
                        and role_f not in ("character_entrance", "character_cross", "character_exit", "reverse_reaction_cut")
                        and (role_f == "scene_aftermath_wide" or len(in_f) == 1)
                    )
                    if is_solo_or_aftermath:
                        role_task_act = _pd.synthesize_role_aftermath_action(
                            prim_f_cid,
                            bible_char_map.get(prim_f_cid),
                            loc_obj_sc,
                            role_f,
                            in_f,
                            has_vo=has_vo_f,
                        )
                        if role_task_act and (
                            "grounded occupational poise" in san_act.lower()
                            or "stands composed on mark" in san_act.lower()
                            or "closed flush wall storage" in san_act.lower()
                            or not san_act.strip()
                        ):
                            # L118: Respect locked standing posture on aftermath/VO beats so a standing actor
                            # never gets a "Seated poised..." aftermath action that forces mid-shot sitting.
                            if postures_map.get(prim_f_cid) == _spatial.POSTURE_STANDING and re.match(
                                r"^\s*seated\b", role_task_act, re.I
                            ):
                                role_task_act = re.sub(r"^\s*seated\b", "Standing", role_task_act, flags=re.I)
                            san_act = role_task_act
                        if not has_vo_f:
                            # Cap silent solo/aftermath holds to <= 5.0s so video diffusion never invents idle nodding or cabinet openings (`L073`/`L074`)
                            cur_trim_s = float(beat_obj.get("target_trim_duration_s") or beat_obj.get("duration_s") or 5.0)
                            if cur_trim_s > 5.0:
                                beat_obj["target_trim_duration_s"] = 4.8
                                beat_obj["needed_duration_s"] = 4.8
                                beat_obj["estimated_screen_s"] = 4.8
                            if int(beat_obj.get("duration_s") or 6) > 6:
                                beat_obj["duration_s"] = 6
                    beat_obj["action_summary"] = san_act
                if beat_obj.get("opening_state"):
                    os_clean = _pd.sanitize_fixture_affordances(
                        str(beat_obj["opening_state"]),
                        allow_portal_door=(role_f in ("character_entrance", "character_exit")),
                    )
                    # L118: Scrub stale opening_state that places an off-frame character physically in the shot
                    # (e.g. "Miriam steps across the threshold" or "Gavin is seen from behind" when absent from in_f).
                    off_os_hit = _find_off_frame_actor_in_opening_state(
                        os_clean, in_f, all_sc_cast, bible_char_map, char_names
                    )
                    if off_os_hit is not None:
                        vis_desc = ", ".join(
                            f"{char_names.get(c, c)} ({postures_map.get(c, 'standing')})"
                            for c in in_f
                        )
                        os_clean = (
                            f"Visible in frame ONLY: {vis_desc} holding grounded positions on their established "
                            "room marks matching Image 1, mouth closed, zero extra people entering."
                        )
                    beat_obj["opening_state"] = os_clean
                if not allow_step:
                    beat_obj.pop("scene_entry_motivate", None)
                    beat_obj.pop("scene_exit_motivate", None)
                prev_canon_slot = eff_slot
                prev_kf_override = cand_kf
                prev_target_cid = str(beat_obj.get("primary_character_id") or in_f[0])
                prev_ots_shd = str(beat_obj.get("ots_shoulder_cid") or "")

            has_dlg_f = bool(str(beat_obj.get("dialogue") or "").strip()) and not bool(beat_obj.get("offscreen_narrator"))
            if has_dlg_f and str(beat_obj.get("lip_visibility") or "on_camera") == "on_camera":
                on_lip_run += 1
                spk_f = str(beat_obj.get("speaker_id") or "").strip()
                if spk_f:
                    spoken_on_camera_in_scene.add(spk_f)
            else:
                on_lip_run = 0

            beat_obj["blocking"] = blk_f
            expanded_beats.append(beat_obj)

        authored_seen_in_scene: Set[str] = set()
        for loc_i, b in enumerate(sc_beats):
            orig_b_pres_set = {str(x) for x in (b.get("characters_present") or []) if x}
            authored_seen_in_scene.update(orig_b_pres_set & set(on_stage))
            postures = dict(postures_per_beat[loc_i]) if loc_i < len(postures_per_beat) else {}
            for sc_s in seated_cids:
                if postures.get(sc_s) in (None, "", _spatial.POSTURE_LEANING):
                    postures[sc_s] = _spatial.POSTURE_SEATED

            beat_slots = _pd.build_scene_3d_slots(
                loc_obj_sc,
                floorplan.bank_left,
                floorplan.bank_right,
                postures,
                bible_char_map,
                props_ledger_all,
                b,
            )

            dlg = str(b.get("dialogue") or "").strip()
            vo_txt = str(b.get("voiceover_text") or "").strip()
            has_spoken_dlg = bool(dlg) and not bool(b.get("offscreen_narrator"))
            framing_raw = str(b.get("framing") or "Medium Shot").strip()
            craft_raw = str(b.get("shot_craft") or "").strip().lower()
            is_insert = (
                "insert" in framing_raw.lower()
                or craft_raw in ("macro_prop_insert", "overhead_90_tabletop", "tactical_prop_isolation_insert")
                or b.get("cutaway_type") == "prop_insert"
            )

            # Pre-validate raw v3 camera_craft & unsafe reveals BEFORE any early branch (STEP A/B/C) normalizes motion
            pre_v3_rc: Optional[Dict[str, Any]] = None
            pre_v3_errs: List[Dict[str, Any]] = []
            if v3_on and (isinstance(b.get("camera_craft"), Mapping) or _cg3._detect_unsafe_face_blind_reveal(b)):
                pre_v3_rc, pre_v3_errs = _cg3.validate_and_resolve_craft_request(b, loc_obj_sc, beat_slots)
                if pre_v3_errs:
                    b["camera_craft_errors"] = list(pre_v3_errs)

            # STEP A: Scheduled 3-Phase / Dramatic 4-Beat Causal Locomotion (`[arrival_tilt] -> character_entrance -> [occupant_turn_reaction] -> character_cross`)
            req_v3_tech_now = (
                str(b["camera_craft"].get("technique") or "").strip()
                if (v3_on and isinstance(b.get("camera_craft"), Mapping))
                else ""
            )
            is_v3_pre_entry_req = req_v3_tech_now in (
                "environment_static",
                "environment_lateral_slider",
                "arrival_tilt_feet_to_hand",
                "footwear_detail_static",
            )
            if is_v3_pre_entry_req and arrivals_at_idx.get(loc_i) and (loc_i + 1) < len(sc_beats):
                nxt_arr = arrivals_at_idx.setdefault(loc_i + 1, [])
                for _dc in arrivals_at_idx[loc_i]:
                    if _dc not in nxt_arr:
                        nxt_arr.append(_dc)
            entering_now = (
                []
                if is_v3_pre_entry_req
                else [c for c in arrivals_at_idx.get(loc_i, []) if c not in on_stage and c not in departed_cids]
            )
            just_crossed_cids.clear()
            if entering_now:
                lead_ent = entering_now[0]
                e_side = _seq.infer_doorway_side(loc_obj_sc) or screen_sides.get(lead_ent, "left")
                target_ent_side = screen_sides.get(lead_ent, e_side)
                has_door = _seq.has_interior_doorframe(loc_obj_sc)

                # Phase 0: Pre-entry door/approach cue on the immediately preceding beat in this scene
                if expanded_beats and str(expanded_beats[-1].get("scene_id") or sc_key) == sc_key:
                    prev_eb = expanded_beats[-1]
                    prev_act = str(prev_eb.get("action_summary") or "").strip()
                    prev_is_ins = "insert" in str(prev_eb.get("framing") or "").lower()
                    if not prev_is_ins and "door latch" not in prev_act.lower() and "footsteps" not in prev_act.lower():
                        cue_tail = (
                            f" At the end of the moment, the wooden door latch clicks on screen-{e_side} and eyes flick toward the doorway."
                            if has_door
                            else f" At the end of the moment, brisk footsteps approach from screen-{e_side}."
                        )
                        prev_eb["action_summary"] = (prev_act.rstrip(".") + "." + cue_tail).strip()

                pre_on_stage = [c for c in on_stage if c not in entering_now]
                pre_dest_allies = [
                    c for c in (floorplan.bank_left if target_ent_side == "left" else floorplan.bank_right)
                    if c in on_stage and c not in entering_now
                ]
                prev_was_arr_tilt = bool(
                    v3_on and expanded_beats and _cg3.is_arrival_tilt(expanded_beats[-1])
                )
                dramatic_arrival = bool(
                    v3_on
                    and (
                        str(b.get("arrival_profile") or "").strip().lower() == "dramatic_4beat"
                        or prev_was_arr_tilt
                    )
                )

                beat_cids_raw = [str(c) for c in (b.get("characters_present") or []) if c]
                already_arrival_beat = (
                    not has_spoken_dlg
                    and not vo_txt
                    and (craft_raw == "arrival_eyeline_bridge" or set(beat_cids_raw) <= set(entering_now))
                )
                for c_e in entering_now:
                    if c_e not in on_stage:
                        on_stage.append(c_e)
                if already_arrival_beat:
                    blk_arr = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
                    blk_arr["enters"] = list(entering_now)
                    blk_arr["enter_side"] = {c_e: e_side for c_e in entering_now}
                    blk_arr["door_side"] = e_side
                    blk_arr["open_plan_corridor"] = not has_door
                    blk_arr["in_frame"] = list(entering_now[:2])
                    blk_arr["plate"] = "detail"
                    blk_arr["tier"] = "medium"
                    b["blocking"] = blk_arr
                    b["continuity_role"] = "character_entrance"
                    if b.get("opening_state"):
                        b["opening_state"] = re.sub(
                            r"\s+while\s+[^,.;]+?\s+turns\s+attention\s+toward\s+(?:the\s+entrance|them)",
                            "",
                            str(b["opening_state"]),
                            flags=re.IGNORECASE,
                        )
                    if not has_spoken_dlg and not vo_txt:
                        _finalize_and_append(b, f"DOOR_ENTER_{'_'.join(entering_now[:2])}", postures, allow_step=True)
                        if dramatic_arrival and pre_on_stage:
                            rxn_b = _seq.make_occupant_turn_reaction_beat(
                                b, entering_now, pre_on_stage, floorplan, postures, bible_char_map, char_names, loc_obj=loc_obj_sc
                            )
                            _finalize_and_append(
                                rxn_b, f"DOOR_REACT_{lead_ent}_{e_side.upper()}", postures
                            )
                        if e_side != target_ent_side and pre_dest_allies:
                            crs_b = _seq.make_floor_crossing_beat(
                                b, entering_now, pre_dest_allies, floorplan, postures, bible_char_map, char_names, loc_obj=loc_obj_sc
                            )
                            _finalize_and_append(
                                crs_b, f"FLOOR_CROSS_{lead_ent}_TO_{target_ent_side.upper()}", postures, allow_step=True
                            )
                        continue
                else:
                    # Phase 1: Portal / Doorway Entrance (`character_entrance`)
                    ent_beat = _seq.make_threshold_entrance_beat(
                        b, entering_now, floorplan, bible_char_map, char_names, loc_obj=loc_obj_sc
                    )
                    _finalize_and_append(ent_beat, f"DOOR_ENTER_{'_'.join(entering_now[:2])}", postures, allow_step=True)
                    # Phase 1.5 (opt-in dramatic 4-beat arrival): Occupants turn heads toward opening doorway before cross
                    if dramatic_arrival and pre_on_stage:
                        rxn_beat = _seq.make_occupant_turn_reaction_beat(
                            b, entering_now, pre_on_stage, floorplan, postures, bible_char_map, char_names, loc_obj=loc_obj_sc
                        )
                        _finalize_and_append(
                            rxn_beat, f"DOOR_REACT_{lead_ent}_{e_side.upper()}", postures
                        )
                    # Phase 2: Mandatory Room Floor Crossing (`character_cross`) when entering from opposite doorway to join an occupied bank
                    if e_side != target_ent_side and pre_dest_allies:
                        crs_beat = _seq.make_floor_crossing_beat(
                            b, entering_now, pre_dest_allies, floorplan, postures, bible_char_map, char_names, loc_obj=loc_obj_sc
                        )
                        _finalize_and_append(
                            crs_beat, f"FLOOR_CROSS_{lead_ent}_TO_{target_ent_side.upper()}", postures, allow_step=True
                        )
                        just_crossed_cids.update(entering_now)

            # STEP B: Silent departure beat converted in-place to threshold exit shot
            dep_now = [c for c in departures_at_idx.get(loc_i, []) if c in on_stage]
            if dep_now and not is_insert and not has_spoken_dlg and not vo_txt:
                ex_in_place = _seq.make_threshold_exit_beat(
                    b, dep_now, floorplan, bible_char_map, char_names, loc_obj=loc_obj_sc, in_place=True
                )
                _finalize_and_append(ex_in_place, f"DOOR_EXIT_{'_'.join(dep_now[:2])}", postures, allow_step=True)
                for c_d in dep_now:
                    if c_d in on_stage:
                        on_stage.remove(c_d)
                    departed_cids.add(c_d)
                continue

            # STEP C: Static prop insert (preserve full readable_insert window when present)
            blk = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            if is_insert:
                blk["tier"] = "insert"
                blk["in_frame"] = []
                blk["plate"] = "detail"
                b["ots_shoulder_cid"] = ""
                if not has_spoken_dlg and not vo_txt and not b.get("readable_insert"):
                    cur_trim = b.get("target_trim_duration_s")
                    try:
                        tv = float(cur_trim) if cur_trim is not None else STATIC_INSERT_WINDOW
                    except (TypeError, ValueError):
                        tv = STATIC_INSERT_WINDOW
                    capped = min(tv, STATIC_INSERT_WINDOW)
                    b["target_trim_duration_s"] = capped
                    b["needed_duration_s"] = capped
                    b["estimated_screen_s"] = capped
                b["blocking"] = blk
                _finalize_and_append(b, f"INSERT_{b.get('beat_id')}", postures)
                continue

            # STEP C2 (`cinema_camera_craft_v3`, opt-in): Resolve authored v3 specialty camera profiles BEFORE
            # ordinary coverage overwrites them, preserving locked 3D world state, barrier slots, and fail-closed errors.
            if v3_on and (pre_v3_rc is not None or pre_v3_errs):
                rc_v3 = pre_v3_rc
                if rc_v3 is not None:
                    b["resolved_camera_craft"] = rc_v3
                    tech_v3 = str(rc_v3["technique"])
                    max_k_v3 = float(rc_v3["max_keep_s"])
                    cur_trim_v3 = b.get("target_trim_duration_s")
                    try:
                        tv3 = float(cur_trim_v3) if cur_trim_v3 is not None else max_k_v3
                    except (TypeError, ValueError):
                        tv3 = max_k_v3
                    capped_v3 = round(min(tv3, max_k_v3), 3)
                    b["target_trim_duration_s"] = capped_v3
                    b["needed_duration_s"] = capped_v3
                    b["estimated_screen_s"] = capped_v3
                    b["lens_mm"] = int(rc_v3["lens_mm"])
                    b["continuity_role"] = str(rc_v3["continuity_role"])
                    b["camera_angle"] = str(rc_v3["camera_clause"] or b.get("camera_angle") or "")
                    b["ots_shoulder_cid"] = ""
                    b.pop("foreground_element", None)
                    frag_v3 = _cg3.craft_key_fragment(rc_v3)

                    if tech_v3 in ("environment_static", "environment_lateral_slider"):
                        blk["tier"] = "environment"
                        blk["plate"] = "detail"
                        blk["in_frame"] = []
                        blk["same_bank_cluster"] = False
                        b["empty_scene"] = True
                        b["characters_present"] = []
                        b["primary_character_id"] = ""
                        b["lead_face_required"] = False
                        b["framing"] = "Wide Shot" if tech_v3 == "environment_lateral_slider" else ("Medium Shot" if int(rc_v3["lens_mm"]) >= 50 else "Wide Shot")
                        b["shot_craft"] = "environment_lateral_slider" if tech_v3 == "environment_lateral_slider" else "pillow_atmospheric_cutaway"
                        env_safe_clause = str(
                            rc_v3.get("setting_clause")
                            or "Quiet unoccupied architectural frame under steady ambient lighting; zero people, zero silhouettes, zero glass reflections."
                        )
                        raw_env_act = str(b.get("action_summary") or "").strip()
                        has_cast_in_env_act = any(
                            any(len(t) >= 3 and re.search(rf"\b{re.escape(t)}\b", raw_env_act, re.I) for t in str(cm.get("name") or "").split()[:1])
                            for cm in bible_char_map.values()
                        )
                        if not raw_env_act or has_cast_in_env_act:
                            b["action_summary"] = env_safe_clause
                        if not str(b.get("opening_state") or "").strip() or any(
                            any(len(t) >= 3 and re.search(rf"\b{re.escape(t)}\b", str(b.get("opening_state") or ""), re.I) for t in str(cm.get("name") or "").split()[:1])
                            for cm in bible_char_map.values()
                        ):
                            b["opening_state"] = env_safe_clause
                        b["blocking"] = blk
                        _finalize_and_append(b, frag_v3, postures)
                        continue

                    if tech_v3 == "footwear_detail_static":
                        fw_cids = [str(c) for c in (b.get("characters_present") or []) if c]
                        actor_fw = str(b.get("primary_character_id") or (fw_cids[0] if fw_cids else (on_stage[0] if on_stage else ""))).strip()
                        in_fw = [actor_fw] if actor_fw else []
                        blk["tier"] = "footwear_detail"
                        blk["plate"] = "detail"
                        blk["in_frame"] = list(in_fw)
                        blk["same_bank_cluster"] = False
                        b["primary_character_id"] = actor_fw
                        b["characters_present"] = list(in_fw)
                        b["lead_face_required"] = False
                        b["framing"] = "Close-up Detail"
                        b["shot_craft"] = "footwear_detail_static"
                        b["gaze"] = ""
                        b["lip_visibility"] = "none"
                        raw_fw_act = str(b.get("action_summary") or "").strip()
                        if not raw_fw_act or _cg3._FACE_PROSE_FORBIDDEN_RE.search(raw_fw_act):
                            b["action_summary"] = (
                                "Trailing footwear takes one crisp step forward and plants into a complete motionless stop "
                                "on the exact floor tile while the bolted floor camera, walls, and baseboards stay 100% frozen; "
                                "shoes and lower hems only."
                            )
                        if not str(b.get("opening_state") or "").strip():
                            act_lbl = _human_label(actor_fw, char_names) if actor_fw else "subject"
                            b["opening_state"] = (
                                f"Floor-level detail framing ONLY {act_lbl}'s shoes, ankles, and lower trouser/coat hem "
                                "over the established floor surface (upper body and face completely out of frame)."
                            )
                        b["blocking"] = blk
                        _finalize_and_append(b, f"{frag_v3}_{actor_fw or 'ACTOR'}", postures, allow_step=True)
                        continue

                    if tech_v3 == "arrival_tilt_feet_to_hand":
                        at_cids = [str(c) for c in (b.get("characters_present") or []) if c]
                        actor_at = str(b.get("primary_character_id") or (at_cids[0] if at_cids else (on_stage[0] if on_stage else ""))).strip()
                        in_at = [actor_at] if actor_at else []
                        at_dir = str(rc_v3.get("direction") or "left").strip().lower()
                        travel_dir = "left-to-right" if at_dir == "left" else "right-to-left"
                        blk["tier"] = "arrival_tilt"
                        blk["plate"] = "detail"
                        blk["in_frame"] = list(in_at)
                        blk["door_side"] = at_dir
                        blk["same_bank_cluster"] = False
                        b["primary_character_id"] = actor_at
                        b["characters_present"] = list(in_at)
                        b["lead_face_required"] = False
                        b["framing"] = "Close-up Detail"
                        b["shot_craft"] = "arrival_tilt_feet_to_hand"
                        b["gaze"] = ""
                        b["lip_visibility"] = "none"
                        act_lbl_at = _human_label(actor_at, char_names) if actor_at else "subject"
                        raw_at_act = str(b.get("action_summary") or "").strip()
                        if not raw_at_act or _cg3._FACE_ONLY_FORBIDDEN_RE.search(raw_at_act):
                            b["action_summary"] = (
                                f"From a three-quarter rear-side exterior angle moving {travel_dir} toward the wooden room door, "
                                f"{act_lbl_at}'s shoes plant cleanly to a halt at the doorway threshold as the camera executes one smooth "
                                "vertical tilt-up from floor footwear (0.25m) to waist height (1.05m) where a flat palm gently pushes the "
                                "unlatched wooden door panel slightly ajar; camera stops strictly below chest height with zero face or head visible."
                            )
                        if not str(b.get("opening_state") or "").strip():
                            b["opening_state"] = (
                                f"Three-quarter rear-side floor-level exterior framing (0.25m height) showing ONLY {act_lbl_at}'s "
                                f"shoes, ankles, and lower garment hem stopped immediately beside the wooden room door threshold on screen-"
                                f"{'right' if at_dir == 'left' else 'left'} (upper torso and face completely out of frame)."
                            )
                        b["blocking"] = blk
                        _finalize_and_append(b, f"{frag_v3}_{actor_at or 'ACTOR'}", postures, allow_step=True)
                        continue

                    if tech_v3 == "high_diagonal_35_static":
                        hd_cids = list(on_stage[:4]) or [str(c) for c in (b.get("characters_present") or []) if c][:4]
                        blk["tier"] = "wide"
                        blk["plate"] = "elev_diag_35"
                        blk["in_frame"] = list(hd_cids)
                        blk["same_bank_cluster"] = False
                        blk["z_depth"] = {c: ("fore" if idx_hd == 0 else "mid") for idx_hd, c in enumerate(hd_cids)}
                        b["framing"] = "Wide Shot"
                        b["shot_craft"] = "elevated_dialogue_geography"
                        b["lead_face_required"] = False
                        if hd_cids and str(b.get("primary_character_id") or "") not in hd_cids:
                            b["primary_character_id"] = hd_cids[0]
                        if not str(b.get("opening_state") or "").strip():
                            hd_notes = [
                                f"{_human_label(c, char_names)} ({beat_slots[c].landmark_phrase})"
                                if c in beat_slots
                                else f"{_human_label(c, char_names)} ({postures.get(c, 'standing')})"
                                for c in hd_cids
                            ]
                            b["opening_state"] = (
                                "Elevated 35-degree diagonal overview preserving locked 3D room marks: "
                                + "; ".join(hd_notes)
                                + "."
                            )
                        b["blocking"] = blk
                        _finalize_and_append(b, f"{frag_v3}_{'_'.join(hd_cids) or 'ROOM'}", postures)
                        continue

                    if tech_v3 in (
                        "authority_low_static",
                        "dolly_push_in_slow",
                        "rack_focus_static",
                        "frame_within_frame_static",
                        "short_sided_tension_static",
                    ):
                        auth_cid = str(b.get("speaker_id") or b.get("primary_character_id") or (on_stage[0] if on_stage else "")).strip()
                        if auth_cid not in on_stage and on_stage:
                            auth_cid = on_stage[0]
                        auth_side = screen_sides.get(auth_cid, "left")
                        auth_opp = _spatial.opposite_side(auth_side)
                        blk["tier"] = "medium"
                        blk["plate"] = f"side_{auth_side}"
                        blk["bank_side"] = auth_side
                        blk["in_frame"] = [auth_cid] if auth_cid else []
                        blk["same_bank_cluster"] = False
                        blk["z_depth"] = {auth_cid: ("fore" if tech_v3 == "dolly_push_in_slow" else "mid")} if auth_cid else {}
                        b["primary_character_id"] = auth_cid
                        b["framing"] = (
                            "Medium Close-up"
                            if tech_v3 in ("dolly_push_in_slow", "rack_focus_static", "short_sided_tension_static")
                            else "Medium Shot"
                        )
                        _sc_map_v3 = {
                            "dolly_push_in_slow": "dolly_push_in_slow",
                            "rack_focus_static": "rack_focus_static",
                            "authority_low_static": "low_angle_authority",
                            "frame_within_frame_static": "frame_within_frame_static",
                            "short_sided_tension_static": "short_sided_entrapment_single",
                        }
                        b["shot_craft"] = _sc_map_v3[tech_v3]
                        if tech_v3 == "short_sided_tension_static":
                            b["look_room_grammar"] = "short_sided_tension"
                        elif tech_v3 == "frame_within_frame_static" and not b.get("foreground_element"):
                            view_info_fwf = _pd.resolve_craft_camera_view(loc_obj_sc, tech_v3, str(rc_v3.get("view_id") or ""), beat_slots)
                            if view_info_fwf.get("foreground_element"):
                                b["foreground_element"] = str(view_info_fwf["foreground_element"])
                        b["lead_face_required"] = True
                        b["gaze"] = b.get("gaze") or f"looking screen-{auth_opp}"
                        b["lip_visibility"] = "on_camera" if has_spoken_dlg else "none"
                        b["blocking"] = blk
                        _finalize_and_append(b, f"{frag_v3}_{auth_cid}_{auth_side.upper()}", postures)
                        continue

                    if tech_v3 == "depth_layer_two_shot_static":
                        fg_cid = str(b.get("speaker_id") or b.get("primary_character_id") or (on_stage[0] if on_stage else "")).strip()
                        if fg_cid not in on_stage and on_stage:
                            fg_cid = on_stage[0]
                        fg_side = screen_sides.get(fg_cid, "left")
                        fg_opp = _spatial.opposite_side(fg_side)
                        # Pick second figure preserving bank order: prefer same-bank ally else authored partner on stage
                        own_b_dl = [c for c in (floorplan.bank_left if fg_side == "left" else floorplan.bank_right) if c in on_stage and c != fg_cid]
                        req_chars_dl = [str(c) for c in (b.get("characters_present") or []) if str(c) in on_stage and str(c) != fg_cid]
                        bg_cid = (own_b_dl[0] if own_b_dl else (req_chars_dl[0] if req_chars_dl else next((c for c in on_stage if c != fg_cid), "")))
                        dl_in = [c for c in (fg_cid, bg_cid) if c]
                        # Maintain exact Bank-L -> Bank-R left-to-right order in `in_frame`
                        if len(dl_in) == 2 and screen_sides.get(dl_in[0]) == "right" and screen_sides.get(dl_in[1]) == "left":
                            dl_in = [dl_in[1], dl_in[0]]
                        blk["tier"] = "two" if len(dl_in) >= 2 else "medium"
                        blk["plate"] = f"side_{fg_side}"
                        blk["bank_side"] = fg_side
                        blk["in_frame"] = dl_in
                        blk["same_bank_cluster"] = bool(bg_cid and screen_sides.get(bg_cid) == fg_side)
                        blk["z_depth"] = {fg_cid: "fore", **({bg_cid: "back"} if bg_cid else {})}
                        b["primary_character_id"] = fg_cid
                        b["characters_present"] = dl_in
                        b["framing"] = "Medium Two-Shot" if len(dl_in) >= 2 else "Medium Shot"
                        b["shot_craft"] = "depth_layer_two_shot_static"
                        b["lead_face_required"] = True
                        b["gaze"] = b.get("gaze") or f"looking screen-{fg_opp}"
                        b["lip_visibility"] = "on_camera" if has_spoken_dlg else "none"
                        b["blocking"] = blk
                        _finalize_and_append(b, f"{frag_v3}_{'_'.join(dl_in) or 'PAIR'}", postures)
                        continue

            # Sanitize dynamic mid-shot prop handoffs while preserving resting/anchored occupational props
            if b.get("action_summary"):
                b["action_summary"] = sanitize_character_shot_prop_physics(str(b["action_summary"]))
            if b.get("pre_action"):
                b["pre_action"] = sanitize_character_shot_prop_physics(str(b["pre_action"]))
            b["prop_at_rest_in_dialogue"] = True

            live_L = [c for c in floorplan.bank_left if c in on_stage]
            live_R = [c for c in floorplan.bank_right if c in on_stage]

            spk_cid = str(b.get("speaker_id") or b.get("primary_character_id") or (on_stage[0] if on_stage else "")).strip()
            if spk_cid not in on_stage and on_stage:
                spk_cid = on_stage[0]
            spk_side = screen_sides.get(spk_cid, "left")
            opp_bank = live_R if spk_side == "left" else live_L
            own_bank = live_L if spk_side == "left" else live_R

            addr_raw = str(b.get("addressee") or "").strip()
            voc_addr = _pd.infer_vocative_addressee(dlg, spk_cid, on_stage, bible_char_map, char_names) if has_spoken_dlg else None
            explicit_addr = (
                voc_addr
                if (voc_addr and voc_addr in on_stage and voc_addr != spk_cid)
                else (addr_raw if (addr_raw and addr_raw in on_stage and addr_raw != spk_cid) else "")
            )
            if explicit_addr:
                partner_cid = explicit_addr
                b["addressee"] = explicit_addr
            elif opp_bank:
                partner_cid = opp_bank[0]
            else:
                partner_cid = next((c for c in on_stage if c != spk_cid), "")

            is_intra_bank_address = bool(
                has_spoken_dlg and explicit_addr and explicit_addr in own_bank and explicit_addr != spk_cid
            )
            gaze_3d = _pd.compute_3d_eyeline_gaze(
                spk_cid,
                partner_cid,
                beat_slots,
                default_target_side=_spatial.opposite_side(spk_side),
                target_name=_human_label(partner_cid, char_names) if partner_cid else "",
            )

            if has_spoken_dlg:
                dlg_turn_idx += 1
            is_turn = bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))
            is_vo_or_closing = bool(b.get("offscreen_narrator")) or bool(vo_txt) or (loc_i == len(sc_beats) - 1 and not has_spoken_dlg)

            nxt_b_raw = sc_beats[loc_i + 1] if (loc_i + 1) < len(sc_beats) else None
            nxt_spk = str((nxt_b_raw or {}).get("speaker_id") or "").strip()

            slot_chosen = ""
            slot_family_used = ""

            # --- COVERAGE CASE 1: Solo character alone on stage (`len(on_stage) == 1`) ---
            if len(on_stage) == 1:
                sole = on_stage[0]
                s_side = screen_sides.get(sole, "left")
                opp_s = _spatial.opposite_side(s_side)
                sole_mcu_base = f"SINGLE_50MM_{sole}_{s_side.upper()}"
                if prev_canon_slot.startswith(sole_mcu_base) or (loc_i == len(sc_beats) - 1 and prev_canon_slot):
                    slot_chosen = f"SOLO_WIDE_MASTER_{sole}"
                    slot_family_used = slot_chosen
                    sl_1 = beat_slots.get(sole)
                    sole_zone = (
                        f"{sl_1.landmark_phrase}; {sl_1.posture_anchor}"
                        if sl_1 is not None
                        else str(((loc_obj_sc or {}).get("bank_zone_locks") or {}).get(s_side) or f"on the screen-{s_side} mark")
                    )
                    sole_nm = _human_label(sole, char_names)
                    b["framing"] = "Wide Shot"
                    b["shot_craft"] = "establishing_wide_master"
                    b["camera_craft_v4"] = "establishing_wide_master"
                    b["continuity_role"] = "scene_aftermath_wide"
                    b["lens_mm"] = 24
                    b["lead_face_required"] = False
                    b["primary_character_id"] = sole
                    b["ots_shoulder_cid"] = ""
                    b.pop("foreground_element", None)
                    b["gaze"] = f"looking screen-{opp_s}"
                    b["camera_angle"] = (
                        f"24mm locked-off architectural wide view framing {sole_nm} alone ({sole_zone}) "
                        f"while the center and screen-{opp_s} zones stand quiet and unoccupied"
                    )
                    b["opening_state"] = (
                        f"{sole_nm} remains alone ({sole_zone}), looking screen-{opp_s} across the quiet "
                        f"unoccupied space, mouth closed."
                    )
                    blk["tier"] = "wide"
                    blk["same_bank_cluster"] = False
                    blk["in_frame"] = [sole]
                    blk["plate"] = "master"
                    blk["z_depth"] = {sole: "mid"}
                else:
                    slot_family_used = sole_mcu_base
                    _, slot_chosen = _stage_bank_cluster_shot(
                        b, blk,
                        bank_cids=[sole],
                        bank_side=s_side,
                        primary_cid=sole,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="on_camera" if has_spoken_dlg else "none",
                        barrier_slots=beat_slots,
                        tier_variant=_next_tier_for_base(sole_mcu_base),
                    )

            # --- COVERAGE CASE 2: Exactly 2 characters on stage (`len(on_stage) == 2`) ---
            elif len(on_stage) == 2:
                if (loc_i == 0 and not has_spoken_dlg) or is_vo_or_closing:
                    b["framing"] = "Wide Shot"
                    b["shot_craft"] = "establishing_wide_master"
                    b["camera_craft_v4"] = "establishing_wide_master"
                    b["continuity_role"] = "scene_aftermath_wide" if is_vo_or_closing else "scene_establish"
                    b["lens_mm"] = 35
                    b["lead_face_required"] = False
                    b["primary_character_id"] = spk_cid
                    b["ots_shoulder_cid"] = ""
                    b.pop("foreground_element", None)
                    b.pop("on_camera_listener", None)
                    b["lip_visibility"] = "distant_wide" if has_spoken_dlg else "none"
                    blk["tier"] = "wide"
                    blk["plate"] = "master"
                    if len(live_L) == 2 or len(live_R) == 2:
                        same_side = "left" if len(live_L) == 2 else "right"
                        empty_side = _spatial.opposite_side(same_side)
                        ordered_2 = sorted(on_stage, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                        c_a, c_b = ordered_2[0], ordered_2[1]
                        slot_chosen = f"MASTER2_{same_side.upper()}_{c_a}_{c_b}"
                        slot_family_used = slot_chosen
                        blk["same_bank_cluster"] = True
                        blk["bank_side"] = same_side
                        blk["in_frame"] = [c_a, c_b]
                        blk["z_depth"] = {c_a: "mid", c_b: "mid"}
                        sl_a, sl_b = beat_slots.get(c_a), beat_slots.get(c_b)
                        _armchair_used_2 = False
                        if sl_a is not None:
                            p_a_2 = f"{sl_a.landmark_phrase}; {sl_a.posture_anchor}"
                            _armchair_used_2 = "armchair" in p_a_2.lower()
                        elif postures.get(c_a) == _spatial.POSTURE_SEATED:
                            p_a_2 = "seated upright in the armchair"
                            _armchair_used_2 = True
                        else:
                            p_a_2 = "standing on mark"
                        if sl_b is not None:
                            p_b_2 = f"{sl_b.landmark_phrase}; {sl_b.posture_anchor}"
                        elif postures.get(c_b) == _spatial.POSTURE_SEATED:
                            p_b_2 = (
                                "seated upright on the edge of the hospital bed"
                                if (_armchair_used_2 and _pd.detect_location_archetype(loc_obj_sc) == _pd.ARCHETYPE_PATIENT_ROOM)
                                else ("seated upright on the side chair" if _armchair_used_2 else "seated upright in the armchair")
                            )
                        else:
                            p_b_2 = "standing immediately beside on mark"
                        b["gaze"] = f"looking screen-{empty_side}"
                        b["camera_angle"] = (
                            f"35mm locked-off wide room aftermath view framing {_human_label(c_a, char_names)} ({p_a_2}) "
                            f"and {_human_label(c_b, char_names)} ({p_b_2}) together on screen-{same_side} while the "
                            f"screen-{empty_side} side of the room stands visibly empty and unoccupied"
                        )
                        b["opening_state"] = (
                            f"{_human_label(c_a, char_names)} ({p_a_2}) and {_human_label(c_b, char_names)} ({p_b_2}) "
                            f"on screen-{same_side}; the screen-{empty_side} zone of the room is completely empty of people, mouths closed."
                        )
                    else:
                        c_l = live_L[0] if live_L else on_stage[0]
                        c_r = next((c for c in on_stage if c != c_l), on_stage[-1])
                        slot_chosen = f"MASTER2_{c_l}_{c_r}"
                        slot_family_used = slot_chosen
                        blk["same_bank_cluster"] = False
                        blk["in_frame"] = [c_l, c_r]
                        blk["z_depth"] = {c_l: "mid", c_r: "mid"}
                        b["camera_angle"] = (
                            f"35mm locked-off wide two-person room view framing {_human_label(c_l, char_names)} and "
                            f"{_human_label(c_r, char_names)} on their 3D room marks"
                        )
                elif len(live_L) == 2 or len(live_R) == 2:
                    b_side2 = "left" if len(live_L) == 2 else "right"
                    ordered_sb2 = sorted(on_stage, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                    cand_cluster = f"BANK_{b_side2.upper()}_CLUSTER_{'_'.join(ordered_sb2)}"
                    if prev_canon_slot.startswith(cand_cluster) and not is_intra_bank_address:
                        cu_base = f"CLOSEUP_85MM_{spk_cid}_{b_side2.upper()}"
                        slot_family_used = cu_base
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=b_side2,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(cu_base),
                        )
                    else:
                        slot_family_used = cand_cluster
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=on_stage,
                            bank_side=b_side2,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            intra_bank_partner=partner_cid if is_intra_bank_address else None,
                            tier_variant=_next_tier_for_base(cand_cluster),
                        )
                else:
                    # 1 on Bank L vs 1 on Bank R: clean complementary 50mm Dirty OTS reverse pair on bank-scoped side plates
                    rev_base = f"OTS_{partner_cid}_OVER_{spk_cid}"
                    fwd_base = f"OTS_{spk_cid}_OVER_{partner_cid}"
                    use_listener_rev = (
                        has_spoken_dlg
                        and partner_cid
                        and not prev_canon_slot.startswith(rev_base)
                        and (
                            (on_lip_run >= 2 and not is_turn and spk_cid in spoken_on_camera_in_scene)
                            or prev_canon_slot.startswith(fwd_base)
                        )
                    )
                    if use_listener_rev:
                        slot_family_used = rev_base
                        rev_gaze = _pd.compute_3d_eyeline_gaze(
                            partner_cid,
                            spk_cid,
                            beat_slots,
                            default_target_side=spk_side,
                            target_name=_human_label(spk_cid, char_names),
                        )
                        _, slot_chosen = _stage_ots_shot(
                            b, blk,
                            target_cid=partner_cid,
                            shoulder_cid=spk_cid,
                            side_by_cid=screen_sides,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="back_of_speaker",
                            on_camera_listener=partner_cid,
                            barrier_slots=beat_slots,
                            gaze_override=rev_gaze,
                            tier_variant=_next_tier_for_base(rev_base),
                        )
                    else:
                        slot_family_used = fwd_base
                        _, slot_chosen = _stage_ots_shot(
                            b, blk,
                            target_cid=spk_cid,
                            shoulder_cid=partner_cid,
                            side_by_cid=screen_sides,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(fwd_base),
                        )

            # --- COVERAGE CASE 3: Exactly 3 characters on stage (`len(on_stage) == 3`) ---
            elif len(on_stage) == 3:
                ordered_3 = [*live_L, *live_R]
                master3_slot = "MASTER3_" + "_".join(ordered_3)
                if loc_i == 0 or (is_vo_or_closing and prev_canon_slot != master3_slot):
                    slot_chosen = master3_slot
                    slot_family_used = master3_slot
                    b["framing"] = "Wide Shot"
                    b["shot_craft"] = "establishing_wide_master"
                    b["camera_craft_v4"] = "establishing_wide_master"
                    b["continuity_role"] = "scene_establish"
                    b["lens_mm"] = 28
                    b["lead_face_required"] = False
                    b["primary_character_id"] = spk_cid if spk_cid in ordered_3 else ordered_3[0]
                    b["ots_shoulder_cid"] = ""
                    b.pop("foreground_element", None)
                    b.pop("on_camera_listener", None)
                    b["lip_visibility"] = "distant_wide" if has_spoken_dlg else "none"
                    blk["tier"] = "wide"
                    blk["same_bank_cluster"] = False
                    blk["in_frame"] = list(ordered_3)
                    blk["plate"] = "master"
                    # Keep co-bank allies in consistent near/mid plane; never split co-bank allies across a solid barrier!
                    blk["z_depth"] = {
                        c: ("fore" if screen_sides.get(c) == "left" else "mid")
                        for c in ordered_3
                    }
                    slot_notes: List[str] = []
                    _armchair_used_3 = False
                    for c in ordered_3:
                        sl_3 = beat_slots.get(c)
                        if sl_3 is not None:
                            n3 = f"{_human_label(c, char_names)} ({sl_3.landmark_phrase}; {sl_3.posture_anchor})"
                            slot_notes.append(n3)
                            if "armchair" in n3.lower():
                                _armchair_used_3 = True
                        elif postures.get(c) == _spatial.POSTURE_SEATED:
                            if not _armchair_used_3:
                                slot_notes.append(f"{_human_label(c, char_names)} seated upright in the armchair")
                                _armchair_used_3 = True
                            elif _pd.detect_location_archetype(loc_obj_sc) == _pd.ARCHETYPE_PATIENT_ROOM:
                                slot_notes.append(f"{_human_label(c, char_names)} seated upright on the edge of the hospital bed")
                            else:
                                slot_notes.append(f"{_human_label(c, char_names)} seated upright on a chair")
                        else:
                            slot_notes.append(f"{_human_label(c, char_names)} standing on mark")
                    b["camera_angle"] = (
                        f"28mm locked-off deep-focus three-person wide master establishing "
                        f"{', '.join(_human_label(c, char_names) for c in ordered_3)} on their locked 3D room marks"
                    )
                    b["opening_state"] = (
                        "Ensemble positioned on locked 3D room marks: "
                        + "; ".join(slot_notes)
                        + ", mouths naturally closed."
                    )
                elif len(own_bank) == 2:
                    ordered_own = sorted(own_bank, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                    cand_bank_slot = f"BANK_{spk_side.upper()}_CLUSTER_{'_'.join(ordered_own)}"
                    if is_intra_bank_address:
                        slot_family_used = cand_bank_slot
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=own_bank,
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            intra_bank_partner=partner_cid,
                            tier_variant=1,
                        )
                    elif prev_canon_slot.startswith(cand_bank_slot):
                        cu_base = f"CLOSEUP_85MM_{spk_cid}_{spk_side.upper()}"
                        slot_family_used = cu_base
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=spk_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(cu_base),
                        )
                    else:
                        slot_family_used = cand_bank_slot
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=own_bank,
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(
                                cand_bank_slot, min_tier=1 if (spk_cid in just_crossed_cids) else 0
                            ),
                        )
                else:
                    # Speaker is the 1-person bank (`Walter` seated on Bank R, or `Claire` standing on Bank R)
                    if postures.get(spk_cid) == _spatial.POSTURE_SEATED:
                        s_base = f"SINGLE_50MM_{spk_cid}_{spk_side.upper()}"
                        slot_family_used = s_base
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=[spk_cid],
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(s_base),
                        )
                    else:
                        # Addressee-True OTS: frame over the ACTUAL addressed person on `opp_bank`!
                        pinned_shd = (
                            partner_cid
                            if (partner_cid and partner_cid in opp_bank)
                            else (opp_bank[0] if opp_bank else partner_cid)
                        )
                        cand_ots = f"OTS_{spk_cid}_OVER_{pinned_shd}"
                        would_fg_swap = bool(
                            prev_target_cid == spk_cid and prev_ots_shd and prev_ots_shd != pinned_shd
                        )
                        if (prev_canon_slot.startswith(cand_ots) or would_fg_swap) and opp_bank:
                            opp_ord3 = sorted(opp_bank[:2], key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                            opp_s3 = _spatial.opposite_side(spk_side)
                            opp_base3 = f"BANK_{opp_s3.upper()}_CLUSTER_{'_'.join(opp_ord3)}"
                            slot_family_used = opp_base3
                            lst3 = pinned_shd if pinned_shd in opp_bank else opp_bank[0]
                            _, slot_chosen = _stage_bank_cluster_shot(
                                b, blk,
                                bank_cids=opp_bank,
                                bank_side=opp_s3,
                                primary_cid=lst3,
                                postures=postures,
                                char_names=char_names,
                                lip_visibility="offscreen_speaker" if has_spoken_dlg else "none",
                                on_camera_listener=lst3 if has_spoken_dlg else None,
                                barrier_slots=beat_slots,
                                tier_variant=_next_tier_for_base(opp_base3),
                            )
                        else:
                            slot_family_used = cand_ots
                            _, slot_chosen = _stage_ots_shot(
                                b, blk,
                                target_cid=spk_cid,
                                shoulder_cid=pinned_shd,
                                side_by_cid=screen_sides,
                                postures=postures,
                                char_names=char_names,
                                lip_visibility="on_camera" if has_spoken_dlg else "none",
                                barrier_slots=beat_slots,
                                gaze_override=gaze_3d,
                                tier_variant=_next_tier_for_base(cand_ots),
                            )

            # --- COVERAGE CASE 4: 4+ characters on stage (`len(on_stage) >= 4`) ---
            else:
                ordered_own = sorted(own_bank[:2], key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                cand_own_slot = (
                    f"BANK_{spk_side.upper()}_CLUSTER_{'_'.join(ordered_own)}"
                    if len(ordered_own) >= 2
                    else f"SINGLE_50MM_{spk_cid}_{spk_side.upper()}"
                )
                opp_side = _spatial.opposite_side(spk_side)
                lst_lead = partner_cid if partner_cid in opp_bank else (opp_bank[0] if opp_bank else "")
                ordered_opp = sorted(opp_bank[:2], key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                cand_opp_cluster = (
                    f"BANK_{opp_side.upper()}_CLUSTER_{'_'.join(ordered_opp)}"
                    if len(ordered_opp) >= 2
                    else (f"SINGLE_50MM_{lst_lead}_{opp_side.upper()}" if lst_lead else "")
                )

                parting_cu_slot = (
                    f"CLOSEUP_85MM_{spk_cid}_{spk_side.upper()}"
                    if len(own_bank) >= 2
                    else f"SINGLE_50MM_{spk_cid}_{spk_side.upper()}"
                )
                if is_intra_bank_address and len(own_bank) >= 2:
                    # Speaker explicitly addresses their co-bank ally beside them (e.g. Gavin -> Claire, Walter -> Miriam):
                    # NEVER cut away to the unaddressed opposite bank, and keep setup anchored to `cand_own_slot` (`L119b`).
                    slot_family_used = cand_own_slot
                    _, slot_chosen = _stage_bank_cluster_shot(
                        b, blk,
                        bank_cids=own_bank[:2],
                        bank_side=spk_side,
                        primary_cid=spk_cid,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="on_camera" if has_spoken_dlg else "none",
                        barrier_slots=beat_slots,
                        gaze_override=gaze_3d,
                        intra_bank_partner=partner_cid,
                        tier_variant=1,
                    )
                elif dep_now and len(dep_now) >= 2 and spk_cid in dep_now and not prev_canon_slot.startswith(parting_cu_slot):
                    slot_family_used = parting_cu_slot
                    if len(own_bank) >= 2:
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=spk_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(parting_cu_slot),
                        )
                    else:
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=[spk_cid],
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(parting_cu_slot),
                        )
                elif prev_canon_slot.startswith(cand_own_slot):
                    if has_spoken_dlg and not is_turn and opp_bank and lst_lead:
                        slot_family_used = cand_opp_cluster
                        opp_gaze = _pd.compute_3d_eyeline_gaze(
                            lst_lead,
                            spk_cid,
                            beat_slots,
                            default_target_side=spk_side,
                            target_name=_human_label(spk_cid, char_names),
                        )
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=opp_bank[:2],
                            bank_side=opp_side,
                            primary_cid=lst_lead,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="offscreen_speaker",
                            on_camera_listener=lst_lead,
                            barrier_slots=beat_slots,
                            gaze_override=opp_gaze,
                            tier_variant=_next_tier_for_base(cand_opp_cluster),
                        )
                    elif len(own_bank) >= 2:
                        cu_base4 = f"CLOSEUP_85MM_{spk_cid}_{spk_side.upper()}"
                        slot_family_used = cu_base4
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=spk_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(cu_base4),
                        )
                    else:
                        slot_family_used = cand_own_slot
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=[spk_cid],
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                            barrier_slots=beat_slots,
                            gaze_override=gaze_3d,
                            tier_variant=_next_tier_for_base(cand_own_slot, min_tier=1),
                        )
                elif (
                    has_spoken_dlg
                    and on_lip_run >= 2
                    and not is_turn
                    and spk_cid in spoken_on_camera_in_scene
                    and len(opp_bank) == 1
                    and lst_lead
                ):
                    if prev_canon_slot.startswith(cand_opp_cluster) and len(opp_bank) >= 2:
                        cu_lst4 = f"CLOSEUP_85MM_{lst_lead}_{opp_side.upper()}"
                        slot_family_used = cu_lst4
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=lst_lead,
                            bank_side=opp_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="offscreen_speaker",
                            on_camera_listener=lst_lead,
                            tier_variant=_next_tier_for_base(cu_lst4),
                        )
                    else:
                        rx_cids = [lst_lead] if prev_canon_slot.startswith(cand_opp_cluster) else opp_bank[:2]
                        slot_family_used = cand_opp_cluster
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=rx_cids,
                            bank_side=opp_side,
                            primary_cid=lst_lead,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="offscreen_speaker",
                            on_camera_listener=lst_lead,
                            barrier_slots=beat_slots,
                            tier_variant=_next_tier_for_base(cand_opp_cluster),
                        )
                else:
                    slot_family_used = cand_own_slot
                    _, slot_chosen = _stage_bank_cluster_shot(
                        b, blk,
                        bank_cids=own_bank[:2],
                        bank_side=spk_side,
                        primary_cid=spk_cid,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="on_camera" if has_spoken_dlg else "none",
                        barrier_slots=beat_slots,
                        gaze_override=gaze_3d,
                        tier_variant=_next_tier_for_base(
                            cand_own_slot, min_tier=1 if (spk_cid in just_crossed_cids) else 0
                        ),
                    )

            b["blocking"] = blk
            _finalize_and_append(b, slot_chosen, postures, base_slot_family=slot_family_used or slot_chosen)

            # STEP D: Post-beat threshold exit shot if characters depart right after this spoken/VO beat
            if dep_now:
                ex_after = _seq.make_threshold_exit_beat(
                    b, dep_now, floorplan, bible_char_map, char_names, loc_obj=loc_obj_sc, in_place=False
                )
                _finalize_and_append(ex_after, f"DOOR_EXIT_{'_'.join(dep_now[:2])}", postures, allow_step=True)
                for c_d in dep_now:
                    if c_d in on_stage:
                        on_stage.remove(c_d)
                    departed_cids.add(c_d)
                continue

            # STEP E: Optional `1.8s` Silent Reverse-Bank Reaction Cut after peak confrontation lines
            raw_int = b.get("dramatic_intensity")
            try:
                int_val = float(raw_int) if isinstance(raw_int, (int, float)) and not isinstance(raw_int, bool) else 2.0
                if 0.0 < int_val <= 1.0:
                    int_val *= 5.0
            except (TypeError, ValueError):
                int_val = 2.0
            nxt_has_arrival = bool(arrivals_at_idx.get(loc_i + 1))
            nxt_is_silent = bool(nxt_b_raw is not None and not str(nxt_b_raw.get("dialogue") or "").strip())
            nxt_spk_on_opp_bank = bool(nxt_spk and nxt_spk in opp_bank)
            should_insert_rx = (
                has_spoken_dlg
                and not is_intra_bank_address
                and str(b.get("lip_visibility") or "on_camera") == "on_camera"
                and (bool(b.get("is_scene_turn")) or int_val >= 4.5)
                and len(dlg.split()) >= 7
                and bool(opp_bank)
                and not nxt_is_silent
                and not (nxt_spk_on_opp_bank and not nxt_has_arrival)
                and rx_inserted_in_scene < max_rx_per_scene
            )
            if should_insert_rx:
                rx_inserted_in_scene += 1
                rx = copy.deepcopy(b)
                base_bid = str(b.get("beat_id") or f"B{loc_i + 1:03d}")
                rx["beat_id"] = f"{base_bid}_RX"
                rx.pop("shot_id", None)
                rx.pop("scene_card_overlay", None)
                rx["dialogue"] = ""
                rx["narration"] = ""
                rx["voiceover_text"] = ""
                rx["voiceover_utt_ids"] = []
                rx["dialogue_utterances"] = []
                rx["speaker"] = ""
                rx["speaker_id"] = ""
                rx["addressee"] = None
                rx["offscreen_narrator"] = False
                rx["audio_mode"] = "SILENT_ACTION"
                rx["is_scene_turn"] = False
                rx["duration_s"] = 4
                rx["target_trim_duration_s"] = 1.8
                rx["needed_duration_s"] = 1.8
                rx["estimated_screen_s"] = 1.8
                rx["continuity_role"] = "reverse_reaction_cut"
                rx_blk: Dict[str, Any] = {}
                rx_partner = partner_cid if partner_cid in opp_bank else opp_bank[0]
                rx_side = screen_sides.get(rx_partner, _spatial.opposite_side(spk_side))
                rx_shd = spk_cid if spk_cid in own_bank else (own_bank[0] if own_bank else spk_cid)
                opp_co_present = [c for c in opp_bank if c in (authored_seen_in_scene - departed_cids)]
                if len(opp_co_present) <= 1 and len(on_stage) <= 3 and rx_partner != rx_shd:
                    rx_ots_base = f"OTS_{rx_partner}_OVER_{rx_shd}"
                    _, rx_slot = _stage_ots_shot(
                        rx, rx_blk,
                        target_cid=rx_partner,
                        shoulder_cid=rx_shd,
                        side_by_cid=screen_sides,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="none",
                        barrier_slots=beat_slots,
                        tier_variant=_next_tier_for_base(rx_ots_base),
                    )
                    rx_fam = rx_ots_base
                else:
                    rx_ord = sorted(opp_bank[:2], key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                    _, _ = _stage_bank_cluster_shot(
                        rx, rx_blk,
                        bank_cids=opp_bank[:2],
                        bank_side=rx_side,
                        primary_cid=rx_partner,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="none",
                        barrier_slots=beat_slots,
                        tier_variant=1,
                    )
                    rx_slot = f"RX_50MM_BANK_{rx_side.upper()}_{'_'.join(rx_ord)}"
                    rx_fam = rx_slot
                rx_names = " and ".join(_human_label(c_rx, char_names) for c_rx in (opp_bank[:2] if len(opp_bank) >= 2 else [rx_partner]))
                rx_verb = "hold" if len(opp_bank) >= 2 else "holds"
                if nxt_has_arrival:
                    door_cue_sd = _seq.infer_doorway_side(loc_obj_sc) or rx_side
                    turn_verb = "shift their gaze" if len(opp_bank) >= 2 else "shifts gaze"
                    rx["action_summary"] = (
                        f"{rx_names} {rx_verb} tense silence on mark absorbing the words, then {turn_verb} sharply "
                        f"toward the screen-{door_cue_sd} room doorway as the door latch clicks softly, lips closed."
                    )
                else:
                    rx["action_summary"] = (
                        f"{rx_names} {rx_verb} steady eye contact across the room in tense silence, absorbing the words with "
                        "subtle jaw tension and composed expression, lips resting completely closed."
                    )
                rx["continuity_role"] = "reverse_reaction_cut"
                rx["blocking"] = rx_blk
                _finalize_and_append(rx, rx_slot, postures, base_slot_family=rx_fam)

    if isinstance(bible, dict) and scene_blocking_out:
        existing_sb = bible.get("scene_blocking")
        merged_sb = dict(existing_sb) if isinstance(existing_sb, Mapping) else {}
        for sk_out, sb_val in scene_blocking_out.items():
            merged_sb.setdefault(sk_out, sb_val)
        bible["scene_blocking"] = merged_sb

    beats[:] = expanded_beats


def audit_cinema_staging_v2(
    shots: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Mechanically verify zero-zoom, 3D barrier parity, 3-phase locomotion, addressee truth, keyframe fatigue, & sequence continuity."""
    if not shots or (bible is not None and not enabled(bible)):
        return []

    findings: List[Dict[str, Any]] = list(_seq.audit_sequence_continuity(shots, bible))
    on_lip_count = 0
    unique_kfs = set()
    char_shots = 0

    kf_counts_by_scene: Dict[str, Dict[str, int]] = {}
    prev_kf_by_scene: Dict[str, str] = {}
    barrier_seen_by_scene: Dict[str, Dict[str, str]] = {}
    _custody_scene_id = ""
    _seen_empty_custody: Dict[str, str] = {}
    bible_char_map: Dict[str, Mapping[str, Any]] = {
        str(c.get("id")): c
        for c in ((bible or {}).get("characters") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    bible_loc_map: Dict[str, Mapping[str, Any]] = {
        str(l.get("id")): l
        for l in ((bible or {}).get("locations") or [])
        if isinstance(l, Mapping) and l.get("id")
    }

    for idx_sh, sh in enumerate(shots):
        sid = str(sh.get("shot_id") or "")
        sk = _seq._shot_scene_key(sh)
        cam_m = str(sh.get("camera_motion") or "static").lower()
        post_m = str(sh.get("post_camera_motion") or "static").lower()
        sub_m = str(sh.get("subpixel_move") or "static").lower()
        cp = str(sh.get("compiled_prompt") or "")
        role = str(sh.get("continuity_role") or "")
        blk = sh.get("blocking") if isinstance(sh.get("blocking"), Mapping) else {}

        is_v3_moving_sh = _cg3.enabled(bible) and _cg3.is_moving_craft(sh)
        if is_v3_moving_sh:
            if (
                post_m != "static"
                or sub_m != "static"
                or sh.get("allow_post_zoom") is True
                or re.search(r"(?<!\bno\s)(?<!\bzero\s)\bzoom[- ]in\b", cp, re.I)
            ):
                findings.append(
                    {
                        "code": "CS2_ZOOM_OR_CAMERA_DRIFT_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"v3 moving shot leaked post zoom/crop: post={post_m}, subpx={sub_m}, allow_post_zoom={sh.get('allow_post_zoom')}",
                    }
                )
        elif (
            cam_m not in ("static", "locked", "none", "")
            or post_m != "static"
            or sub_m != "static"
            or sh.get("allow_post_zoom") is True
            or re.search(r"\bdolly\s+push-in\b|\bzoom[- ]in\b", cp, re.I)
        ):
            findings.append(
                {
                    "code": "CS2_ZOOM_OR_CAMERA_DRIFT_LEAK",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"cam={cam_m}, post={post_m}, subpx={sub_m}, allow_post_zoom={sh.get('allow_post_zoom')}",
                }
            )
        is_ins = (
            "insert" in str(sh.get("framing") or "").lower()
            or sh.get("cutaway_type") == "prop_insert"
            or sh.get("empty_scene") is True
            or str(sh.get("continuity_role") or "") in ("v3_environment_cutaway", "v3_environment_slider")
        )
        if not is_ins:
            char_shots += 1
            in_now_g0 = _seq._shot_in_frame(sh)
            prim_g0 = str(sh.get("primary_character_id") or "").strip()
            if in_now_g0 and prim_g0 not in in_now_g0:
                findings.append(
                    {
                        "code": "CS2_PRIMARY_CHARACTER_OFF_FRAME",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"primary_character_id '{prim_g0}' is not in blocking.in_frame {in_now_g0} (L094 hybrid still bug).",
                    }
                )
            # L118: Reject stale opening_state placing an off-frame character physically inside the shot
            os_g0 = str(sh.get("opening_state") or "")
            off_hit = _find_off_frame_actor_in_opening_state(
                os_g0, in_now_g0, list(bible_char_map.keys()), bible_char_map, None
            )
            if off_hit is not None:
                cid_chk, c_nm = off_hit
                findings.append(
                    {
                        "code": "CS2_OPENING_STATE_OFF_FRAME_ACTOR",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"opening_state stages off-frame character {cid_chk} ('{c_nm}') absent from blocking.in_frame {in_now_g0} (L118).",
                    }
                )
            kf_k = str(sh.get("keyframe_key") or sid)
            unique_kfs.add(kf_k)

            # Gate 1: Keyframe fatigue cap (<= 2 uses per scene, 0 back-to-back)
            sc_kfs = kf_counts_by_scene.setdefault(sk, {})
            sc_kfs[kf_k] = sc_kfs.get(kf_k, 0) + 1
            if sc_kfs[kf_k] > MAX_KEYFRAME_REUSE_PER_SCENE:
                findings.append(
                    {
                        "code": "CS2_KEYFRAME_FATIGUE_EXCEEDED",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Keyframe '{kf_k}' reused {sc_kfs[kf_k]}x in scene {sk} (cap={MAX_KEYFRAME_REUSE_PER_SCENE}).",
                    }
                )
            if prev_kf_by_scene.get(sk) == kf_k:
                findings.append(
                    {
                        "code": "CS2_CONSECUTIVE_IDENTICAL_KEYFRAME",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Back-to-back shots in scene {sk} share identical keyframe '{kf_k}'.",
                    }
                )
            prev_kf_by_scene[sk] = kf_k

            # Gate 2: 3D Barrier Topology invariance within scene
            b_slots = blk.get("barrier_slots") if isinstance(blk.get("barrier_slots"), Mapping) else {}
            sc_barriers = barrier_seen_by_scene.setdefault(sk, {})
            if role not in ("character_entrance", "character_cross", "character_exit", "v3_arrival_tilt_feet_to_hand"):
                for cid_b, b_info in b_slots.items():
                    if not isinstance(b_info, Mapping):
                        continue
                    rel_sig = f"{b_info.get('side')}|{b_info.get('barrier_id')}|{b_info.get('barrier_relation')}"
                    if cid_b in sc_barriers and sc_barriers[cid_b] != rel_sig:
                        findings.append(
                            {
                                "code": "CS2_TOPOLOGY_BARRIER_VIOLATION",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"{cid_b} jumped 3D barrier slot '{sc_barriers[cid_b]}' -> '{rel_sig}' in {sk}.",
                            }
                        )
                    sc_barriers[cid_b] = rel_sig

            # Gate 3: Opposite-side portal entrance must be followed by `character_cross` when joining occupied opposite bank
            if role == "character_entrance":
                door_s = str(blk.get("door_side") or "")
                in_ent = _seq._shot_in_frame(sh)
                marks_ent = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
                pres_ent = [str(c) for c in (blk.get("present") or []) if c]
                if in_ent and door_s in ("left", "right"):
                    lead_e = in_ent[0]
                    tgt_s = str(((marks_ent.get(lead_e) or {}) if isinstance(marks_ent.get(lead_e), Mapping) else {}).get("side") or "")
                    dest_occ = [
                        c for c in pres_ent
                        if c not in in_ent
                        and str(((marks_ent.get(c) or {}) if isinstance(marks_ent.get(c), Mapping) else {}).get("side") or "") == tgt_s
                    ]
                    if tgt_s and tgt_s != door_s and dest_occ:
                        nxt_sh = shots[idx_sh + 1] if (idx_sh + 1) < len(shots) else None
                        nxt2_sh = shots[idx_sh + 2] if (idx_sh + 2) < len(shots) else None
                        nxt_role = str(nxt_sh.get("continuity_role") or "") if nxt_sh else ""
                        nxt2_role = str(nxt2_sh.get("continuity_role") or "") if nxt2_sh else ""
                        has_valid_cross = (
                            nxt_role == "character_cross"
                            or (nxt_role == "occupant_turn_reaction" and nxt2_role == "character_cross")
                        )
                        if not has_valid_cross:
                            findings.append(
                                {
                                    "code": "CS2_MISSING_CROSS_AFTER_OPPOSITE_PORTAL",
                                    "severity": "HARD",
                                    "shot_id": sid,
                                    "detail": (
                                        f"{lead_e} entered from screen-{door_s} to join {dest_occ} on screen-{tgt_s} "
                                        "without an intervening 'character_cross' room floor crossing shot."
                                    ),
                                }
                            )

            # Gate 4: Intra-bank addressee must NOT cut away to unaddressed opposite bank
            spk_a = str(sh.get("speaker_id") or "").strip()
            addr_a = str(sh.get("addressee") or "").strip()
            marks_a = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
            if spk_a and addr_a and spk_a != addr_a and str(sh.get("dialogue") or "").strip():
                s_spk = str(((marks_a.get(spk_a) or {}) if isinstance(marks_a.get(spk_a), Mapping) else {}).get("side") or "")
                s_adr = str(((marks_a.get(addr_a) or {}) if isinstance(marks_a.get(addr_a), Mapping) else {}).get("side") or "")
                in_now = _seq._shot_in_frame(sh)
                if s_spk and s_spk == s_adr and (spk_a not in in_now and addr_a not in in_now):
                    findings.append(
                        {
                            "code": "CS2_ADDRESSEE_WRONG_BANK_CUTAWAY",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"{spk_a} addressed co-bank ally {addr_a} ({s_spk}), yet shot cut away to {in_now}.",
                        }
                    )

            # Gate 5: Ban empty-handed statue prompt leak & outdoor bokeh in interior tight close-up
            if "keep hands empty and out of frame" in cp.lower():
                findings.append(
                    {
                        "code": "CS2_EMPTY_HANDS_STATUE_PROMPT_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "Empty-handed mannequin prompt leaked into character video prompt.",
                    }
                )
            if role == "tight_closeup" and re.search(r"warm amber and cool slate-blue", cp, re.I):
                findings.append(
                    {
                        "code": "CS2_CLOSEUP_EXTERIOR_BOKEH_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "Exterior-style warm/slate bokeh prompt leaked into interior close-up.",
                    }
                )

            if re.search(r"at the start held by .* by the end held by", cp, re.I):
                findings.append(
                    {
                        "code": "CS2_PROP_HOLDER_MUTATION_IN_CHARACTER_SHOT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "Dynamic prop holder transition leaked into character shot prompt.",
                    }
                )
        # Gate 6: Ban mid-scene fade-to-black / fade-in blackouts inside a continuous scene
        if idx_sh > 0:
            prev_sh = shots[idx_sh - 1]
            same_sc = (
                bool(str(sh.get("scene_id") or "").strip())
                and str(sh.get("scene_id") or "").strip() == str(prev_sh.get("scene_id") or "").strip()
                and str(sh.get("chapter_id") or "") == str(prev_sh.get("chapter_id") or "")
                and not bool(sh.get("is_flashback"))
                and not bool(prev_sh.get("is_flashback"))
            )
            _black_words = {
                "fade", "fade_in", "fadein", "fade_from_black", "fade_out",
                "fadeout", "fade_to_black", "fade_through_black", "dip_to_black", "dip_black_fast",
            }
            t_in_k = re.sub(r"[\s\-]+", "_", str(sh.get("transition_in") or "cut").strip().lower())
            t_out_prev_k = re.sub(r"[\s\-]+", "_", str(prev_sh.get("transition_out") or "cut").strip().lower())
            if same_sc and (t_in_k in _black_words or t_out_prev_k in _black_words):
                findings.append(
                    {
                        "code": "CS2_MID_SCENE_FADE_BLACK_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Mid-scene blackout transition ({prev_sh.get('shot_id')} out='{t_out_prev_k}' -> "
                            f"{sid} in='{t_in_k}') inside continuous scene {sh.get('scene_id')}."
                        ),
                    }
                )
        # Gate 7: Ban unpinned operable background door/cabinet affordance triggers on non-portal shots (`L073`)
        if role not in ("character_entrance", "character_exit") and _pd._UNPINNED_FIXTURE_RE.search(
            f"{sh.get('action_summary') or ''} {sh.get('opening_state') or ''}"
        ):
            findings.append(
                {
                    "code": "CS2_UNPINNED_ARTICULATED_FIXTURE",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": "Unpinned operable glass-doored/hinged background cabinet leaked into non-portal shot prose.",
                }
            )
        # Gate 8: Scene-wide PropCustodyLedger continuity — occupational hand prop cannot pop in mid-scene after empty-handed appearance (`L075`/`L089`)
        sc_id_cur = str(sh.get("scene_id") or "")
        if sc_id_cur != _custody_scene_id:
            _custody_scene_id = sc_id_cur
            _seen_empty_custody = {}
        if not sh.get("readable_insert") and role != "character_exit":
            curr_prop_ctx = str(sh.get("anchored_prop_context") or "").lower()
            ots_shd_c = str(sh.get("ots_shoulder_cid") or "")
            for c_vis in _seq._shot_in_frame(sh):
                if ots_shd_c and c_vis == ots_shd_c:
                    continue
                c_nm_low = str(((bible_char_map.get(c_vis) or {}).get("name") or c_vis)).split()[0].lower()
                m_seg = re.search(rf"\b{re.escape(c_nm_low)}\s*:\s*([^;]+)", curr_prop_ctx)
                seg_txt = m_seg.group(1) if m_seg else curr_prop_ctx
                prop_m = re.search(r"\b(clipboard|logbook|notepad)\b", seg_txt)
                has_hand_prop = prop_m.group(1) if prop_m else ""
                if not has_hand_prop and role in ("character_entrance", "character_cross"):
                    _seen_empty_custody.setdefault(c_vis, sid)
                elif (
                    has_hand_prop
                    and c_vis in _seen_empty_custody
                    and not re.search(r"\b(?:picks?\s+up|takes?|retrieves?|opens?)\b", str(sh.get("action_summary") or ""), re.I)
                ):
                    findings.append(
                        {
                            "code": "CS2_PROP_CUSTODY_POP_IN",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"{c_vis} acquired '{has_hand_prop}' in {sid} after empty-handed entrance/cross {_seen_empty_custody[c_vis]}.",
                        }
                    )
                    _seen_empty_custody.pop(c_vis, None)

        # Gate 8B (`L071`/`L072`/`L074`/`L088`): Explicit OTS world-zone, asymmetric mirror, and unmotivated solo idle-hold checks
        if sh.get("horizontal_flip") is True:
            findings.append(
                {
                    "code": "CS2_ASYMMETRIC_MIRROR_FORBIDDEN",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": "Horizontal keyframe mirroring is forbidden on character shots with asymmetric garments/badges.",
                }
            )
        ots_shd_chk = str(sh.get("ots_shoulder_cid") or "").strip()
        if ots_shd_chk and _pd.detect_location_archetype(bible_loc_map.get(str(sh.get("location") or ""))) == _pd.ARCHETYPE_NURSES_STATION:
            marks_chk = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
            shd_side_w = str(((marks_chk.get(ots_shd_chk) or {}) if isinstance(marks_chk.get(ots_shd_chk), Mapping) else {}).get("side") or "")
            open_low = f"{sh.get('opening_state') or ''} {sh.get('camera_angle') or ''}".lower()
            shd_nm_low = str(((bible_char_map.get(ots_shd_chk) or {}).get("name") or ots_shd_chk)).split()[-1].lower()
            if shd_side_w == "left" and f"{shd_nm_low}: standing outside on the visitor" in open_low:
                findings.append(
                    {
                        "code": "CS2_OTS_WORLD_ZONE_INVERTED",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Inner-well staff OTS shoulder {ots_shd_chk} inverted onto outer visitor corridor.",
                    }
                )
        if (
            not str(sh.get("dialogue") or "").strip()
            and not str(sh.get("voiceover_text") or "").strip()
            and not sh.get("voiceover_path")
            and not sh.get("readable_insert")
            and len(_seq._shot_in_frame(sh)) == 1
            and float(sh.get("target_trim_duration_s") or sh.get("duration_s") or 0.0) > 5.8
        ):
            findings.append(
                {
                    "code": "CS2_UNMOTIVATED_SOLO_IDLE_HOLD",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"Silent solo shot held > 5.8s ({sh.get('target_trim_duration_s')}s) risks generative idle head-nodding.",
                }
            )
        # Gate 9: Ban `< 30°` / `< 1.75x` axial jump-cuts between consecutive shots of the exact same solo subject (`L078B`)
        if idx_sh > 0 and role not in ("character_entrance", "character_cross", "character_exit"):
            prev_ax = shots[idx_sh - 1]
            if (
                str(prev_ax.get("scene_id") or "") == str(sh.get("scene_id") or "")
                and not sh.get("readable_insert")
                and not prev_ax.get("readable_insert")
                and str(prev_ax.get("continuity_role") or "") not in ("character_entrance", "character_cross", "character_exit")
            ):
                in_c1 = _seq._shot_in_frame(sh)
                in_c0 = _seq._shot_in_frame(prev_ax)
                p0_ax = str(((prev_ax.get("blocking") or {}) if isinstance(prev_ax.get("blocking"), Mapping) else {}).get("plate") or "")
                p1_ax = str(blk.get("plate") or "")
                l0_ax = float(prev_ax.get("lens_mm") or 35)
                l1_ax = float(sh.get("lens_mm") or 35)
                l_ratio = max(l0_ax, l1_ax) / max(1.0, min(l0_ax, l1_ax))
                if len(in_c1) == 1 and in_c1 == in_c0:
                    if p0_ax == p1_ax and l_ratio < 1.75:
                        findings.append(
                            {
                                "code": "CS2_AXIAL_JUMPCUT_SAME_SUBJECT",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"Axial jump-cut on solo subject {in_c1[0]} ({prev_ax.get('shot_id')} {l0_ax:g}mm/{p0_ax} -> {sid} {l1_ax:g}mm/{p1_ax}, ratio={l_ratio:.2f} < 1.75).",
                            }
                        )
                elif (
                    len(in_c1) >= 2
                    and set(in_c1) == set(in_c0)
                    and p0_ax
                    and p0_ax == p1_ax
                    and l_ratio < 1.75
                    and isinstance(bible, Mapping)
                    and isinstance(bible.get("world_rules"), Mapping)
                    and bible["world_rules"].get("directing_craft_audit_v1") is True
                ):
                    # Gate 9C (opt-in `directing_craft_audit_v1`): identical-plate multi-person axial jump-cut
                    # (e.g. 2-shot -> 2-shot or OTS -> OTS at <1.75x focal step with identical shoulder anchor).
                    sh0_ots = str(prev_ax.get("ots_shoulder_cid") or "")
                    sh1_ots = str(sh.get("ots_shoulder_cid") or "")
                    if sh0_ots == sh1_ots:
                        findings.append(
                            {
                                "code": "CS2_AXIAL_JUMPCUT_MULTI_SUBJECT",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": (
                                    f"Identical-plate multi-person axial jump-cut on {in_c1} "
                                    f"({prev_ax.get('shot_id')} {l0_ax:g}mm/{p0_ax} -> {sid} {l1_ax:g}mm/{p1_ax}, "
                                    f"ratio={l_ratio:.2f} < 1.75); cut to opposite bank, change OTS shoulder, or step >=1.75x tighter."
                                ),
                            }
                        )
                elif p0_ax and p0_ax == p1_ax and in_c0 and in_c1:
                    # Gate 9B (arrival_4beat_pilot S007->S008 lesson): cutting on the SAME bank/plate from a 2-shot
                    # [A, B] to a solo [A] (or [A] -> [A, B]) without a >=1.75x focal step (e.g. 50mm -> 90mm CU) leaves
                    # B's empty mark visible in frame, making B visibly vanish/pop-in on a jump cut.
                    s0_c, s1_c = set(in_c0), set(in_c1)
                    if (s1_c < s0_c or s0_c < s1_c) and l_ratio < 1.75:
                        edge_c = set(str(x) for x in (blk.get("edge") or []))
                        dropped_or_popped = sorted((s0_c ^ s1_c) - edge_c)
                        if dropped_or_popped:
                            findings.append(
                                {
                                    "code": "CS2_SAME_BANK_VANISH_JUMPCUT",
                                    "severity": "HARD",
                                    "shot_id": sid,
                                    "detail": (
                                        f"Same-bank jump-cut drops/pops {dropped_or_popped} at near-identical framing "
                                        f"({prev_ax.get('shot_id')} {l0_ax:g}mm/{p0_ax} {in_c0} -> {sid} {l1_ax:g}mm/{p1_ax} {in_c1}, "
                                        f"ratio={l_ratio:.2f} < 1.75); step in to a tight >=85mm Close-Up (ratio >= 1.75x) "
                                        f"cropping out the empty partner mark, keep the two-shot, or cut to the opposite bank."
                                    ),
                                }
                            )

        # Gate 10: Ban screenplay stage-direction prose or internal shot IDs inside `readable_insert.text` (`L077`/`L081`)
        ri_obj = sh.get("readable_insert")
        if isinstance(ri_obj, Mapping) and ri_obj.get("text"):
            ri_txt = str(ri_obj.get("text") or "")
            if _pd._INSERT_STAGE_DIR_PREFIX_RE.search(ri_txt) or re.search(r"\bSHOT_\d{3}", ri_txt):
                findings.append(
                    {
                        "code": "CS2_INSERT_STAGE_DIRECTION_LEAK",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": f"Stage-direction meta-prose or shot ID leaked into readable_insert.text: {ri_txt[:80]!r}",
                    }
                )

        # Gate 11: Ban `night-shift` / `strictly no daylight` leaks on `DAWN` or `DAY` scenes (`L079`)
        tod_chk = resolve_shot_time_of_day(sh, {"shots": shots})
        if tod_chk in ("DAWN", "EARLY_MORNING", "SUNRISE", "DAY", "DAYTIME", "MORNING", "AFTERNOON", "NOON"):
            low_cp = cp.lower()
            for bad_night_tok in ("night-shift", "nighttime exposure lock", "strictly no daylight", "dark nighttime window"):
                if bad_night_tok in low_cp:
                    findings.append(
                        {
                            "code": "CS2_TOD_LIGHTING_CONTRADICTION",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"Shot time_of_day='{tod_chk}' contains contradictory night token {bad_night_tok!r}.",
                        }
                    )
                    break

        # Gate 12 (`L121`): Single-armchair hospital patient rooms must never assign 2+ characters to the sole armchair
        if _pd.detect_location_archetype(bible_loc_map.get(str(sh.get("location") or ""))) == _pd.ARCHETYPE_PATIENT_ROOM:
            armchair_re = re.compile(r"\bin\s+(?:the|an?)\s+(?:[\w-]+\s+){0,5}armchair\b", re.I)
            b_slots_arm = blk.get("barrier_slots") if isinstance(blk.get("barrier_slots"), Mapping) else {}
            armchair_slot_holders = [
                cid_arm
                for cid_arm, s_info in b_slots_arm.items()
                if isinstance(s_info, Mapping)
                and (
                    str(s_info.get("barrier_relation") or "") == "seated_armchair"
                    or bool(armchair_re.search(str(s_info.get("landmark_phrase") or "")))
                )
            ]
            os_arm_txt = str(sh.get("opening_state") or "")
            if len(armchair_slot_holders) >= 2 or len(armchair_re.findall(os_arm_txt)) >= 2:
                findings.append(
                    {
                        "code": "CS2_SINGLE_ARMCHAIR_DUPLICATE_SEATING",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": (
                            f"Patient room assigns 2+ characters to the sole rehab armchair "
                            f"(slots={armchair_slot_holders})."
                            if len(armchair_slot_holders) >= 2
                            else "Patient room opening_state assigns 2+ characters to the sole rehab armchair."
                        ),
                    }
                )

        if str(sh.get("dialogue") or "").strip() and str(sh.get("lip_visibility") or "on_camera") == "on_camera":
            on_lip_count += 1

    if len(shots) >= 8 and (on_lip_count / len(shots)) > 0.62:
        findings.append(
            {
                "code": "CS2_EXCESSIVE_ON_LIP_RATIO",
                "severity": "WARN",
                "shot_id": "ALL",
                "detail": f"on_camera lip shots = {on_lip_count}/{len(shots)} ({on_lip_count / len(shots):.0%}) > 62%",
            }
        )
    if char_shots >= 12 and len(unique_kfs) >= char_shots:
        findings.append(
            {
                "code": "CS2_LOW_CAMERA_SETUP_REUSE",
                "severity": "WARN",
                "shot_id": "ALL",
                "detail": f"unique setup keyframes = {len(unique_kfs)}/{char_shots} character shots",
            }
        )
    if _cg3.enabled(bible):
        findings.extend(_cg3.audit_cinema_grammar_v3(shots, bible))
    return findings


# Backwards-compatible alias for tests referencing MAX_STATIC_PROP_INSERT_TRIM_S
MAX_STATIC_PROP_INSERT_TRIM_S = STATIC_INSERT_WINDOW
