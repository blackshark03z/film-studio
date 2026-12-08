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

from . import sequence_continuity as _seq
from . import spatial_continuity as _spatial

FLAG = "cinema_staging_v2"
STATIC_INSERT_WINDOW = 2.85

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
        " beside the stationary surface",
    ),
    (
        re.compile(rf"\bleans?\s+over\s+the\s+(?:[\w-]+\s+){{0,2}}{_PROP_NOUN_CLASS}\s+beside\s+(a|an|the)\s+([^.;]+)", re.I),
        r"stands beside the stationary surface where \1 \2 rests untouched",
    ),
    (
        re.compile(
            rf"\b([A-Z][a-z]+)\s+closes\s+the\s+([^.;]*?{_PROP_NOUN_CLASS})\s+[^.;]*?\band\s+extends\s+it[^.;]*\.?"
            rf"\s*(?:[A-Z][a-z]+\s+hesitates\s+before\s+taking\s+the\s+\w+[^.;]*\.?)?",
            re.I,
        ),
        r"\1 stands firm beside the stationary \2 resting untouched while holding unwavering eye contact.",
    ),
    (
        re.compile(
            rf"\b(?:slides|pushes|pulls|hands|passes|extends|flips\s+open|snaps\s+shut|picks\s+up|sets\s+down|"
            rf"tucks|nudges|taps|squares|lifts|closes|opens|rests|holds)\s+(?:the|a|an|his|her|their|beside\s+the)\s+"
            rf"(?:[\w-]+\s+){{0,5}}{_PROP_NOUN_CLASS}\b[^.;]*",
            re.I,
        ),
        "holds grounded composure with hands settled still out of frame",
    ),
    (
        re.compile(r"\bdrapes\s+(?:his|her|their)\s+stethoscope[^.;]*", re.I),
        "stands composed on mark with steady authority",
    ),
)

