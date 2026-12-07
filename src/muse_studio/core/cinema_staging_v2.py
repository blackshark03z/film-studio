"""Theatrical K2 Ensemble Staging, Zero-Zoom, Prop-at-Rest & Shot/Reverse-Shot Engine (`cinema_staging_v2`).

Addresses five core filmmaking & AI-generability gaps identified from pilot master review + *The K2* telemetry:
1. **Zero Zoom-In (`0%` native or post-production digital zoom)**:
   Bans synthetic `MasterAssembler` crop-zooms (`push_in`, `pull_out`, `axial_cut_in`, `dolly_pan_*`) and
   generation-stage `dolly_push_in_realization` zoom prompts. High-stakes turns hold on locked-off static
   sticks (`50mm` / `35mm`) so actor micro-expressions and eyes carry dramatic weight without camera drift.
2. **Prop-at-Rest Physics Lock (Zero Self-Moving Objects)**:
   Separates human dialogue/reaction performance from hand-prop transfers. Strips/rewrites prop-moving
   clauses (`rolling the tray`, `closing/extending the packet`, `pulling the walker`, `closing the binder`)
   and dynamic `state_in -> state_out` holder transitions on character shots so furniture, trays, folders,
   and binders never move by themselves while hands are hidden.
3. **K2 3-Plane Ensemble Staging & Seated Landmark Persistence**:
   Eliminates isolated 1-person blank-wall singles in `>= 2`-person rooms. Anchors seated characters
   (e.g. an elder in an armchair) in 3-person Wide Masters and Asymmetric Vertical-Power Dirty OTS pairs,
   while framing standing conversational pairs in tight complementary `50mm` Dirty-OTS reverse setups.
4. **Reduced Mouth/Lip-Sync Ratio (`<= 50%`) + True Shot/Reverse-Shot Cutting**:
   Routes exposition & counter-beats through 3-person Deep-Focus Ensemble geography (`distant_wide`) and
   Back-of-Speaker Dirty-OTS Listener Reactions (`back_of_speaker`), and inserts crisp `1.8s` silent
   reverse-angle reaction cuts (`reverse_reaction_cut`) on the addressee after peak confrontation lines.
5. **Multi-Camera Canonical Setup Keyframe Reuse + OTS Back-Head & Night-Plate Locks**:
   Binds repeated returns to the same physical camera setup (`MASTER_3P`, `OTS_A_OVER_B`, `OTS_B_OVER_A`)
   to one shared `keyframe_key` so room architecture, lighting, cabinetry, and foreground hair/coats stay
   pixel-locked across every dialogue cut.
"""
from __future__ import annotations

import copy
import hashlib
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import spatial_continuity as _spatial

FLAG = "cinema_staging_v2"
MAX_STATIC_PROP_INSERT_TRIM_S = 2.85

PROP_AT_REST_VIDEO_CLAUSE = (
    "All furniture, rolling trays, binders, folders, walkers, and background objects remain completely "
    "stationary at rest throughout the shot; zero unattended object movement."
)

_ZOOM_OR_DRIFT_ANGLE_RE = re.compile(
    r"\b(?:subtle\s+slow\s+|slow,?\s+inexorable\s+|native\s+3d\s+)?(?:dolly\s+push-in|push-in|zoom-in|pull-back|sweeping\s+3d|panoramic\s+reveal\s+gliding)\b",
    re.I,
)

