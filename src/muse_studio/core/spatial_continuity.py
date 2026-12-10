"""Spatial, Ensemble & Cut-to-Cut Continuity Engine (`spatial_continuity_v1`).

Closes seven root-cause continuity defect classes proven across 480 production shots:
1. 180-degree eyeline vs screen-side polarity self-contradictions (`SPATIAL_EYELINE_POLARITY_CONFLICT`).
2. Same-side off-screen gaze targets & own-side wall closures (`SPATIAL_SAME_SIDE_OFFSCREEN_TARGET`).
3. Per-shot `idx % 4` wall-teleportation replaced by deterministic `(location, side, depth)` landmark locking.
4. Multi-person room "solo amnesia" (`Wide`/`Medium Wide` shots dropping co-present cast, or 3-4 consecutive
   solo singles erasing everyone else from the room -> `SPATIAL_SOLO_WIDE_IN_GROUP_SCENE`,
   `SPATIAL_GROUP_SOLO_RUN_EXCEEDED`, `SPATIAL_ENSEMBLE_CAST_ORPHANED`).
5. Unbound `Over-the-Shoulder` shots missing `ots_shoulder_cid` (`SPATIAL_OTS_MISSING_SHOULDER_ID`).
6. Unmotivated standing/sitting flip-flops across adjacent cuts (`SPATIAL_POSTURE_FLIP_UNMOTIVATED`) via a
   cumulative per-scene posture state machine (`standing`, `seated`, `leaning`, `kneeling`).
7. Near-zero camera-setup reuse (`159/160` unique keyframes) replaced by canonical per-scene camera setup keys
   that invalidate only on real visual state changes (cast, marks, posture, wardrobe, time_of_day, props).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "spatial_continuity_v1"

POSTURE_STANDING = "standing"
POSTURE_SEATED = "seated"
POSTURE_LEANING = "leaning"
POSTURE_KNEELING = "kneeling"

_SIT_TRANSITION_RE = re.compile(
    r"\b(?:sits?\s+down|settles?\s+(?:into|onto)\s+(?:the\s+)?(?:chair|stool|bench|seat|booth|couch|sofa)|"
    r"sinks?\s+(?:into|onto)\s+(?:the\s+)?(?:chair|stool|bench|seat|booth)|takes?\s+a\s+seat|"
    r"drops?\s+onto\s+(?:the\s+)?(?:stool|chair|bench))\b",
    re.I,
)
_SEATED_STATIC_RE = re.compile(
    r"\b(?:seated|sitting|sits\s+(?:at|on|beside|behind|across|in)\b|perched\s+on\s+(?:the\s+)?stool|"
    r"(?:upright\s+)?in\s+(?:his|her|their|the)\s+(?:[\w-]+\s+){0,3}(?:armchair|wheelchair|recliner|chair|stool|booth|seat|hospital\s+bed))\b",
    re.I,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[.;!?\n]+|\b(?:while|whereas)\b|,\s*(?:while|and)\s+(?=[A-Z])",
    re.I,
)
_STAND_TRANSITION_RE = re.compile(
    r"\b(?:stands?\s+up|rises?\s+(?:from|to\s+(?:his|her|their)\s+feet|slowly|abruptly)|"
    r"pushes?\s+back\s+from\s+the\s+(?:table|desk|bench)\s+and\s+stands|gets?\s+to\s+(?:his|her|their)\s+feet|"
    r"steps?\s+(?:forward|across|toward|up|in|into|out)|walks?\s+(?:in|into|across|over|toward|out|away)|"
    r"strides?\s+(?:in|into|across|forward|toward|out))\b",
    re.I,
)
_KNEEL_RE = re.compile(r"\b(?:kneels?|kneeling|crouches?|crouching|squats?|squatting)\b", re.I)
_LEAN_RE = re.compile(
    r"\b(?:leans?\s+(?:against|on|over)|leaning\s+(?:against|on|over)|braced\s+against)\b",
    re.I,
)
_LANDMARK_SIDE_RE = re.compile(r"\bscreen[- ](left|right)\b", re.I)
_LANDMARK_HEAD_RE = re.compile(
    r"^(.*?)\s+(?:sit|sits|stand|stands|is|are|lies|lie|runs|run|rests|hangs|leans|waits)\b",
    re.I,
)
_SAME_SIDE_ANCHOR_RE = re.compile(
    r"\bon\s+screen-(left|right)\b[^.;]{0,120}?\bangled\s+toward\b[^.;]{0,80}?\boff-screen\s+(left|right)\b",
    re.I,
)


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """True when `world_rules.spatial_continuity_v1` is True, or implicitly when `cinematic_camera_v2` is True
    unless `spatial_continuity_v1` is explicitly set to `False`."""
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    if not isinstance(wr, Mapping):
        return False
    if wr.get(FLAG) is False:
        return False
    return bool(wr.get(FLAG) is True or wr.get("cinematic_camera_v2") is True)


def opposite_side(side: str) -> str:
    return "right" if str(side).lower().replace("screen-", "") == "left" else "left"


def deterministic_zone_anchor(
    loc_id: str,
    side: str,
    margin_anchors: Sequence[str],
    *,
    set_facts: Sequence[str] = (),
) -> str:
    """Return ONE locked architectural/environmental anchor for `(loc_id, side)` across the entire scene.

    Eliminates `margin_anchors[idx % len(margin_anchors)]` which teleported the same stationary character
    across 4 different walls/pillars/booths on consecutive reverse shots in the same room.
    """
    norm_side = "right" if "right" in str(side).lower() else "left"
    for fact in set_facts or ():
        f_txt = str(fact or "").strip()
        if not f_txt:
            continue
        sides_found = {m.group(1).lower() for m in _LANDMARK_SIDE_RE.finditer(f_txt)}
        if sides_found == {norm_side}:
            m_head = _LANDMARK_HEAD_RE.match(f_txt)
            if m_head and m_head.group(1).strip():
                cand = m_head.group(1).strip(" ,.;:")
                if 4 <= len(cand) <= 64:
                    return cand[0].lower() + cand[1:]
    if not margin_anchors:
        return "solid architectural wall"
    digest = hashlib.sha256(f"{loc_id}|{norm_side}".encode("utf-8")).digest()
    pick_idx = digest[0] % len(margin_anchors)
    if norm_side == "right" and len(margin_anchors) >= 2:
        left_idx = hashlib.sha256(f"{loc_id}|left".encode("utf-8")).digest()[0] % len(margin_anchors)
        if pick_idx == left_idx:
            pick_idx = (pick_idx + 1) % len(margin_anchors)
    return str(margin_anchors[pick_idx])


def resolve_interlocutor_and_gaze(
    *,
    subject_cid: str,
    beat: Mapping[str, Any],
    active_scene_cast: Sequence[str],
    screen_sides: Mapping[str, str],
    look_room_grammar: str = "",
) -> Tuple[str, str, str]:
    """Resolve `(target_partner_cid, gaze_str, target_effective_side)` for `subject_cid` without polarity conflicts.

    Guarantees:
    - Under `short_sided_tension`, the actor intentionally faces their near frame edge (`screen-left -> looking screen-left`).
    - Under normal 180-degree grammar, an actor on `screen-left` ALWAYS faces `looking screen-right` across the axis,
      and an actor on `screen-right` ALWAYS faces `looking screen-left` across the axis.
    - Prefers `addressee` / `speaker` on the opposite side of the axis; if the active addressee shares a screen half
      in a 3-5 person ensemble, still orients the camera-relative eyeline inward across the open look-room half (`opposite_side(subj_side)`),
      never outward into the subject's own behind-the-back frame edge.
    """
    subj_side = str(screen_sides.get(subject_cid) or "left").lower().replace("screen-", "")
    if subj_side not in ("left", "right"):
        subj_side = "left"
    opp_side = opposite_side(subj_side)

    if str(look_room_grammar or "").strip() == "short_sided_tension":
        short_gaze = f"looking screen-{subj_side}"
        partner_ss = _pick_best_partner(subject_cid, beat, active_scene_cast, screen_sides, prefer_side=opp_side)
        return partner_ss, short_gaze, opp_side

    partner_cid = _pick_best_partner(subject_cid, beat, active_scene_cast, screen_sides, prefer_side=opp_side)
    # Standard 180-degree cinema look-room invariant: subject on screen-left looks screen-right; screen-right looks screen-left.
    gaze_str = f"looking screen-{opp_side}"
    return partner_cid, gaze_str, opp_side


def _pick_best_partner(
    subject_cid: str,
    beat: Mapping[str, Any],
    active_scene_cast: Sequence[str],
    screen_sides: Mapping[str, str],
    *,
    prefer_side: str,
) -> str:
    addr = str(beat.get("addressee") or beat.get("addressee_id") or "").strip()
    spk = str(beat.get("speaker_id") or beat.get("speaker") or "").strip()
    others = [str(c) for c in active_scene_cast if str(c) and str(c) != subject_cid]
    if not others:
        return ""
    # 1) Explicit conversational partner on the opposite side of the 180-degree line
    for cand in (addr, spk):
        if cand and cand in others and screen_sides.get(cand) == prefer_side:
            return cand
    # 2) Any active scene partner on the opposite side of the 180-degree line
    for cand in others:
        if screen_sides.get(cand) == prefer_side:
            return cand
    # 3) Fallback to explicit conversational partner even if sharing side in a 3+ group
    for cand in (addr, spk):
        if cand and cand in others:
            return cand
    return others[0]


def select_active_ensemble_subset(
    *,
    beat: Mapping[str, Any],
    active_scene_cast: Sequence[str],
    primary_cid: str,
    screen_sides: Mapping[str, str],
    disp_names: Mapping[str, str],
    last_seen_beat_idx: Mapping[str, int],
    cur_loc_i: int,
    target_count: int = 2,
) -> List[str]:
    """Select the `target_count` (`2` or `3`) most Dramatically & Spatially relevant characters in a multi-person scene.

    Fixes the `active_scene_cast[:2]` slicing bug that permanently starved characters 3..5 in 3-5 person rooms.
    Prioritizes:
    1. `primary_cid` (speaker or visual subject)
    2. Explicit `addressee` / opposite-side interlocutor
    3. Characters named in `action_summary`
    4. Least-recently-seen co-present witness in `active_scene_cast` (preventing ensemble cast orphaning).
    """
    active_list = [str(c) for c in active_scene_cast if str(c)]
    if not active_list:
        return [primary_cid] if primary_cid else []
    cap = max(1, min(int(target_count), len(active_list)))

    chosen: List[str] = []
    if primary_cid and primary_cid in active_list:
        chosen.append(primary_cid)

    partner_cid, _, _ = resolve_interlocutor_and_gaze(
        subject_cid=primary_cid or active_list[0],
        beat=beat,
        active_scene_cast=active_list,
        screen_sides=screen_sides,
    )
    if partner_cid and partner_cid in active_list and partner_cid not in chosen and len(chosen) < cap:
        chosen.append(partner_cid)

    act_txt = str(beat.get("action_summary") or "").strip()
    if act_txt and len(chosen) < cap:
        for cid in active_list:
            if cid in chosen:
                continue
            nm = str(disp_names.get(cid) or "").strip()
            if nm and len(nm) >= 3 and re.search(rf"\b{re.escape(nm)}\b", act_txt, re.I):
                chosen.append(cid)
                if len(chosen) >= cap:
                    break

    if len(chosen) < cap:
        # Pick least-recently-seen scene members first, preferring opposite side balance
        remaining = [c for c in active_list if c not in chosen]
        remaining.sort(key=lambda c: (last_seen_beat_idx.get(c, -1), active_list.index(c)))
        for cid in remaining:
            chosen.append(cid)
            if len(chosen) >= cap:
                break
    return chosen[:cap]


def infer_character_posture_step(
    text: str,
    char_label: str,
    prev_posture: str = POSTURE_STANDING,
    *,
    is_sole_actor: bool = False,
) -> Tuple[str, bool]:
    """Advance one character's posture state (`(new_posture, explicit_transition)`) from beat prose."""
    if not text:
        return prev_posture, False

    clauses = _CLAUSE_SPLIT_RE.split(text)
    relevant_chunks: List[str] = []
    if char_label and len(char_label) >= 2:
        pat = re.compile(rf"\b{re.escape(char_label)}\b", re.I)
        for cl in clauses:
            if pat.search(cl):
                relevant_chunks.append(cl)
    if not relevant_chunks and is_sole_actor:
        relevant_chunks = [text]
    if not relevant_chunks:
        return prev_posture, False

    probe = " . ".join(relevant_chunks)
    if _SIT_TRANSITION_RE.search(probe):
        return POSTURE_SEATED, True
    if _STAND_TRANSITION_RE.search(probe):
        return POSTURE_STANDING, True
    if _KNEEL_RE.search(probe):
        return POSTURE_KNEELING, (prev_posture != POSTURE_KNEELING)
    if _SEATED_STATIC_RE.search(probe):
        return POSTURE_SEATED, False
    if _LEAN_RE.search(probe) and prev_posture == POSTURE_STANDING:
        return POSTURE_LEANING, False
    return prev_posture, False


