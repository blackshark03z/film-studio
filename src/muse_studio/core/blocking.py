"""Scene blocking (blocking_v1): who is present in a scene, where each one stands, and what a shot shows.

Design: docs/muse/BLOCKING_COVERAGE_DESIGN.md. Flag ``world_rules.blocking_v1`` (JSON ``true`` only), default OFF.
Nothing here runs with the flag off: the compiler, ref_pack and the keyframe composer only call in after ``enabled``.

Marks are master-relative (the same frame as ``set_facts``): ``side`` left/right, ``depth`` front/mid/back, ``at`` a
landmark. A mark changes only through a beat's ``blocking.moves``; presence only through ``enters`` / ``exits`` and
the cumulative default (a character stays from the beat that first lists them until an explicit exit).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from muse_studio.core.director_pass import _authored_turn, size_class
from muse_studio.core.preprod_axis import both_human, opposite, scene_axis_enabled, side_of
from studio_face import scene_boundary as _sb
from studio_face.characters import is_cast

FLAG = "blocking_v1"
PAIR_FLAG = "pair_side_v1"   # needs blocking_v1 + scene_axis_v1: a derived mark never puts a talking pair on one side
EDGE_FLAG = "presence_edge_v1"   # needs blocking_v1: medium singles keep the same-band neighbour partly in frame
EDGE_MAX = 2
GAP_G2_FLAG = "gap_g2_v1"   # strand-scoped scene state, group-shot finding, size progression rule
STRAND_SEP = "@"
GROUP_CAST_MAX = 4          # people a group fill keeps in frame (the video cast cap)
REVERSAL_RUN = 2            # consecutive direction changes of >= 1 rung (4 shots: tight-wide-tight-wide) = a reversal run
DEPTHS = ("front", "mid", "back")
SINGLES_RUN_MAX = 4
SOLO_CLAUSE = "Only this character in frame, same cast and wardrobe as the reference."

_DEPTH_WORD = {"front": "in the foreground", "mid": "in the mid-ground", "back": "in the background"}
_MOVE_RE = re.compile(r"\b(walks?|walking|steps? (?:up|forward|toward|towards|in|out|onto|off|back)|cross(?:es|ing)?|"
                      r"approach(?:es|ing)?|backs? away|strides?|advances?|charges?|rushes?|runs?)\b", re.I)
_LANDMARK_RE = re.compile(r"^(.*?)\s+(?:sit|sits|stand|stands|is|are|lies|lie|runs|run|rests|hangs|leans|waits)\b", re.I)


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """True only for the JSON boolean ``true`` (absent, "true" or 1 = OFF)."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def edge_enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """presence_edge_v1: JSON ``true`` only, and only with blocking_v1 on (the flag is a no-op alone)."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return enabled(bible) and isinstance(rules, Mapping) and rules.get(EDGE_FLAG) is True


def gap_g2_enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """gap_g2_v1: JSON ``true`` only. Strand-scoped scene state (Q06), a group-shot fill finding (S11), the size
    progression rule (C08). Independent of ``blocking_v1`` for the pure checks; ``resolve`` only runs under it."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(GAP_G2_FLAG) is True


def pair_side_enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    """pair_side_v1: JSON ``true`` only, and only with blocking_v1 AND scene_axis_v1 on (the sides only matter to the
    per-scene axis gate; the flag is a no-op alone)."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return (enabled(bible) and scene_axis_enabled(bible) and isinstance(rules, Mapping)
            and rules.get(PAIR_FLAG) is True)


# ------------------------------------------------------------------------------------------------------ shot tier
def tier(framing: Any) -> str:
    sc = size_class(framing)
    if sc in ("MWS", "WS", "EWS"):
        return "wide"
    if sc == "TWO":
        return "two"
    if sc in ("ECU", "CU", "MCU"):
        return "tight"
    if sc == "OTS":
        return "ots"
    if sc == "INSERT":
        return "insert"
    return "medium"


# --------------------------------------------------------------------------------------------------------- scenes
def _beat_loc(b: Mapping[str, Any]) -> str:
    return str(b.get("location") or b.get("location_id") or "")


def scene_keys(beats: Sequence[Mapping[str, Any]], bible: Optional[Mapping[str, Any]] = None) -> List[str]:
    """One scene key per beat: an authored ``scene_id``, else the first beat_id of the run of beats with the same
    (chapter, location).

    scene_boundary_v1 (``bible`` given and the flag on): the shared boundary decides (``studio_face.scene_boundary``): a
    time jump, a scene-card overlay or a real transition also starts a scene, so a return to a place after a time jump
    is a new scene with fresh presence and marks."""
    if _sb.enabled(bible):
        return _sb.scene_ids(beats)
    keys: List[str] = []
    prev: Optional[tuple] = None
    cur = ""
    for i, b in enumerate(beats):
        if b.get("scene_id"):
            cur = str(b["scene_id"])
            prev = ("__authored__", cur)
            keys.append(cur)
            continue
        sig = (str(b.get("chapter_id") or "CH01"), _beat_loc(b))
        if sig != prev:
            cur = str(b.get("beat_id") or f"#{i + 1}")
            prev = sig
        keys.append(cur)
    return keys


def _strand_info(beats: Sequence[Mapping[str, Any]], bible: Optional[Mapping[str, Any]] = None
                 ) -> "tuple[List[str], List[str]]":
    """gap_g2_v1 (Q06): (state keys, strand names), index-aligned with ``beats``.

    A strand is one thread of an intercut scene. A beat's strand is its authored ``strand`` text, else its location
    when that differs from the scene's first beat, else the strand of the scene's first beat (the main strand, which
    keeps the plain scene key; any other strand gets ``<scene>@<strand>``). A scene with a single strand returns the
    plain keys and an empty strand name, so a film without an intercut is untouched."""
    keys = scene_keys(beats, bible)
    main: Dict[str, str] = {}
    first_loc: Dict[str, str] = {}
    seen: Dict[str, List[str]] = {}
    names: List[str] = []
    for b, k in zip(beats, keys):
        loc, ex = _beat_loc(b), str(b.get("strand") or "").strip()
        if k not in main:
            first_loc[k], main[k] = loc, (ex or loc)
            seen[k] = [main[k]]
        name = ex or (loc if loc and loc != first_loc[k] else main[k])
        if name not in seen[k]:
            seen[k].append(name)
        names.append(name)
    if all(len(v) == 1 for v in seen.values()):
        return keys, ["" for _ in keys]
    out = [k if n == main[k] else f"{k}{STRAND_SEP}{n}" for k, n in zip(keys, names)]
    return out, [n if len(seen[k]) > 1 else "" for k, n in zip(keys, names)]


def strand_keys(beats: Sequence[Mapping[str, Any]], bible: Optional[Mapping[str, Any]] = None) -> List[str]:
    """Per-beat scene + strand state key (see ``_strand_info``)."""
    return _strand_info(beats, bible)[0]


