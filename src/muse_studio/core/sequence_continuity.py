"""First-principles 2-Bank Scene Floorplan, Character Lifecycle Automaton & Cut-to-Cut Sequence Continuity Engine.

Eliminates four structural multi-person continuity defects across AI film compilation:
1. **Unmotivated Entrances / Teleportation**: Characters cannot transition from `UNENTERED` directly into
   mid-room dialogue; late arrivals and 4th+ cast dropped from 3-person opening masters receive an explicit
   threshold `character_entrance` shot before joining their spatial bank `ON_STAGE`.
2. **Unmotivated Exits / Disappearances**: Characters leaving a scene transition through an explicit
   `character_exit` threshold/corridor shot before disappearing from subsequent frames, and full-room `master`
   plates are never used when `len(on_stage)` exceeds the in-frame character reference ceiling.
3. **Empty-Furniture Background Erasure**: Single-bank shots (`1-person`, `OTS`, or `same_bank_cluster` 2-ally
   shots) in rooms with opposite-bank `ON_STAGE` occupants bind strictly to their own bank's spatial crop
   (`side_left` / `side_right`) rather than the empty full-room `master` plate.
4. **Axial Foreground-Swap & Same-Setup Jump Cuts**: Enforces 2-Bank Max-Cut spatial clustering across the
   180-degree axis and mechanically blocks `[A_left | C_right] -> [B_left | C_right]` foreground swaps as well
   as consecutive identical camera setups (`30-degree / 2-rung` continuity law).
"""
from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import spatial_continuity as _spatial

SEQ_FLAG = "sequence_continuity_v1"

_THRESHOLD_ARRIVAL_RE = re.compile(
    r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?:steps?|walks?|enters?|comes?|arrives?|pushes?|slips?)\s+"
    r"(?:cleanly\s+|quietly\s+|calmly\s+|briskly\s+|in\s+|into\s+|through\s+|past\s+)*"
    r"(?:the\s+)?(?:doorway|door|threshold|entrance|room|ward|office|station|bay|hall)\b",
    re.I,
)
_DEPARTURE_CUE_RE = re.compile(
    r"\b(?:walks?\s+(?:down|away|out|quietly\s+back|toward\s+the\s+(?:corridor|hallway|door|elevator|exit))|"
    r"stepping\s+(?:into|out\s+into|through)\s+the\s+(?:corridor|hallway|hall|doorway)|"
    r"steps?\s+out\s+(?:into|to|through)|"
    r"turning\s+toward\s+the\s+(?:elevator|corridor|hallway|door|exit)|"
    r"heading\s+to\s+[\w\s]+call|doors?\s+swing\s+shut|leaves?\s+the\s+room|exits?\s+the)\b",
    re.I,
)
_THRESHOLD_PREP_RE = re.compile(
    r"\b(?:at\s+the\s+threshold|inside\s+the\s+doorway|by\s+the\s+door(?:way)?|near\s+the\s+door(?:way)?)\b",
    re.I,
)
_ALONE_OPENER_RE = re.compile(
    r"^\s*(?:alone|now\s+alone|left\s+alone|by\s+(?:himself|herself|themselves))\b",
    re.I,
)
_SEATED_FURNITURE_WORDS = ("armchair", "chair", "wheelchair", "recliner", "sofa", "couch", "bench", "stool", "bed")
_DOORWAY_WORDS = (
    "doorway",
    "doorframe",
    "corridor door",
    "room door",
    "bedroom door",
    "ward door",
    "office door",
    "entrance door",
    "hallway door",
)
_OPEN_PLAN_SET_WORDS = (
    "nurses' station",
    "nurses station",
    "nursing counter",
    "reception desk",
    "curved maple",
    "alcove",
    "lobby",
    "concourse",
    "gym",
    "therapy bay",
)
_NAMED_CABINET_SIGN_RE = re.compile(
    r"\b[A-Z][A-Za-z]+\s+(?:Property|Storage|Records?|Medication|Supply|File|Evidence)\s+Cabinet(?:\s+[A-Z0-9-]+)?\b"
)
_NAMED_BINDER_RECORD_RE = re.compile(r"\bMedication\s+Administration\s+Record\b")


@dataclass
class SceneFloorplan:
    scene_key: str
    location_id: str
    bank_left: List[str] = field(default_factory=list)
    bank_right: List[str] = field(default_factory=list)
    side_by_cid: Dict[str, str] = field(default_factory=dict)
    seated_cids: List[str] = field(default_factory=list)


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(bible, Mapping):
        return False
    wr = bible.get("world_rules")
    if not isinstance(wr, Mapping):
        return False
    return wr.get(SEQ_FLAG) is True or wr.get("cinema_staging_v2") is True


def _human_label(cid: str, char_names: Optional[Mapping[str, str]], char_map: Optional[Mapping[str, Mapping[str, Any]]] = None) -> str:
    if char_names and char_names.get(cid):
        return str(char_names[cid])
    if char_map and cid in char_map:
        nm = str((char_map[cid] or {}).get("name") or "").strip()
        if nm:
            toks = nm.split()
            if len(toks) >= 2 and toks[0].lower().rstrip(".") in ("dr", "mr", "mrs", "ms", "prof", "capt", "sgt", "det"):
                return f"{toks[0]} {toks[-1]}"
            return toks[0]
    raw = re.sub(r"^CHAR_", "", str(cid or "")).replace("_", " ").strip()
    return raw.title() if raw else "Character"