def track_scene_postures(
    sc_beats: Sequence[Dict[str, Any]],
    all_scene_cids: Sequence[str],
    disp_names: Mapping[str, str],
) -> List[Dict[str, str]]:
    """Track cumulative `{cid: posture}` across every beat of one scene.

    Includes Script Supervisor look-ahead: if a character's first posture cue in the scene is a static seated
    description (`seated across the desk`, `sitting at the booth`) with no prior stand/walk/enter verb in that scene,
    their initial posture at Beat 0 of the scene is seeded as `seated` so they never flip from standing to seated mid-scene.
    """
    current: Dict[str, str] = {str(c): POSTURE_STANDING for c in all_scene_cids if str(c)}
    for cid in list(current.keys()):
        lbl = str(disp_names.get(cid) or cid.removeprefix("CHAR_").title()).split()[0]
        pat = re.compile(rf"\b{re.escape(lbl)}\b", re.I) if len(lbl) >= 2 else None
        for b_scan in sc_beats:
            evs = b_scan.get("scene_events") or []
            if any(
                isinstance(ev, Mapping)
                and str(ev.get("character_id") or "") == cid
                and str(ev.get("type") or ev.get("event") or "").lower() == "enter"
                for ev in (evs if isinstance(evs, Sequence) else ())
            ):
                break
            blob_s = f"{b_scan.get('opening_state') or ''} {b_scan.get('action_summary') or ''}".strip()
            if not blob_s:
                continue
            b_cids_s = [str(c) for c in (b_scan.get("characters_present") or []) if str(c)]
            rel_clauses = [
                cl for cl in _CLAUSE_SPLIT_RE.split(blob_s)
                if (pat is not None and pat.search(cl)) or (len(b_cids_s) == 1 and b_cids_s[0] == cid)
            ]
            if not rel_clauses:
                continue
            rel_txt = " . ".join(rel_clauses)
            if _SIT_TRANSITION_RE.search(rel_txt) or _STAND_TRANSITION_RE.search(rel_txt):
                break
            if _SEATED_STATIC_RE.search(rel_txt):
                current[cid] = POSTURE_SEATED
                break

    per_beat: List[Dict[str, str]] = []
    for b in sc_beats:
        # Snapshot posture AT START of beat (`T=0` keyframe state) before mid-beat sit/stand transition completes,
        # unless `opening_state` itself already describes the new posture.
        open_txt = str(b.get("opening_state") or "").strip()
        act_txt = str(b.get("action_summary") or "").strip()
        b_cids = [str(c) for c in (b.get("characters_present") or []) if str(c)]
        if open_txt:
            for cid in list(current.keys()):
                lbl = str(disp_names.get(cid) or cid.removeprefix("CHAR_").title()).split()[0]
                p_open, _ = infer_character_posture_step(
                    open_txt,
                    lbl,
                    current[cid],
                    is_sole_actor=(len(b_cids) == 1 and b_cids[0] == cid),
                )
                current[cid] = p_open
        start_snapshot = dict(current)
        per_beat.append(start_snapshot)

        if act_txt:
            for cid in list(current.keys()):
                lbl = str(disp_names.get(cid) or cid.removeprefix("CHAR_").title()).split()[0]
                p_end, _ = infer_character_posture_step(
                    act_txt,
                    lbl,
                    current[cid],
                    is_sole_actor=(len(b_cids) == 1 and b_cids[0] == cid),
                )
                current[cid] = p_end
    return per_beat