def landmark(loc: Optional[Mapping[str, Any]], side: str) -> Optional[str]:
    """The landmark of the first set fact that names exactly ``side`` ("the gravel drive and ..."), else None."""
    for fact in (loc or {}).get("set_facts") or []:
        if side_of(fact) == f"screen-{side}":
            m = _LANDMARK_RE.match(str(fact).strip())
            if m and m.group(1).strip():
                head = m.group(1).strip().rstrip(",")
                return head[0].lower() + head[1:]
    return None


def opposite_side(side: str) -> str:
    return "right" if side == "left" else "left"


def _norm_mark(raw: Any) -> Optional[Dict[str, str]]:
    if not isinstance(raw, Mapping):
        return None
    side = str(raw.get("side") or "").lower().replace("screen-", "")
    if side not in ("left", "right"):
        return None
    depth = str(raw.get("depth") or "front").lower()
    out = {"side": side, "depth": depth if depth in DEPTHS else "front"}
    if raw.get("at"):
        out["at"] = str(raw["at"]).strip()
    return out


def gaze_side(char: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The side a character stands on from its axis_gaze (eyes screen-left -> stands right), else None."""
    stand = opposite(side_of((char or {}).get("axis_gaze")))
    return stand.replace("screen-", "") if stand else None


def default_side(char: Optional[Mapping[str, Any]], taken: Sequence[str]) -> str:
    """The gaze side, else the side with fewer marks so far (tie -> left). ``taken`` = the sides already marked.
    With the gaze-known characters marked first this matches ``pair_placement``: a partner with no gaze takes the
    side opposite the one whose gaze is known; two with no gaze keep arrival order (left, right)."""
    side = gaze_side(char)
    if side:
        return side
    return "right" if list(taken).count("left") > list(taken).count("right") else "left"


def _graph_side(graph: Any, a: str, b: str) -> Optional[str]:
    """Screen side a trip a -> b leaves by ("right" for left-to-right travel), from the location graph; else None."""
    direction = graph.direction(a, b) if graph is not None and a and b and a != b else None
    return None if direction is None else ("right" if direction == "left-to-right" else "left")


def _scene_pairs(chars: Mapping[Any, Mapping[str, Any]], beats: Sequence[Mapping[str, Any]],
                 keys: Sequence[str]) -> Dict[str, Dict[str, List[str]]]:
    """pair_side_v1: {scene key: {character id: [partners]}} for the two people a multi-person beat names first (the pair
    ``film_qc_engine._pair_facing_findings`` checks), human pairs only (an animal or an extra has no eyeline to keep)."""
    out: Dict[str, Dict[str, List[str]]] = {}
    for b, key in zip(beats, keys):
        present = [str(c) for c in b.get("characters_present") or []]
        if len(present) < 2 or present[0] == present[1]:
            continue
        a, c = chars.get(present[0]), chars.get(present[1])
        if a is None or c is None or not both_human(a, c):
            continue
        edges = out.setdefault(key, {})
        for x, y in ((present[0], present[1]), (present[1], present[0])):
            if y not in edges.setdefault(x, []):
                edges[x].append(y)
    return out


def resolve(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]], graph: Any = None) -> List[Dict[str, Any]]:
    """Per beat (index-aligned): {"scene", "present", "marks", "moves", "derived"} plus, only when there is one,
    ``exit_side`` / ``enter_side`` ({id: "left" | "right"}, WP-K).

    ``marks`` are the marks at the START of the beat (the first frame); ``moves`` the marks the beat ends on.
    ``exit_side``: a character in ``blocking.exits`` leaves by the side of the mark the beat ends on, or, when
    ``graph`` (location_graph_v1) knows the way to the next beat's place, by the side that travel direction leaves.
    ``enter_side``: the next time that character comes in at ANOTHER place they keep the travel direction across the
    cut (exit screen-left -> enter screen-right; the graph direction when known); back at the same place they use the
    side they left by, and only when the beat lists them in ``blocking.enters``. An ``enters`` id with no earlier exit
    comes in from its own mark's side."""
    chars = {c.get("id"): c for c in bible.get("characters", []) or [] if isinstance(c, Mapping)}
    locs = {l.get("id"): l for l in bible.get("locations", []) or [] if isinstance(l, Mapping)}
    authored = bible.get("scene_blocking") if isinstance(bible.get("scene_blocking"), Mapping) else {}
    g2 = gap_g2_enabled(bible)
    keys, strands = _strand_info(beats, bible) if g2 else (scene_keys(beats, bible), [])
    sb_on = _sb.enabled(bible)
    authored_keys: Dict[str, str] = {}
    if sb_on:   # a beat that records its source id wins; a later insert without one (a cutaway) never overrides it
        for b, key in zip(beats, keys):
            if "authored_scene_id" in b:
                authored_keys.setdefault(key, str(b.get("authored_scene_id") or "").strip())
        for b, key in zip(beats, keys):
            authored_keys.setdefault(key, str(b.get("scene_id") or "").strip())

    def _authored_scene(key: str) -> Any:
        got = authored.get(key)
        if got is not None or not sb_on or (g2 and STRAND_SEP in key):   # a strand never borrows the main strand's cast
            return got
        return authored.get(authored_keys.get(key, ""))   # source identity, never a guessed numeric suffix
    pairs = _scene_pairs(chars, beats, keys) if pair_side_enabled(bible) else {}   # {} = off
    out: List[Dict[str, Any]] = []
    scene = None
    present: List[str] = []
    marks: Dict[str, Dict[str, str]] = {}
    derived: Dict[str, bool] = {}
    leaving: List[str] = []
    loc: Mapping[str, Any] = {}
    last_exit: Dict[str, tuple] = {}   # id -> (side, place) of the last exit, film-wide
    casts: List[List[str]] = []   # who each beat brings on: its own cast, enters, and at a scene opening the authored cast
    opened: set = set()   # gap_g2_v1: strands of the current scene already opened (a return restores state, see below)
    def _scene_event_cids(b_item: Mapping[str, Any], kind: str) -> List[str]:
        evs = b_item.get("scene_events")
        if not isinstance(evs, Sequence) or isinstance(evs, (str, bytes)):
            return []
        want = kind.lower()
        return [
            str(ev["character_id"])
            for ev in evs
            if isinstance(ev, Mapping)
            and str(ev.get("type") or ev.get("event") or "").strip().lower() == want
            and ev.get("character_id")
        ]

    for i, (b, key) in enumerate(zip(beats, keys)):
        bk = b.get("blocking") if isinstance(b.get("blocking"), Mapping) else {}
        opens = i == 0 or key != keys[i - 1]
        if g2 and opens:
            if i and keys[i - 1].split(STRAND_SEP)[0] != key.split(STRAND_SEP)[0]:
                opened.clear()
            opens = key not in opened   # a strand return never brings the authored cast on again: who left stays gone
            opened.add(key)
        sb = _authored_scene(key) if opens else None
        opening = (sb.get("present") or []) if isinstance(sb, Mapping) else []
        sc_cast = b.get("scene_cast") if isinstance(b.get("scene_cast"), Sequence) and not isinstance(b.get("scene_cast"), (str, bytes)) else []
        ev_in = _scene_event_cids(b, "enter")
        casts.append([str(c) for c in [*opening, *sc_cast, *(b.get("characters_present") or []), *(bk.get("enters") or []), *ev_in]])
    saved: Dict[str, tuple] = {}   # gap_g2_v1: per-strand state of the scene being intercut (cleared on a new scene)
    for i, (b, key) in enumerate(zip(beats, keys)):
        if key != scene:
            if g2 and scene is not None:
                if scene.split(STRAND_SEP)[0] != key.split(STRAND_SEP)[0]:
                    saved.clear()
                else:
                    saved[scene] = (present, marks, derived, leaving, loc)
            if g2 and key in saved:   # back to a strand of the same scene: its own cast, marks and place come back
                present, marks, derived, leaving, loc = saved.pop(key)
                scene = key
            else:
                scene, present, marks, derived, leaving = key, [], {}, {}, []
                loc = locs.get(_beat_loc(b)) or {}
                sb = _authored_scene(key) if isinstance(_authored_scene(key), Mapping) else {}
                for cid in sb.get("present") or []:
                    if cid not in present:
                        present.append(str(cid))
                for cid, m in (sb.get("marks") or {}).items():
                    nm = _norm_mark(m)
                    if nm:
                        marks[str(cid)] = nm
                        derived[str(cid)] = False
        for cid in leaving:
            if cid in present:
                present.remove(cid)
        leaving = []
        bk = b.get("blocking") if isinstance(b.get("blocking"), Mapping) else {}
        explicit = {str(c) for c in [*(bk.get("enters") or []), *_scene_event_cids(b, "enter")]}
        enter_side: Dict[str, str] = {}
        for cid in casts[i]:
            if not cid:
                continue
            fresh = cid not in present
            if fresh:
                present.append(cid)
            if cid in last_exit:   # the first appearance after an exit uses it up, however the person is listed
                side, there = last_exit.pop(cid)
                here = _beat_loc(b)
                if there and here and there != here:
                    gs = _graph_side(graph, there, here)
                    enter_side[cid] = (opposite_side(gs) if gs else opposite_side(side))
                elif cid in explicit:
                    enter_side[cid] = side
            elif fresh and cid in explicit:
                enter_side[cid] = ""   # filled from the mark below
        bk_marks_in = bk.get("marks") if isinstance(bk.get("marks"), Mapping) else {}
        seq_on = isinstance((bible or {}).get("world_rules"), Mapping) and (
            (bible or {})["world_rules"].get("cinema_staging_v2") is True
            or (bible or {})["world_rules"].get("sequence_continuity_v1") is True
        )
        new = [c for c in present if c not in marks]
        for cid in [c for c in new if gaze_side(chars.get(c))] + [c for c in new if not gaze_side(chars.get(c))]:
            if cid not in marks:
                pre_nm = _norm_mark(bk_marks_in.get(cid)) if seq_on else None
                if pre_nm is not None:
                    lm_pre = landmark(loc, pre_nm["side"])
                    if lm_pre and "at" not in pre_nm:
                        pre_nm["at"] = lm_pre
                    marks[cid] = pre_nm
                    derived[cid] = False
                    continue
                side = default_side(chars.get(cid), [m["side"] for m in marks.values()])
                partner_sides = [marks[p]["side"] for p in pairs.get(key, {}).get(cid, ()) if p in marks]
                if side in partner_sides and opposite_side(side) not in partner_sides:
                    side = opposite_side(side)   # a pair that talks cannot face each other from one side
                used = sum(1 for m in marks.values() if m["side"] == side)
                mark = {"side": side, "depth": DEPTHS[min(used, 2)]}
                lm = landmark(loc, side)
                if lm:
                    mark["at"] = lm
                marks[cid] = mark
                derived[cid] = True
        moves = {}
        for cid, m in (bk.get("moves") or {}).items():
            nm = _norm_mark(m)
            if nm:
                moves[str(cid)] = nm
        entry = {"scene": key, "present": list(present), "marks": copy.deepcopy({c: marks[c] for c in present}),
                 "moves": moves, "derived": {c: derived.get(c, True) for c in present}}
        if g2 and strands[i]:
            entry["strand"] = strands[i]
        enter_side = {c: (s or marks.get(c, {}).get("side", "")) for c, s in enter_side.items()}
        enter_side = {c: s for c, s in enter_side.items() if s}
        if enter_side:
            entry["enter_side"] = enter_side
        for cid, nm in moves.items():
            marks[cid] = nm
            derived[cid] = False
        leaving = [str(c) for c in [*(bk.get("exits") or []), *_scene_event_cids(b, "exit")]]
        exit_side: Dict[str, str] = {}
        for cid in leaving:
            if cid in present:
                # where this person is seen next (not where the film cuts to next)
                nxt = next((_beat_loc(beats[j]) for j in range(i + 1, len(beats)) if cid in casts[j]), "")
                side = _graph_side(graph, _beat_loc(b), nxt) or marks.get(cid, {}).get("side")
                if side:
                    exit_side[cid] = side
                    last_exit[cid] = (side, _beat_loc(b))
        if exit_side:
            entry["exit_side"] = exit_side
        out.append(entry)
    return out


# ------------------------------------------------------------------------------------------------- shot rendering
def short_look(char: Optional[Mapping[str, Any]]) -> str:
    look = str((char or {}).get("look_verbatim") or (char or {}).get("name") or "a person").strip()
    head = re.split(r"[,.;]", look, maxsplit=1)[0].strip()
    words = head.split()
    head = " ".join(words[:12])
    return (head[0].lower() + head[1:]) if head else "a person"


def position_text(mark: Mapping[str, Any]) -> str:
    txt = f"on screen-{mark['side']} {_DEPTH_WORD.get(mark.get('depth', 'front'), 'in the foreground')}"
    return txt + (f" by {mark['at']}" if mark.get("at") else "")


_SIDE_PHRASE = re.compile(r"\s*\b(?:on |to the |at the |at )?(?:the )?screen[- ](?:left|right)\b", re.I)
_SIDE_WORD = re.compile(r"\bscreen[- ](left|right)\b", re.I)
# split a two-sided fact after each side word ("... on screen-left and the porch ... on screen-right") or at ";"
_CLAUSE_SPLIT = re.compile(r"\s*;\s*|(?:(?<=left)|(?<=right))(?:\s*,\s*(?:and\s+)?|\s+and\s+)", re.I)


def _side_clauses(fact: str, want: str) -> Optional[str]:
    """A fact that names BOTH sides ("the truck sits on screen-left and the porch stands on screen-right"): keep only
    the clauses on ``want``'s side. None when no clause is on that side or a clause names both (fact dropped)."""
    keep: List[str] = []
    for part in (p for p in _CLAUSE_SPLIT.split(fact) if p and p.strip()):
        sides = {m.group(1).lower() for m in _SIDE_WORD.finditer(part)}
        if len(sides) > 1:
            return None
        if sides == {want}:
            keep.append(part)
    return " and ".join(keep) if keep else None


def facts_for_plate(loc: Optional[Mapping[str, Any]], plate: str) -> List[str]:
    """The set facts that hold in ``plate``'s frame.

    master/detail: all facts (master-relative). side_<s>: the facts on that side or on no side, with the screen-side
    words removed (a side crop re-centres the frame, so "screen-right" of the master is no longer screen-right).
    reverse: ``locations[].reverse_facts`` only (the master's features are behind the camera); none authored = no
    facts."""
    facts = [str(f) for f in (loc or {}).get("set_facts") or [] if f]
    if plate in ("side_left", "side_right"):
        want = plate.split("_", 1)[1]
        kept: List[str] = []
        for f in facts:
            sides = {m.group(1).lower() for m in _SIDE_WORD.finditer(f)}
            if len(sides) > 1:
                f = _side_clauses(f, want)
            elif sides and sides != {want}:
                f = None
            if f:
                kept.append(f)
        return [re.sub(r"\s+", " ", _SIDE_PHRASE.sub("", f)).strip() for f in kept]
    if plate == "reverse":
        return [str(f) for f in (loc or {}).get("reverse_facts") or [] if f]
    return facts


def _depth_rank(mark: Mapping[str, Any]) -> int:
    return DEPTHS.index(mark.get("depth", "front")) if mark.get("depth") in DEPTHS else 0


def edge_candidates(tier_: str, in_frame: Sequence[str], off: Sequence[str], marks: Mapping[str, Any],
                    primary_cid: Optional[str], *, reverse: bool = False, insert: bool = False) -> List[str]:
    """presence_edge_v1: who a medium single should keep partly in frame. The tier is medium, one person in frame (the
    subject, with a mark) and the off-frame present character's mark is on the subject's depth band or nearer the
    camera (a neighbour at that depth is inside the field of view; a deeper one stays behind the subject's plate). Max
    ``EDGE_MAX``, nearest first, ties in scene order. A reverse-plate single is not staged (its marks do not map to the
    screen). Shared by ``shot_blocking`` and the preprod ``PRESENCE_HIDDEN`` warning."""
    if tier_ != "medium" or insert or reverse or len(in_frame) != 1 or not primary_cid or in_frame[0] != primary_cid:
        return []
    sm = marks.get(primary_cid)
    if not isinstance(sm, Mapping) or sm.get("side") not in ("left", "right"):
        return []
    cands = [c for c in off if isinstance(marks.get(c), Mapping) and marks[c].get("side") in ("left", "right")
             and _depth_rank(marks[c]) <= _depth_rank(sm)]
    cands.sort(key=lambda c: (_depth_rank(marks[c]), list(off).index(c)))
    return cands[:EDGE_MAX]


def _edge_sentence(edge: Sequence[str], edge_side: Mapping[str, str], subject: str,
                   char_map: Mapping[str, Mapping[str, Any]], walkers: bool = False) -> str:
    parts = [f"{short_look(char_map.get(c))} stays partly in frame at the screen-{edge_side[c]} edge on their mark "
             f"(shoulder, arm and side of the head, soft focus, turned toward {subject}), silent and still"
             for c in edge]
    return "; ".join(parts) + ("; nobody else walks into frame." if walkers else "; nobody walks into frame.")


def _beat_active_cast(
    beat: Mapping[str, Any],
    candidates: Sequence[str],
    primary_cid: Optional[str],
    char_map: Mapping[str, Mapping[str, Any]],
) -> List[str]:
    """Return candidates explicitly active in `beat` (`primary_cid`, `addressee`, or named in action prose).

    Fixes `SHOT_149_CH08` where a 5-character recital scene dropped `CHAR_ESTHER` into `off_frame` behind passive
    early `scene_cast` entries even though `action_summary` explicitly staged `"glances up at Esther in the aisle"`.
    """
    active: List[str] = []
    cand_set = set(candidates)
    for k_id in (
        primary_cid,
        beat.get("addressee"),
        beat.get("addressee_id"),
        beat.get("listener_id"),
        beat.get("on_camera_listener"),
    ):
        cid_s = str(k_id or "").strip()
        if cid_s and cid_s in cand_set and cid_s not in active:
            active.append(cid_s)
    prose = " ".join(
        str(beat.get(f) or "").strip() for f in ("action_summary", "action", "pre_action")
    ).strip()
    if prose:
        for cid_c in candidates:
            if cid_c in active:
                continue
            cobj = char_map.get(cid_c) or {}
            raw_nm = str(cobj.get("name") or "").strip()
            tokens: List[str] = []
            if raw_nm:
                tokens.append(raw_nm)
                first_tok = raw_nm.split()[0].strip()
                if len(first_tok) >= 3:
                    tokens.append(first_tok)
            if any(re.search(rf"\b{re.escape(tok)}\b", prose, flags=re.I) for tok in tokens):
                active.append(cid_c)
    return active


def shot_blocking(state: Mapping[str, Any], beat: Mapping[str, Any], *, framing: str, chars_present: Sequence[str],
                  primary_cid: Optional[str], char_map: Mapping[str, Mapping[str, Any]],
                  loc: Optional[Mapping[str, Any]], insert: bool = False, empty: bool = False,
                  cast_cap: Optional[int] = None, presence_edge: bool = False) -> Dict[str, Any]:
    """The ``blocking`` block of one shot: tier, who is in frame, the location plate, the plate-aware set facts and
    the cast clause (None = keep the legacy clause). ``cast_cap`` (WP-O) is the routed video model's in-frame cast
    limit: a wide with more people keeps the first ``cast_cap`` (the primary always stays) and the rest go off frame.
    ``presence_edge`` (presence_edge_v1): see ``edge_candidates``; those people leave ``off_frame`` and get ``edge`` /
    ``edge_side`` / ``edge_clause`` keys and a cast clause that keeps them partly in frame at their side."""
    t = "insert" if insert else tier(framing)
    present = [c for c in state.get("present", [])]
    marks = dict(state.get("marks", {}))
    chars_present = [str(c) for c in chars_present or []]
    bk_in = beat.get("blocking") if isinstance(beat.get("blocking"), Mapping) else {}
    has_explicit_in_frame = (
        "in_frame" in bk_in
        and isinstance(bk_in.get("in_frame"), Sequence)
        and not isinstance(bk_in.get("in_frame"), (str, bytes))
    )
    if has_explicit_in_frame:
        in_frame: List[str] = [str(c) for c in bk_in["in_frame"] if str(c)]
        for c in in_frame:
            if c not in present:
                present.append(c)
    elif empty or (not chars_present and not primary_cid):
        in_frame = []
    elif t == "wide":
        # the beat's own cast first (so the first two are the legacy pair the axis / pair gates judge), then the rest
        # of the scene by depth
        lead = list(chars_present) + ([primary_cid] if primary_cid and primary_cid not in chars_present else [])
        others = sorted((c for c in present if c not in lead),
                        key=lambda c: (_depth_rank(marks.get(c, {})), present.index(c)))
        in_frame = lead + others
    elif t == "two" or len(chars_present) >= 2:
        in_frame = list(chars_present)
    elif t == "insert":
        in_frame = []
    else:
        in_frame = [primary_cid] if primary_cid else list(chars_present[:1])
    subject_mark = marks.get(primary_cid or "") if primary_cid else None
    intended_in_frame: Optional[List[str]] = None
    if cast_cap and t == "wide" and len(in_frame) > cast_cap:
        intended_in_frame = list(in_frame)
        kept = list(in_frame[:cast_cap])
        must_keep = _beat_active_cast(beat, in_frame, primary_cid, char_map)[:cast_cap]
        missing_must = [c for c in must_keep if c not in kept]
        if missing_must:
            must_set = set(must_keep)
            evictable_idx = [i for i in range(len(kept) - 1, -1, -1) if kept[i] not in must_set]
            for idx_ev, cid_m in zip(evictable_idx, missing_must):
                kept[idx_ev] = cid_m
        in_frame = kept

    explicit_plate = str(bk_in.get("plate") or "").strip()
    if explicit_plate in ("master", "detail", "reverse", "side_left", "side_right"):
        plate = explicit_plate
    elif insert:
        plate = "detail"
    elif not in_frame:
        plate = "master"
    elif t in ("wide", "two") or len(in_frame) >= 2:
        plate = "master"
    elif subject_mark:
        plate = f"side_{subject_mark['side']}"
    else:
        plate = "master"

    warnings: List[str] = []
    fallback_plate: Optional[str] = None
    if str(beat.get("camera_side") or "").lower() == "reverse":
        if plate.startswith("side_") and t in ("tight", "medium", "ots"):
            # v2: a reverse single draws on the location's reverse plate (the set behind the master camera) so its
            # background is the other half of the room. Screen direction does not change: the subject keeps the bible
            # gaze (axis gates unchanged), only the background turns. A missing / mirrored reverse plate falls back
            # to this side crop at keyframe time (plate_gate.blocking_plate, BLOCKING_REVERSE_PLATE_MISSING).
            plate, fallback_plate = "reverse", plate
        else:
            # a reverse wide / two-shot would flip every mark: not drawn, the master stays
            warnings.append("BLOCKING_REVERSE_UNSUPPORTED")
    off = [c for c in present if c not in in_frame]
    edge: List[str] = []
    edge_side: Dict[str, str] = {}
    edge_clause: Optional[str] = None
    if presence_edge:
        edge = edge_candidates(t, in_frame, off, marks, primary_cid,
                               reverse=(plate == "reverse" or str(beat.get("camera_side") or "").lower() == "reverse"),
                               insert=insert)
        edge_side = {c: str(marks[c]["side"]) for c in edge}
        off = [c for c in off if c not in edge]
    cast_clause: Optional[str] = None
    moves = dict(state.get("moves") or {})
    walkers = {c for k in ("exit_side", "enter_side") for c in (state.get(k) or {}) if c in in_frame}   # WP-K
    if t == "wide" and len(in_frame) >= 2:
        parts = [f"{short_look(char_map.get(c))} " + (
                     f"starts {position_text(marks[c])} and moves to end {position_text(moves[c])}" if c in moves
                     else position_text(marks[c]))
                 for c in in_frame if c in marks]
        if walkers:   # someone walks in or out: the lock covers only the others
            lock = ("Everyone else stays on their mark and in frame; nobody else enters."
                    if any(c not in walkers and c not in moves for c in in_frame) else "Nobody else enters.")
            cast_clause = "Blocking: " + "; ".join(parts) + f". {lock}"
        elif any(c in moves for c in in_frame):   # a movement beat: only the movers leave their mark
            cast_clause = ("Blocking: " + "; ".join(parts) + ". Everyone else stays on their mark; all of them stay "
                           "in frame; nobody else enters.")
        else:
            cast_clause = ("Blocking for the whole take: " + "; ".join(parts) + ". Every one of them stays on their "
                           "mark and in frame; nobody else enters.")
    elif t in ("medium", "two") and (off or edge) and in_frame:
        # in frame: no screen side (a side plate re-centres the frame); off frame: the side they are off to
        here = "; ".join(
            f"{short_look(char_map.get(c))} " + (
                (f"moves to {moves[c]['at']}" if moves[c].get("at") else "moves to their new mark") if c in moves
                else "stays on their mark" + (f" by {marks[c]['at']}" if marks.get(c, {}).get("at") else ""))
            for c in in_frame if c not in walkers)
        lead = f"{here}. " if here else ""
        if edge:   # presence_edge_v1: the same-band neighbour stays partly in frame, the rest are off frame
            subject = str((char_map.get(primary_cid or "") or {}).get("name") or "").strip() or short_look(
                char_map.get(primary_cid or ""))
            edge_clause = _edge_sentence(edge, edge_side, subject, char_map, bool(walkers))
            rest = [c for c in off if c not in edge and c in marks]
            tail = (" The others in the scene stay off-frame on their marks ("
                    + "; ".join(f"{short_look(char_map.get(c))} {position_text(marks[c])}" for c in rest) + ")."
                    ) if rest else ""
            cast_clause = f"Blocking: {lead}{edge_clause}{tail}"
        else:
            nobody = "nobody else" if walkers else "nobody"
            if beat.get("canonical_setup_slot") or bk_in.get("same_bank_cluster") is not None:
                cast_clause = (
                    f"Blocking: {lead}All other scene characters stay completely out of frame; "
                    f"{nobody} walks into frame."
                )
            else:
                away = "; ".join(f"{short_look(char_map.get(c))} {position_text(marks[c])}" for c in off if c in marks)
                cast_clause = (f"Blocking: {lead}The others in the scene stay off-frame on their marks ({away}); "
                               f"{nobody} walks into frame.")
    # tight / ots / insert / nobody else present: the legacy clause stands (solo lock only where it is true)

    out = {
        "version": 1,
        "scene": state.get("scene"),
        "tier": t,
        "present": present,
        "in_frame": in_frame,
        "off_frame": off,
        "marks": {c: dict(marks[c]) for c in present if c in marks},
        "moves": dict(state.get("moves") or {}),
        "plate": plate,
        "set_facts": facts_for_plate(loc, plate),
        "cast_clause": cast_clause,
        "warnings": warnings,
    }
    if fallback_plate:
        out["fallback_plate"] = fallback_plate
    if edge:   # presence_edge_v1: only when someone is staged at the edge (flag off / nobody: no keys at all)
        out["edge"] = edge
        out["edge_side"] = edge_side
        out["edge_clause"] = edge_clause
    for k in ("exit_side", "enter_side"):   # WP-K: only the people in frame (none in an insert), only when the beat has one
        sides = {c: s for c, s in (state.get(k) or {}).items() if c in in_frame and t != "insert"}
        if bk_in.get("door_side") in ("left", "right") and isinstance(bk_in.get(k), Mapping) and t != "insert":
            authored_sides = {
                str(c): str(s)
                for c, s in bk_in[k].items()
                if str(c) in in_frame and str(s) in ("left", "right")
            }
            if authored_sides:
                sides = authored_sides
        if sides:
            out[k] = sides
    if intended_in_frame is not None:
        out["cast_cap"] = cast_cap
        out["cast_dropped"] = [c for c in intended_in_frame if c not in in_frame]
    anchor_txt = str(bk_in.get("spatial_anchor") or "").strip() if has_explicit_in_frame or isinstance(bk_in.get("spatial_anchor"), str) else ""
    if anchor_txt:
        out["spatial_anchor"] = anchor_txt
        out["cast_clause"] = f"{cast_clause} {anchor_txt}".strip() if cast_clause else anchor_txt
    if isinstance(bk_in.get("z_depth"), Mapping):
        out["z_depth"] = {str(k): str(v) for k, v in bk_in["z_depth"].items()}
    if isinstance(bk_in.get("screen_positions"), Mapping):
        out["screen_positions"] = {str(k): str(v) for k, v in bk_in["screen_positions"].items()}
    ots_shd = str(beat.get("ots_shoulder_cid") or bk_in.get("ots_shoulder_cid") or "").strip()
    if ots_shd and ots_shd in in_frame:
        out["ots_shoulder_cid"] = ots_shd
    if bk_in.get("same_bank_cluster") is True:
        out["same_bank_cluster"] = True
    if bk_in.get("bank_side") in ("left", "right"):
        out["bank_side"] = str(bk_in["bank_side"])
    if bk_in.get("door_side") in ("left", "right"):
        out["door_side"] = str(bk_in["door_side"])
    if bk_in.get("cross_end_side_of_ally") in ("screen-left", "screen-right"):
        out["cross_end_side_of_ally"] = str(bk_in["cross_end_side_of_ally"])
    if isinstance(bk_in.get("open_plan_corridor"), bool):
        out["open_plan_corridor"] = bk_in["open_plan_corridor"]
    for k_ev in ("enters", "exits"):
        ev_vals = bk_in.get(k_ev)
        if isinstance(ev_vals, Sequence) and not isinstance(ev_vals, (str, bytes)) and ev_vals:
            out[k_ev] = [str(c) for c in ev_vals if str(c)]
    if has_explicit_in_frame or isinstance(beat.get("scene_cast"), Sequence):
        out["scene_cast"] = list(present)
    return out


def fingerprint(block: Mapping[str, Any]) -> str:
    """kf_key part: a still drawn under one blocking never serves another."""
    core = {k: block.get(k) for k in ("tier", "in_frame", "marks", "plate")}
    if block.get("same_bank_cluster"):
        core["same_bank_cluster"] = True
    if block.get("edge"):   # presence_edge_v1: a still drawn with an edge partner never serves a shot without one
        core["edge"] = [block["edge"], block.get("edge_side")]
    return "bk_" + hashlib.sha256(json.dumps(core, sort_keys=True).encode("utf-8")).hexdigest()[:8]


# ------------------------------------------------------------------------------------------- rendered size drift
# Size ladder EWS..ECU and the face-height share (largest face box height / frame height) a rendered still shows at
# each rung. Calibrated on farmer25 + farmer25_ap1 kf_check.json (102 KFs with faces): medians WS .091, TWO .148,
# MS .175, OTS .204, MCU .211, CU .404, ECU .43. One step = one rung, read on a log scale between the centres.
SIZE_LADDER = ("EWS", "WS", "MWS", "MS", "MCU", "CU", "ECU")
SIZE_HR_CENTRES = (0.03, 0.06, 0.095, 0.15, 0.22, 0.33, 0.50)
SIZE_DRIFT_STEPS = 1.0
_BARE_STEP = {"TWO": 3.0, "OTS": 3.5}   # a bare / medium two-shot frames at MS; an OTS sits between MS and MCU


def planned_step(framing: Any) -> Optional[float]:
    """Ladder rung of a planned framing (two-shot / OTS read through their size qualifier); None = not judged
    (insert, unknown)."""
    sc = size_class(framing)
    if sc in SIZE_LADDER:
        return float(SIZE_LADDER.index(sc))
    if sc not in _BARE_STEP:
        return None
    q = re.sub(r"over[\s-]the[\s-]shoulder|\bots\b|two[\s-]shot|\bgroup\b", " ", str(framing or "").lower())
    qs = size_class(q)
    if qs == "CU" and not re.search(r"close[\s-]?up|\bcu\b", q):
        qs = "MCU"   # a bare "close" two-shot: faces at MCU size
    return float(SIZE_LADDER.index(qs)) if qs in SIZE_LADDER and qs != "MS" else _BARE_STEP[sc]


def measured_step(hr: float) -> float:
    """Continuous ladder position of a face-height share (log interpolation, extrapolated past both ends)."""
    import math

    lc = [math.log(c) for c in SIZE_HR_CENTRES]
    x = math.log(max(float(hr), 1e-3))
    if x <= lc[1]:
        return (x - lc[0]) / (lc[1] - lc[0])
    for i in range(1, len(lc) - 1):
        if x <= lc[i + 1]:
            return i + (x - lc[i]) / (lc[i + 1] - lc[i])
    n = len(lc) - 1
    return n + (x - lc[n]) / (lc[n] - lc[n - 1])


def size_drift(framing: Any, faces: Sequence[Mapping[str, Any]], *, steps: float = SIZE_DRIFT_STEPS
               ) -> Optional[Dict[str, Any]]:
    """``BLOCKING_SIZE_DRIFT`` row when the rendered framing (largest detected face) is ``steps`` or more rungs away
    from the planned size, else None. No faces, an insert or an unknown framing is not judged. Warn only."""
    p = planned_step(framing)
    hrs = [float(f["hr"]) for f in faces or [] if isinstance(f, Mapping) and f.get("hr")]
    if p is None or not hrs:
        return None
    hr = max(hrs)
    m = measured_step(hr)
    d = m - p
    if abs(d) < steps:
        return None
    rung = SIZE_LADDER[min(len(SIZE_LADDER) - 1, max(0, int(round(m))))]
    return {"code": "BLOCKING_SIZE_DRIFT", "planned": str(framing or ""), "planned_class": size_class(framing),
            "measured_class": rung, "face_hr": round(hr, 3), "steps": round(d, 2),
            "direction": "tighter" if d > 0 else "wider"}


def _manifest_shots(project: Path) -> Dict[str, Dict[str, Any]]:
    p = project / "shots_manifest.json"
    if not p.is_file():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    shots = raw.get("shots", []) if isinstance(raw, Mapping) else raw
    return {str(s.get("shot_id")): s for s in shots or [] if isinstance(s, Mapping) and s.get("shot_id")}


def drift_report(project: Path, film: Path, *, bible: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Rendered-vs-planned size of every keyframe kf_check measured (``<film>/takes/jobs/*/kf_check.json``, latest
    check per shot). Flag OFF = no rows. Read-only."""
    if bible is None:
        bp = project / "story_bible.json"
        bible = json.loads(bp.read_text(encoding="utf-8")) if bp.is_file() else {}
    if not enabled(bible):
        return {"flag": FLAG, "enabled": False, "checked": 0, "warnings": []}
    shots = _manifest_shots(project)
    latest: Dict[str, tuple] = {}
    for f in sorted((film / "takes" / "jobs").glob("*/kf_check.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        at = str(doc.get("checked_at") or "")
        for r in doc.get("results") or []:
            sid = str(r.get("shot_id") or "")
            sid = sid[3:] if sid.startswith("KF_") and sid[3:] in shots else sid
            if sid in shots and (sid not in latest or at >= latest[sid][0]):
                latest[sid] = (at, r)
    rows = []
    for sid in sorted(latest):
        r = latest[sid][1]
        w = size_drift(shots[sid].get("framing"), r.get("faces") or [])
        if w:
            rows.append({"shot_id": sid, "path": r.get("path"), **w})
    return {"flag": FLAG, "enabled": True, "checked": len(latest), "warnings": rows}


def positions(block: Mapping[str, Any]) -> Dict[str, str]:
    """{cid: position text} for the characters in frame (take_chaining ``position`` fact)."""
    marks = block.get("marks") or {}
    return {c: position_text(marks[c]) for c in block.get("in_frame") or [] if c in marks}


# ------------------------------------------------------------------------------------------------------------ lint
def lint(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]], *, singles_max: int = SINGLES_RUN_MAX
         ) -> List[Dict[str, Any]]:
    """Preprod warnings (never blocking): GROUP_SHOT_MISSING, MOVE_SHOT_MISSING, SINGLES_RUN."""
    states = resolve(bible, beats)
    warns: List[Dict[str, Any]] = []
    by_scene: Dict[str, List[int]] = {}
    for i, st in enumerate(states):
        by_scene.setdefault(st["scene"], []).append(i)
    g2 = gap_g2_enabled(bible)
    gaps = {r["scene"]: r for r in group_gaps(bible, beats, states)}   # {} = flag off
    for scene, idxs in by_scene.items():
        third_at = None if g2 else next((i for i in idxs if len(states[i]["present"]) >= 3), None)
        if third_at is not None and not any(tier(beats[i].get("framing")) == "wide" for i in idxs if i >= third_at):
            warns.append({"code": "GROUP_SHOT_MISSING", "scene": scene, "beat_id": beats[third_at].get("beat_id"),
                          "present": states[third_at]["present"],
                          "why": "3+ people present and no wide shot after the third arrival"})
        if scene in gaps:
            warns.append(_group_warning(gaps[scene]))
        for j, i in enumerate(idxs):
            b = beats[i]
            moving = bool(states[i]["moves"]) or bool(_MOVE_RE.search(str(b.get("action_summary") or "")))
            if not moving or len(states[i]["present"]) < 2:
                continue
            window = [i] + ([idxs[j + 1]] if j + 1 < len(idxs) else [])
            if not any(tier(beats[k].get("framing")) in ("wide", "two") for k in window):
                warns.append({"code": "MOVE_SHOT_MISSING", "scene": scene, "beat_id": b.get("beat_id"),
                              "why": "distance changes but neither this beat nor the next is a wide or two-shot"})
        run: List[Any] = []
        for i in idxs:
            t = tier(beats[i].get("framing"))
            single = t in ("tight", "medium", "ots") and len(beats[i].get("characters_present") or []) <= 1
            if single:
                run.append(beats[i].get("beat_id"))
                continue
            if len(run) > singles_max:
                warns.append({"code": "SINGLES_RUN", "scene": scene, "beats": run, "max": singles_max,
                              "why": f"{len(run)} singles in a row with no wide re-establish"})
            run = [] if t in ("wide", "two") else run
        if len(run) > singles_max:
            warns.append({"code": "SINGLES_RUN", "scene": scene, "beats": run, "max": singles_max,
                          "why": f"{len(run)} singles in a row with no wide re-establish"})
    if g2:
        warns += size_progression(bible, beats)
    return warns


def _humans(ids: Sequence[Any], chars: Sequence[Mapping[str, Any]]) -> List[str]:
    """``ids`` without the bible's animals and extras (``is_cast``); an id the bible does not know counts as a person."""
    background = {str(c.get("id")) for c in chars if not is_cast(dict(c))}
    return [c for c in dict.fromkeys(str(i) for i in ids or []) if c not in background]


def _shows_group(b: Mapping[str, Any], chars: Sequence[Mapping[str, Any]]) -> bool:
    """gap_g2_v1: a shot that shows the group: a wide that lists anyone (the compiler then puts the rest of the scene in
    frame, an animal or extra listed as the subject included), or any shot that lists 3+ people."""
    ids = [c for c in b.get("characters_present") or [] if c]
    return len(_humans(ids, chars)) >= 3 or (bool(ids) and tier(b.get("framing")) == "wide")


def _after_beat(state: Mapping[str, Any], beat: Mapping[str, Any]) -> tuple:
    """(present, marks) when the beat ends, its moves taken and its exits gone: what a shot inserted after it opens on."""
    bk = beat.get("blocking") if isinstance(beat.get("blocking"), Mapping) else {}
    gone = {str(c) for c in bk.get("exits") or []}
    return ([c for c in state.get("present") or [] if c not in gone],
            {**(state.get("marks") or {}), **(state.get("moves") or {})})


def group_gaps(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]],
               states: Optional[Sequence[Mapping[str, Any]]] = None) -> List[Dict[str, Any]]:
    """gap_g2_v1 (S11): one row per scene + strand where 3+ people are together and no wide / group shot follows:
    ``{"scene", "index", "beat_id", "present", "marks"}``. ``index`` = the first beat that ENDS with 3+ people (a group
    shot can follow it); ``present`` / ``marks`` are those people (no animals or extras) as that beat ends. Empty with
    the flag off. ``states`` = ``resolve(...)`` of the same beats when the caller already has it."""
    if not gap_g2_enabled(bible):
        return []
    states = states if states is not None else resolve(bible, beats)
    by_scene: Dict[str, List[int]] = {}
    for i, st in enumerate(states):
        by_scene.setdefault(st["scene"], []).append(i)
    chars = [c for c in bible.get("characters") or [] if isinstance(c, Mapping)]
    rows = []
    for scene, idxs in by_scene.items():
        for i in idxs:
            present, marks = _after_beat(states[i], beats[i])
            people = _humans(present, chars)
            if len(people) < 3:
                continue
            if not any(_shows_group(beats[j], chars) for j in idxs if j >= i):
                rows.append({"scene": scene, "index": i, "beat_id": beats[i].get("beat_id"), "present": people,
                             "marks": {c: dict(marks[c]) for c in people if c in marks}})
            break
    return rows