# High-risk prop-manipulation clauses in character/dialogue prose that cause poltergeist object movement when hands stay hidden
_PROP_MOTION_REWRITES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r",?\s*rolling\s+the\s+(?:overbed\s+)?tray[^.;]*", re.I),
        " beside the stationary overbed tray",
    ),
    (
        re.compile(r"\bleans?\s+over\s+the\s+rolling\s+tray\s+beside\s+a\s+([^.;]+)", re.I),
        r"stands beside the stationary overbed tray where a \1 rests untouched",
    ),
    (
        re.compile(
            r"\b([A-Z][a-z]+)\s+closes\s+the\s+([^.;]+?)\s+(?:cleanly\s+)?on\s+the\s+(?:rolling\s+)?tray\s+and\s+extends\s+it[^.;]*\.?\s*(?:[A-Z][a-z]+\s+hesitates\s+before\s+taking\s+the\s+\w+[^.;]*\.?)?",
            re.I,
        ),
        r"\1 stands firm beside the stationary \2 resting untouched on the tray while holding unwavering eye contact.",
    ),
    (
        re.compile(
            r"\bpulls\s+the\s+rolling\s+walker\s+gently\s+within\s+([A-Z][a-z]+)'s\s+reach\s+while\s+([A-Z][a-z]+)\s+tucks\s+the\s+([^.;]+?)\s+safely\s+inside\s+(?:his|her)\s+\w+",
            re.I,
        ),
        r"stands quietly beside \1's armchair as \2 rests calmly with the \3 settled still in lap",
    ),
    (
        re.compile(r"\bcloses\s+the\s+([^.;]+?binder)\s+partway\s+and\b", re.I),
        r"stands poised behind the open stationary \1 on the counter and",
    ),
    (
        re.compile(r"\brests\s+the\s+([^.;]+?cardholder)\s+squarely\s+in\s+(?:his|her)\s+lap", re.I),
        r"sits composed and upright in the padded armchair with steady gaze",
    ),
    (
        re.compile(r"\bholds\s+a\s+scuffed\s+tan\s+leather\s+cardholder[^.;]*", re.I),
        "sits upright with calm dignity in the padded armchair",
    ),
    (
        re.compile(
            r"\b(?:slides|pushes|pulls|hands|passes|extends|flips\s+open|snaps\s+shut|picks\s+up|sets\s+down|tucks|nudges|taps|squares|lifts)\s+(?:the|a|an|his|her|beside\s+the)\s+"
            r"(?:[\w-]+\s+){0,4}(?:tray|folder|packet|binder|clipboard|walker|envelope|cardholder|pen|file|chart|basket|sheet|blotter)\b[^.;]*",
            re.I,
        ),
        "holds grounded composure beside the stationary surface",
    ),
    (
        re.compile(r"\bdrapes\s+(?:his|her)\s+stethoscope[^.;]*", re.I),
        "stands composed on mark with steady clinical authority",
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


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """True strictly when `bible['world_rules']['cinema_staging_v2'] is True`."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    return isinstance(wr, Mapping) and wr.get(FLAG) is True


def sanitize_character_shot_prop_physics(text: str) -> str:
    """Rewrite high-risk prop-moving verbs in character/dialogue prose so props remain stationary at rest."""
    out = str(text or "").strip()
    if not out:
        return ""
    for pat, repl in _PROP_MOTION_REWRITES:
        out = pat.sub(repl, out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


_CAMERA_BREAKING_LOCOMOTION_RE = re.compile(
    r"\b(?:walks?\s+(?:down|quietly|away|out|into|across|back)|doors?\s+swing\s+shut|steps?\s+(?:forward|calmly|cleanly|out|into|across|through)|"
    r"gestures?\s+toward\s+the\s+[\w\s-]*?(?:schedule|board|door|corridor|hallway)|turning\s+toward\s+the\s+elevator|"
    r"heading\s+to\s+[\w\s]+call)\b",
    re.I,
)


def sanitize_video_action_for_in_frame(
    action_text: str,
    *,
    in_frame: Sequence[str],
    all_scene_cast: Sequence[str],
    bible_char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
    primary_cid: str,
    postures: Mapping[str, str],
) -> str:
    """Ensure video motion prose only references characters physically in `in_frame` and uses stationary marks.

    Prevents Muse I2V from spawning off-frame characters, morphing existing actors into off-frame cast, melting
    solid walls into exit corridors, or inserting mid-shot jump-cuts/camera pans to chase room-crossing motion.
    """
    raw = sanitize_character_shot_prop_physics(action_text)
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
            # Strip trailing subclauses referencing off-frame cast ("as Miriam joins them", "reporting cleanly to Dr. Ortiz")
            s_trimmed = re.sub(
                r",?\s*\b(?:as|while|past|toward|towards|to|beside|between)\b[^.!?]*",
                lambda m: "" if (off_pat and off_pat.search(m.group(0))) else m.group(0),
                s,
                flags=re.I,
            ).strip()
            if s_trimmed and not s_trimmed.endswith((".", "!", "?")):
                s_trimmed += "."
            # If the sentence still names an off-frame character (e.g. off-frame character is the subject), drop it
            if not s_trimmed or len(s_trimmed.split()) < 4 or off_pat.search(s_trimmed):
                continue
            s = s_trimmed
        if _CAMERA_BREAKING_LOCOMOTION_RE.search(s):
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
    joined = " ".join(kept_sentences)
    return re.sub(r"\s{2,}", " ", joined).strip()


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
    # Keep only upper-body garment cues (coats, scrubs, blazers, shirts, cardigans) relevant to a BACK OTS shoulder;
    # strip front-only face/chest accessories (glasses, lanyards, keycards, badges, lapel pins) so they never render on a back!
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
        if upper_parts:
            cloth = ", ".join(upper_parts[:2])
        else:
            cloth = ""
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
    """Return an explicit NIGHT or DAY architectural window/lighting lock for `plan_missing_location_plates`."""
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
    has_night = bool(_NIGHT_CUE_RE.search(joined))
    has_day = bool(_DAY_CUE_RE.search(joined))
    if has_night and not has_day:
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
    txt = re.sub(r"\s{2,}", " ", txt).strip()
    return txt


def _build_canonical_kf_override(
    *,
    loc_id: str,
    scene_id: str,
    slot_name: str,
    in_frame: Sequence[str],
    postures: Mapping[str, str],
    bible_char_map: Mapping[str, Mapping[str, Any]],
    chapter_id: str,
) -> str:
    slot_slug = re.sub(r"[^a-z0-9]+", "_", slot_name.lower()).strip("_")[:44]
    pw_bits: List[str] = []
    for cid in in_frame:
        p = str(postures.get(cid) or "standing")
        c_obj = bible_char_map.get(cid) or {}
        wbc = c_obj.get("wardrobe_by_chapter") if isinstance(c_obj.get("wardrobe_by_chapter"), Mapping) else {}
        w = str((wbc or {}).get(chapter_id) or "")[:24]
        pw_bits.append(f"{cid}:{p}:{w}")
    pw_hash = hashlib.sha256("|".join(pw_bits).encode("utf-8")).hexdigest()[:8]
    sc_slug = re.sub(r"[^a-z0-9]+", "_", (scene_id or chapter_id or "sc").lower()).strip("_")[:10]
    return f"{loc_id}__cam2_{sc_slug}__{slot_slug}__{pw_hash}"


def apply_cinema_staging_v2_pass(
    beats: List[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
    *,
    char_names: Optional[Mapping[str, str]] = None,
) -> None:
    """Upgrade `beats` in-place with K2 multi-camera ensemble staging, zero-zoom, prop-at-rest, and reverse cuts."""
    if not enabled(bible) or not beats:
        return

    bible_char_map: Dict[str, Mapping[str, Any]] = {}
    if isinstance(bible, Mapping):
        for c in bible.get("characters") or []:
            if isinstance(c, Mapping) and c.get("id"):
                bible_char_map[str(c["id"])] = c

    # Group contiguous scene runs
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

    for sc_indices in scene_ranges:
        sc_beats = [beats[i] for i in sc_indices]
        if not sc_beats:
            continue

        # Collect active scene cast, screen sides, and scene-persistent seated anchors
        all_sc_cast: List[str] = []
        screen_sides: Dict[str, str] = {}
        seated_cids: List[str] = []
        posture_counts: Dict[str, int] = {}

        for b in sc_beats:
            for c in (b.get("scene_cast") or b.get("characters_present") or []):
                cs = str(c).strip()
                if cs and cs not in all_sc_cast:
                    all_sc_cast.append(cs)
            blk = b.get("blocking") if isinstance(b.get("blocking"), Mapping) else {}
            marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
            for cid_m, m_info in marks.items():
                if isinstance(m_info, Mapping) and m_info.get("side") in ("left", "right"):
                    screen_sides.setdefault(str(cid_m), str(m_info["side"]))
            sp_pos = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), Mapping) else {}
            for cid_s, s_val in sp_pos.items():
                sv = str(s_val or "").lower().replace("screen-", "")
                if sv in ("left", "right"):
                    screen_sides.setdefault(str(cid_s), sv)
            p_map = blk.get("postures") if isinstance(blk.get("postures"), Mapping) else {}
            for cid_p, p_val in p_map.items():
                if str(p_val) == _spatial.POSTURE_SEATED:
                    posture_counts[str(cid_p)] = posture_counts.get(str(cid_p), 0) + 1

        for cid_chk, cnt in posture_counts.items():
            if cnt >= max(1, len(sc_beats) // 3):
                seated_cids.append(cid_chk)

        for idx_c, cid_c in enumerate(all_sc_cast):
            screen_sides.setdefault(cid_c, "left" if idx_c % 2 == 0 else "right")

        on_lip_run = 0
        dlg_turn_idx = 0
        rx_inserted_in_scene = 0
        max_rx_per_scene = 2 if len(sc_beats) >= 8 else 1
        departed_cids: set[str] = set()
        prev_canon_slot = ""

        for loc_i, b in enumerate(sc_beats):
            # Track characters exiting at or before this beat, or explicit solitary aftermath ("Alone ...")
            act_raw_here = str(b.get("action_summary") or "")
            cur_live_cast = [c for c in all_sc_cast if c not in departed_cids]
            is_alone_beat = bool(re.search(r"\balone\b", act_raw_here, re.I)) and len(b.get("characters_present") or []) == 1
            if is_alone_beat:
                sole_c = str((b.get("characters_present") or [""])[0]).strip()
                if sole_c:
                    for c_other in all_sc_cast:
                        if c_other != sole_c:
                            departed_cids.add(c_other)
                    cur_live_cast = [sole_c]
            b["scene_cast"] = list(cur_live_cast)

            loc_id = str(b.get("location") or "LOC_SET").strip()
            chapter_id = str(b.get("chapter_id") or "CH01").strip()
            scene_id = str(b.get("scene_id") or chapter_id).strip()
            framing = str(b.get("framing") or "Medium Shot").strip()
            craft = str(b.get("shot_craft") or "").strip().lower()
            is_insert = (
                "insert" in framing.lower()
                or craft in ("macro_prop_insert", "overhead_90_tabletop", "tactical_prop_isolation_insert")
                or b.get("cutaway_type") == "prop_insert"
            )

            # 1) Sanitize self-moving prop physics on all character beats
            if not is_insert:
                if b.get("action_summary"):
                    b["action_summary"] = sanitize_character_shot_prop_physics(str(b["action_summary"]))
                if b.get("pre_action"):
                    b["pre_action"] = sanitize_character_shot_prop_physics(str(b["pre_action"]))
                b["prop_at_rest_in_dialogue"] = True

            blk = dict(b.get("blocking") or {}) if isinstance(b.get("blocking"), Mapping) else {}
            postures = dict(blk.get("postures") or {}) if isinstance(blk.get("postures"), Mapping) else {}
            for sc_seated in seated_cids:
                if postures.get(sc_seated) in (None, "", _spatial.POSTURE_LEANING):
                    postures[sc_seated] = _spatial.POSTURE_SEATED
            if postures:
                blk["postures"] = postures

            in_frame = [str(c) for c in (blk.get("in_frame") or b.get("characters_present") or []) if str(c) and str(c) in cur_live_cast]
            if not in_frame and not is_insert:
                in_frame = [str(c) for c in (b.get("characters_present") or []) if str(c) and str(c) in cur_live_cast]
            beat_cids = [str(c) for c in (b.get("characters_present") or []) if str(c) and str(c) in cur_live_cast]
            dlg = str(b.get("dialogue") or "").strip()
            vo_txt = str(b.get("voiceover_text") or "").strip()
            has_spoken_dlg = bool(dlg) and not bool(b.get("offscreen_narrator"))

            # 2) Fix empty-plate scene opener (`loc_i == 0`) when characters are actually described in the opening beat
            if loc_i == 0 and not is_insert and len(in_frame) < min(3, len(cur_live_cast)) and (beat_cids or cur_live_cast):
                seed_cast: List[str] = []
                for sc_s in seated_cids:
                    if sc_s in cur_live_cast and sc_s not in seed_cast:
                        seed_cast.append(sc_s)
                for bc in [*beat_cids, *cur_live_cast]:
                    if bc in cur_live_cast and bc not in seed_cast:
                        seed_cast.append(bc)
                    if len(seed_cast) >= 3:
                        break
                in_frame = seed_cast[:3]
                framing = "Wide Shot"
                b["framing"] = framing
                b["shot_craft"] = "establishing_wide_master"
                b["camera_craft_v4"] = "establishing_wide_master"
                b["continuity_role"] = "scene_establish"
                b["lens_mm"] = 28
                b["lead_face_required"] = False
                b["primary_character_id"] = in_frame[0]
                b["camera_angle"] = (
                    f"28mm locked-off deep-focus wide master on the viewer side of the 180-degree axis establishing "
                    f"room geography and {', '.join(_human_label(c, char_names) for c in in_frame)} on their marks"
                )
                blk["tier"] = "wide"
                blk["in_frame"] = list(in_frame)
                blk["z_depth"] = {
                    c: ("mid" if idx_z == 0 else ("fore" if idx_z == 1 else "bg"))
                    for idx_z, c in enumerate(in_frame)
                }

            # 3) Multi-person K2 staging: ban isolated 1-person blank-wall singles & flat 2-shots; use 3-person Masters + Complementary Reverse OTS!
            spk_cid = str(b.get("speaker_id") or b.get("primary_character_id") or (in_frame[0] if in_frame else "")).strip()
            if spk_cid and spk_cid not in cur_live_cast and cur_live_cast:
                spk_cid = in_frame[0] if in_frame else cur_live_cast[0]

            partner_cid, _, _ = _spatial.resolve_interlocutor_and_gaze(
                subject_cid=spk_cid or (cur_live_cast[0] if cur_live_cast else ""),
                beat=b,
                active_scene_cast=cur_live_cast or beat_cids,
                screen_sides=screen_sides,
            )

            if not is_insert and len(cur_live_cast) >= 2:
                if has_spoken_dlg:
                    dlg_turn_idx += 1

                # Upgrade any 1-person solo shot OR flat spoken 2-person Two-Shot in a dialogue duel into
                # either a 3-person Deep-Focus Ensemble Master (every 4th turn) or Complementary Reverse 50mm Dirty OTS!
                is_last_aftermath = (loc_i == len(sc_beats) - 1) and not has_spoken_dlg
                fl_now_check = str(b.get("framing") or "").lower()
                is_flat_spoken_twoshot = (
                    has_spoken_dlg
                    and len(in_frame) == 2
                    and str(b.get("shot_craft") or "") != "profile_two_shot_standoff"
                    and ("two-shot" in fl_now_check or "two shot" in fl_now_check or fl_now_check == "medium wide shot")
                    and "over-the-shoulder" not in fl_now_check
                )
                if (len(in_frame) == 1 or is_flat_spoken_twoshot) and partner_cid and not is_last_aftermath:
                    if len(cur_live_cast) >= 3 and (dlg_turn_idx % 4 == 0):
                        # 3-Person Deep-Focus K2 Ensemble Geography (includes seated anchor if present!)
                        trio: List[str] = [spk_cid, partner_cid]
                        for c_cand in [*seated_cids, *cur_live_cast]:
                            if c_cand in cur_live_cast and c_cand not in trio:
                                trio.append(c_cand)
                            if len(trio) >= 3:
                                break
                        in_frame = trio[:3]
                        framing = "Wide Shot"
                        b["framing"] = framing
                        b["shot_craft"] = "elevated_dialogue_geography"
                        b["camera_craft_v4"] = "establishing_wide_master"
                        b["lens_mm"] = 28
                        b["lip_visibility"] = "distant_wide" if has_spoken_dlg else "none"
                        b["lead_face_required"] = False
                        b["ots_shoulder_cid"] = ""
                        b.pop("on_camera_listener", None)
                        blk["tier"] = "wide"
                        blk["in_frame"] = list(in_frame)
                        blk["z_depth"] = {
                            c: ("mid" if i_z == 0 else ("fore" if i_z == 1 else "bg"))
                            for i_z, c in enumerate(in_frame)
                        }
                        b["camera_angle"] = (
                            f"28mm locked-off deep-focus three-person ensemble setup framing "
                            f"{', '.join(_human_label(c, char_names) for c in in_frame)} on their locked room marks"
                        )
                    else:
                        # Complementary 50mm Dirty OTS Pair (`OTS_spk_OVER_partner`)
                        in_frame = [spk_cid, partner_cid]
                        framing = "Over-the-Shoulder"
                        b["framing"] = framing
                        b["shot_craft"] = "dirty_ots_axis_pair"
                        b["camera_craft_v4"] = "dirty_ots_axis_pair"
                        b["lens_mm"] = 50
                        b["primary_character_id"] = spk_cid
                        b["ots_shoulder_cid"] = partner_cid
                        b["lip_visibility"] = "on_camera" if has_spoken_dlg else "none"
                        b.pop("on_camera_listener", None)
                        blk["tier"] = "ots"
                        blk["in_frame"] = list(in_frame)
                        blk["z_depth"] = {spk_cid: "mid", partner_cid: "fore"}
                        t_side = screen_sides.get(spk_cid, "left")
                        s_side = _spatial.opposite_side(t_side)
                        b["foreground_element"] = (
                            f"soft-focus foreground back shoulder and head of {_human_label(partner_cid, char_names)} "
                            f"anchored on screen-{s_side} (seen strictly from behind)"
                        )
                        b["camera_angle"] = (
                            f"50mm locked-off 180-degree axis dirty over-the-shoulder setup past "
                            f"{_human_label(partner_cid, char_names)}'s screen-{s_side} shoulder toward "
                            f"{_human_label(spk_cid, char_names)} on screen-{t_side}"
                        )

                # Prevent Empty-Armchair 2-Shots: in a room with a seated landmark character (Walter),
                # Wide / Medium-Wide shots must include the seated character (3-person ensemble), while 2-person visitor duels use 50mm Dirty OTS!
                live_seated = [sc for sc in seated_cids if sc in cur_live_cast]
                if live_seated and len(in_frame) == 2 and not any(sc in in_frame for sc in live_seated):
                    fl_cur = str(b.get("framing") or "").lower()
                    if ("wide" in fl_cur or "two-shot" in fl_cur or "two shot" in fl_cur) and "over-the-shoulder" not in fl_cur:
                        if loc_i in (0, len(sc_beats) - 1) or (dlg_turn_idx % 4 == 1):
                            sc_anchor = live_seated[0]
                            in_frame = [in_frame[0], in_frame[1], sc_anchor]
                            framing = "Wide Shot"
                            b["framing"] = framing
                            b["shot_craft"] = "elevated_dialogue_geography" if has_spoken_dlg else "establishing_wide_master"
                            b["lens_mm"] = 28
                            b["lip_visibility"] = "distant_wide" if has_spoken_dlg else "none"
                            b["lead_face_required"] = False
                            b["ots_shoulder_cid"] = ""
                            blk["tier"] = "wide"
                            blk["in_frame"] = list(in_frame)
                            blk["z_depth"] = {in_frame[0]: "fore", in_frame[1]: "mid", sc_anchor: "bg"}
                            b["camera_angle"] = (
                                f"28mm locked-off deep-focus ensemble wide angle framing "
                                f"{', '.join(_human_label(c, char_names) for c in in_frame)} with "
                                f"{_human_label(sc_anchor, char_names)} seated in the armchair"
                            )
                        else:
                            # Convert flat visitor 2-shot into tight 50mm Complementary Dirty OTS across visitor axis
                            tgt_c = spk_cid if spk_cid in in_frame else in_frame[0]
                            shd_c = next((c for c in in_frame if c != tgt_c), partner_cid)
                            in_frame = [tgt_c, shd_c]
                            framing = "Over-the-Shoulder"
                            b["framing"] = framing
                            b["shot_craft"] = "dirty_ots_axis_pair"
                            b["lens_mm"] = 50
                            b["primary_character_id"] = tgt_c
                            b["ots_shoulder_cid"] = shd_c
                            blk["tier"] = "ots"
                            blk["in_frame"] = list(in_frame)
                            blk["z_depth"] = {tgt_c: "mid", shd_c: "fore"}
                            t_side = screen_sides.get(tgt_c, "left")
                            s_side = _spatial.opposite_side(t_side)
                            b["foreground_element"] = (
                                f"soft-focus foreground back shoulder and head of {_human_label(shd_c, char_names)} "
                                f"on screen-{s_side} (seen strictly from behind)"
                            )
                            b["camera_angle"] = (
                                f"50mm locked-off 180-degree axis dirty over-the-shoulder setup past "
                                f"{_human_label(shd_c, char_names)}'s screen-{s_side} shoulder toward "
                                f"{_human_label(tgt_c, char_names)} on screen-{t_side}"
                            )

                # 4) Mouth / Lip-Sync Moderation: break >= 2 consecutive `on_camera` mouth-talking shots using Route-A Back-of-Speaker Listener OTS!
                cur_lip = str(b.get("lip_visibility") or ("on_camera" if has_spoken_dlg else "none")).strip().lower()
                is_turn = bool(b.get("is_scene_turn") or b.get("is_climax_closeup"))
                if has_spoken_dlg and cur_lip == "on_camera":
                    on_lip_run += 1
                elif has_spoken_dlg:
                    on_lip_run = 0

                if (
                    has_spoken_dlg
                    and on_lip_run >= 2
                    and not is_turn
                    and partner_cid
                    and partner_cid != spk_cid
                    and loc_i >= 2
                ):
                    cand_listener_slot = f"OTS_{partner_cid}_OVER_{spk_cid}"
                    if cand_listener_slot != prev_canon_slot:
                        # Hold camera on Listener's silent reacting face past Speaker's blurred foreground shoulder (`back_of_speaker`)!
                        in_frame = [partner_cid, spk_cid]
                        framing = "Over-the-Shoulder"
                        b["framing"] = framing
                        b["shot_craft"] = "ots_listener_reaction"
                        b["camera_craft_v4"] = "dirty_ots_axis_pair"
                        b["continuity_role"] = "listener_reaction_ots"
                        b["lens_mm"] = 50
                        b["primary_character_id"] = partner_cid
                        b["on_camera_listener"] = partner_cid
                        b["ots_shoulder_cid"] = spk_cid
                        b["lip_visibility"] = "back_of_speaker"
                        b["speaker_in_frame"] = True
                        b["lead_face_required"] = False
                        blk["tier"] = "ots"
                        blk["in_frame"] = list(in_frame)
                        blk["z_depth"] = {partner_cid: "mid", spk_cid: "fore"}
                        t_side = screen_sides.get(partner_cid, "left")
                        s_side = _spatial.opposite_side(t_side)
                        b["foreground_element"] = (
                            f"soft-focus foreground back shoulder and neck of {_human_label(spk_cid, char_names)} "
                            f"on screen-{s_side} (seen strictly from behind, mouth unseen)"
                        )
                        b["camera_angle"] = (
                            f"50mm locked-off over-the-shoulder reaction angle past {_human_label(spk_cid, char_names)}'s "
                            f"screen-{s_side} shoulder holding sharp focus on {_human_label(partner_cid, char_names)}'s "
                            f"silent reacting face on screen-{t_side}"
                        )
                        on_lip_run = 0
                    elif len(cur_live_cast) >= 3:
                        # If listener OTS would jump-cut on the exact previous camera, pull out to 28mm 3-Person Ensemble Geography (`distant_wide`)!
                        trio_rel: List[str] = [spk_cid, partner_cid]
                        for c_cand in [*seated_cids, *cur_live_cast]:
                            if c_cand in cur_live_cast and c_cand not in trio_rel:
                                trio_rel.append(c_cand)
                            if len(trio_rel) >= 3:
                                break
                        in_frame = trio_rel[:3]
                        framing = "Wide Shot"
                        b["framing"] = framing
                        b["shot_craft"] = "elevated_dialogue_geography"
                        b["camera_craft_v4"] = "establishing_wide_master"
                        b["lens_mm"] = 28
                        b["lip_visibility"] = "distant_wide"
                        b["lead_face_required"] = False
                        b["ots_shoulder_cid"] = ""
                        b.pop("on_camera_listener", None)
                        blk["tier"] = "wide"
                        blk["in_frame"] = list(in_frame)
                        blk["z_depth"] = {
                            c: ("mid" if i_z == 0 else ("fore" if i_z == 1 else "bg"))
                            for i_z, c in enumerate(in_frame)
                        }
                        b["camera_angle"] = (
                            f"28mm locked-off deep-focus three-person ensemble setup framing "
                            f"{', '.join(_human_label(c, char_names) for c in in_frame)} on their locked room marks"
                        )
                        on_lip_run = 0

                # Prevent consecutive identical OTS setup jump-cuts when speaker changed or stayed
                cur_shd_chk = str(b.get("ots_shoulder_cid") or "").strip()
                cur_tgt_chk = str(b.get("primary_character_id") or (in_frame[0] if in_frame else "")).strip()
                if cur_shd_chk and cur_tgt_chk and f"OTS_{cur_tgt_chk}_OVER_{cur_shd_chk}" == prev_canon_slot:
                    # Flip to the complementary reverse OTS across the 180-degree axis!
                    rev_tgt, rev_shd = cur_shd_chk, cur_tgt_chk
                    in_frame = [rev_tgt, rev_shd]
                    b["primary_character_id"] = rev_tgt
                    b["ots_shoulder_cid"] = rev_shd
                    if has_spoken_dlg and rev_tgt != spk_cid:
                        b["on_camera_listener"] = rev_tgt
                        b["lip_visibility"] = "back_of_speaker"
                        b["shot_craft"] = "ots_listener_reaction"
                        b["lead_face_required"] = False
                    else:
                        b.pop("on_camera_listener", None)
                        b["lip_visibility"] = "on_camera" if has_spoken_dlg else "none"
                        b["shot_craft"] = "dirty_ots_axis_pair"
                    blk["tier"] = "ots"
                    blk["in_frame"] = list(in_frame)
                    blk["z_depth"] = {rev_tgt: "mid", rev_shd: "fore"}
                    t_side_f = screen_sides.get(rev_tgt, "left")
                    s_side_f = _spatial.opposite_side(t_side_f)
                    b["foreground_element"] = (
                        f"soft-focus foreground back shoulder and head of {_human_label(rev_shd, char_names)} "
                        f"on screen-{s_side_f} (seen strictly from behind)"
                    )
                    b["camera_angle"] = (
                        f"50mm locked-off 180-degree axis dirty over-the-shoulder counter-angle past "
                        f"{_human_label(rev_shd, char_names)}'s screen-{s_side_f} shoulder toward "
                        f"{_human_label(rev_tgt, char_names)} on screen-{t_side_f}"
                    )

                # 5) Asymmetric Vertical Power Geometry (*The K2* §2.1) when one OTS participant is seated and the other is standing
                shd_now = str(b.get("ots_shoulder_cid") or "").strip()
                tgt_now = str(b.get("primary_character_id") or (in_frame[0] if in_frame else "")).strip()
                if shd_now and tgt_now and shd_now != tgt_now and "over-the-shoulder" in str(b.get("framing") or "").lower():
                    tgt_p = postures.get(tgt_now, _spatial.POSTURE_STANDING)
                    shd_p = postures.get(shd_now, _spatial.POSTURE_STANDING)
                    t_side = screen_sides.get(tgt_now, "left")
                    s_side = _spatial.opposite_side(t_side)
                    if tgt_p == _spatial.POSTURE_SEATED and shd_p != _spatial.POSTURE_SEATED:
                        b["shot_craft"] = (
                            "ots_listener_reaction"
                            if b.get("lip_visibility") == "back_of_speaker"
                            else "asymmetric_vertical_power_ots"
                        )
                        b["camera_angle"] = (
                            f"50mm locked-off 15-degree high-angle dirty over-the-shoulder setup looking down past "
                            f"standing {_human_label(shd_now, char_names)}'s screen-{s_side} shoulder onto "
                            f"{_human_label(tgt_now, char_names)} seated upright in the padded armchair on screen-{t_side}"
                        )
                    elif tgt_p != _spatial.POSTURE_SEATED and shd_p == _spatial.POSTURE_SEATED:
                        b["shot_craft"] = (
                            "ots_listener_reaction"
                            if b.get("lip_visibility") == "back_of_speaker"
                            else "asymmetric_vertical_power_ots"
                        )
                        b["camera_angle"] = (
                            f"50mm locked-off 12-degree low-angle dirty over-the-shoulder setup looking up past "
                            f"seated {_human_label(shd_now, char_names)}'s lower screen-{s_side} shoulder toward "
                            f"standing {_human_label(tgt_now, char_names)} on screen-{t_side}"
                        )

            # 6) Enforce 100% Zero Zoom-In (generation + post-production)
            b["camera_motion"] = "static"
            b["camera_move"] = "static"
            b["post_camera_motion"] = "static"
            b["subpixel_move"] = "static"
            b["lock_static_camera"] = True
            b["force_native_camera_motion"] = False
            b["allow_camera_motion"] = False
            b.pop("allow_post_zoom", None)
            b.pop("intentional_camera_motion", None)
            if str(b.get("shot_craft") or "") in ("dolly_push_in_realization", "motivated_dolly_or_pullback"):
                b["shot_craft"] = "dirty_ots_axis_pair" if b.get("ots_shoulder_cid") else "reaction_landing_hold"
            b["camera_angle"] = _clean_static_angle_text(str(b.get("camera_angle") or ""))

            # Update gaze polarity cleanly for current primary character
            prim_final = str(b.get("primary_character_id") or (in_frame[0] if in_frame else "")).strip()
            if prim_final and not is_insert:
                _, gaze_locked, _ = _spatial.resolve_interlocutor_and_gaze(
                    subject_cid=prim_final,
                    beat=b,
                    active_scene_cast=all_sc_cast or in_frame,
                    screen_sides=screen_sides,
                    look_room_grammar=str(b.get("look_room_grammar") or ""),
                )
                b["gaze"] = gaze_locked

            # 7) Canonical Multi-Camera Setup Keyframe Override (`canonical_kf_override`)
            has_enter_exit = any(
                isinstance(ev, Mapping) and str(ev.get("type") or ev.get("event") or "").lower() in ("enter", "exit")
                for ev in (b.get("scene_events") or [])
            )
            if is_insert and not in_frame and not has_spoken_dlg and not vo_txt:
                cur_trim = b.get("target_trim_duration_s")
                try:
                    trim_val = float(cur_trim) if cur_trim is not None else MAX_STATIC_PROP_INSERT_TRIM_S
                except (TypeError, ValueError):
                    trim_val = MAX_STATIC_PROP_INSERT_TRIM_S
                capped_trim = min(trim_val, MAX_STATIC_PROP_INSERT_TRIM_S)
                b["target_trim_duration_s"] = capped_trim
                b["needed_duration_s"] = capped_trim
                b["estimated_screen_s"] = capped_trim
            if not is_insert and in_frame:
                shd_slot = str(b.get("ots_shoulder_cid") or "").strip()
                if shd_slot and prim_final and shd_slot != prim_final:
                    canon_slot = f"OTS_{prim_final}_OVER_{shd_slot}"
                    t_nm = _human_label(prim_final, char_names)
                    s_nm = _human_label(shd_slot, char_names)
                    t_p_lbl = "seated upright in the armchair" if postures.get(prim_final) == _spatial.POSTURE_SEATED else "standing poised"
                    b["opening_state"] = (
                        f"{t_nm} is {t_p_lbl} in sharp focus facing across the axis past {s_nm}'s soft-focus foreground "
                        f"back shoulder, mouth naturally closed, hands out of frame."
                    )
                elif len(in_frame) >= 3:
                    ordered_3 = sorted(in_frame[:3], key=lambda c: (0 if screen_sides.get(c) == "left" else 1, c))
                    canon_slot = "MASTER3_" + "_".join(ordered_3)
                    in_frame = ordered_3
                    blk["tier"] = "wide"
                    b["characters_present"] = list(ordered_3)
                    b["lead_face_required"] = False
                    if spk_cid and spk_cid in ordered_3:
                        prim_final = spk_cid
                    else:
                        prim_final = ordered_3[0]
                    seat_notes = [
                        f"{_human_label(c, char_names)} seated upright in the armchair"
                        for c in ordered_3
                        if postures.get(c) == _spatial.POSTURE_SEATED
                    ]
                    stand_notes = [
                        f"{_human_label(c, char_names)} standing on mark"
                        for c in ordered_3
                        if postures.get(c) != _spatial.POSTURE_SEATED
                    ]
                    b["opening_state"] = (
                        "Ensemble positioned on locked room marks before the line: "
                        + ", ".join([*seat_notes, *stand_notes])
                        + ", mouths naturally closed, hands still."
                    )
                elif len(in_frame) == 2:
                    c_l = next((c for c in in_frame if screen_sides.get(c) == "left"), in_frame[0])
                    c_r = next((c for c in in_frame if c != c_l), in_frame[-1])
                    canon_slot = f"TWO_{c_l}_{c_r}"
                    if spk_cid and spk_cid in in_frame:
                        prim_final = spk_cid
                    else:
                        prim_final = in_frame[0]
                else:
                    prim_final = in_frame[0]
                    canon_slot = f"SOLO_{in_frame[0]}_{screen_sides.get(in_frame[0], 'left').upper()}"

                b["primary_character_id"] = prim_final
                focus_for_gaze = str(b.get("on_camera_listener") or prim_final).strip()
                if focus_for_gaze:
                    _, gaze_locked2, _ = _spatial.resolve_interlocutor_and_gaze(
                        subject_cid=focus_for_gaze,
                        beat=b,
                        active_scene_cast=all_sc_cast or in_frame,
                        screen_sides=screen_sides,
                        look_room_grammar=str(b.get("look_room_grammar") or ""),
                    )
                    b["gaze"] = gaze_locked2

                if has_enter_exit and loc_i > 0:
                    canon_slot += f"__EV_{b.get('beat_id')}"

                b["canonical_setup_slot"] = canon_slot
                prev_canon_slot = canon_slot
                b["canonical_kf_override"] = _build_canonical_kf_override(
                    loc_id=loc_id,
                    scene_id=scene_id,
                    slot_name=canon_slot,
                    in_frame=in_frame,
                    postures=postures,
                    bible_char_map=bible_char_map,
                    chapter_id=chapter_id,
                )

            blk["in_frame"] = list(in_frame)
            blk["present"] = list(cur_live_cast)
            blk["scene_cast"] = list(cur_live_cast)
            if b.get("ots_shoulder_cid"):
                blk["ots_shoulder_cid"] = str(b["ots_shoulder_cid"])
            else:
                blk.pop("ots_shoulder_cid", None)
            if in_frame:
                blk["screen_positions"] = {c: f"screen-{screen_sides.get(c, 'left')}" for c in all_sc_cast}
            if is_insert and not in_frame and not has_spoken_dlg and not vo_txt:
                cur_trim = b.get("target_trim_duration_s")
                try:
                    trim_val = float(cur_trim) if cur_trim is not None else MAX_STATIC_PROP_INSERT_TRIM_S
                except (TypeError, ValueError):
                    trim_val = MAX_STATIC_PROP_INSERT_TRIM_S
                capped_trim = min(trim_val, MAX_STATIC_PROP_INSERT_TRIM_S)
                b["target_trim_duration_s"] = capped_trim
                b["needed_duration_s"] = capped_trim
                b["estimated_screen_s"] = capped_trim
            if not is_insert and in_frame:
                b["action_summary"] = sanitize_video_action_for_in_frame(
                    str(b.get("action_summary") or ""),
                    in_frame=in_frame,
                    all_scene_cast=all_sc_cast,
                    bible_char_map=bible_char_map,
                    char_names=char_names,
                    primary_cid=str(b.get("primary_character_id") or in_frame[0]),
                    postures=postures,
                )
                b.pop("scene_entry_motivate", None)
                b.pop("scene_exit_motivate", None)
            b["blocking"] = blk
            expanded_beats.append(b)

            # Advance departed_cids AFTER this beat renders if exit events occurred on this beat
            for ev_x in (b.get("scene_events") or []):
                if isinstance(ev_x, Mapping) and str(ev_x.get("type") or ev_x.get("event") or "").lower() == "exit":
                    ex_cid = str(ev_x.get("character_id") or "").strip()
                    if ex_cid:
                        departed_cids.add(ex_cid)
            if re.search(r"\bturning\s+toward\s+the\s+elevator\s+hall\b|\bsteps?\s+out\s+into\s+the\s+corridor\b", act_raw_here, re.I):
                if spk_cid:
                    departed_cids.add(spk_cid)

            # 8) Optional Crisp `1.8s` Silent Reverse-Angle Reaction Cut after peak confrontation turns!
            nxt_b = sc_beats[loc_i + 1] if (loc_i + 1) < len(sc_beats) else None
            nxt_is_silent_on_partner = bool(
                nxt_b is not None
                and not str(nxt_b.get("dialogue") or "").strip()
                and partner_cid in (nxt_b.get("characters_present") or [])
            )
            raw_int = b.get("dramatic_intensity")
            try:
                int_val = float(raw_int) if isinstance(raw_int, (int, float)) and not isinstance(raw_int, bool) else 2.0
                if 0.0 < int_val <= 1.0:
                    int_val *= 5.0
            except (TypeError, ValueError):
                int_val = 2.0
            is_high_stakes_line = (
                has_spoken_dlg
                and str(b.get("lip_visibility") or "on_camera") == "on_camera"
                and (bool(b.get("is_scene_turn")) or int_val >= 4.0)
                and len(dlg.split()) >= 7
                and bool(partner_cid)
                and partner_cid != spk_cid
                and not nxt_is_silent_on_partner
                and rx_inserted_in_scene < max_rx_per_scene
            )
            if is_high_stakes_line:
                rx_inserted_in_scene += 1
                rx = copy.deepcopy(b)
                base_bid = str(b.get("beat_id") or f"B{loc_i+1:03d}")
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
                rx["offscreen_narrator"] = False
                rx["audio_mode"] = "SILENT_ACTION"
                rx["is_scene_turn"] = False
                rx["duration_s"] = 4
                rx["target_trim_duration_s"] = 1.8
                rx["needed_duration_s"] = 1.8
                rx["estimated_screen_s"] = 1.8
                rx["continuity_role"] = "reverse_reaction_cut"
                rx["shot_craft"] = "reaction_landing_hold"
                rx["camera_craft_v4"] = "dirty_ots_axis_pair"
                rx["framing"] = "Over-the-Shoulder"
                rx["lens_mm"] = 50
                rx["primary_character_id"] = partner_cid
                rx["ots_shoulder_cid"] = spk_cid
                rx["lip_visibility"] = "none"
                rx["lead_face_required"] = False
                rx.pop("on_camera_listener", None)
                rx["characters_present"] = [partner_cid, spk_cid]
                t_side_rx = screen_sides.get(partner_cid, "left")
                s_side_rx = _spatial.opposite_side(t_side_rx)
                rx["gaze"] = f"looking screen-{s_side_rx}"
                p_nm_rx = _human_label(partner_cid, char_names)
                s_nm_rx = _human_label(spk_cid, char_names)
                p_post_rx = postures.get(partner_cid, _spatial.POSTURE_STANDING)
                s_post_rx = postures.get(spk_cid, _spatial.POSTURE_STANDING)
                if p_post_rx == _spatial.POSTURE_SEATED and s_post_rx != _spatial.POSTURE_SEATED:
                    rx["camera_angle"] = (
                        f"50mm locked-off 15-degree high-angle dirty over-the-shoulder setup looking down past "
                        f"standing {s_nm_rx}'s screen-{s_side_rx} shoulder onto {p_nm_rx} seated upright in the padded armchair on screen-{t_side_rx}"
                    )
                elif p_post_rx != _spatial.POSTURE_SEATED and s_post_rx == _spatial.POSTURE_SEATED:
                    rx["camera_angle"] = (
                        f"50mm locked-off 12-degree low-angle dirty over-the-shoulder setup looking up past "
                        f"seated {s_nm_rx}'s lower screen-{s_side_rx} shoulder toward standing {p_nm_rx} on screen-{t_side_rx}"
                    )
                else:
                    rx["camera_angle"] = (
                        f"50mm locked-off 180-degree axis dirty over-the-shoulder reaction counter-angle past "
                        f"{s_nm_rx}'s screen-{s_side_rx} shoulder onto {p_nm_rx}'s silent reacting face on screen-{t_side_rx}"
                    )
                rx["foreground_element"] = (
                    f"soft-focus foreground back shoulder and head of {s_nm_rx} on screen-{s_side_rx} (seen strictly from behind)"
                )
                rx_slot = f"OTS_{partner_cid}_OVER_{spk_cid}"
                rx["canonical_setup_slot"] = rx_slot
                prev_canon_slot = rx_slot
                rx_p_lbl = "seated upright in the armchair" if p_post_rx == _spatial.POSTURE_SEATED else "standing poised"
                rx["opening_state"] = (
                    f"{p_nm_rx} is {rx_p_lbl} in sharp focus facing across the axis past {s_nm_rx}'s soft-focus foreground "
                    f"back shoulder, mouth naturally closed, hands out of frame."
                )
                rx["action_summary"] = (
                    f"{p_nm_rx} holds steady eye contact across the axis in tense silence, absorbing the words with "
                    f"subtle jaw tension and composed expression, lips resting completely closed."
                )
                rx_blk = copy.deepcopy(blk)
                rx_blk["tier"] = "ots"
                rx_blk["in_frame"] = [partner_cid, spk_cid]
                rx_blk["ots_shoulder_cid"] = spk_cid
                rx_blk["z_depth"] = {partner_cid: "mid", spk_cid: "fore"}
                rx["blocking"] = rx_blk
                rx["canonical_kf_override"] = _build_canonical_kf_override(
                    loc_id=loc_id,
                    scene_id=scene_id,
                    slot_name=rx_slot,
                    in_frame=[partner_cid, spk_cid],
                    postures=postures,
                    bible_char_map=bible_char_map,
                    chapter_id=chapter_id,
                )
                expanded_beats.append(rx)

    beats[:] = expanded_beats


def audit_cinema_staging_v2(
    shots: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Mechanically verify zero-zoom, prop-at-rest, mouth-ratio discipline, and multi-camera setup reuse."""
    if not shots or (bible is not None and not enabled(bible)):
        return []

    findings: List[Dict[str, Any]] = []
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
                "detail": f"on_camera lip shots = {on_lip_count}/{len(shots)} ({on_lip_count/len(shots):.0%}) > 58%",
            }
        )
    if char_shots >= 8 and len(unique_kfs) > int(char_shots * 0.80):
        findings.append(
            {
                "code": "CS2_LOW_CAMERA_SETUP_REUSE",
                "severity": "WARN",
                "shot_id": "ALL",
                "detail": f"unique setup keyframes = {len(unique_kfs)}/{char_shots} character shots",
            }
        )
    return findings