def format_posture_lock_clause(
    in_frame: Sequence[str],
    postures: Mapping[str, str],
    disp_names: Mapping[str, str],
) -> str:
    """Concise T=0 posture continuity clause (`Posture continuity: Esther seated; Preston standing.`)."""
    bits: List[str] = []
    for cid in in_frame:
        cs = str(cid or "").strip()
        if not cs:
            continue
        pos = str(postures.get(cs) or "").strip()
        if pos in (POSTURE_SEATED, POSTURE_KNEELING, POSTURE_LEANING):
            lbl = str(disp_names.get(cs) or cs.removeprefix("CHAR_").replace("_", " ").title()).split()[0]
            bits.append(f"{lbl} remains {pos}")
        elif pos == POSTURE_STANDING and any(
            postures.get(str(o)) in (POSTURE_SEATED, POSTURE_KNEELING) for o in in_frame if str(o) != cs
        ):
            lbl = str(disp_names.get(cs) or cs.removeprefix("CHAR_").replace("_", " ").title()).split()[0]
            bits.append(f"{lbl} remains standing")
    if not bits:
        return ""
    return "Posture continuity: " + "; ".join(bits) + "."


def physical_camera_setup_slot(
    *,
    framing: str,
    shot_craft: str,
    in_frame: Sequence[str],
    visual_primary_cid: str,
    ots_shoulder_cid: str,
    screen_sides: Mapping[str, str],
) -> str:
    """Normalize equivalent prose craft names onto one physical camera setup slot per scene.

    Ensures e.g. `tight_single_clean_wall_anchor` and `shot_reverse_shot_counter` on the exact same character,
    framing, and screen side share one locked camera setup keyframe instead of minting drifting duplicates.
    """
    fl = str(framing or "").strip().lower()
    cl = str(shot_craft or "").strip().lower()
    cast = [str(c) for c in in_frame if str(c)]
    if not cast or "insert" in fl or cl in ("macro_prop_insert", "overhead_90_tabletop", "tactical_prop_isolation_insert"):
        return f"FACELESS_{cl.upper() or 'EMPTY'}"
    if ots_shoulder_cid and len(cast) >= 2:
        tgt = visual_primary_cid or cast[0]
        return f"OTS_{tgt}_OVER_{ots_shoulder_cid}"
    if len(cast) >= 3:
        return "ENSEMBLE3_" + "_".join(cast[:3])
    if len(cast) == 2:
        c_l = next((c for c in cast if screen_sides.get(c) == "left"), cast[0])
        c_r = next((c for c in cast if c != c_l), cast[-1])
        if "profile" in cl or ("two-shot" in fl and "wide" not in fl and "medium" not in fl):
            return f"PROFILE_TWO_{c_l}_{c_r}"
        if "wide" in fl and "medium" not in fl:
            return f"WIDE_MASTER_{c_l}_{c_r}"
        if cl in ("low_angle_authority", "low_angle_dominance"):
            return f"MWS_LOW_{visual_primary_cid}_{c_l}_{c_r}"
        if cl in ("high_angle_vulnerability", "high_angle_isolation", "elevated_dialogue_geography"):
            return f"MWS_HIGH_{c_l}_{c_r}"
        if "workbench" in cl:
            return f"MWS_BENCH_{visual_primary_cid}_{c_l}_{c_r}"
        return f"MWS_TWO_{c_l}_{c_r}"
    subj = cast[0]
    side = str(screen_sides.get(subj) or "left").upper()
    if "extreme close" in fl or "ecu" in fl:
        return f"ECU_SINGLE_{subj}_{side}"
    if "close" in fl and "medium" not in fl:
        return f"CU_SINGLE_{subj}_{side}"
    if "medium close" in fl or "mcu" in fl:
        return f"MCU_SINGLE_{subj}_{side}"
    if "wide" in fl:
        return f"WIDE_SOLO_{subj}_{side}"
    return f"MS_SINGLE_{subj}_{side}"