def _group_warning(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {"code": "GROUP_SHOT_MISSING", "scene": row["scene"], "beat_id": row["beat_id"], "present": row["present"],
            "why": "3+ people present and no wide / group shot after the third arrival",
            "fill": {"class": "group", "after_beat_id": row["beat_id"]}}


def group_fill_findings(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Preprod rows for the coordinator hook: GROUP_SHOT_MISSING with the group fill the director pass can insert.
    Empty with the flag off."""
    return [_group_warning(r) for r in group_gaps(bible, beats)]


# ------------------------------------------------------------------------------------ size progression (gap_g2_v1)
def _size_exception(b: Mapping[str, Any]) -> bool:
    """The author's explicit motive for a size reversal: ``size_exception`` true or a non-empty reason text."""
    v = b.get("size_exception")
    return v is True or (isinstance(v, str) and bool(v.strip()))


def size_progression(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]],
                     states: Optional[Sequence[Mapping[str, Any]]] = None) -> List[Dict[str, Any]]:
    """gap_g2_v1 (C08): ``SIZE_REVERSAL`` rows. Per scene + strand, over the person shots in order (inserts, unknown
    framings, fills and cutaways are skipped), a run of ``REVERSAL_RUN`` (2) or more consecutive direction changes of one
    rung or more (tight-wide-tight-wide) is an unmotivated size reversal, unless a beat of the run carries the author's
    ``size_exception`` (true or a reason text) or is the scene's turn (the author's ``scene_turn`` or
    ``director_pass.scene_turn``). Equal sizes
    (dialogue shot / reverse shot) are no step. One row per run. Empty with the flag off. Warn only."""
    if not gap_g2_enabled(bible):
        return []
    keys = [st["scene"] for st in states] if states is not None else strand_keys(beats, bible)
    by_scene: Dict[str, List[int]] = {}
    for i, k in enumerate(keys):
        by_scene.setdefault(k, []).append(i)
    rows: List[Dict[str, Any]] = []
    for scene, idxs in by_scene.items():
        seq: List[tuple] = []   # (beat index, rung)
        for i in idxs:
            b = beats[i]
            if b.get("cutaway_type") or (b.get("director_pass") or {}).get("inserted"):
                continue
            p = planned_step(b.get("framing"))
            if p is not None:
                seq.append((i, p))
        # direction of each step between consecutive person shots; an equal size is no step and no direction
        steps: List[tuple] = []   # (seq position the step lands on, direction)
        for n in range(1, len(seq)):
            d = seq[n][1] - seq[n - 1][1]
            if abs(d) >= 1.0:
                steps.append((n, 1 if d > 0 else -1))
        flips = [k for k in range(1, len(steps)) if steps[k][1] != steps[k - 1][1]]   # step k reverses step k-1
        run: List[int] = []
        for k in flips + [None]:
            if k is not None and (not run or k - run[-1] == 1):
                run.append(k)
                continue
            if len(run) >= REVERSAL_RUN:
                rows.append(_reversal_row(scene, seq, beats, steps, run))
            run = [k] if k is not None else []
    return [r for r in rows if r]