def _infer_seated_furniture_side(loc_obj: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not isinstance(loc_obj, Mapping):
        return None
    facts = [str(f or "").lower() for f in (loc_obj.get("set_facts") or []) if str(f or "").strip()]
    # Prefer dedicated seating furniture (armchair, chair, wheelchair, sofa, bench, stool) before a bed
    chair_words = tuple(w for w in _SEATED_FURNITURE_WORDS if w != "bed")
    for words_group in (chair_words, ("bed",)):
        for f_low in facts:
            if any(re.search(rf"\b{re.escape(w)}s?\b", f_low) for w in words_group):
                if "screen-right" in f_low or "screen right" in f_low:
                    return "right"
                if "screen-left" in f_low or "screen left" in f_low:
                    return "left"
    return None


def infer_doorway_side(loc_obj: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Infer fixed screen side (`'left'` / `'right'`) of a room's entry doorway from `set_facts` or `look_verbatim`."""
    if not isinstance(loc_obj, Mapping):
        return None
    clauses: List[str] = [str(f or "") for f in (loc_obj.get("set_facts") or [])]
    look_v = str(loc_obj.get("look_verbatim") or "")
    if look_v:
        clauses.extend(re.split(r"[.;]", look_v))
    for cl in clauses:
        c_low = cl.lower()
        if any(w in c_low for w in _DOORWAY_WORDS) or re.search(r"\b(?:doorway|doorframe|corridor\s+entrance)\b", c_low):
            if "screen-left" in c_low or "screen left" in c_low:
                return "left"
            if "screen-right" in c_low or "screen right" in c_low:
                return "right"
    return None


def has_interior_doorframe(loc_obj: Optional[Mapping[str, Any]]) -> bool:
    """Return False for open-plan stations/counters/bays that have no bedroom/office door in `set_facts` or `look_verbatim`."""
    if not isinstance(loc_obj, Mapping) or not loc_obj:
        return True
    blob = " ".join(
        [
            str(loc_obj.get("name") or ""),
            str(loc_obj.get("look_verbatim") or ""),
            *[str(f or "") for f in (loc_obj.get("set_facts") or [])],
        ]
    ).lower()
    if not blob.strip():
        return True
    # Match standalone room/corridor door words while ignoring cabinet doors ("glass-doored cabinet")
    cleaned_blob = re.sub(r"\bglass-doored\b|\bcabinet\s+doors?\b", " ", blob)
    if any(w in cleaned_blob for w in _DOORWAY_WORDS) or re.search(r"\b(?:doorway|doorframe|wooden\s+door)\b", cleaned_blob):
        return True
    if any(w in cleaned_blob for w in _OPEN_PLAN_SET_WORDS):
        return False
    return True


def scrub_named_set_signage(text: str) -> str:
    """Replace title-case cabinet/binder labels in location prose with generic visual nouns so stills stay free of wall signs."""
    if not text:
        return ""
    out = _NAMED_CABINET_SIGN_RE.sub("closed flush wall storage panel", str(text))
    out = _NAMED_BINDER_RECORD_RE.sub("clinical chart", out)
    return out


def partition_scene_banks(
    scene_beats: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]],
    postures_by_beat: Sequence[Mapping[str, str]],
    *,
    scene_key: str = "S01",
) -> SceneFloorplan:
    """Partition all scene characters into two opposing 180-degree spatial banks via Max-Cut dialogue graph."""
    loc_id = str((scene_beats[0].get("location") or scene_beats[0].get("location_id") or "") if scene_beats else "")
    loc_map = {
        str(l.get("id")): l
        for l in ((bible or {}).get("locations") or [])
        if isinstance(l, Mapping) and l.get("id")
    }
    char_map = {
        str(c.get("id")): c
        for c in ((bible or {}).get("characters") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    loc_obj = loc_map.get(loc_id)

    all_cast: List[str] = []
    for b in scene_beats:
        for src in (b.get("characters_present") or [], b.get("scene_cast") or []):
            for c in src:
                cs = str(c or "").strip()
                if cs and cs in char_map and cs not in all_cast:
                    all_cast.append(cs)
        spk = str(b.get("speaker_id") or "").strip()
        if spk and spk in char_map and spk not in all_cast:
            all_cast.append(spk)

    seated_cids: List[str] = []
    for pmap in postures_by_beat:
        for cid, pos in pmap.items():
            if pos == _spatial.POSTURE_SEATED and cid in all_cast and cid not in seated_cids:
                seated_cids.append(cid)

    if not all_cast:
        return SceneFloorplan(scene_key=scene_key, location_id=loc_id)
    if len(all_cast) == 1:
        c0 = all_cast[0]
        g0 = str((char_map.get(c0) or {}).get("axis_gaze") or "").lower()
        s0 = "right" if "screen-left" in g0 else "left"
        return SceneFloorplan(
            scene_key=scene_key,
            location_id=loc_id,
            bank_left=[c0] if s0 == "left" else [],
            bank_right=[c0] if s0 == "right" else [],
            side_by_cid={c0: s0},
            seated_cids=seated_cids,
        )

    # Build undirected dialogue opposition weights W(u, v) and physical co-location weights C(u, v)
    weights: Dict[Tuple[str, str], float] = {}
    co_bank_weights: Dict[Tuple[str, str], float] = {}
    authored_side_votes: Dict[str, Dict[str, int]] = {c: {"left": 0, "right": 0} for c in all_cast}
    prev_spk = ""

    def _char_name_tokens(cid: str) -> List[str]:
        cobj = char_map.get(cid) or {}
        toks: List[str] = []
        full = str(cobj.get("name") or "").strip()
        if full:
            toks.append(full)
            parts = full.split()
            if parts and len(parts[0]) >= 3 and parts[0].lower().rstrip(".") not in ("dr", "mr", "mrs", "ms", "nurse"):
                toks.append(parts[0])
            if len(parts) >= 2 and len(parts[-1]) >= 3:
                toks.append(parts[-1])
        lbl = _human_label(cid, None, char_map)
        if lbl and lbl not in toks:
            toks.append(lbl)
        return [t for t in toks if len(t) >= 3]

    char_tok_patterns: Dict[str, str] = {
        c: "(?:" + "|".join(re.escape(t) for t in _char_name_tokens(c)) + ")"
        for c in all_cast
        if _char_name_tokens(c)
    }

    for b in scene_beats:
        spk = str(b.get("speaker_id") or "").strip()
        act_txt = f"{b.get('action_summary') or ''} {b.get('pre_action') or ''}".strip()

        blk_in = b.get("blocking")
        if isinstance(blk_in, Mapping) and isinstance(blk_in.get("marks"), Mapping):
            for m_cid, m_val in blk_in["marks"].items():
                if m_cid in authored_side_votes and isinstance(m_val, Mapping):
                    ms = str(m_val.get("side") or "").lower()
                    if ms in ("left", "right"):
                        authored_side_votes[m_cid][ms] += 1

        # Physical blocking cues in action prose:
        # Match ONLY when a co-location preposition is directly followed by another character's name
        # (e.g. "beside Walter's armchair", "pauses beside Claire"), never a prop ("beside a blue packet").
        if act_txt:
            for sent in re.split(r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<=[.!?])\s+", act_txt):
                if not sent:
                    continue
                for v_cid, v_pat in char_tok_patterns.items():
                    m_col = re.search(
                        rf"\b(?:beside|next\s+to|flanking|alongside|shoulder[- ]to[- ]shoulder\s+with)\s+"
                        rf"(?:(?:his|her|their|uncle|aunt|nurse|dr\.?|mr\.?|mrs\.?|ms\.?)\s+)?{v_pat}\b",
                        sent,
                        re.I,
                    )
                    if m_col:
                        prefix = sent[: m_col.start()]
                        u_cands = [u for u in all_cast if u != v_cid and _match_char_in_text(prefix, u, char_map, None)]
                        if not u_cands and spk and spk in all_cast and spk != v_cid:
                            u_cands = [spk]
                        for u_cid in u_cands[:1]:
                            p_col = (min(u_cid, v_cid), max(u_cid, v_cid))
                            co_bank_weights[p_col] = co_bank_weights.get(p_col, 0.0) + 3.5
                    m_opp = re.search(
                        rf"\b(?:facing|faces?|confronts?|stares?\s+at|looks?\s+at|across\s+(?:the\s+[\w-]+\s+)?from)\s+"
                        rf"(?:(?:his|her|their|uncle|aunt|nurse|dr\.?|mr\.?|mrs\.?|ms\.?)\s+)?{v_pat}\b",
                        sent,
                        re.I,
                    )
                    if m_opp:
                        prefix_o = sent[: m_opp.start()]
                        u_opp = [u for u in all_cast if u != v_cid and _match_char_in_text(prefix_o, u, char_map, None)]
                        if not u_opp and spk and spk in all_cast and spk != v_cid:
                            u_opp = [spk]
                        for u_cid in u_opp:
                            p_opp = (min(u_cid, v_cid), max(u_cid, v_cid))
                            weights[p_opp] = weights.get(p_opp, 0.0) + 3.5
                # Detect co-subject pair "<CharA> and <CharB> stand/sit/remain behind/beside/by/at ..."
                present_in_sent = [c for c in all_cast if _match_char_in_text(sent, c, char_map, None)]
                if len(present_in_sent) >= 2:
                    for i_p in range(len(present_in_sent) - 1):
                        ca_p, cb_p = present_in_sent[i_p], present_in_sent[i_p + 1]
                        pa_t, pb_t = char_tok_patterns.get(ca_p), char_tok_patterns.get(cb_p)
                        if pa_t and pb_t and re.search(
                            rf"\b{pa_t}\b(?:\s+\w+)?\s+and\s+(?:(?:dr\.?|mr\.?|mrs\.?|ms\.?|nurse)\s+)?{pb_t}\b\s+"
                            r"(?:stand|stands|standing|sit|sits|sitting|remain|wait|work)\b",
                            sent,
                            re.I,
                        ):
                            p_ab = (min(ca_p, cb_p), max(ca_p, cb_p))
                            co_bank_weights[p_ab] = co_bank_weights.get(p_ab, 0.0) + 4.0

        if not spk or spk not in all_cast or bool(b.get("offscreen_narrator")):
            continue
        addr = str(b.get("addressee") or "").strip()
        if (not addr or addr not in all_cast or addr == spk) and prev_spk and prev_spk != spk:
            addr = prev_spk
        if addr and addr in all_cast and addr != spk:
            pair = (min(spk, addr), max(spk, addr))
            weights[pair] = weights.get(pair, 0.0) + 2.0
        for co in (b.get("characters_present") or []):
            co_s = str(co or "").strip()
            if co_s in all_cast and co_s != spk:
                pair2 = (min(spk, co_s), max(spk, co_s))
                weights[pair2] = weights.get(pair2, 0.0) + 0.25
        prev_spk = spk

    # Cohort lifecycle affinity: in 4+ cast scenes, a remaining 2-person aftermath pair and the departed pair each share bank affinity
    if len(all_cast) >= 4 and scene_beats:
        last_present = [
            str(c).strip()
            for c in (scene_beats[-1].get("characters_present") or [])
            if str(c).strip() in all_cast
        ]
        if len(last_present) == 2:
            p_rem = (min(last_present[0], last_present[1]), max(last_present[0], last_present[1]))
            co_bank_weights[p_rem] = co_bank_weights.get(p_rem, 0.0) + 2.5
            dep_pair = [c for c in all_cast if c not in last_present]
            if len(dep_pair) == 2:
                p_dep = (min(dep_pair[0], dep_pair[1]), max(dep_pair[0], dep_pair[1]))
                co_bank_weights[p_dep] = co_bank_weights.get(p_dep, 0.0) + 2.5

    pinned_side: Dict[str, str] = {}
    furn_side = _infer_seated_furniture_side(loc_obj)
    if seated_cids and furn_side in ("left", "right"):
        pinned_side[seated_cids[0]] = furn_side
    if isinstance(loc_obj, Mapping) and isinstance(loc_obj.get("bank_cast_locks"), Mapping):
        for b_sd, c_list in loc_obj["bank_cast_locks"].items():
            sd_norm = str(b_sd or "").strip().lower()
            if sd_norm in ("left", "right") and isinstance(c_list, Sequence) and not isinstance(c_list, (str, bytes)):
                for c_pin in c_list:
                    cp_s = str(c_pin or "").strip()
                    if cp_s in all_cast:
                        pinned_side[cp_s] = sd_norm
    prose_side_bonus: Dict[str, Dict[str, float]] = {c: {"left": 0.0, "right": 0.0} for c in all_cast}
    loc_blob = f"{(loc_obj or {}).get('name') or ''} {(loc_obj or {}).get('look_verbatim') or ''}".lower()
    is_nursing_counter_loc = bool(re.search(r"\b(?:nurses?'?\s+station|nursing\s+station|nursing\s+counter)\b", loc_blob))
    nursing_staff_cids: List[str] = []
    nursing_outside_cids: List[str] = []
    if is_nursing_counter_loc:
        for c_occ in all_cast:
            c_meta = char_map.get(c_occ) or {}
            r_blob = f"{c_meta.get('role') or ''} {c_meta.get('name') or ''} {c_meta.get('look_verbatim') or ''}".lower()
            if any(k in r_blob for k in ("physician", "hospitalist", "doctor", "dr.", "nurse", "rn", "scrubs")):
                prose_side_bonus[c_occ]["left"] += 4.0
                nursing_staff_cids.append(c_occ)
            else:
                prose_side_bonus[c_occ]["right"] += 4.0
                nursing_outside_cids.append(c_occ)
        if nursing_staff_cids and nursing_outside_cids:
            for c_st in nursing_staff_cids:
                pinned_side.setdefault(c_st, "left")
            for c_out in nursing_outside_cids:
                pinned_side.setdefault(c_out, "right")
    for b_vote in scene_beats:
        act_v = str(b_vote.get("action_summary") or "")
        if not act_v:
            continue
        for c_v in all_cast:
            if _match_char_in_text(act_v, c_v, char_map, None):
                if re.search(r"\b(?:screen-left|left\s+(?:counter|wing|side|desk|wall|alcove))\b", act_v, re.I):
                    prose_side_bonus[c_v]["left"] += 2.5
                elif re.search(r"\b(?:screen-right|right\s+(?:counter|wing|side|desk|wall|window))\b", act_v, re.I):
                    prose_side_bonus[c_v]["right"] += 2.5

    n = len(all_cast)
    if is_nursing_counter_loc and nursing_staff_cids and nursing_outside_cids:
        min_left = max(1, min(len(nursing_staff_cids), n - 1))
        max_left = min_left
    else:
        min_left = max(1, n // 2)
        max_left = min(n - 1, (n + 1) // 2)

    best_score = -1e9
    best_left: Set[str] = set(all_cast[:min_left])

    for k in range(min_left, max_left + 1):
        for comb in itertools.combinations(all_cast, k):
            l_set = set(comb)
            valid = True
            for pcid, pside in pinned_side.items():
                if pside == "left" and pcid not in l_set:
                    valid = False
                    break
                if pside == "right" and pcid in l_set:
                    valid = False
                    break
            if not valid:
                continue
            cut_w = 0.0
            for (u, v), w in weights.items():
                if (u in l_set) != (v in l_set):
                    cut_w += w
                else:
                    cut_w -= 0.35 * w
            for (u, v), cw in co_bank_weights.items():
                if (u in l_set) == (v in l_set):
                    cut_w += cw
                else:
                    cut_w -= cw
            # Respect authored bible axis_gaze (or pre-authored blocking.marks) as a prior when physical staging agrees
            for cid in all_cast:
                ag = str((char_map.get(cid) or {}).get("axis_gaze") or "").lower()
                want_l = "screen-right" in ag
                want_r = "screen-left" in ag
                if want_l and cid in l_set:
                    cut_w += 0.85
                elif want_r and cid not in l_set:
                    cut_w += 0.85
                elif not want_l and not want_r:
                    votes = authored_side_votes.get(cid) or {}
                    if votes.get("left", 0) > votes.get("right", 0) and cid in l_set:
                        cut_w += 0.45
                    elif votes.get("right", 0) > votes.get("left", 0) and cid not in l_set:
                        cut_w += 0.45
                p_bon = prose_side_bonus.get(cid) or {}
                cut_w += p_bon.get("left", 0.0) if cid in l_set else p_bon.get("right", 0.0)
            if cut_w > best_score:
                best_score = cut_w
                best_left = l_set

    bank_left = [c for c in all_cast if c in best_left]
    bank_right = [c for c in all_cast if c not in best_left]
    side_by_cid = {**{c: "left" for c in bank_left}, **{c: "right" for c in bank_right}}
    return SceneFloorplan(
        scene_key=scene_key,
        location_id=loc_id,
        bank_left=bank_left,
        bank_right=bank_right,
        side_by_cid=side_by_cid,
        seated_cids=seated_cids,
    )


def _match_char_in_text(text: str, cid: str, char_map: Mapping[str, Mapping[str, Any]], char_names: Optional[Mapping[str, str]]) -> bool:
    if not text:
        return False
    cobj = char_map.get(cid) or {}
    cands: List[str] = []
    full = str(cobj.get("name") or "").strip()
    if full:
        cands.append(full)
        first = full.split()[0].strip()
        if len(first) >= 3 and first.lower().rstrip(".") not in ("dr", "mr", "mrs", "ms", "nurse"):
            cands.append(first)
        if len(full.split()) >= 2:
            cands.append(full.split()[-1].strip())
    lbl = _human_label(cid, char_names, char_map)
    if lbl and lbl not in cands:
        cands.append(lbl)
    return any(re.search(rf"\b{re.escape(tok)}\b", text, re.I) for tok in cands if len(tok) >= 3)


def detect_deferred_opening_arrivals(
    scene_beats: Sequence[Mapping[str, Any]],
    all_cast: Sequence[str],
    char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
) -> Dict[str, int]:
    """Identify characters who enter via threshold after the opening frame rather than starting seated/on-mark.

    Returns `{cid: target_beat_index}` where `character_entrance` should occur immediately before `target_beat_index`.
    """
    if not scene_beats:
        return {}
    # L095: Skip leading face-free prop-insert beats (empty `characters_present`) when resolving initial room occupants
    b0_idx, b0 = next(
        (
            (i_sb, sb)
            for i_sb, sb in enumerate(scene_beats)
            if [str(c) for c in (sb.get("characters_present") or []) if str(c) in char_map]
        ),
        (0, scene_beats[0]),
    )
    b0_act = str(b0.get("action_summary") or "")
    b0_present = [str(c) for c in (b0.get("characters_present") or []) if str(c) in char_map]
    b0_explicit_enter = {
        str(ev.get("character_id"))
        for sb in scene_beats[1:]
        for ev in (sb.get("scene_events") or [])
        if isinstance(ev, Mapping) and str(ev.get("type") or ev.get("event") or "").lower() == "enter" and ev.get("character_id")
    }
    # If Beat 0 explicitly carries `scene_cast` (already in the room) and < 3 are in `b0_present`, fill up to 3 non-entering room occupants
    if len(b0_present) < 3 and isinstance(b0.get("scene_cast"), Sequence) and not isinstance(b0.get("scene_cast"), (str, bytes)):
        for sc_c in b0.get("scene_cast") or []:
            sc_s = str(sc_c or "").strip()
            if (
                sc_s
                and sc_s in char_map
                and sc_s not in b0_present
                and sc_s not in b0_explicit_enter
                and not any(
                    _match_char_in_text(m.group(1), sc_s, char_map, char_names)
                    for m in _THRESHOLD_ARRIVAL_RE.finditer(" ".join(str(sb.get("action_summary") or "") for sb in scene_beats))
                )
            ):
                b0_present.append(sc_s)
                if len(b0_present) >= 3:
                    break
    deferred: Dict[str, int] = {}

    # 1. Explicit doorway arrival prose in Beat 0 when scene has >= 4 cast (3-char ref cap on opening wide)
    #    or when the arriving character does not speak in Beat 0..1.
    for m in _THRESHOLD_ARRIVAL_RE.finditer(b0_act):
        who_txt = m.group(1).strip()
        for cid in all_cast:
            if _match_char_in_text(who_txt, cid, char_map, char_names):
                first_active = next(
                    (
                        idx
                        for idx, sb in enumerate(scene_beats)
                        if idx >= 1
                        and (
                            str(sb.get("speaker_id") or "") == cid
                            or cid == str(sb.get("addressee") or "")
                        )
                    ),
                    1 if len(scene_beats) > 1 else 0,
                )
                if first_active >= 1 and (len(b0_present) >= 4 or first_active >= 2):
                    deferred[cid] = first_active

    # 2. Do NOT fabricate doorway entrances for characters already listed in `b0_present` without arrival prose (`L095`).
    #    (Opening wide shots respect the 3-character still ref cap via bank framing without faking mid-scene hallway doors.)

    # 3. Characters absent from `b0` who first appear at Beat k > b0_idx WITH explicit arrival prose or `enter` event
    seen_initial = set(b0_present) - set(deferred.keys())
    for cid in all_cast:
        if cid in seen_initial or cid in deferred:
            continue
        first_idx = next(
            (
                idx
                for idx, sb in enumerate(scene_beats)
                if idx > b0_idx
                and (
                    cid in [str(x) for x in (sb.get("characters_present") or [])]
                    or str(sb.get("speaker_id") or "") == cid
                )
            ),
            None,
        )
        if first_idx is not None and first_idx > b0_idx:
            sb_first = scene_beats[first_idx]
            act_first = str(sb_first.get("action_summary") or "")
            has_arrival_cue = (
                cid in b0_explicit_enter
                or str(sb_first.get("arrival_profile") or "").strip().lower() == "dramatic_4beat"
                or bool(
                    re.search(r"\b(?:step|steps|stepping|walk|walks|walking|stride|strides|enter|enters|entering|approach|approaches|return|returns|push|pushes|knock|knocks|arrive|arrives)\b", act_first, re.I)
                )
            )
            if has_arrival_cue:
                deferred[cid] = first_idx

    return deferred


def detect_scene_departures(
    scene_beats: Sequence[Mapping[str, Any]],
    all_cast: Sequence[str],
) -> Dict[int, List[str]]:
    """Return `{beat_index: [departing_cids]}` for characters who leave the scene on or immediately after `beat_index`."""
    n = len(scene_beats)
    if n <= 1:
        return {}
    departures: Dict[int, List[str]] = {}
    already_departed: Set[str] = set()

    # Last beat index where each character actively participates (`characters_present` or `speaker_id`)
    last_seen: Dict[str, int] = {}
    for idx, b in enumerate(scene_beats):
        cids_here = {str(c) for c in (b.get("characters_present") or []) if c}
        spk = str(b.get("speaker_id") or "").strip()
        if spk and not bool(b.get("offscreen_narrator")):
            cids_here.add(spk)
        for c in cids_here:
            if c in all_cast:
                last_seen[c] = idx

    for idx, b in enumerate(scene_beats):
        # Explicit scene_events / blocking.exits
        explicit_out: List[str] = []
        for ev in (b.get("scene_events") or []):
            if isinstance(ev, Mapping) and str(ev.get("type") or ev.get("event") or "").lower() == "exit":
                ec = str(ev.get("character_id") or "").strip()
                if ec and ec not in already_departed:
                    explicit_out.append(ec)
        bk_raw = b.get("blocking") if isinstance(b.get("blocking"), Mapping) else {}
        for ec in (bk_raw.get("exits") or []):
            ecs = str(ec or "").strip()
            if ecs and ecs not in already_departed and ecs not in explicit_out:
                explicit_out.append(ecs)

        act_here = str(b.get("action_summary") or "")
        nxt_act = str(scene_beats[idx + 1].get("action_summary") or "") if (idx + 1) < n else ""
        has_dep_cue = bool(_DEPARTURE_CUE_RE.search(act_here))
        nxt_is_alone = bool(_ALONE_OPENER_RE.search(nxt_act))

        if idx < n - 1 and (has_dep_cue or nxt_is_alone):
            # Any character whose final active appearance in the scene was at `idx` (or `idx - 1` if `idx - 1` was a threshold prep beat) departs here!
            for cid in all_cast:
                if cid in already_departed or cid in explicit_out:
                    continue
                ls = last_seen.get(cid, -1)
                if ls == idx:
                    explicit_out.append(cid)
                elif (
                    ls == idx - 1
                    and idx >= 1
                    and (nxt_is_alone or _THRESHOLD_PREP_RE.search(str(scene_beats[idx - 1].get("action_summary") or "")))
                ):
                    explicit_out.append(cid)

        if explicit_out:
            departures[idx] = explicit_out
            already_departed.update(explicit_out)

    return departures


def make_threshold_entrance_beat(
    template_beat: Mapping[str, Any],
    entering_cids: Sequence[str],
    floorplan: SceneFloorplan,
    char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
    *,
    loc_obj: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Synthesize a clean, silent threshold entrance shot for `entering_cids` aligned to the room's physical doorway side."""
    ent = copy.deepcopy(dict(template_beat))
    base_bid = str(template_beat.get("beat_id") or "B000")
    ent["beat_id"] = f"{base_bid}_ENT"
    ent.pop("shot_id", None)
    ent.pop("scene_card_overlay", None)
    cids = [str(c) for c in entering_cids[:2] if c]
    lead = cids[0]
    bank_side = floorplan.side_by_cid.get(lead, "left")
    door_side = infer_doorway_side(loc_obj) or bank_side
    opp = _spatial.opposite_side(door_side)
    open_plan = not has_interior_doorframe(loc_obj)
    nm = _human_label(lead, char_names, char_map)

    ent["dialogue"] = ""
    ent["narration"] = ""
    ent["voiceover_text"] = ""
    ent["voiceover_utt_ids"] = []
    ent["dialogue_utterances"] = []
    ent["speaker"] = ""
    ent["speaker_id"] = ""
    ent["addressee"] = None
    ent["offscreen_narrator"] = False
    ent["audio_mode"] = "SILENT_ACTION"
    ent["is_scene_turn"] = False
    ent["characters_present"] = list(cids)
    ent["primary_character_id"] = lead
    ent["ots_shoulder_cid"] = ""
    for _stale_k in ("on_camera_listener", "foreground_element", "spatial_anchor", "kf_context", "prop_continuity", "prop_state_carried"):
        ent.pop(_stale_k, None)
    ent["lip_visibility"] = "none"
    ent["lead_face_required"] = True
    ent["framing"] = "Medium Shot" if len(cids) == 1 else "Medium Two-Shot"
    ent["lens_mm"] = 50 if len(cids) == 1 else 35
    ent["continuity_role"] = "character_entrance"
    ent["shot_craft"] = "arrival_eyeline_bridge"
    ent["camera_craft_v4"] = "arrival_eyeline_bridge"
    ent["gaze"] = f"looking screen-{opp}"
    if open_plan:
        ent["camera_angle"] = (
            f"50mm locked-off waist-up interior corridor approach setup framing {nm} stepping calmly inward from "
            f"screen-{door_side} with a smooth windowless cream corridor wall behind and looking screen-{opp}"
        )
        ent["opening_state"] = (
            f"{nm} framed waist-up at the screen-{door_side} interior corridor approach with a windowless cream hallway "
            f"wall behind, facing screen-{opp}, mouth closed, hands relaxed out of frame."
        )
        ent["action_summary"] = (
            f"From the screen-{door_side} interior corridor approach, {nm} takes one calm grounded step inward and "
            f"settles with level eye contact looking screen-{opp}."
        )
    else:
        ent["camera_angle"] = (
            f"50mm locked-off waist-up doorway threshold setup on screen-{door_side} framing {nm} pushing open the "
            f"wooden room door by its brushed-metal lever handle and stepping inward across the wood-trimmed doorway "
            f"threshold with a windowless cream hallway wall directly behind, looking screen-{opp}"
        )
        ent["opening_state"] = (
            f"{nm} framed waist-up at the screen-{door_side} wood-trimmed doorway threshold with one hand on the "
            f"wooden room door's brushed-metal lever handle as the door opens inward from a windowless cream interior "
            f"hallway wall behind, facing screen-{opp}, mouth closed."
        )
        ent["action_summary"] = (
            f"Starting from the open screen-{door_side} wooden room doorway in Image 1, {nm} pushes the door open wider "
            f"so the wooden door stays propped wide open behind (strictly DO NOT pull or close the door, and maintain "
            f"exact sleeve length to both wrists and collar badge intact throughout), releases the handle, and steps "
            f"cleanly forward across the threshold into the room looking screen-{opp} with composed focus."
        )
    ent["duration_s"] = 4
    ent["target_trim_duration_s"] = 2.4
    ent["needed_duration_s"] = 2.4
    ent["estimated_screen_s"] = 2.4
    ent["camera_motion"] = "static"
    ent["camera_move"] = "static"
    ent["post_camera_motion"] = "static"
    ent["subpixel_move"] = "static"
    ent["lock_static_camera"] = True
    ent["blocking"] = {
        "tier": "medium",
        "in_frame": list(cids),
        "enters": list(cids),
        "enter_side": {c: door_side for c in cids},
        "plate": "detail",
        "bank_side": door_side,
        "door_side": door_side,
        "open_plan_corridor": open_plan,
        "same_bank_cluster": len(cids) >= 2,
    }
    return ent


def make_occupant_turn_reaction_beat(
    template_beat: Mapping[str, Any],
    entering_cids: Sequence[str],
    pre_on_stage: Sequence[str],
    floorplan: SceneFloorplan,
    postures: Mapping[str, str],
    char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
    *,
    loc_obj: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Synthesize Phase-1.5 interior occupant turn reaction (`occupant_turn_reaction`):
    existing room occupants turn their heads cleanly toward `door_side` as the newcomer opens the door."""
    rxn = copy.deepcopy(dict(template_beat))
    base_bid = str(template_beat.get("beat_id") or "B000")
    rxn["beat_id"] = f"{base_bid}_RXN"
    rxn.pop("shot_id", None)
    rxn.pop("scene_card_overlay", None)
    rxn.pop("camera_craft", None)
    rxn.pop("resolved_camera_craft", None)

    ent_set = {str(c) for c in entering_cids if c}
    occ_all = [str(c) for c in pre_on_stage if c and str(c) not in ent_set]
    lead_ent = str(entering_cids[0]) if entering_cids else ""
    target_side = floorplan.side_by_cid.get(lead_ent, "right")
    door_side = infer_doorway_side(loc_obj) or _spatial.opposite_side(target_side)

    # Bank-scoped interior reaction setup (never use full-room `master` plate while entering cast is off-frame):
    # prefer a bank with >= 2 existing occupants (e.g. confronting pair turning together toward doorway),
    # otherwise frame the occupant on the bank opposite `door_side` looking straight toward the doorway.
    occ_left = [c for c in occ_all if floorplan.side_by_cid.get(c) == "left"]
    occ_right = [c for c in occ_all if floorplan.side_by_cid.get(c) == "right"]
    occ_opp_door = occ_right if door_side == "left" else occ_left
    occ_same_door = occ_left if door_side == "left" else occ_right
    if len(occ_same_door) >= 2 and len(occ_same_door) > len(occ_opp_door):
        in_frame = list(occ_same_door[:2])
        occ_side = door_side
    elif occ_opp_door:
        in_frame = list(occ_opp_door[:2])
        occ_side = _spatial.opposite_side(door_side)
    else:
        in_frame = list(occ_all[:2])
        occ_side = floorplan.side_by_cid.get(in_frame[0], target_side) if in_frame else target_side
    plate = f"side_{occ_side}"
    bank_side = occ_side
    tier = "two" if len(in_frame) >= 2 else "medium"
    same_bank = len(in_frame) >= 2
    lens_mm = 35 if len(in_frame) >= 2 else 50
    framing = "Medium Two-Shot" if len(in_frame) >= 2 else "Medium Shot"

    names_list = [_human_label(c, char_names, char_map) for c in in_frame]
    names = ", ".join(names_list[:-1]) + f" and {names_list[-1]}" if len(names_list) > 1 else (names_list[0] if names_list else "the occupants")
    posture_notes = ", ".join(
        f"{_human_label(c, char_names, char_map)} ({postures.get(c, 'standing')})" for c in in_frame
    )
    verb_turn = "turn their heads smoothly" if len(in_frame) >= 2 else "turns their head smoothly"
    verb_stay = "stay planted" if len(in_frame) >= 2 else "stays planted"

    rxn["dialogue"] = ""
    rxn["narration"] = ""
    rxn["voiceover_text"] = ""
    rxn["voiceover_utt_ids"] = []
    rxn["dialogue_utterances"] = []
    rxn["speaker"] = ""
    rxn["speaker_id"] = ""
    rxn["addressee"] = None
    rxn["offscreen_narrator"] = False
    rxn["audio_mode"] = "SILENT_ACTION"
    rxn["is_scene_turn"] = False
    rxn["characters_present"] = list(in_frame)
    rxn["primary_character_id"] = in_frame[0] if in_frame else ""
    rxn["ots_shoulder_cid"] = ""
    for _stale_r in ("on_camera_listener", "foreground_element", "spatial_anchor", "kf_context", "prop_continuity", "prop_state_carried"):
        rxn.pop(_stale_r, None)
    rxn["lip_visibility"] = "none"
    rxn["lead_face_required"] = True
    rxn["framing"] = framing
    rxn["lens_mm"] = lens_mm
    rxn["continuity_role"] = "occupant_turn_reaction"
    rxn["shot_craft"] = "occupant_doorway_reaction"
    rxn["camera_craft_v4"] = "occupant_doorway_reaction"
    rxn["gaze"] = f"looking screen-{door_side}"
    rxn["camera_angle"] = (
        f"{lens_mm}mm locked-off interior reaction setup staying strictly on the Master camera side of the 180-degree "
        f"axis, framing {names} inside the room as they turn their heads toward the opening doorway on screen-{door_side}"
    )
    rxn["opening_state"] = (
        f"Inside the room on their exact established 3D marks ({posture_notes}), {names} pause mid-conversation at "
        f"the sound of the screen-{door_side} wooden door opening; mouths closed."
    )
    rxn["action_summary"] = (
        f"Reacting to the wooden door swinging open on screen-{door_side}, {names} {verb_turn} to look sharply "
        f"toward screen-{door_side} in quiet alertness; bodies and postures {verb_stay} on their exact marks, mouths closed."
    )
    rxn["duration_s"] = 4
    rxn["target_trim_duration_s"] = 2.5
    rxn["needed_duration_s"] = 2.5
    rxn["estimated_screen_s"] = 2.5
    rxn["camera_motion"] = "static"
    rxn["camera_move"] = "static"
    rxn["post_camera_motion"] = "static"
    rxn["subpixel_move"] = "static"
    rxn["lock_static_camera"] = True
    rxn["blocking"] = {
        "tier": tier,
        "in_frame": list(in_frame),
        "plate": plate,
        "bank_side": bank_side,
        "door_side": door_side,
        "same_bank_cluster": same_bank,
        "z_depth": {c: "mid" for c in in_frame},
    }
    return rxn


def make_floor_crossing_beat(
    template_beat: Mapping[str, Any],
    entering_cids: Sequence[str],
    dest_allies: Sequence[str],
    floorplan: SceneFloorplan,
    postures: Mapping[str, str],
    char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
    *,
    loc_obj: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Synthesize Phase-2 room floor crossing shot (`character_cross`) walking from `door_side` up beside `dest_allies`,
    locking the exact final side relative to `dest_allies` to match `floorplan` bank order in the following dialogue shots."""
    crs = copy.deepcopy(dict(template_beat))
    base_bid = str(template_beat.get("beat_id") or "B000")
    crs["beat_id"] = f"{base_bid}_CRS"
    crs.pop("shot_id", None)
    crs.pop("scene_card_overlay", None)
    crs.pop("camera_craft", None)
    crs.pop("resolved_camera_craft", None)

    lead = str(entering_cids[0])
    target_side = floorplan.side_by_cid.get(lead, "right")
    door_side = infer_doorway_side(loc_obj) or _spatial.opposite_side(target_side)
    opp_target = _spatial.opposite_side(target_side)
    allies = [str(c) for c in dest_allies if c and str(c) != lead][:2]

    # End-Mark Continuity Lock: align left-to-right visual order & final resting side relative to ally with floorplan bank order
    bank_list = list(floorplan.bank_left if target_side == "left" else floorplan.bank_right)
    ally_lead = allies[0] if allies else ""
    if ally_lead and lead in bank_list and ally_lead in bank_list:
        end_side_of_ally = "screen-right" if bank_list.index(lead) > bank_list.index(ally_lead) else "screen-left"
    else:
        end_side_of_ally = f"screen-{target_side}"
    if ally_lead and end_side_of_ally == "screen-right":
        in_frame = [ally_lead, lead, *[c for c in allies[1:] if c not in (ally_lead, lead)]][:3]
    else:
        in_frame = [lead, *allies][:3]

    nm = _human_label(lead, char_names, char_map)
    ally_nm = _human_label(ally_lead, char_names, char_map) if ally_lead else "the target mark"
    ally_seated = bool(ally_lead and postures.get(ally_lead) == _spatial.POSTURE_SEATED)
    if ally_lead and end_side_of_ally == "screen-right":
        ally_pos_phrase = "center-left of this frame with open floor space on their screen-right"
    elif ally_lead and end_side_of_ally == "screen-left":
        ally_pos_phrase = "center-right of this frame with open floor space on their screen-left"
    else:
        ally_pos_phrase = f"on screen-{target_side}"
    ally_clause = (
        f"{ally_nm} sits upright in the padded armchair positioned {ally_pos_phrase}"
        if ally_seated
        else (f"{ally_nm} stands on mark positioned {ally_pos_phrase}" if ally_lead else f"the screen-{target_side} mark")
    )
    end_mark_phrase = (
        f"directly on {ally_nm}'s {end_side_of_ally}" if ally_lead else f"on the screen-{target_side} mark"
    )

    crs["dialogue"] = ""
    crs["narration"] = ""
    crs["voiceover_text"] = ""
    crs["voiceover_utt_ids"] = []
    crs["dialogue_utterances"] = []
    crs["speaker"] = ""
    crs["speaker_id"] = ""
    crs["addressee"] = None
    crs["offscreen_narrator"] = False
    crs["audio_mode"] = "SILENT_ACTION"
    crs["is_scene_turn"] = False
    crs["characters_present"] = list(in_frame)
    crs["primary_character_id"] = lead
    crs["ots_shoulder_cid"] = ""
    for _stale_c in ("on_camera_listener", "foreground_element", "spatial_anchor", "kf_context", "prop_continuity", "prop_state_carried"):
        crs.pop(_stale_c, None)
    crs["lip_visibility"] = "none"
    crs["lead_face_required"] = False
    crs["framing"] = "Medium Wide Shot" if len(in_frame) >= 2 else "Medium Shot"
    crs["lens_mm"] = 35
    crs["continuity_role"] = "character_cross"
    crs["shot_craft"] = "room_floor_approach"
    crs["camera_craft_v4"] = "establishing_wide_master"
    crs["gaze"] = f"looking screen-{target_side}" if door_side != target_side else f"looking screen-{opp_target}"
    crs["camera_angle"] = (
        f"35mm locked-off medium-wide room approach on the screen-{target_side} zone framing {nm} walking across the "
        f"floor from screen-{door_side} to stop {end_mark_phrase} while {ally_clause}"
    )
    crs["opening_state"] = (
        f"On the screen-{target_side} half of the room, {ally_clause}; {nm} enters from the screen-{door_side} frame "
        f"edge in mid-stride walking briskly across the floor toward {end_mark_phrase}, mouths closed."
    )
    crs["action_summary"] = (
        f"{nm} walks briskly across the room floor with measured footsteps from screen-{door_side} and comes to a "
        f"grounded halt {end_mark_phrase}, turning to face screen-{opp_target} while {ally_nm} remains on mark."
    )
    crs["duration_s"] = 4
    crs["target_trim_duration_s"] = 2.6
    crs["needed_duration_s"] = 2.6
    crs["estimated_screen_s"] = 2.6
    crs["camera_motion"] = "static"
    crs["camera_move"] = "static"
    crs["post_camera_motion"] = "static"
    crs["subpixel_move"] = "static"
    crs["lock_static_camera"] = True
    crs["blocking"] = {
        "tier": "two" if len(in_frame) >= 2 else "medium",
        "in_frame": list(in_frame),
        "plate": f"side_{target_side}",
        "bank_side": target_side,
        "door_side": door_side,
        "same_bank_cluster": len(in_frame) >= 2,
        "cross_end_side_of_ally": end_side_of_ally,
        "z_depth": {c: "mid" for c in in_frame},
    }
    return crs


def make_threshold_exit_beat(
    template_beat: Mapping[str, Any],
    departing_cids: Sequence[str],
    floorplan: SceneFloorplan,
    char_map: Mapping[str, Mapping[str, Any]],
    char_names: Optional[Mapping[str, str]],
    *,
    loc_obj: Optional[Mapping[str, Any]] = None,
    in_place: bool = False,
) -> Dict[str, Any]:
    """Build or convert a clean silent threshold/corridor departure shot for `departing_cids` before they leave `ON_STAGE`."""
    ex = dict(template_beat) if in_place else copy.deepcopy(dict(template_beat))
    base_bid = str(template_beat.get("beat_id") or "B000")
    if not in_place:
        ex["beat_id"] = f"{base_bid}_EXT"
        ex.pop("shot_id", None)
        ex.pop("scene_card_overlay", None)
    cids = [str(c) for c in departing_cids[:2] if c]
    lead = cids[0]
    bank_side = floorplan.side_by_cid.get(lead, "right")
    door_side = infer_doorway_side(loc_obj) or bank_side
    open_plan = not has_interior_doorframe(loc_obj)
    names = " and ".join(_human_label(c, char_names, char_map) for c in cids)
    verb_step = "take" if len(cids) >= 2 else "takes"

    ex["dialogue"] = ""
    ex["narration"] = ""
    ex["voiceover_text"] = ""
    ex["voiceover_utt_ids"] = []
    ex["dialogue_utterances"] = []
    ex["speaker"] = ""
    ex["speaker_id"] = ""
    ex["addressee"] = None
    ex["offscreen_narrator"] = False
    ex["audio_mode"] = "SILENT_ACTION"
    ex["is_scene_turn"] = False
    ex["characters_present"] = list(cids)
    ex["primary_character_id"] = lead
    ex["ots_shoulder_cid"] = ""
    for _stale_x in ("on_camera_listener", "foreground_element", "spatial_anchor", "kf_context", "prop_continuity", "prop_state_carried"):
        ex.pop(_stale_x, None)
    ex["lip_visibility"] = "none"
    ex["lead_face_required"] = False
    ex["framing"] = "Medium Shot" if len(cids) == 1 else "Medium Two-Shot"
    ex["lens_mm"] = 50 if len(cids) == 1 else 35
    ex["continuity_role"] = "character_exit"
    ex["shot_craft"] = "departure_hold_lingering"
    ex["camera_craft_v4"] = "departure_hold_lingering"
    ex["gaze"] = f"looking screen-{door_side}"
    if open_plan:
        ex["camera_angle"] = (
            f"{'50mm' if len(cids) == 1 else '35mm'} locked-off windowless interior elevator corridor departure setup "
            f"framing {names} in three-quarter rear-side profile walking away down the smooth cream corridor toward screen-{door_side}"
        )
        ex["opening_state"] = (
            f"{names} seen in three-quarter rear-side departure profile walking away down a windowless cream interior "
            f"elevator corridor toward screen-{door_side}, mouths closed, hands out of frame."
        )
        ex["action_summary"] = (
            f"{names} {verb_step} two unhurried steps away down the windowless interior corridor toward screen-{door_side} "
            "while the camera remains completely stationary."
        )
    else:
        ex["camera_angle"] = (
            f"{'50mm' if len(cids) == 1 else '35mm'} locked-off windowless interior hallway departure setup looking out "
            f"through the open wooden doorway framing {names} in three-quarter rear-side profile walking away down the cream corridor toward screen-{door_side}"
        )
        ex["opening_state"] = (
            f"{names} seen in three-quarter rear-side departure profile stepping outward through the open wooden doorway "
            f"and facing away down a windowless cream interior hallway corridor toward screen-{door_side}, mouths closed, hands out of frame."
        )
        ex["action_summary"] = (
            f"{names} {verb_step} two unhurried steps outward away from the doorway down the windowless interior hallway "
            f"corridor toward screen-{door_side} while the camera remains completely stationary."
        )
    ex["duration_s"] = 4
    ex["target_trim_duration_s"] = 2.5
    ex["needed_duration_s"] = 2.5
    ex["estimated_screen_s"] = 2.5
    ex["camera_motion"] = "static"
    ex["camera_move"] = "static"
    ex["post_camera_motion"] = "static"
    ex["subpixel_move"] = "static"
    ex["lock_static_camera"] = True
    ex["blocking"] = {
        "tier": "two" if len(cids) >= 2 else "medium",
        "in_frame": list(cids),
        "exits": list(cids),
        "exit_side": {c: door_side for c in cids},
        "plate": "detail",
        "bank_side": door_side,
        "door_side": door_side,
        "open_plan_corridor": open_plan,
        "same_bank_cluster": len(cids) >= 2,
    }
    return ex


def _shot_scene_key(sh: Mapping[str, Any]) -> str:
    blk = sh.get("blocking") if isinstance(sh.get("blocking"), Mapping) else {}
    return str(sh.get("scene_id") or blk.get("scene") or f"{sh.get('chapter_id')}|{sh.get('location')}")


def _shot_in_frame(sh: Mapping[str, Any]) -> List[str]:
    blk = sh.get("blocking") if isinstance(sh.get("blocking"), Mapping) else {}
    raw = blk.get("in_frame") if isinstance(blk.get("in_frame"), list) else (sh.get("characters_present") or [])
    return [str(c) for c in raw if c]


def _shot_side_map(sh: Mapping[str, Any]) -> Dict[str, str]:
    blk = sh.get("blocking") if isinstance(sh.get("blocking"), Mapping) else {}
    out: Dict[str, str] = {}
    sp = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), Mapping) else {}
    marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
    for cid in _shot_in_frame(sh):
        s_raw = str(sp.get(cid) or ((marks.get(cid) or {}).get("side") if isinstance(marks.get(cid), Mapping) else "") or "").lower()
        s_clean = s_raw.replace("screen-", "").strip()
        if s_clean in ("left", "right"):
            out[cid] = s_clean
    ots_shd = str(sh.get("ots_shoulder_cid") or blk.get("ots_shoulder_cid") or "").strip()
    prim = str(sh.get("primary_character_id") or "").strip()
    if ots_shd and prim and prim in out and ots_shd in _shot_in_frame(sh):
        out[ots_shd] = _spatial.opposite_side(out[prim])
    return out


_TIME_ELLIPSIS_RE = re.compile(
    r"\b(?:next\s+(?:morning|day|evening|night)|later\s+that|hours?\s+later|minutes?\s+later|"
    r"days?\s+later|weeks?\s+later|months?\s+later|years?\s+(?:later|earlier|ago)|"
    r"before\s+dawn|at\s+dawn|at\s+dusk|that\s+(?:night|evening|morning|afternoon)|"
    r"flashback|meanwhile|intercut|cut\s+to\s+later|the\s+following\s+(?:day|morning))\b",
    re.I,
)
_ARRIVAL_BRIDGE_RE = re.compile(
    r"\b(?:arrives?|steps?\s+(?:into|inside|through|onto)|walks?\s+(?:into|inside|through|up\s+to|down\s+the)|"
    r"enters?|pulls?\s+up|opens?\s+the\s+door|pushes?\s+(?:open|through)|outside\s+the|exterior\b|ext\.)\b",
    re.I,
)


_MOTIVATED_TRANSITION_KINDS = frozenset({
    "dissolve", "cross_dissolve", "fade", "fade_out", "fade_in", "fade_to_black",
    "wipe", "time_cut", "time_ellipsis", "ellipsis", "montage", "flashback", "match_cut",
})


_TRIVIAL_MOTIVATION_RE = re.compile(
    r"\b(?:no\s+reason|blah|lorem|ipsum|placeholder|dummy|tbd|todo|random|just\s+cut|"
    r"hard\s+cut|jump\s+cut|direct\s+cut|straight\s+cut|smash\s+cut)\b",
    re.IGNORECASE,
)
_FILMIC_TRANSITION_CUE_RE = re.compile(
    r"\b(?:sound\s+bridge|audio\s+bridge|pre-?lap|j-?cut|l-?cut|voiceover|narration|match\s+cut|"
    r"time\s+jump|time\s+ellipsis|ellipsis|later|morning|dawn|dusk|evening|night|next\s+day|"
    r"hours?\s+later|minutes?\s+later|days?\s+later|weeks?\s+later|arrival|arrives?|enters?|entering|"
    r"exits?|exiting|departs?|departure|walks?|walking|drives?|driving|travels?|corridor|hallway|"
    r"doorway|threshold|flashback|intercut|parallel|montage|dissolve|fade|title\s+card|time\s+card|"
    r"exterior|establishing|reaction\s+cut|cutaway|footsteps|phone\s+ring|knock|bus|train|rain)\b",
    re.IGNORECASE,
)


_NEGATED_MOTIVATION_RE = re.compile(
    r"\b(?:no|not|never|none|nobody|nothing|without|neither|nor|zero|absent|missing|lacks?|lacking|"
    r"omitted|omits?|omit|skipped|skips?|skip|excluded|excludes?|removed|removes?|dropped|drops?|"
    r"cancelled|canceled|cancels?|rejected|rejects?|declined|declines?|refused|refuses?|"
    r"abandoned|abandons?|denied|denies?|voided|prevented|blocked|cut\s+out|left\s+out|"
    r"fails?|failed|failing|unable|incapable|hesitates?|hesitated|stops?\s+short|stops?\s+before|turns?\s+back|"
    r"isn't|aren't|wasn't|weren't|doesn't|don't|didn't|won't|wouldn't|can't|cannot|couldn't|shouldn't|"
    r"hasn't|haven't|hadn't)\b",
    re.IGNORECASE,
)
_IMAGINED_TRANSITION_RE = re.compile(
    r"\b(?:imagines?|imagined|imagining|dreams?|dreamed|wishes?|wished|pretends?|pretended|fantasizes?)\b",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"(?<!\bext)(?<!\bint)[.!?]+(?:\s+|$)|[;\n]+|,\s*(?:and|but|while|though|although|yet)\b",
    re.IGNORECASE,
)
_POST_CUE_CANCEL_RE = re.compile(
    r"^\s*(?:not\b|never\b|none\b|false\b|no\b|[:\-—]+\s*(?:no|none|false|omitted|absent|cancelled|canceled)\b|"
    r"(?:[\w\s]{0,25})\b(?:is|was|were|are)\s+(?:omitted|absent|cancelled|canceled|skipped|rejected|denied|impossible)\b)",
    re.IGNORECASE,
)
_CAUSAL_TEXT_STOP = frozenset({
    "the", "and", "with", "from", "that", "this", "into", "over", "onto", "then", "than",
    "they", "them", "their", "there", "while", "where", "when", "his", "her", "its", "for",
    "are", "was", "were", "has", "have", "had", "not", "but", "out", "off", "she", "him",
})


def _shot_has_unnegated_cue(
    shot: Mapping[str, Any],
    fields: Sequence[str],
    cue_re: "re.Pattern[str]",
    *,
    strict_p1: bool,
) -> bool:
    """R6-M04 / R7-M04: evaluate departure/arrival cues per field and independent clause, rejecting pre-cue
    negation/inability/imagination (`never`, `fails to`, `unable to`, `refuses to`, `imagines`) and direct
    post-cue cancellation (`is omitted/absent`), while allowing benign trailing manner phrases (`without speaking`)
    and preserving exact P0 joined matching when `strict_p1=False`."""
    if not strict_p1:
        joined = " ".join(str(shot.get(k) or "") for k in fields)
        return bool(cue_re.search(joined))
    for k in fields:
        raw_val = str(shot.get(k) or "").strip()
        if not raw_val:
            continue
        for clause in _CLAUSE_SPLIT_RE.split(raw_val):
            cl = clause.strip()
            if not cl:
                continue
            cl_norm = cl.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u2032", "'")
            for m_cue in cue_re.finditer(cl):
                prefix = cl_norm[:m_cue.end()]
                suffix = cl_norm[m_cue.end():]
                if (
                    not _NEGATED_MOTIVATION_RE.search(prefix)
                    and not _IMAGINED_TRANSITION_RE.search(prefix)
                    and not _POST_CUE_CANCEL_RE.search(suffix)
                ):
                    return True
    return False


def _valid_transition_motivation(text: Any) -> bool:
    """True only for a genuine filmic transition rationale (R2-M01 / R3-08 / R3-M02 / R4-M01 / R5-M02: rejects filler,
    punctuation variants, contractions, imagined/non-real wording, and absence/omission/cancellation wording)."""
    if not isinstance(text, str):
        return False
    raw_low = text.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u2032", "'")
    if _NEGATED_MOTIVATION_RE.search(raw_low) or _IMAGINED_TRANSITION_RE.search(raw_low):
        return False
    norm = " ".join(re.sub(r"[^a-zA-Z0-9\s]", " ", raw_low).split())
    if len(norm) < 12 or _TRIVIAL_MOTIVATION_RE.search(norm) or _NEGATED_MOTIVATION_RE.search(norm):
        return False
    letters_only = re.sub(r"[^a-z]", "", norm)
    if len(set(letters_only)) < 5:
        return False
    words = re.findall(r"[a-z]{2,}", norm)
    if len(words) < 3 or len(set(words)) < 3:
        return False
    return bool(_FILMIC_TRANSITION_CUE_RE.search(norm))


def _is_motivated_cross_scene_transition(
    prev_shot: Mapping[str, Any],
    curr_shot: Mapping[str, Any],
    *,
    has_shared_char: bool = True,
    strict_p1: bool = True,
) -> bool:
    """Return True when a location change across scenes has a visible film bridge, exit, arrival, time ellipsis,
    genuine establishing wide, or (in strict_p1) validated transition_motivation (Audit G07 / G07-P1 / R3-M02)."""
    tr_prev = str(prev_shot.get("scene_transition") or "").strip().lower().replace("-", "_").replace(" ", "_")
    tr_curr = str(curr_shot.get("scene_transition") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if (
        prev_shot.get("is_flashback") or curr_shot.get("is_flashback")
        or curr_shot.get("is_time_ellipsis") or curr_shot.get("time_jump")
        or tr_prev in _MOTIVATED_TRANSITION_KINDS or tr_curr in _MOTIVATED_TRANSITION_KINDS
        or curr_shot.get("scene_card_overlay") or curr_shot.get("super_text") or curr_shot.get("time_card")
        or prev_shot.get("is_intercut") or curr_shot.get("is_intercut")
        or (strict_p1 and (
            _valid_transition_motivation(curr_shot.get("transition_motivation"))
            or _valid_transition_motivation(prev_shot.get("transition_motivation"))
        ))
    ):
        return True
    blk_a = prev_shot.get("blocking") if isinstance(prev_shot.get("blocking"), Mapping) else {}
    blk_b = curr_shot.get("blocking") if isinstance(curr_shot.get("blocking"), Mapping) else {}
    role_a = str(prev_shot.get("continuity_role") or "").lower()
    role_b = str(curr_shot.get("continuity_role") or "").lower()
    shot_role_b = str(curr_shot.get("shot_role") or "").lower()
    framing_b = str(curr_shot.get("framing") or "").lower()
    tier_b = str(blk_b.get("tier") or "").lower()

    if not strict_p1:
        # P0 compatibility mode (exact match to P0 HEAD for legacy review_s1_v1-only bibles without P1 flags — R2-H03 / R3-02)
        if (
            "wide" in framing_b
            or "establishing" in framing_b
            or "insert" in framing_b
            or tier_b in ("wide", "establishing", "insert")
            or role_b in ("character_entrance", "scene_establishing", "establishing", "v3_arrival_tilt_feet_to_hand")
            or shot_role_b == "establishing"
            or bool(blk_b.get("enters"))
        ):
            return True
    else:
        # Genuine establishing / arrival / threshold shot opening the new location (G07-P1: bare Medium Wide or bare Insert
        # with no establishing/departure/arrival/ellipsis/match-cut cue does NOT exempt a cross-scene teleport!)
        is_genuine_establishing = (
            "establishing" in framing_b
            or tier_b == "establishing"
            or role_b in ("character_entrance", "scene_establishing", "establishing", "v3_arrival_tilt_feet_to_hand")
            or shot_role_b == "establishing"
            or bool(blk_b.get("enters"))
        )
        if is_genuine_establishing:
            return True
        # Pure Wide Shot (NOT Medium Wide) opening a different-cast scene or empty location establishes the new space
        if (not has_shared_char) and ("wide" in framing_b and "medium" not in framing_b) and not _shot_in_frame(curr_shot):
            return True

    # Preceding shot explicitly exited / departed the previous location (visible fields only, never hidden subtext)
    if role_a == "character_exit" or bool(blk_a.get("exits")):
        return True
    if _shot_has_unnegated_cue(prev_shot, ("action_summary", "opening_state", "narration"), _DEPARTURE_CUE_RE, strict_p1=strict_p1):
        return True

    # Current shot states explicit visible time ellipsis or arrival/exterior bridge (never hidden subtext; R4-M01/R5-M02/R6-M04: per-clause negation/imagined check)
    curr_fields = ("action_summary", "opening_state", "narration", "location_name")
    if _shot_has_unnegated_cue(curr_shot, curr_fields, _TIME_ELLIPSIS_RE, strict_p1=strict_p1):
        return True
    if _shot_has_unnegated_cue(curr_shot, curr_fields, _ARRIVAL_BRIDGE_RE, strict_p1=strict_p1):
        return True
    return False


CAUSAL_DEPENDENCY_KEYS: Tuple[str, ...] = (
    "requires_beat_id",
    "requires_shot_id",
    "causal_precondition_beat_id",
    "causal_precondition_shot_id",
    "transition_bridge_for",
)


def _canon_dep_set(raw: Any) -> Optional[List[str]]:
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    if isinstance(raw, (list, tuple)):
        if not all(isinstance(x, str) and x.strip() for x in raw):
            return None
        return [x.strip() for x in raw]
    return None


def merge_and_check_causal_dependencies(
    beats: Sequence[Mapping[str, Any]],
    kept_shots: Sequence[Mapping[str, Any]],
    *,
    all_shots: Optional[Sequence[Mapping[str, Any]]] = None,
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Shared G07-P1 / R3-H04 validator across preprod_review.code_checks() AND cli._assemble() post-cut paths:
    checks authored beat order, compiled shot order, rejects manifest null/[]/replacement overrides that conflict
    with authored beat dependencies, and enforces the union of authored + compiled dependencies on execution order."""
    beat_list = [b for b in (beats or []) if isinstance(b, Mapping)]
    shot_list = [s for s in (kept_shots or []) if isinstance(s, Mapping)]
    all_list = [s for s in (all_shots if all_shots is not None else shot_list) if isinstance(s, Mapping)]

    shot_to_beat: Dict[str, str] = {
        str(s["shot_id"]): str(s["beat_id"])
        for s in all_list
        if s.get("shot_id") and s.get("beat_id")
    }
    beat_by_id: Dict[str, Dict[str, Any]] = {}
    beat_order: Dict[str, int] = {}
    duplicate_beat_ids: List[str] = []
    for idx_ord, b_item in enumerate(beat_list):
        raw_bid = str(b_item.get("beat_id") or "").strip()
        if not raw_bid:
            continue
        if raw_bid not in beat_by_id:
            beat_by_id[raw_bid] = dict(b_item)
            beat_order[raw_bid] = idx_ord
        else:
            if raw_bid not in duplicate_beat_ids:
                duplicate_beat_ids.append(raw_bid)
            existing_b = beat_by_id[raw_bid]
            # R6-H03: never allow a duplicate authored beat_id without dependencies to overwrite an earlier dependency!
            for ck_dup in CAUSAL_DEPENDENCY_KEYS:
                v_old = _canon_dep_set(existing_b.get(ck_dup)) or []
                v_new = _canon_dep_set(b_item.get(ck_dup))
                if v_new is None and ck_dup in b_item and b_item[ck_dup] is not None:
                    existing_b[ck_dup] = b_item[ck_dup]
                else:
                    merged_dup = list(dict.fromkeys(list(v_old) + list(v_new or [])))
                    if merged_dup:
                        existing_b[ck_dup] = merged_dup if len(merged_dup) > 1 else merged_dup[0]

    breaks: List[Dict[str, Any]] = []
    seen: set = set()

    def _add(pb: Dict[str, Any]) -> None:
        k = (pb["shot_id"], pb["issue"])
        if k not in seen:
            seen.add(k)
            breaks.append(pb)

    for dup_bid in duplicate_beat_ids:
        _add({
            "shot_id": dup_bid,
            "required_id": "beat_id",
            "issue": f"CAUSAL_PRECONDITION_CONFLICT:{dup_bid}->duplicate_authored_beat_id",
        })

    if beat_list and all_shots is None:
        for pb in detect_causal_precondition_breaks(beat_list, shot_to_beat=shot_to_beat):
            _add(pb)

    def _enrich(src_shots: Sequence[Mapping[str, Any]], check_conflicts: bool) -> List[Dict[str, Any]]:
        enriched: List[Dict[str, Any]] = []
        for s in src_shots:
            merged = dict(s)
            sid = str(s.get("shot_id") or s.get("beat_id") or "")
            b_src = beat_by_id.get(str(s.get("beat_id") or ""))
            if b_src:
                for ck in CAUSAL_DEPENDENCY_KEYS:
                    if ck not in b_src or b_src[ck] is None:
                        continue
                    b_vals = _canon_dep_set(b_src[ck])
                    if not b_vals:
                        continue
                    if ck not in s:
                        merged[ck] = list(b_vals) if len(b_vals) > 1 else b_vals[0]
                    else:
                        s_vals = _canon_dep_set(s[ck])
                        if s_vals is None:
                            # Malformed shot value will also be flagged by detect_causal_precondition_breaks
                            if check_conflicts:
                                _add({
                                    "shot_id": sid,
                                    "required_id": ck,
                                    "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid}->{ck}(authored={b_vals},shot=malformed)",
                                })
                            merged[ck] = list(b_vals) if len(b_vals) > 1 else b_vals[0]
                        else:
                            missing_from_shot = [v for v in b_vals if v not in s_vals]
                            if missing_from_shot and check_conflicts:
                                _add({
                                    "shot_id": sid,
                                    "required_id": missing_from_shot[0],
                                    "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid}->{ck}(authored={b_vals},shot={s_vals})",
                                })
                            union_vals = list(dict.fromkeys(list(b_vals) + list(s_vals)))
                            merged[ck] = union_vals if len(union_vals) > 1 else union_vals[0]
            enriched.append(merged)
        return enriched

    if shot_list:
        # R4-H04 / R5-H02: validate authored causal dependencies unconditionally (malformed objects, missing beat_id
        # on authored causal beats, unmapped causal beats, AND surviving shots stripped of beat_id when beats declare causality!)
        mapped_beats_in_all = {str(s.get("beat_id") or "") for s in all_list if s.get("beat_id")}
        any_authored_causal = False
        for idx_b, b in enumerate(beat_list):
            bid_b = str(b.get("beat_id") or "").strip()
            has_authored_dep = False
            for ck in CAUSAL_DEPENDENCY_KEYS:
                if ck not in b or b[ck] is None:
                    continue
                b_vals = _canon_dep_set(b[ck])
                if b_vals is None:
                    any_authored_causal = True
                    _add({
                        "shot_id": bid_b or f"beat[{idx_b}]",
                        "required_id": ck,
                        "issue": f"CAUSAL_PRECONDITION_MALFORMED:{bid_b or f'beat[{idx_b}]'}->{ck}(authored_malformed)",
                    })
                elif b_vals:
                    has_authored_dep = True
                    any_authored_causal = True
            if has_authored_dep:
                if not bid_b:
                    _add({
                        "shot_id": f"beat[{idx_b}]",
                        "required_id": "beat_id",
                        "issue": f"CAUSAL_PRECONDITION_MALFORMED:beat[{idx_b}]->authored_causal_beat_missing_beat_id",
                    })
                elif bid_b not in mapped_beats_in_all:
                    _add({
                        "shot_id": bid_b,
                        "required_id": bid_b,
                        "issue": f"CAUSAL_PRECONDITION_CONFLICT:{bid_b}->unmapped_beat_id_in_manifest",
                    })
        if any_authored_causal and beat_by_id:
            for s in shot_list:
                sid_s = str(s.get("shot_id") or "")
                bid_s = str(s.get("beat_id") or "").strip()
                if not bid_s or bid_s not in beat_by_id:
                    _add({
                        "shot_id": sid_s or "unknown_shot",
                        "required_id": "beat_id",
                        "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_s or 'unknown_shot'}->surviving_shot_missing_or_unknown_beat_id({bid_s!r})",
                    })

            def _norm_act(m: Mapping[str, Any]) -> str:
                return " ".join(str(m.get("action_summary") or "").split()).strip().lower()

            def _content_toks(m: Mapping[str, Any], keys: Sequence[str]) -> set:
                txt = " ".join(str(m.get(k) or "") for k in keys)
                return {w for w in re.findall(r"[a-z]{3,}", txt.lower()) if w not in _CAUSAL_TEXT_STOP}

            beat_toks_map = {
                bid_k: _content_toks(b_obj, ("action_summary", "dialogue", "narration", "opening_state"))
                for bid_k, b_obj in beat_by_id.items()
            }
            beat_act_map = {bid_k: _norm_act(b_obj) for bid_k, b_obj in beat_by_id.items()}

            # R7-H03: when `bible` is available, compile canonical reference shots from `beat_list` so `shot_id` -> `beat_id`
            # and `compiled_prompt` -> `beat_id` bindings are verified directly against ScreenplayCompiler (defeating
            # swap+reverse+stripped-action, swap+reverse+swapped-action, and near-identical trailing-period edits)!
            ref_sid_to_bid: Dict[str, str] = {}
            ref_bid_prompts: Dict[str, set] = {}
            locs_fallback = False
            if isinstance(bible, Mapping) and not duplicate_beat_ids:
                try:
                    from .screenplay_compiler import ScreenplayCompiler as _sc_causal
                except Exception:
                    _sc_causal = None
                if _sc_causal is not None:
                    bible_dict = dict(bible)
                    if not isinstance(bible_dict.get("locations"), list) or not bible_dict.get("locations"):
                        # R8-H04: deleting bible.locations must not switch the canonical shot_id/prompt binding off
                        locs_fallback = True
                        bible_dict["locations"] = [{"id": "LOC_DEFAULT", "name": "Default", "look_verbatim": "room"}]
                    beats_clean = [dict(bx) for bx in beat_list if isinstance(bx, Mapping) and bx.get("beat_id")]
                    for _idx_ls, _ls in enumerate((None, False, True)):
                        for _am in ("native_drama", "hybrid_narrated", "narrated_drama"):
                            try:
                                _cref = _sc_causal.compile_shots(
                                    bible_dict, copy.deepcopy(beats_clean), audio_mode=_am, strict_bible=False, long_shots=_ls,
                                )
                            except Exception:
                                continue
                            for _rsh in (_cref.get("shots") or []):
                                if not isinstance(_rsh, Mapping):
                                    continue
                                _rsid = str(_rsh.get("shot_id") or "").strip()
                                _rbid = str(_rsh.get("beat_id") or "").strip()
                                _rp = _rsh.get("compiled_prompt")
                                if _idx_ls == 0 and _am == "native_drama" and _rsid and _rbid and _rsid not in ref_sid_to_bid:
                                    ref_sid_to_bid[_rsid] = _rbid
                                if _rbid and isinstance(_rp, str) and _rp.strip():
                                    ref_bid_prompts.setdefault(_rbid, set()).add(_rp)
            manifest_looks_compiled = bool(ref_sid_to_bid) and (
                any(isinstance(x.get("compiled_prompt"), str) and x["compiled_prompt"].strip() for x in all_list)
                or any(str(x.get("shot_id") or "").strip() in ref_sid_to_bid for x in all_list)
            )

            def _fold(txt: Any) -> str:
                return " ".join(str(txt or "").split()).lower()

            beat_act_fold = {bk: _fold(bo.get("action_summary")) for bk, bo in beat_by_id.items()}
            beat_spoken_fold = {
                bk: [s_f for s_f in (_fold(bo.get("dialogue")), _fold(bo.get("narration"))) if len(s_f) >= 10]
                for bk, bo in beat_by_id.items()
            }

            # R8-H04: ScreenplayCompiler numbers SHOT_NNN in beat order, so a larger shot number may never carry an earlier
            # beat (independent of bible.locations, beats.json prompts and action_summary on the shot)
            numbered: List[Tuple[int, str, str]] = []
            for s_num in all_list:
                m_num = re.match(r"SHOT_(\d+)", str(s_num.get("shot_id") or "").strip())
                b_num = str(s_num.get("beat_id") or "").strip()
                if m_num and b_num in beat_order:
                    numbered.append((int(m_num.group(1)), str(s_num.get("shot_id")), b_num))
            numbered.sort(key=lambda x: x[0])
            max_ord_seen = -1
            for _n, sid_n, bid_n in numbered:
                if beat_order[bid_n] < max_ord_seen:
                    _add({
                        "shot_id": sid_n,
                        "required_id": bid_n,
                        "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_n}->shot_id_number_order_contradicts_beat_order({bid_n})",
                    })
                max_ord_seen = max(max_ord_seen, beat_order[bid_n])

            # R6-H03 / R7-H03: enforce authored beat order, canonical compiled shot_id/prompt mapping, & shot-to-beat integrity
            prev_ord = -1
            prev_bid_seen = ""
            for s_chk in all_list:
                sid_chk = str(s_chk.get("shot_id") or s_chk.get("beat_id") or "unknown_shot").strip()
                bid_chk = str(s_chk.get("beat_id") or "").strip()
                if not bid_chk or bid_chk not in beat_by_id:
                    continue
                if sid_chk in ref_sid_to_bid and ref_sid_to_bid[sid_chk] != bid_chk:
                    _add({
                        "shot_id": sid_chk,
                        "required_id": ref_sid_to_bid[sid_chk],
                        "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->compiled_shot_id_belongs_to_{ref_sid_to_bid[sid_chk]}_not_{bid_chk}",
                    })
                if manifest_looks_compiled and ref_bid_prompts.get(bid_chk):
                    sp_raw = s_chk.get("compiled_prompt")
                    if not isinstance(sp_raw, str) or not sp_raw.strip():
                        _add({
                            "shot_id": sid_chk,
                            "required_id": bid_chk,
                            "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->compiled_prompt_missing_for_{bid_chk}",
                        })
                    elif sp_raw not in ref_bid_prompts[bid_chk] and any(
                        sp_raw in op_set for obid, op_set in ref_bid_prompts.items() if obid != bid_chk
                    ):
                        _add({
                            "shot_id": sid_chk,
                            "required_id": bid_chk,
                            "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->compiled_prompt_belongs_to_other_beat(claimed={bid_chk})",
                        })
                cp_fold = _fold(s_chk.get("compiled_prompt"))
                if cp_fold:
                    own_act = beat_act_fold.get(bid_chk, "")
                    own_in = len(own_act) >= 8 and own_act in cp_fold
                    other_hit = next(
                        (ob for ob, oa in beat_act_fold.items()
                         if ob != bid_chk and len(oa) >= 8 and oa != own_act and oa not in own_act and oa in cp_fold),
                        None,
                    )
                    if not other_hit:
                        own_spoken = set(beat_spoken_fold.get(bid_chk, ()))
                        other_hit = next(
                            (ob for ob, sp_list in beat_spoken_fold.items()
                             if ob != bid_chk and any(sp not in own_spoken and sp in cp_fold for sp in sp_list)),
                            None,
                        )
                    if other_hit and not own_in:
                        _add({
                            "shot_id": sid_chk,
                            "required_id": bid_chk,
                            "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->compiled_prompt_action_belongs_to_{other_hit}(claimed={bid_chk})",
                        })
                src_bid_raw = str(s_chk.get("source_beat_id") or "").strip()
                if src_bid_raw and src_bid_raw != bid_chk:
                    _add({
                        "shot_id": sid_chk,
                        "required_id": src_bid_raw,
                        "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->source_beat_id_mismatch(beat_id={bid_chk},source_beat_id={src_bid_raw})",
                    })
                cur_ord = beat_order.get(bid_chk, -1)
                if cur_ord >= 0 and prev_ord >= 0 and cur_ord < prev_ord:
                    _add({
                        "shot_id": sid_chk,
                        "required_id": prev_bid_seen,
                        "issue": f"CAUSAL_PRECONDITION_REORDERED:{sid_chk}->manifest_beat_order({bid_chk}_after_{prev_bid_seen})",
                    })
                if cur_ord >= 0:
                    prev_ord = max(prev_ord, cur_ord)
                    if cur_ord == prev_ord:
                        prev_bid_seen = bid_chk
                s_act = _norm_act(s_chk)
                claimed_act = beat_act_map.get(bid_chk, "")
                if s_act and claimed_act and s_act != claimed_act:
                    matched_other = next(
                        (obid for obid, oact in beat_act_map.items() if obid != bid_chk and oact == s_act),
                        None,
                    )
                    if matched_other is not None:
                        _add({
                            "shot_id": sid_chk,
                            "required_id": matched_other,
                            "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->swapped_beat_id(claimed={bid_chk},content_matches={matched_other})",
                        })
                        continue
                s_toks = _content_toks(s_chk, ("action_summary", "dialogue", "narration", "opening_state"))
                if not s_toks:
                    s_toks = _content_toks(s_chk, ("visual_prompt", "compiled_prompt", "prompt"))
                c_toks = beat_toks_map.get(bid_chk) or set()
                if s_toks and c_toks:
                    for obid, o_toks in beat_toks_map.items():
                        if obid == bid_chk or not o_toks:
                            continue
                        uniq_c = c_toks - o_toks
                        uniq_o = o_toks - c_toks
                        if uniq_c and uniq_o and len(s_toks & uniq_c) == 0 and len(s_toks & uniq_o) >= 2:
                            _add({
                                "shot_id": sid_chk,
                                "required_id": obid,
                                "issue": f"CAUSAL_PRECONDITION_CONFLICT:{sid_chk}->swapped_beat_id_tokens(claimed={bid_chk},content_matches={obid})",
                            })
                            break
        enr_kept = _enrich(shot_list, check_conflicts=True)
        enr_all = _enrich(all_list, check_conflicts=True) if all_shots is not None else None
        if enr_all is not None:
            for pb_all in detect_causal_precondition_breaks(enr_all):
                _add(pb_all)
        for pb in detect_causal_precondition_breaks(enr_kept, enr_all):
            _add(pb)
    return breaks


def detect_causal_precondition_breaks(
    kept_shots: Sequence[Mapping[str, Any]],
    all_shots: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    shot_to_beat: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Audit G07-P1 / R2-H04: verify causal preconditions (`requires_beat_id`, `requires_shot_id`,
    `causal_precondition_shot_id`, `causal_precondition_beat_id`, `transition_bridge_for`) are well-typed,
    present in their exact beat/shot namespace (never cross-contaminating beat_id with shot_id), AND ordered
    strictly BEFORE every dependent shot."""
    breaks: List[Dict[str, Any]] = []
    beat_pos: Dict[str, int] = {}
    shot_pos: Dict[str, int] = {}
    for idx, sh in enumerate(kept_shots):
        bval = str(sh.get("beat_id") or "").strip()
        sval = str(sh.get("shot_id") or "").strip()
        if bval and bval not in beat_pos:
            beat_pos[bval] = idx
        if sval and sval not in shot_pos:
            shot_pos[sval] = idx
    if shot_to_beat:
        for sid_k, bid_v in shot_to_beat.items():
            sk, bv = str(sid_k or "").strip(), str(bid_v or "").strip()
            if sk and bv and bv in beat_pos and sk not in shot_pos:
                shot_pos[sk] = beat_pos[bv]

    def _parse_ids(raw: Any, cur_id: str, fld: str) -> List[str]:
        if raw is None:
            return []
        if isinstance(raw, str):
            s = raw.strip()
            if not s:
                breaks.append({"shot_id": cur_id, "required_id": fld, "issue": f"CAUSAL_PRECONDITION_MALFORMED:{cur_id}->{fld}(empty)"})
                return []
            return [s]
        if isinstance(raw, (list, tuple)):
            if not raw:
                return []
            out_ids: List[str] = []
            for item in raw:
                if isinstance(item, str) and item.strip():
                    out_ids.append(item.strip())
                else:
                    breaks.append({"shot_id": cur_id, "required_id": fld, "issue": f"CAUSAL_PRECONDITION_MALFORMED:{cur_id}->{fld}({type(item).__name__})"})
            return out_ids
        breaks.append({"shot_id": cur_id, "required_id": fld, "issue": f"CAUSAL_PRECONDITION_MALFORMED:{cur_id}->{fld}({type(raw).__name__})"})
        return []

    def _resolve_bridge_target_pos(tgt: str) -> Optional[int]:
        if tgt in shot_pos:
            return shot_pos[tgt]
        if tgt in beat_pos:
            return beat_pos[tgt]
        return None

    for idx, sh in enumerate(kept_shots):
        cur_id = str(sh.get("shot_id") or sh.get("beat_id") or f"#{idx + 1}")
        for fld in ("requires_beat_id", "causal_precondition_beat_id"):
            if fld in sh:
                for rid in _parse_ids(sh.get(fld), cur_id, fld):
                    if rid not in beat_pos:
                        breaks.append({"shot_id": cur_id, "required_id": rid, "issue": f"CAUSAL_PRECONDITION_DROPPED:{cur_id}->missing({rid})"})
                    elif beat_pos[rid] >= idx:
                        breaks.append({"shot_id": cur_id, "required_id": rid, "issue": f"CAUSAL_PRECONDITION_REORDERED:{cur_id}->after({rid})"})
        for fld in ("requires_shot_id", "causal_precondition_shot_id"):
            if fld in sh:
                for rid in _parse_ids(sh.get(fld), cur_id, fld):
                    if rid not in shot_pos:
                        breaks.append({"shot_id": cur_id, "required_id": rid, "issue": f"CAUSAL_PRECONDITION_DROPPED:{cur_id}->missing({rid})"})
                    elif shot_pos[rid] >= idx:
                        breaks.append({"shot_id": cur_id, "required_id": rid, "issue": f"CAUSAL_PRECONDITION_REORDERED:{cur_id}->after({rid})"})
        # Check surviving transition bridge ordering: bridge MUST precede its target!
        if "transition_bridge_for" in sh:
            for tgt in _parse_ids(sh.get("transition_bridge_for"), cur_id, "transition_bridge_for"):
                tpos = _resolve_bridge_target_pos(tgt)
                if tpos is not None and idx >= tpos:
                    breaks.append({
                        "shot_id": tgt,
                        "required_id": cur_id,
                        "issue": f"CAUSAL_BRIDGE_REORDERED:{tgt}->bridge_after({cur_id})",
                    })
    # Also detect if an authored transition bridge shot (`transition_bridge_for`) was dropped while its target survived
    if all_shots is not None:
        kept_shot_ids = set(shot_pos.keys())
        kept_beat_ids = set(beat_pos.keys())
        for sh in all_shots:
            s_id = str(sh.get("shot_id") or "").strip()
            b_id = str(sh.get("beat_id") or "").strip()
            bid_s = s_id or b_id
            if not bid_s:
                continue
            still_present = (s_id and s_id in kept_shot_ids) or (not s_id and b_id in kept_beat_ids)
            if still_present:
                continue
            if "transition_bridge_for" in sh:
                for tgt in _parse_ids(sh.get("transition_bridge_for"), bid_s, "transition_bridge_for"):
                    if _resolve_bridge_target_pos(tgt) is not None:
                        breaks.append({
                            "shot_id": tgt,
                            "required_id": bid_s,
                            "issue": f"CAUSAL_BRIDGE_DROPPED:{tgt}->missing_bridge({bid_s})",
                        })
    return breaks


def detect_pair_transition_issues(
    prev_shot: Mapping[str, Any],
    curr_shot: Mapping[str, Any],
    *,
    strict_p1: bool = True,
) -> List[str]:
    """Inspect a single cut `(prev_shot -> curr_shot)` for same-scene axial/setup jump cuts AND cross-scene teleports (G07 / G07-P1)."""
    in_a, in_b = _shot_in_frame(prev_shot), _shot_in_frame(curr_shot)
    if _shot_scene_key(prev_shot) != _shot_scene_key(curr_shot):
        loc_a = str(prev_shot.get("location") or prev_shot.get("location_id") or "").strip()
        loc_b = str(curr_shot.get("location") or curr_shot.get("location_id") or "").strip()
        shared = sorted(set(in_a) & set(in_b))
        if loc_a and loc_b and loc_a != loc_b:
            if shared and not _is_motivated_cross_scene_transition(prev_shot, curr_shot, has_shared_char=True, strict_p1=strict_p1):
                return [f"SEQ_CROSS_SCENE_UNMOTIVATED_JUMP:{loc_a}->{loc_b}({','.join(shared)})"]
            if strict_p1 and (not shared) and not _is_motivated_cross_scene_transition(prev_shot, curr_shot, has_shared_char=False, strict_p1=True):
                return [f"SEQ_CROSS_SCENE_UNMOTIVATED_CUT:{loc_a}->{loc_b}(no_shared_char)"]
        return []
    issues: List[str] = []
    if not in_a or not in_b:
        return []

    # 1. Identical canonical camera setup back-to-back inside the same scene (violates 30-degree / 2-rung rule)
    slot_a = str(prev_shot.get("canonical_setup_slot") or "").strip()
    slot_b = str(curr_shot.get("canonical_setup_slot") or "").strip()
    if slot_a and slot_b and slot_a == slot_b:
        issues.append(f"SEQ_SAME_SETUP_JUMPCUT:{slot_a}")
    elif not slot_a and not slot_b and in_a == in_b:
        fa = str(prev_shot.get("framing") or "").strip().lower()
        fb = str(curr_shot.get("framing") or "").strip().lower()
        blk_a0 = prev_shot.get("blocking") if isinstance(prev_shot.get("blocking"), Mapping) else {}
        blk_b0 = curr_shot.get("blocking") if isinstance(curr_shot.get("blocking"), Mapping) else {}
        shd_a0 = str(prev_shot.get("ots_shoulder_cid") or blk_a0.get("ots_shoulder_cid") or "").strip()
        shd_b0 = str(curr_shot.get("ots_shoulder_cid") or blk_b0.get("ots_shoulder_cid") or "").strip()
        prim_a0 = str(prev_shot.get("primary_character_id") or prev_shot.get("speaker") or "").strip()
        prim_b0 = str(curr_shot.get("primary_character_id") or curr_shot.get("speaker") or "").strip()
        # Shot/reverse-shot OTS flips `ots_shoulder_cid` or focal subject across the 180-degree axis (~120 deg move),
        # so it is a reverse angle, NOT a same-setup jump cut.
        if fa and fa == fb and shd_a0 == shd_b0 and (not prim_a0 or not prim_b0 or prim_a0 == prim_b0):
            issues.append(f"SEQ_SAME_SETUP_JUMPCUT:{','.join(in_a)}@{fa}")

    # 2. Foreground-Swap / Opposite-Slot Swap Jump Cut:
    #    e.g. `[Gavin(left), Claire(right)] -> [Miriam(left), Claire(right)]` where one side holds the exact same
    #    focal character at the same non-wide framing while the opposite screen slot swaps to a different actor!
    blk_a = prev_shot.get("blocking") if isinstance(prev_shot.get("blocking"), Mapping) else {}
    blk_b = curr_shot.get("blocking") if isinstance(curr_shot.get("blocking"), Mapping) else {}
    tier_a = str(blk_a.get("tier") or "").lower()
    tier_b = str(blk_b.get("tier") or "").lower()
    role_a = str(prev_shot.get("continuity_role") or "")
    role_b = str(curr_shot.get("continuity_role") or "")
    if (
        len(in_a) == 2
        and len(in_b) == 2
        and set(in_a) != set(in_b)
        and tier_a not in ("wide", "insert")
        and tier_b not in ("wide", "insert")
        and role_a not in ("character_entrance", "character_cross", "character_exit")
        and role_b not in ("character_entrance", "character_cross", "character_exit")
        and not bool(blk_a.get("same_bank_cluster"))
        and not bool(blk_b.get("same_bank_cluster"))
    ):
        sides_a = _shot_side_map(prev_shot)
        sides_b = _shot_side_map(curr_shot)
        shared = set(in_a) & set(in_b)
        if len(shared) == 1:
            anchor = next(iter(shared))
            other_a = next(c for c in in_a if c != anchor)
            other_b = next(c for c in in_b if c != anchor)
            if (
                sides_a.get(anchor)
                and sides_a.get(anchor) == sides_b.get(anchor)
                and sides_a.get(other_a)
                and sides_a.get(other_a) == sides_b.get(other_b)
            ):
                # Especially egregious when `anchor` was the facing primary subject in BOTH shots (e.g. OTS_Claire_OVER_Gavin -> OTS_Claire_OVER_Miriam)
                # or both shots are 2-shots sharing the same background!
                prim_a = str(prev_shot.get("primary_character_id") or "")
                prim_b = str(curr_shot.get("primary_character_id") or "")
                shd_a = str(prev_shot.get("ots_shoulder_cid") or blk_a.get("ots_shoulder_cid") or "")
                shd_b = str(curr_shot.get("ots_shoulder_cid") or blk_b.get("ots_shoulder_cid") or "")
                if (prim_a == anchor and prim_b == anchor) or (not shd_a and not shd_b):
                    issues.append(
                        f"SEQ_FOREGROUND_SWAP_JUMPCUT:anchor={anchor}({sides_a[anchor]}),swapped={other_a}->{other_b}({sides_a[other_a]})"
                    )
    return issues


def audit_sequence_continuity(
    shots: Sequence[Mapping[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Mechanically validate scene presence lifecycle, plate occupancy, OTS ref hygiene, and cut-to-cut transitions."""
    if not shots or (bible is not None and not enabled(bible)):
        return []

    char_map = {
        str(c.get("id")): c
        for c in ((bible or {}).get("characters") or [])
        if isinstance(c, Mapping) and c.get("id")
    }
    findings: List[Dict[str, Any]] = []

    # Group shots into contiguous scene runs
    runs: List[Tuple[str, List[Mapping[str, Any]]]] = []
    for sh in shots:
        sk = _shot_scene_key(sh)
        if not runs or runs[-1][0] != sk:
            runs.append((sk, []))
        runs[-1][1].append(sh)

    for sk, sc_shots in runs:
        if not sc_shots:
            continue
        on_stage: Set[str] = set()
        departed: Set[str] = set()
        first_char_shot_seen = False

        # Precompute last appearance index of every character in this scene run
        last_idx_in_scene: Dict[str, int] = {}
        for idx, sh in enumerate(sc_shots):
            for c in _shot_in_frame(sh):
                last_idx_in_scene[c] = idx

        for idx, sh in enumerate(sc_shots):
            sid = str(sh.get("shot_id") or f"#{idx + 1}")
            blk = sh.get("blocking") if isinstance(sh.get("blocking"), Mapping) else {}
            in_f = _shot_in_frame(sh)
            role = str(sh.get("continuity_role") or "")
            is_ins = "insert" in str(sh.get("framing") or "").lower() or sh.get("cutaway_type") == "prop_insert"

            if not is_ins and in_f:
                enters_here = {str(c) for c in (blk.get("enters") or []) if c}
                if role == "character_entrance" or sh.get("shot_craft") == "arrival_eyeline_bridge":
                    enters_here.update(in_f)

                if not first_char_shot_seen:
                    on_stage.update(in_f)
                    first_char_shot_seen = True
                else:
                    for c in in_f:
                        if c in departed and c not in enters_here:
                            findings.append(
                                {
                                    "code": "SEQ_DEPARTED_CHARACTER_RESURRECTED",
                                    "severity": "HARD",
                                    "shot_id": sid,
                                    "detail": f"{c} reappeared in {sk} after departing without an entrance shot.",
                                }
                            )
                        elif c not in on_stage and c not in enters_here:
                            # Exterior 3/4 arrival tilt immediately followed by `character_entrance` for `c` is a valid pre-entrance beat
                            is_valid_pre_entrance_tilt = (
                                role == "v3_arrival_tilt_feet_to_hand"
                                and (idx + 1) < len(sc_shots)
                                and str(sc_shots[idx + 1].get("continuity_role") or "") == "character_entrance"
                                and c in _shot_in_frame(sc_shots[idx + 1])
                            )
                            if is_valid_pre_entrance_tilt:
                                continue
                            # Check if character was already listed in opening `blocking.present` (<=3-person scene where Shot 0 was a tight opener)
                            init_pres = {str(x) for x in ((sc_shots[0].get("blocking") or {}).get("present") or []) if x}
                            sc0_in = set(_shot_in_frame(sc_shots[0]))
                            if len(sc0_in) >= 3 or c not in init_pres:
                                findings.append(
                                    {
                                        "code": "SEQ_UNMOTIVATED_ENTRANCE",
                                        "severity": "HARD",
                                        "shot_id": sid,
                                        "detail": f"{c} appeared mid-scene in {sk} without a doorway/arrival entrance shot.",
                                    }
                                )
                            on_stage.add(c)
                    on_stage.update(enters_here)

                # Check plate vs off-frame on-stage occupants:
                # Full-room `master` plate is illegal when on-stage characters are excluded from `in_frame`!
                plate_now = str(blk.get("plate") or "master")
                off_on_stage = [c for c in on_stage if c not in in_f and c not in departed]
                if plate_now == "master" and off_on_stage and role not in ("character_entrance", "character_cross", "character_exit"):
                    findings.append(
                        {
                            "code": "SEQ_EMPTY_MASTER_PLATE_BEHIND_OCCUPIED_ROOM",
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": (
                                f"Shot frames {in_f} on full-room 'master' plate while on-stage cast {off_on_stage} "
                                "would vanish from their occupied room furniture; use bank-scoped side plate."
                            ),
                        }
                    )

                # Check OTS back-shoulder frontal reference / frontal face leak
                ots_shd = str(sh.get("ots_shoulder_cid") or blk.get("ots_shoulder_cid") or "").strip()
                if ots_shd and ots_shd in char_map:
                    shd_anchor = str((char_map[ots_shd] or {}).get("anchor_image") or "").strip()
                    shd_anchor_name = shd_anchor.replace("\\", "/").split("/")[-1] if shd_anchor else ""
                    extra_names = [str(r).replace("\\", "/").split("/")[-1] for r in (sh.get("extra_refs") or [])]
                    if shd_anchor_name and shd_anchor_name in extra_names:
                        findings.append(
                            {
                                "code": "SEQ_OTS_FRONTAL_REF_OR_LOOK_LEAK",
                                "severity": "HARD",
                                "shot_id": sid,
                                "detail": f"OTS back-shoulder {ots_shd} frontal anchor '{shd_anchor_name}' leaked into video extra_refs.",
                            }
                        )

                # Process explicit exits on this shot
                exits_here = {str(c) for c in (blk.get("exits") or []) if c}
                if role == "character_exit":
                    exits_here.update(in_f)
                if exits_here:
                    for ec in exits_here:
                        on_stage.discard(ec)
                        departed.add(ec)
                else:
                    # Detect silent mid-scene abandonment: if the NEXT shot explicitly declares remaining cast "Alone..."
                    # while currently `on_stage` characters never appear again and had no exit shot!
                    if (idx + 1) < len(sc_shots):
                        nxt_act = str(sc_shots[idx + 1].get("action_summary") or "")
                        if _ALONE_OPENER_RE.search(nxt_act):
                            nxt_in = set(_shot_in_frame(sc_shots[idx + 1]))
                            abandoned = [
                                c for c in sorted(on_stage)
                                if c not in nxt_in and last_idx_in_scene.get(c, -1) <= idx
                            ]
                            if abandoned:
                                findings.append(
                                    {
                                        "code": "SEQ_UNMOTIVATED_DISAPPEARANCE",
                                        "severity": "HARD",
                                        "shot_id": str(sc_shots[idx + 1].get("shot_id") or sid),
                                        "detail": f"{abandoned} vanished before '{nxt_act[:45]}...' with no preceding character_exit shot.",
                                    }
                                )

            # Check pairwise cut transition from previous character shot in this scene
            if idx >= 1:
                prev_sh = sc_shots[idx - 1]
                for issue in detect_pair_transition_issues(prev_sh, sh):
                    code, _, detail = issue.partition(":")
                    findings.append(
                        {
                            "code": code,
                            "severity": "HARD",
                            "shot_id": sid,
                            "detail": f"Cut {prev_sh.get('shot_id')} -> {sid}: {detail}",
                        }
                    )

    # Check cross-scene boundary transitions across contiguous scene runs (G07)
    for r_idx in range(1, len(runs)):
        prev_run_shots = runs[r_idx - 1][1]
        curr_run_shots = runs[r_idx][1]
        if not prev_run_shots or not curr_run_shots:
            continue
        prev_edge = prev_run_shots[-1]
        curr_edge = curr_run_shots[0]
        for issue in detect_pair_transition_issues(prev_edge, curr_edge):
            code, _, detail = issue.partition(":")
            findings.append(
                {
                    "code": code,
                    "severity": "HARD",
                    "shot_id": str(curr_edge.get("shot_id") or ""),
                    "detail": f"Cross-scene cut {prev_edge.get('shot_id')} -> {curr_edge.get('shot_id')}: {detail}",
                }
            )

    return findings