_NIGHT_CUE_RE = re.compile(
    r"\b(?:night|nighttime|night-shift|midnight|late[- ]night|10:\d\d\s*pm|11:\d\d\s*pm|\d+\s*pm|evening|after\s+hours|amber\s+bedside)\b",
    re.I,
)
_DAY_CUE_RE = re.compile(
    r"\b(?:daylight|daytime|morning\s+sun|bright\s+sunlight|sunny\s+afternoon|midday|noon)\b",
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
        c_obj = bible_char_map.get(ocid) or {}
        full = str(c_obj.get("name") or _human_label(ocid, char_names) or "").strip()
        if full:
            off_tokens.append(full)
            parts = [p for p in full.split() if len(p) > 2 and p.lower() not in ("dr.", "mr.", "ms.", "mrs.", "nurse")]
            off_tokens.extend(parts)
        for al in (c_obj.get("aliases") or []):
            al_s = str(al or "").strip()
            if len(al_s) > 2:
                off_tokens.append(al_s)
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
        if not allow_threshold_step and _CAMERA_BREAKING_LOCOMOTION_RE.search(s):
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
                r"\b(?:shoes?|boots?|sneakers?|pumps?|socks?|slacks|trousers|skirt|pants|glasses|lanyard|keycard|badge|pin|reel)\b",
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
        bits.append(f"wearing {cloth}")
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
) -> str:
    slot_slug = re.sub(r"[^a-z0-9]+", "_", slot_name.lower()).strip("_")[:44]
    pw_bits: List[str] = [f"plate:{plate}"]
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
    b["primary_character_id"] = primary_cid if primary_cid in cids else cids[0]
    b["gaze"] = f"looking screen-{opp_side}"

    if len(cids) >= 2:
        # Order seated anchor consistently if present so canonical setup slot stays identical across speakers on this bank
        ordered = sorted(cids, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
        slot = f"BANK_{bank_side.upper()}_CLUSTER_{'_'.join(ordered)}"
        b["framing"] = "Medium Two-Shot"
        b["shot_craft"] = "ots_listener_reaction" if lip_visibility == "offscreen_speaker" else "same_bank_two_shot"
        b["camera_craft_v4"] = "establishing_wide_master"
        b["continuity_role"] = "same_bank_cluster"
        b["lens_mm"] = 35
        b["lead_face_required"] = False
        blk["tier"] = "two"
        blk["same_bank_cluster"] = True
        blk["in_frame"] = list(cids)
        blk["z_depth"] = {cids[0]: "mid", cids[1]: "mid"}
        desc_parts = [
            f"{_human_label(c, char_names)} "
            + ("seated upright in the armchair" if postures.get(c) == _spatial.POSTURE_SEATED else "standing beside on mark")
            for c in ordered
        ]
        b["camera_angle"] = (
            f"35mm locked-off medium two-shot on the screen-{bank_side} zone framing {' and '.join(desc_parts)} "
            f"side-by-side, both looking screen-{opp_side} across the room toward their interlocutors"
        )
        b["opening_state"] = (
            f"{' and '.join(desc_parts)} positioned side-by-side on the screen-{bank_side} half of the room, "
            f"both looking screen-{opp_side}, mouths closed, hands resting still."
        )
        return cids, slot

    sole = cids[0]
    is_seat = postures.get(sole) == _spatial.POSTURE_SEATED
    slot = f"SINGLE_50MM_{sole}_{bank_side.upper()}"
    b["framing"] = "Medium Shot" if is_seat else "Medium Close-up"
    b["shot_craft"] = "reaction_landing_hold" if lip_visibility != "on_camera" else "tight_single_clean_wall_anchor"
    b["camera_craft_v4"] = "tight_single_clean_wall_anchor"
    b["continuity_role"] = "bank_single"
    b["lens_mm"] = 50
    b["lead_face_required"] = True
    blk["tier"] = "medium" if is_seat else "tight"
    blk["same_bank_cluster"] = False
    blk["in_frame"] = [sole]
    blk["z_depth"] = {sole: "mid"}
    nm = _human_label(sole, char_names)
    p_clause = "seated upright in the padded armchair" if is_seat else "standing poised on mark"
    b["camera_angle"] = (
        f"50mm locked-off medium portrait on the screen-{bank_side} zone framing {nm} {p_clause}, "
        f"looking screen-{opp_side} across the axis"
    )
    b["opening_state"] = f"{nm} is {p_clause} looking screen-{opp_side}, mouth closed, hands out of frame."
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
) -> Tuple[List[str], str]:
    """Configure `b` and `blk` as an 85mm f/1.8 tight bokeh Close-up so punching into 1 member of a 2-ally bank never exposes an empty neighbor spot."""
    _ = postures
    opp_side = _spatial.opposite_side(bank_side)
    slot = f"CLOSEUP_85MM_{target_cid}_{bank_side.upper()}"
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
    b["gaze"] = f"looking screen-{opp_side}"
    b["camera_angle"] = (
        f"85mm f/1.8 locked-off tight cinema close-up isolating {nm}'s face and upper collar against a soft "
        f"out-of-focus bokeh background, looking screen-{opp_side}"
    )
    b["opening_state"] = (
        f"{nm} framed in a tight 85mm head-and-collar portrait against a softly blurred bokeh background, "
        f"looking screen-{opp_side}, mouth closed, hands out of frame."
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
    b["gaze"] = f"looking screen-{s_side}"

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
    if tgt_p == _spatial.POSTURE_SEATED and shd_p != _spatial.POSTURE_SEATED:
        b["camera_angle"] = (
            f"50mm locked-off 15-degree high-angle dirty over-the-shoulder setup looking down past standing {s_nm}'s "
            f"screen-{s_side} shoulder onto {t_nm} seated upright in the padded armchair on screen-{t_side}"
        )
    elif tgt_p != _spatial.POSTURE_SEATED and shd_p == _spatial.POSTURE_SEATED:
        b["camera_angle"] = (
            f"50mm locked-off 12-degree low-angle dirty over-the-shoulder setup looking up past seated {s_nm}'s "
            f"lower screen-{s_side} shoulder toward standing {t_nm} on screen-{t_side}"
        )
    else:
        b["camera_angle"] = (
            f"50mm locked-off 180-degree axis dirty over-the-shoulder setup past {s_nm}'s screen-{s_side} shoulder "
            f"toward {t_nm} on screen-{t_side}"
        )
    t_p_lbl = "seated upright in the armchair" if tgt_p == _spatial.POSTURE_SEATED else "standing poised"
    b["opening_state"] = (
        f"{t_nm} is {t_p_lbl} in sharp focus on screen-{t_side} facing across the axis past {s_nm}'s soft-focus "
        f"foreground back shoulder on screen-{s_side}, mouth naturally closed, hands out of frame."
    )
    slot = f"OTS_{target_cid}_OVER_{shoulder_cid}"
    return [target_cid, shoulder_cid], slot


def apply_cinema_staging_v2_pass(
    beats: List[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
    *,
    char_names: Optional[Mapping[str, str]] = None,
) -> None:
    """Upgrade `beats` in-place with 2-Bank Floorplan, Presence Lifecycle (`Entrance/Exit`), and Cut-to-Cut Continuity."""
    if not enabled(bible) or not beats:
        return

    bible_char_map: Dict[str, Mapping[str, Any]] = {}
    bible_loc_map: Dict[str, Mapping[str, Any]] = {}
    if isinstance(bible, Mapping):
        for c in bible.get("characters") or []:
            if isinstance(c, Mapping) and c.get("id"):
                bible_char_map[str(c["id"])] = c
        for loc_it in bible.get("locations") or []:
            if isinstance(loc_it, Mapping) and loc_it.get("id"):
                bible_loc_map[str(loc_it["id"])] = loc_it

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
        all_sc_cast = [*floorplan.bank_left, *floorplan.bank_right]
        screen_sides = dict(floorplan.side_by_cid)
        seated_cids = list(floorplan.seated_cids)

        # Compute deterministic Entrance and Exit lifecycle schedules
        deferred_arrivals = _seq.detect_deferred_opening_arrivals(sc_beats, all_sc_cast, bible_char_map, char_names)
        arrivals_at_idx: Dict[int, List[str]] = {}
        for cid_arr, arr_idx in deferred_arrivals.items():
            arrivals_at_idx.setdefault(arr_idx, []).append(cid_arr)

        departures_at_idx = _seq.detect_scene_departures(sc_beats, all_sc_cast)

        initial_on_stage = [c for c in all_sc_cast if c not in deferred_arrivals]
        if not initial_on_stage and all_sc_cast:
            # Never start empty if cast exists: pull earliest active character on stage
            first_c = all_sc_cast[0]
            initial_on_stage = [first_c]
            for k_arr, lst_arr in list(arrivals_at_idx.items()):
                if first_c in lst_arr:
                    lst_arr.remove(first_c)

        # Record authoritative initial `scene_blocking` for `blocking.resolve()` parity on re-compiles
        init_marks: Dict[str, Dict[str, str]] = {}
        for c_m in all_sc_cast:
            s_m = screen_sides.get(c_m, "left")
            same_s_idx = (floorplan.bank_left if s_m == "left" else floorplan.bank_right).index(c_m)
            init_marks[c_m] = {"side": s_m, "depth": ("front" if same_s_idx == 0 else "mid")}
        scene_blocking_out[sc_key] = {
            "present": list(initial_on_stage),
            "marks": copy.deepcopy(init_marks),
        }

        on_stage: List[str] = list(initial_on_stage)
        departed_cids: Set[str] = set()
        prev_canon_slot = ""
        prev_target_cid = ""
        prev_ots_shd = ""
        on_lip_run = 0
        spoken_on_camera_in_scene: Set[str] = set()
        dlg_turn_idx = 0
        rx_inserted_in_scene = 0
        max_rx_per_scene = 2 if len(sc_beats) >= 8 else 1

        def _finalize_and_append(
            beat_obj: Dict[str, Any],
            slot_name: str,
            postures_map: Mapping[str, str],
            *,
            allow_step: bool = False,
        ) -> None:
            nonlocal prev_canon_slot, prev_target_cid, prev_ots_shd, on_lip_run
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
            blk_f.pop("spatial_anchor", None)
            if not allow_step:
                for _walk_k in ("enters", "enter_side", "exits", "exit_side"):
                    blk_f.pop(_walk_k, None)
            if beat_obj.get("ots_shoulder_cid"):
                blk_f["ots_shoulder_cid"] = str(beat_obj["ots_shoulder_cid"])
            else:
                blk_f.pop("ots_shoulder_cid", None)

            beat_obj["camera_motion"] = "static"
            beat_obj["camera_move"] = "static"
            beat_obj["post_camera_motion"] = "static"
            beat_obj["subpixel_move"] = "static"
            beat_obj["lock_static_camera"] = True
            beat_obj["force_native_camera_motion"] = False
            beat_obj["allow_camera_motion"] = False
            beat_obj.pop("allow_post_zoom", None)
            beat_obj.pop("intentional_camera_motion", None)
            beat_obj["camera_angle"] = _clean_static_angle_text(str(beat_obj.get("camera_angle") or ""))
            beat_obj["scene_cast"] = list(on_stage)
            beat_obj["characters_present"] = list(in_f)

            is_ins_f = "insert" in str(beat_obj.get("framing") or "").lower() or beat_obj.get("cutaway_type") == "prop_insert"
            if not is_ins_f and in_f:
                beat_obj["canonical_setup_slot"] = slot_name
                beat_obj["canonical_kf_override"] = _build_canonical_kf_override(
                    loc_id=str(beat_obj.get("location") or loc_id_sc),
                    scene_id=sc_key,
                    slot_name=slot_name,
                    in_frame=in_f,
                    postures=postures_map,
                    bible_char_map=bible_char_map,
                    chapter_id=str(beat_obj.get("chapter_id") or chapter_id_sc),
                    plate=plate_f,
                )
                has_sp_dlg = bool(str(beat_obj.get("dialogue") or "").strip()) and not bool(beat_obj.get("offscreen_narrator"))
                if str(beat_obj.get("continuity_role") or "") == "scene_establish" and not has_sp_dlg:
                    beat_obj["action_summary"] = (
                        "All visible characters hold calm, grounded eye contact on their established marks under steady "
                        "ambient lighting with natural subtle breathing and zero object handling."
                    )
                else:
                    beat_obj["action_summary"] = sanitize_video_action_for_in_frame(
                        str(beat_obj.get("action_summary") or ""),
                        in_frame=in_f,
                        all_scene_cast=all_sc_cast,
                        bible_char_map=bible_char_map,
                        char_names=char_names,
                        primary_cid=str(beat_obj.get("primary_character_id") or in_f[0]),
                        postures=postures_map,
                        allow_threshold_step=allow_step,
                    )
                if not allow_step:
                    beat_obj.pop("scene_entry_motivate", None)
                    beat_obj.pop("scene_exit_motivate", None)
                prev_canon_slot = slot_name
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

        for loc_i, b in enumerate(sc_beats):
            postures = dict(postures_per_beat[loc_i]) if loc_i < len(postures_per_beat) else {}
            for sc_s in seated_cids:
                if postures.get(sc_s) in (None, "", _spatial.POSTURE_LEANING):
                    postures[sc_s] = _spatial.POSTURE_SEATED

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

            # STEP A: Scheduled threshold entrances arriving right before `loc_i`
            entering_now = [c for c in arrivals_at_idx.get(loc_i, []) if c not in on_stage and c not in departed_cids]
            if entering_now:
                beat_cids_raw = [str(c) for c in (b.get("characters_present") or []) if c]
                already_arrival_beat = (
                    craft_raw == "arrival_eyeline_bridge"
                    or (not has_spoken_dlg and not vo_txt and set(beat_cids_raw) <= set(entering_now))
                )
                for c_e in entering_now:
                    if c_e not in on_stage:
                        on_stage.append(c_e)
                if already_arrival_beat:
                    blk_arr = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
                    blk_arr["enters"] = list(entering_now)
                    e_side = _seq.infer_doorway_side(loc_obj_sc) or screen_sides.get(entering_now[0], "left")
                    blk_arr["enter_side"] = {c_e: e_side for c_e in entering_now}
                    blk_arr["door_side"] = e_side
                    blk_arr["open_plan_corridor"] = not _seq.has_interior_doorframe(loc_obj_sc)
                    blk_arr["in_frame"] = list(entering_now[:2])
                    blk_arr["plate"] = "detail"
                    blk_arr["tier"] = "medium"
                    b["blocking"] = blk_arr
                    b["continuity_role"] = "character_entrance"
                    if not has_spoken_dlg and not vo_txt:
                        _finalize_and_append(b, f"DOOR_ENTER_{'_'.join(entering_now[:2])}", postures, allow_step=True)
                        continue
                else:
                    ent_beat = _seq.make_threshold_entrance_beat(
                        b, entering_now, floorplan, bible_char_map, char_names, loc_obj=loc_obj_sc
                    )
                    _finalize_and_append(ent_beat, f"DOOR_ENTER_{'_'.join(entering_now[:2])}", postures, allow_step=True)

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

            # STEP C: Static prop insert
            blk = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            if is_insert:
                blk["tier"] = "insert"
                blk["in_frame"] = []
                blk["plate"] = "detail"
                b["ots_shoulder_cid"] = ""
                if not has_spoken_dlg and not vo_txt:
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

            # Sanitize self-moving props on character beats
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
            if addr_raw and addr_raw in on_stage and addr_raw != spk_cid:
                partner_cid = addr_raw
            elif opp_bank:
                partner_cid = opp_bank[0]
            else:
                partner_cid = next((c for c in on_stage if c != spk_cid), "")

            if has_spoken_dlg:
                dlg_turn_idx += 1
            is_turn = bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))
            is_vo_or_closing = bool(b.get("offscreen_narrator")) or bool(vo_txt) or (loc_i == len(sc_beats) - 1 and not has_spoken_dlg)

            # Lookahead speaker bank to pick scale shifts cleanly on consecutive same-bank turns
            nxt_b_raw = sc_beats[loc_i + 1] if (loc_i + 1) < len(sc_beats) else None
            nxt_spk = str((nxt_b_raw or {}).get("speaker_id") or "").strip()
            nxt_same_bank = bool(
                nxt_spk
                and nxt_spk in own_bank
                and not arrivals_at_idx.get(loc_i + 1)
                and not dep_now
            )

            slot_chosen = ""

            # --- COVERAGE CASE 1: Solo character alone on stage (`len(on_stage) == 1`) ---
            if len(on_stage) == 1:
                sole = on_stage[0]
                s_side = screen_sides.get(sole, "left")
                opp_s = _spatial.opposite_side(s_side)
                sole_mcu_slot = f"SINGLE_50MM_{sole}_{s_side.upper()}"
                if prev_canon_slot == sole_mcu_slot or (loc_i == len(sc_beats) - 1 and prev_canon_slot):
                    # 3-rung architectural wide pullback (`off_on_stage == []` -> `master` plate is 100% legal!)
                    slot_chosen = f"SOLO_WIDE_MASTER_{sole}"
                    z_locks_1 = (
                        loc_obj_sc.get("bank_zone_locks")
                        if isinstance((loc_obj_sc or {}).get("bank_zone_locks"), Mapping)
                        else {}
                    )
                    sole_zone = str((z_locks_1 or {}).get(s_side) or f"on the screen-{s_side} mark")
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
                        f"24mm locked-off architectural wide view framing {sole_nm} alone on screen-{s_side} "
                        f"({sole_zone}) while the center and screen-{opp_s} zones stand quiet and unoccupied"
                    )
                    b["opening_state"] = (
                        f"{sole_nm} remains alone on screen-{s_side} ({sole_zone}), looking screen-{opp_s} across the "
                        f"quiet unoccupied room, mouth closed, hands resting still."
                    )
                    blk["tier"] = "wide"
                    blk["same_bank_cluster"] = False
                    blk["in_frame"] = [sole]
                    blk["plate"] = "master"
                    blk["z_depth"] = {sole: "mid"}
                else:
                    _, slot_chosen = _stage_bank_cluster_shot(
                        b, blk,
                        bank_cids=[sole],
                        bank_side=s_side,
                        primary_cid=sole,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="on_camera" if has_spoken_dlg else "none",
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
                        blk["same_bank_cluster"] = True
                        blk["bank_side"] = same_side
                        blk["in_frame"] = [c_a, c_b]
                        blk["z_depth"] = {c_a: "mid", c_b: "mid"}
                        p_a_2 = (
                            "seated upright in the armchair"
                            if postures.get(c_a) == _spatial.POSTURE_SEATED
                            else "standing on mark"
                        )
                        p_b_2 = (
                            "seated upright in the armchair"
                            if postures.get(c_b) == _spatial.POSTURE_SEATED
                            else "standing immediately beside on mark"
                        )
                        b["gaze"] = f"looking screen-{empty_side}"
                        b["camera_angle"] = (
                            f"35mm locked-off wide room aftermath view framing {_human_label(c_a, char_names)} ({p_a_2}) "
                            f"and {_human_label(c_b, char_names)} ({p_b_2}) together on screen-{same_side} while the "
                            f"screen-{empty_side} side of the room stands visibly empty and unoccupied"
                        )
                        b["opening_state"] = (
                            f"{_human_label(c_a, char_names)} is {p_a_2} on screen-{same_side} with "
                            f"{_human_label(c_b, char_names)} {p_b_2} on screen-{same_side}; the screen-{empty_side} "
                            "zone of the room is completely empty of people, mouths closed, hands still."
                        )
                    else:
                        c_l = live_L[0] if live_L else on_stage[0]
                        c_r = next((c for c in on_stage if c != c_l), on_stage[-1])
                        slot_chosen = f"MASTER2_{c_l}_{c_r}"
                        blk["same_bank_cluster"] = False
                        blk["in_frame"] = [c_l, c_r]
                        blk["z_depth"] = {c_l: "mid", c_r: "mid"}
                        b["camera_angle"] = (
                            f"35mm locked-off wide two-person room view framing {_human_label(c_l, char_names)} and "
                            f"{_human_label(c_r, char_names)} on their marks"
                        )
                elif len(live_L) == 2 or len(live_R) == 2:
                    b_side2 = "left" if len(live_L) == 2 else "right"
                    ordered_sb2 = sorted(on_stage, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                    cand_cluster = f"BANK_{b_side2.upper()}_CLUSTER_{'_'.join(ordered_sb2)}"
                    if prev_canon_slot == cand_cluster:
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=b_side2,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                        )
                    else:
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=on_stage,
                            bank_side=b_side2,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                        )
                else:
                    # 1 on Bank L vs 1 on Bank R: clean complementary 50mm Dirty OTS reverse pair on bank-scoped side plates
                    use_listener_rev = (
                        has_spoken_dlg
                        and partner_cid
                        and f"OTS_{partner_cid}_OVER_{spk_cid}" != prev_canon_slot
                        and (
                            (on_lip_run >= 2 and not is_turn and spk_cid in spoken_on_camera_in_scene)
                            or f"OTS_{spk_cid}_OVER_{partner_cid}" == prev_canon_slot
                        )
                    )
                    if use_listener_rev:
                        _, slot_chosen = _stage_ots_shot(
                            b, blk,
                            target_cid=partner_cid,
                            shoulder_cid=spk_cid,
                            side_by_cid=screen_sides,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="back_of_speaker",
                            on_camera_listener=partner_cid,
                        )
                    else:
                        _, slot_chosen = _stage_ots_shot(
                            b, blk,
                            target_cid=spk_cid,
                            shoulder_cid=partner_cid,
                            side_by_cid=screen_sides,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                        )

            # --- COVERAGE CASE 3: Exactly 3 characters on stage (`len(on_stage) == 3`) ---
            elif len(on_stage) == 3:
                ordered_3 = [*live_L, *live_R]
                master3_slot = "MASTER3_" + "_".join(ordered_3)
                if loc_i == 0 or (is_vo_or_closing and prev_canon_slot != master3_slot):
                    slot_chosen = master3_slot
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
                    blk["z_depth"] = {
                        c: ("mid" if i_z == 0 else ("fore" if i_z == 1 else "bg"))
                        for i_z, c in enumerate(ordered_3)
                    }
                    seat_notes = [
                        f"{_human_label(c, char_names)} seated upright in the armchair"
                        for c in ordered_3 if postures.get(c) == _spatial.POSTURE_SEATED
                    ]
                    stand_notes = [
                        f"{_human_label(c, char_names)} standing on mark"
                        for c in ordered_3 if postures.get(c) != _spatial.POSTURE_SEATED
                    ]
                    b["camera_angle"] = (
                        f"28mm locked-off deep-focus three-person wide master establishing "
                        f"{', '.join(_human_label(c, char_names) for c in ordered_3)} on their room marks"
                    )
                    b["opening_state"] = (
                        "Ensemble positioned on locked room marks: "
                        + ", ".join([*seat_notes, *stand_notes])
                        + ", mouths naturally closed, hands still."
                    )
                elif len(own_bank) == 2:
                    # Speaker is on the 2-ally bank (`[Gavin, Claire]` or `[Ortiz, Miriam]`)
                    ordered_own = sorted(own_bank, key=lambda c: (0 if postures.get(c) == _spatial.POSTURE_SEATED else 1, c))
                    cand_bank_slot = f"BANK_{spk_side.upper()}_CLUSTER_{'_'.join(ordered_own)}"
                    if prev_canon_slot == cand_bank_slot:
                        # Avoid same-setup jump cut AND never shoot a waist-up 1-person frame that erases the co-bank partner:
                        # punch in 2 rungs to an 85mm f/1.8 tight bokeh Close-up on the speaker!
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=spk_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                        )
                    else:
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=own_bank,
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                        )
                else:
                    # Speaker is the 1-person bank (`Walter` seated on Bank R, or `Claire` standing on Bank R)
                    if postures.get(spk_cid) == _spatial.POSTURE_SEATED:
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=[spk_cid],
                            bank_side=spk_side,
                            primary_cid=spk_cid,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
                        )
                    else:
                        # Pin shoulder partner to `opp_bank[0]` so foreground shoulder NEVER swaps between `opp_bank[0]` and `opp_bank[1]`!
                        pinned_shd = opp_bank[0] if opp_bank else partner_cid
                        cand_ots = f"OTS_{spk_cid}_OVER_{pinned_shd}"
                        if cand_ots == prev_canon_slot and opp_bank:
                            _, slot_chosen = _stage_bank_cluster_shot(
                                b, blk,
                                bank_cids=opp_bank,
                                bank_side=_spatial.opposite_side(spk_side),
                                primary_cid=opp_bank[0],
                                postures=postures,
                                char_names=char_names,
                                lip_visibility="offscreen_speaker" if has_spoken_dlg else "none",
                                on_camera_listener=opp_bank[0] if has_spoken_dlg else None,
                            )
                        else:
                            _, slot_chosen = _stage_ots_shot(
                                b, blk,
                                target_cid=spk_cid,
                                shoulder_cid=pinned_shd,
                                side_by_cid=screen_sides,
                                postures=postures,
                                char_names=char_names,
                                lip_visibility="on_camera" if has_spoken_dlg else "none",
                            )

            # --- COVERAGE CASE 4: 4+ characters on stage (`len(on_stage) >= 4`) ---
            # NEVER use full-room `master` plate; alternate cleanly between opposing 2-bank setups (`side_left` <-> `side_right`)!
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
                if dep_now and len(dep_now) >= 2 and spk_cid in dep_now and parting_cu_slot != prev_canon_slot:
                    # Parting line right before a 2-person `character_exit` doorway two-shot: punch in to an 85mm bokeh CU
                    # on the departing speaker (never a waist-up 1-person shot that erases their co-bank ally) so the cut to the 35mm exit two-shot pulls back cleanly!
                    if len(own_bank) >= 2:
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=spk_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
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
                        )
                elif prev_canon_slot == cand_own_slot:
                    # Consecutive speaker on the SAME bank!
                    # Route to opposite-bank `offscreen_speaker` listener cluster if non-turn, else 85mm bokeh Close-up on speaker!
                    if has_spoken_dlg and not is_turn and opp_bank and lst_lead:
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=opp_bank[:2],
                            bank_side=opp_side,
                            primary_cid=lst_lead,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="offscreen_speaker",
                            on_camera_listener=lst_lead,
                        )
                    elif len(own_bank) >= 2:
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=spk_cid,
                            bank_side=spk_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="on_camera" if has_spoken_dlg else "none",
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
                        )
                elif (
                    has_spoken_dlg
                    and on_lip_run >= 2
                    and not is_turn
                    and spk_cid in spoken_on_camera_in_scene
                    and opp_bank
                    and lst_lead
                ):
                    # Lip-sync breathing gate: after 2 consecutive on-lip dialogue shots (once this speaker has already
                    # been introduced on-camera), play a non-turn beat on the opposite listener bank (or punch in 2 rungs to 85mm CU)!
                    if prev_canon_slot == cand_opp_cluster and len(opp_bank) >= 2:
                        _, slot_chosen = _stage_tight_closeup_shot(
                            b, blk,
                            target_cid=lst_lead,
                            bank_side=opp_side,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="offscreen_speaker",
                            on_camera_listener=lst_lead,
                        )
                    else:
                        rx_cids = [lst_lead] if prev_canon_slot == cand_opp_cluster else opp_bank[:2]
                        _, slot_chosen = _stage_bank_cluster_shot(
                            b, blk,
                            bank_cids=rx_cids,
                            bank_side=opp_side,
                            primary_cid=lst_lead,
                            postures=postures,
                            char_names=char_names,
                            lip_visibility="offscreen_speaker",
                            on_camera_listener=lst_lead,
                        )
                else:
                    _, slot_chosen = _stage_bank_cluster_shot(
                        b, blk,
                        bank_cids=own_bank[:2],
                        bank_side=spk_side,
                        primary_cid=spk_cid,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="on_camera" if has_spoken_dlg else "none",
                    )

            b["blocking"] = blk
            _finalize_and_append(b, slot_chosen, postures)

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
            #         (only when it will not create a same-setup jump cut with `loc_i + 1`!)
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
                and str(b.get("lip_visibility") or "on_camera") == "on_camera"
                and (bool(b.get("is_scene_turn")) or int_val >= 4.5)
                and len(dlg.split()) >= 7
                and bool(opp_bank)
                and not nxt_is_silent
                and not nxt_spk_on_opp_bank  # if opposite bank speaks immediately next, the cut itself IS their reaction+response!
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
                rx_shd = own_bank[0] if own_bank else spk_cid
                if len(on_stage) <= 3 and len(opp_bank) == 1 and rx_partner != rx_shd:
                    _, rx_slot = _stage_ots_shot(
                        rx, rx_blk,
                        target_cid=rx_partner,
                        shoulder_cid=rx_shd,
                        side_by_cid=screen_sides,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="none",
                    )
                else:
                    _, rx_slot = _stage_bank_cluster_shot(
                        rx, rx_blk,
                        bank_cids=opp_bank[:2],
                        bank_side=rx_side,
                        primary_cid=rx_partner,
                        postures=postures,
                        char_names=char_names,
                        lip_visibility="none",
                    )
                rx_names = " and ".join(_human_label(c_rx, char_names) for c_rx in (opp_bank[:2] if len(opp_bank) >= 2 else [rx_partner]))
                rx_verb = "hold" if len(opp_bank) >= 2 else "holds"
                rx["action_summary"] = (
                    f"{rx_names} {rx_verb} steady eye contact across the room in tense silence, absorbing the words with "
                    "subtle jaw tension and composed expression, lips resting completely closed."
                )
                rx["continuity_role"] = "reverse_reaction_cut"
                rx["blocking"] = rx_blk
                _finalize_and_append(rx, rx_slot, postures)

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
    """Mechanically verify zero-zoom, prop-at-rest, mouth-ratio discipline, setup reuse, AND full sequence continuity."""
    if not shots or (bible is not None and not enabled(bible)):
        return []

    findings: List[Dict[str, Any]] = list(_seq.audit_sequence_continuity(shots, bible))
    on_lip_count = 0
    unique_kfs = set()
    char_shots = 0

    for sh in shots:
        sid = str(sh.get("shot_id") or "")
        cam_m = str(sh.get("camera_motion") or "static").lower()
        post_m = str(sh.get("post_camera_motion") or "static").lower()
        sub_m = str(sh.get("subpixel_move") or "static").lower()
        cp = str(sh.get("compiled_prompt") or "")
        if (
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
        is_ins = "insert" in str(sh.get("framing") or "").lower() or sh.get("cutaway_type") == "prop_insert"
        if not is_ins:
            char_shots += 1
            unique_kfs.add(str(sh.get("keyframe_key") or sid))
            if re.search(r"at the start held by .* by the end held by", cp, re.I):
                findings.append(
                    {
                        "code": "CS2_PROP_HOLDER_MUTATION_IN_CHARACTER_SHOT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "detail": "Dynamic prop holder transition leaked into character shot prompt.",
                    }
                )
        if str(sh.get("dialogue") or "").strip() and str(sh.get("lip_visibility") or "on_camera") == "on_camera":
            on_lip_count += 1

    if len(shots) >= 8 and (on_lip_count / len(shots)) > 0.58:
        findings.append(
            {
                "code": "CS2_EXCESSIVE_ON_LIP_RATIO",
                "severity": "WARN",
                "shot_id": "ALL",
                "detail": f"on_camera lip shots = {on_lip_count}/{len(shots)} ({on_lip_count / len(shots):.0%}) > 58%",
            }
        )
    if char_shots >= 8 and len(unique_kfs) > int(char_shots * 0.85):
        findings.append(
            {
                "code": "CS2_LOW_CAMERA_SETUP_REUSE",
                "severity": "WARN",
                "shot_id": "ALL",
                "detail": f"unique setup keyframes = {len(unique_kfs)}/{char_shots} character shots",
            }
        )
    return findings


# Backwards-compatible alias for tests referencing MAX_STATIC_PROP_INSERT_TRIM_S
MAX_STATIC_PROP_INSERT_TRIM_S = STATIC_INSERT_WINDOW