def _reversal_row(scene: str, seq: List[tuple], beats: Sequence[Mapping[str, Any]], steps: List[tuple],
                  run: List[int]) -> Optional[Dict[str, Any]]:
    first = steps[run[0] - 1][0] - 1   # the shot the step before the first reversal starts from
    span = [seq[n][0] for n in range(first, steps[run[-1]][0] + 1)]
    if any(_size_exception(beats[i]) or _authored_turn(beats[i])
           or (beats[i].get("director_pass") or {}).get("scene_turn") for i in span):
        return None
    return {"code": "SIZE_REVERSAL", "scene": scene, "beat_id": beats[span[0]].get("beat_id"),
            "beats": [beats[i].get("beat_id") for i in span],
            "sizes": [str(beats[i].get("framing") or "") for i in span],
            "why": f"{len(run)} size reversals in a row ({len(span)} shots) with no motive; set size_exception on a "
                   f"beat to keep it"}


def size_progression_findings(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Preprod rows for the coordinator hook (same rows as ``size_progression``)."""
    return size_progression(bible, beats)


def report(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    states = resolve(bible, beats)
    scenes: Dict[str, Any] = {}
    for b, st in zip(beats, states):
        sc = scenes.setdefault(st["scene"], {"location": _beat_loc(b), "beats": [], "present_final": [], "marks": {}})
        sc["beats"].append(b.get("beat_id"))
        sc["present_final"] = st["present"]
        sc["marks"] = st["marks"]
    return {"version": 1, "flag": FLAG, "scenes": scenes, "warnings": lint(bible, beats)}


def _main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="blocking_v1 report / lint / drift (read-only)")
    ap.add_argument("cmd", choices=["lint", "report", "drift"])
    ap.add_argument("project")
    ap.add_argument("--beats", default=None, help="beats file (default beats.directed.json if present, else beats.json)")
    ap.add_argument("--film", default=None, help="drift: film folder holding takes/jobs/*/kf_check.json")
    a = ap.parse_args(argv)
    proj = Path(a.project)
    if a.cmd == "drift":
        if not a.film:
            ap.error("drift needs --film")
        json.dump(drift_report(proj, Path(a.film)), sys.stdout, indent=1, ensure_ascii=False)
        print()
        return 0
    bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
    bp = Path(a.beats) if a.beats else (proj / "beats.json")
    raw = json.loads(bp.read_text(encoding="utf-8"))
    beats = raw if isinstance(raw, list) else raw.get("beats", [])
    doc = report(bible, beats) if a.cmd == "report" else {"warnings": lint(bible, beats)}
    json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