def compute_canonical_setup_key(
    *,
    scene_id: str,
    location: str,
    time_of_day: str,
    canonical_slot: str,
    in_frame: Sequence[str],
    visual_primary_cid: str,
    ots_shoulder_cid: str = "",
    lip_visibility: str = "",
    postures: Optional[Mapping[str, str]] = None,
    prop_visual_sig: str = "",
    has_enter_or_exit: bool = False,
    unique_beat_tag: str = "",
) -> str:
    """Compute a stable 16-hex camera setup cache key reusable across repeated shots of the same setup in a scene.

    Unlike beat-level `opening_state` hashing (which busted 98% of keyframes), this key only splits when:
    - scene / location / time_of_day changes,
    - camera setup slot (`WIDE_MASTER`, `TWO_SHOT`, `OTS_A_OVER_B`, `SINGLE_A`, etc.) changes,
    - `in_frame` cast, `visual_primary_cid`, `ots_shoulder_cid`, or `lip_visibility` changes,
    - a visible character's posture (`standing` vs `seated`) or visible prop signature changes,
    - or the beat is a dynamic entrance/departure/insert shot (`has_enter_or_exit` / `unique_beat_tag`).
    """
    ordered_cast = ",".join(str(c).strip() for c in in_frame if str(c).strip())
    posture_sig = ""
    if isinstance(postures, Mapping) and in_frame:
        posture_sig = ",".join(f"{c}:{postures.get(str(c), POSTURE_STANDING)}" for c in in_frame if str(c).strip())
    parts = [
        str(scene_id or "").strip(),
        str(location or "").strip(),
        str(time_of_day or "").strip().upper(),
        str(canonical_slot or "").strip().upper(),
        ordered_cast,
        str(visual_primary_cid or "").strip(),
        str(ots_shoulder_cid or "").strip(),
        str(lip_visibility or "").strip().lower(),
        posture_sig,
        str(prop_visual_sig or "").strip().lower(),
        str(unique_beat_tag or ("DYN" if has_enter_or_exit else "")).strip(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _is_wide_or_mws_non_insert(framing: str, shot_craft: str = "") -> bool:
    fl = str(framing or "").strip().lower()
    cl = str(shot_craft or "").strip().lower()
    if "insert" in fl or cl in (
        "architectural_establishing",
        "pillow_atmospheric_cutaway",
        "overhead_90_tabletop",
        "macro_prop_insert",
        "tactical_prop_isolation_insert",
    ):
        return False
    if "two-shot" in fl or "two shot" in fl or "group" in fl:
        return False
    return "wide" in fl


def audit_spatial_continuity(
    shots_or_beats: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Audit compiled shots or planned beats for cross-shot spatial & ensemble continuity defects.

    Returns structured findings:
        `{"source": "spatial_continuity", "class": CODE, "severity": "HARD"|"WARN", "shot_id", "beat_id", "finding"}`
    """
    if bible is not None and not enabled(bible):
        return []
    findings: List[Dict[str, Any]] = []
    if not shots_or_beats:
        return findings

    prev_scene_key: Optional[str] = None
    solo_run_ids: List[str] = []
    shots_since_seen: Dict[str, int] = {}
    prev_postures: Dict[str, str] = {}
    prev_action_txt: str = ""

    for idx, item in enumerate(shots_or_beats):
        if not isinstance(item, Mapping):
            continue
        sid = str(item.get("shot_id") or item.get("beat_id") or f"#{idx + 1}")
        bid = str(item.get("beat_id") or sid)
        blk = item.get("blocking") if isinstance(item.get("blocking"), Mapping) else {}
        sc_key = str(
            item.get("scene_id")
            or blk.get("scene")
            or f"{item.get('chapter_id') or 'CH01'}|{item.get('location') or 'LOC'}"
        )
        if sc_key != prev_scene_key:
            prev_scene_key = sc_key
            solo_run_ids.clear()
            shots_since_seen.clear()
            prev_postures.clear()
            prev_action_txt = ""

        present = list(blk.get("present") or blk.get("scene_cast") or item.get("scene_cast") or item.get("characters_present") or [])
        present = [str(c) for c in dict.fromkeys(present) if str(c)]
        in_frame = (
            [str(c) for c in (blk.get("in_frame") or []) if str(c)]
            if "in_frame" in blk
            else [str(c) for c in (item.get("characters_present") or []) if str(c)]
        )
        marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
        scr_pos = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), Mapping) else {}
        framing = str(item.get("framing") or "").strip()
        fr_low = framing.lower()
        craft = str(item.get("shot_craft") or "").strip().lower()

        def _side_of_char(cid: str) -> str:
            m_c = marks.get(cid)
            if isinstance(m_c, Mapping) and str(m_c.get("side") or "") in ("left", "right"):
                return str(m_c["side"])
            sp_c = str(scr_pos.get(cid) or "").lower().replace("screen-", "")
            return sp_c if sp_c in ("left", "right") else ""

        # 1) Eyeline vs screen-side polarity check (exempt locomotion threshold/cross shots & intra-bank ally turns)
        gaze = str(item.get("gaze") or "").strip().lower()
        look_room = str(item.get("look_room_grammar") or "").strip().lower()
        cont_role = str(item.get("continuity_role") or "").strip().lower()
        door_s_pol = str(blk.get("door_side") or "").strip().lower()
        exempt_polarity = cont_role in (
            "character_entrance",
            "character_cross",
            "character_exit",
            "intra_bank_dialogue",
        ) or (cont_role == "occupant_turn_reaction" and (not door_s_pol or f"screen-{door_s_pol}" in gaze))
        focus_cid = str(
            item.get("on_camera_listener")
            or item.get("primary_character_id")
            or (in_frame[0] if in_frame else "")
        ).strip()
        if focus_cid and in_frame and len(present) >= 2 and look_room != "short_sided_tension" and not exempt_polarity:
            f_side = _side_of_char(focus_cid)
            if f_side == "right" and "screen-right" in gaze:
                findings.append(
                    {
                        "source": "spatial_continuity",
                        "class": "SPATIAL_EYELINE_POLARITY_CONFLICT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "beat_id": bid,
                        "finding": f"{focus_cid} stands on screen-right but gaze is '{item.get('gaze')}' (looking out of frame away from scene partner).",
                    }
                )
            elif f_side == "left" and "screen-left" in gaze:
                findings.append(
                    {
                        "source": "spatial_continuity",
                        "class": "SPATIAL_EYELINE_POLARITY_CONFLICT",
                        "severity": "HARD",
                        "shot_id": sid,
                        "beat_id": bid,
                        "finding": f"{focus_cid} stands on screen-left but gaze is '{item.get('gaze')}' (looking out of frame away from scene partner).",
                    }
                )

        # 2) Same-side off-screen target in spatial_anchor
        sa_txt = str(blk.get("spatial_anchor") or "")
        m_same = _SAME_SIDE_ANCHOR_RE.search(sa_txt)
        if m_same and m_same.group(1).lower() == m_same.group(2).lower():
            findings.append(
                {
                    "source": "spatial_continuity",
                    "class": "SPATIAL_SAME_SIDE_OFFSCREEN_TARGET",
                    "severity": "HARD",
                    "shot_id": sid,
                    "beat_id": bid,
                    "finding": f"spatial_anchor places subject on screen-{m_same.group(1)} looking toward an off-screen target on the SAME screen-{m_same.group(2)} edge.",
                }
            )

        # 3) OTS missing ots_shoulder_cid or <2 in_frame
        if ("over-the-shoulder" in fr_low or re.search(r"\bots\b", fr_low)) and "insert" not in fr_low:
            shd = str(item.get("ots_shoulder_cid") or blk.get("ots_shoulder_cid") or "").strip()
            if not shd or len(in_frame) < 2:
                findings.append(
                    {
                        "source": "spatial_continuity",
                        "class": "SPATIAL_OTS_MISSING_SHOULDER_ID",
                        "severity": "HARD",
                        "shot_id": sid,
                        "beat_id": bid,
                        "finding": f"Over-the-Shoulder shot lacks explicit ots_shoulder_cid ({shd!r}) or 2-character in_frame ({in_frame}).",
                    }
                )

        # 4) Wide / Medium Wide Shot in >=2-person scene showing only 1 person
        has_dyn_travel = bool(blk.get("enters") or blk.get("exits") or blk.get("enter_side") or blk.get("exit_side"))
        if _is_wide_or_mws_non_insert(framing, craft) and len(present) >= 2 and len(in_frame) == 1 and not has_dyn_travel:
            findings.append(
                {
                    "source": "spatial_continuity",
                    "class": "SPATIAL_SOLO_WIDE_IN_GROUP_SCENE",
                    "severity": "HARD",
                    "shot_id": sid,
                    "beat_id": bid,
                    "finding": f"{framing} ({craft}) shows only {in_frame} while {len(present)} characters {present} occupy the same room.",
                }
            )

        # 5) Consecutive 1-person solo run inside a >=2-person scene (geography amnesia)
        is_faceless = not in_frame
        has_edge = bool(blk.get("edge"))
        if not is_faceless:
            if len(present) >= 2 and len(in_frame) == 1 and not has_edge:
                solo_run_ids.append(sid)
                if len(solo_run_ids) == 3:
                    findings.append(
                        {
                            "source": "spatial_continuity",
                            "class": "SPATIAL_GROUP_SOLO_RUN_EXCEEDED",
                            "severity": "WARN",
                            "shot_id": sid,
                            "beat_id": bid,
                            "finding": f"3+ consecutive isolated 1-person shots ({', '.join(solo_run_ids)}) in a {len(present)}-person scene without OTS, Two-Shot, or edge-anchor relief.",
                        }
                    )
            else:
                solo_run_ids.clear()

            # 6) Ensemble cast orphaning in >=3-person scenes (threshold scales with cast size vs 3-slot frame cap)
            if len(present) >= 3:
                orphan_limit = max(6, len(present) + 2)
                for pc in present:
                    if pc in in_frame or pc in (blk.get("edge") or []):
                        shots_since_seen[pc] = 0
                    else:
                        shots_since_seen[pc] = shots_since_seen.get(pc, 0) + 1
                        if shots_since_seen[pc] == orphan_limit:
                            findings.append(
                                {
                                    "source": "spatial_continuity",
                                    "class": "SPATIAL_ENSEMBLE_CAST_ORPHANED",
                                    "severity": "WARN",
                                    "shot_id": sid,
                                    "beat_id": bid,
                                    "finding": f"Scene member {pc} has vanished from frame for {orphan_limit} consecutive shots in a {len(present)}-person scene.",
                                }
                            )

        # 7) Unmotivated seated <-> standing posture flip (a stand/sit during prev shot's action motivates this shot's T=0 posture)
        cur_post = blk.get("postures") if isinstance(blk.get("postures"), Mapping) else (
            item.get("postures") if isinstance(item.get("postures"), Mapping) else {}
        )
        if cur_post and prev_postures:
            act_blob = f"{prev_action_txt} {item.get('opening_state') or ''} {item.get('action_summary') or ''}"
            has_sit_or_stand = bool(_SIT_TRANSITION_RE.search(act_blob) or _STAND_TRANSITION_RE.search(act_blob))
            if not has_sit_or_stand:
                for cid_p in in_frame:
                    p_now = str(cur_post.get(cid_p) or "")
                    p_old = str(prev_postures.get(cid_p) or "")
                    if {p_now, p_old} == {POSTURE_SEATED, POSTURE_STANDING}:
                        findings.append(
                            {
                                "source": "spatial_continuity",
                                "class": "SPATIAL_POSTURE_FLIP_UNMOTIVATED",
                                "severity": "WARN",
                                "shot_id": sid,
                                "beat_id": bid,
                                "finding": f"{cid_p} flipped from {p_old} to {p_now} without a sit/stand action.",
                            }
                        )
        if cur_post:
            for k_p, v_p in cur_post.items():
                prev_postures[str(k_p)] = str(v_p)
        prev_action_txt = str(item.get("action_summary") or "")

    return findings
