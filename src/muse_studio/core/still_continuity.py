"""WP-C still continuity (``world_rules.still_continuity_v1``; JSON ``true`` only; default OFF: nothing here runs).

ship1 D66-D68: keyframes that contradicted their shot card or their scene passed still QC and the video followed them
(a truck leaving while its driver stays behind, golden hour after a blue night, a side flip, a face close-up drawn as
a waist-up at another place, a prop that changes look between two shots). This module closes that at the still stage.

* Prevention (``time_locks`` / ``still_clause``): every scene keyframe prompt carries one "Continuity lock" sentence:
  the scene's time of day (the first value the scene AUTHORS, carried forward; the location's lock only when the scene
  authors none), what each person in frame wears, who holds which prop at this beat (props ledger / ``prop_states``)
  and the ledger props that are not in the story yet.
* Detection, model-first (``judge_scene``): before any video of a scene is sent, one independent reviewer call per window of
  the scene's keyframe row (one contact sheet, a context tile = the still before the window) judges every keyframe
  against its card (opening, action, time of day, wardrobe, props, place, framing) and against the tile before it.
  Code builds the sheet and the field list; the model gives PASS / RESTAGE (with the reason) per keyframe. A reviewer
  error, a timeout or an answer that is not the strict JSON is NO verdict (never a PASS). A check the image cannot show
  (``unclear``) with no failure is UNCLEAR: not a PASS, not a redraw.
* ``STILL_CONTINUITY.json`` records each verdict bound to its window (ordered shot ids + the SHA-256 of every tile's
  still). ``check`` re-derives the windows from the current manifest and stills: a changed still, or a changed row, makes
  the verdict STALE. The video spec (``lane_plan``) refuses any shot that is not PASS here; the autopilot sends the
  RESTAGE reason back through the still redo route.
"""
from __future__ import annotations

from film_pipeline.agentic import vision_runner

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

FLAG = "still_continuity_v1"
ADVISORY_FLAG = "still_continuity_advisory_v1"
KEPT = "SC_ADVISORY_KEPT"
VERDICT_FILE = "STILL_CONTINUITY.json"
SHEET_DIR = "STILL_CONTINUITY"
VERSION = 1
PROMPT_VERSION = "sc2"
CHECKS = ("opening", "action", "time", "wardrobe", "props", "place", "framing")
CHECK_VALUES = ("ok", "fail", "unclear")
VERDICTS = ("PASS", "RESTAGE", "UNCLEAR")     # recorded; NO_VERDICT is never recorded
MAX_JUDGED = 6                                 # judged tiles per call (+ 1 context tile)
SHEET_COLS = 3
TIMEOUT_S = 300
_BEAT_NO = re.compile(r"^B(\d+)$")


def enabled(bible: Any) -> bool:
    """JSON ``true`` only at ``world_rules.still_continuity_v1``."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def advisory(bible: Any) -> bool:
    """``world_rules.still_continuity_advisory_v1`` (JSON ``true`` only, meaningful only with ``still_continuity_v1``):
    a keyframe the judge does not PASS (RESTAGE at its cap, UNCLEAR, no verdict twice) is KEPT (``keep``) and goes to
    video with the reason reported, instead of FLAGGED."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return enabled(bible) and isinstance(rules, Mapping) and rules.get(ADVISORY_FLAG) is True


def _txt(v: Any) -> str:
    return " ".join(str(v).split()) if isinstance(v, str) else ""


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- facts of a shot (shared by the prompt clause and the judge) ------------------------------------------------------
def _ordered(manifest: Mapping[str, Any]) -> List[Dict[str, Any]]:
    shots = [s for s in (manifest.get("shots") or []) if isinstance(s, dict) and s.get("shot_id")]
    return sorted(shots, key=lambda s: (s.get("order") if isinstance(s.get("order"), (int, float)) else 1e9))


def _explicit_tod(shot: Mapping[str, Any]) -> Optional[str]:
    for key in ("time_of_day", "time_of_day_lock"):
        lock = _txt(shot.get(key))
        if lock:
            return lock
    return None


def _authored_tod(shot: Mapping[str, Any]) -> Optional[str]:
    """The time of day this shot AUTHORS: its compiled ``time_of_day`` (the beat's own, ``location_graph``), else its
    ``time_of_day_lock``, else a time word in its opening / action, else in its authored weather. Lighting moods and the
    location's description are not authored per scene (D66: the porch's "low amber evening or early-morning light" and
    a "warm low sun" mood turned a night scene into golden hour)."""
    from .take_chaining import _keyword_tod
    explicit = _explicit_tod(shot)
    if explicit:
        return explicit
    for key in ("opening_state", "action_summary", "authored_weather"):
        word = _keyword_tod(_txt(shot.get(key)))
        if word:
            return word
    return None


def time_locks(manifest: Mapping[str, Any], bible: Any) -> Dict[str, Dict[str, str]]:
    """{shot id: {"time_of_day", "source"}} per scene row: the first value the row authors, carried forward until a
    later shot explicitly authors ``time_of_day`` / ``time_of_day_lock``; shots before the first authored one take it too
    (one scene, one time — incidental nouns like 'morning bed-board schedule' in a later shot's action_summary do not
    flip an established scene time). A row that authors none takes its location's ``time_of_day_lock``."""
    from .scene_row_review import scene_rows
    locs = {str(x.get("id")): x for x in ((bible or {}).get("locations") or []) if isinstance(x, dict)}
    out: Dict[str, Dict[str, str]] = {}
    for _key, shots in scene_rows(manifest, bible):
        explicit = [_explicit_tod(s) for s in shots]
        own = [_authored_tod(s) for s in shots]
        carried = (
            next(((v, str(shots[i]["shot_id"])) for i, v in enumerate(explicit) if v), None)
            or next(((v, str(shots[i]["shot_id"])) for i, v in enumerate(own) if v), None)
        )
        for s, exp_v in zip(shots, explicit):
            sid = str(s["shot_id"])
            if exp_v:
                carried = (exp_v, sid)
            if carried:
                out[sid] = {"time_of_day": carried[0],
                            "source": "authored" if carried[1] == sid else f"scene ({carried[1]})"}
            else:
                lock = _txt((locs.get(str(s.get("location"))) or {}).get("time_of_day_lock"))
                if lock:
                    out[sid] = {"time_of_day": lock, "source": "location"}
    return out


def _in_frame(shot: Mapping[str, Any]) -> List[str]:
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    cast = blk.get("in_frame")
    return [str(c) for c in (cast if isinstance(cast, list) else shot.get("characters_present") or [])]


def _names(bible: Any) -> Dict[str, str]:
    return {str(c.get("id")): _txt(c.get("name")) or str(c.get("id")) for c in ((bible or {}).get("characters") or [])
            if isinstance(c, dict) and c.get("id")}


def wardrobe(shot: Mapping[str, Any], bible: Any) -> Dict[str, str]:
    """{character id: what they wear in this shot} for the people in frame: the primary's resolved / override wardrobe
    (what the keyframe composer draws), else the shot's continuity record (causal character state), else the chapter
    wardrobe from the bible."""
    chars = {str(c.get("id")): c for c in ((bible or {}).get("characters") or []) if isinstance(c, dict)}
    cont = shot.get("continuity") if isinstance(shot.get("continuity"), Mapping) else {}
    cc = cont.get("characters") if isinstance(cont.get("characters"), Mapping) else {}
    chapter = str(shot.get("chapter_id") or "")
    out: Dict[str, str] = {}
    for cid in _in_frame(shot):
        w = ""
        if cid == str(shot.get("primary_character_id") or ""):
            w = _txt(shot.get("wardrobe_resolved")) or _txt(shot.get("wardrobe_override"))
        info = cc.get(cid)
        if not w and isinstance(info, Mapping):
            w = _txt(info.get("wardrobe"))
        if not w:
            wbc = (chars.get(cid) or {}).get("wardrobe_by_chapter")
            w = _txt(wbc.get(chapter)) if isinstance(wbc, Mapping) else ""
        if w:
            out[cid] = w
    return out


def _parent_beat(shot: Mapping[str, Any]) -> str:
    return str(shot.get("beat_id") or "").split("__")[0]


def _beat_no(beat: str) -> Optional[int]:
    m = _BEAT_NO.match(beat)
    return int(m.group(1)) if m else None


def row_beats(manifest: Mapping[str, Any], bible: Any) -> Dict[str, Set[str]]:
    """{shot id: the parent beat ids of its scene row} (``scene_row_review.scene_rows``)."""
    from .scene_row_review import scene_rows
    out: Dict[str, Set[str]] = {}
    for _key, shots in scene_rows(manifest, bible):
        beats = {_parent_beat(s) for s in shots} - {""}
        for s in shots:
            out[str(s["shot_id"])] = beats
    return out


def _look(p: Mapping[str, Any]) -> str:
    d = _txt(p.get("description"))
    first = re.split(r"(?<=[.!?])\s", d, maxsplit=1)[0] if d else ""
    return first.rstrip(".")[:140]


def props(shot: Mapping[str, Any], bible: Any, beats: Optional[Set[str]] = None) -> Dict[str, Any]:
    """{"states": ["<prop>: <state>", ...], "looks": {prop: look}, "not_yet": [<prop name>, ...]}.

    ``states``: the shot's OPENING state of each prop (``state_in``, causal_state: a keyframe is the first frame, a
    ledger beat entry is the END of its beat) when the shot has one, else the ledger entry of this beat and the held
    props of the continuity record; then the beat's ``prop_states``. Only props that belong to this scene are listed:
    tracked in a beat of its row (``beats``), named in the shot's opening / action, or in ``prop_states`` (``state_in``
    carries every prop film-wide). ``looks``: the ledger description of those props (a prop keeps its look). ``not_yet``
    = ledger props whose first tracked beat comes after this one and that the shot's own text names (ship1: combat
    gloves on the porch, pasted from a chapter wardrobe "from the trunk scene onward", long before the trunk opens)."""
    ledger = [p for p in ((bible or {}).get("props_ledger") or []) if isinstance(p, dict) and p.get("id")]
    by_id = {str(p["id"]): p for p in ledger}
    names = {pid: _txt(p.get("name")) or pid for pid, p in by_id.items()}
    beat = _parent_beat(shot)
    ps = shot.get("prop_states") if isinstance(shot.get("prop_states"), Mapping) else {}
    said = " ".join([_txt(shot.get("opening_state")), _txt(shot.get("action_summary"))]).lower()

    def words(p: Mapping[str, Any]) -> List[str]:
        return [w for w in [_txt(k).lower() for k in (p.get("keywords") or [])] + [_txt(p.get("name")).lower()] if w]

    def named(p: Mapping[str, Any], text: str) -> bool:
        return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words(p))

    def tracked(p: Mapping[str, Any]) -> Set[str]:
        st = p.get("state_tracking") if isinstance(p.get("state_tracking"), Mapping) else {}
        return {str(k).split("__")[0] for k in st}

    def here(pid: str) -> bool:
        p = by_id[pid]
        return bool((beats and tracked(p) & set(beats)) or (said and named(p, said)) or pid in ps)

    states: List[str] = []
    seen: Set[str] = set()
    state_in = shot.get("state_in") if isinstance(shot.get("state_in"), Mapping) else {}
    if state_in:
        for pid, txt in state_in.items():
            pid = str(pid)
            if pid in by_id and _txt(txt) and pid not in ps and here(pid):
                states.append(f"{names[pid]}: {_txt(txt)}")
                seen.add(pid)
    else:
        for pid, p in by_id.items():
            st = p.get("state_tracking") if isinstance(p.get("state_tracking"), Mapping) else {}
            txt = _txt(st.get(beat)) if beat else ""
            if txt and pid not in ps:
                states.append(f"{names[pid]}: {txt}")
                seen.add(pid)
    for pid, txt in ps.items():
        if _txt(txt):
            states.append(f"{names.get(str(pid), str(pid))}: {_txt(txt)}")
            seen.add(str(pid))
    if not state_in:
        cont = shot.get("continuity") if isinstance(shot.get("continuity"), Mapping) else {}
        cc = cont.get("characters") if isinstance(cont.get("characters"), Mapping) else {}
        nm = _names(bible)
        stated = [names[p].lower() for p in sorted(seen) if p in names]
        for cid in _in_frame(shot):
            info = cc.get(cid)
            held = [_txt(h) for h in (info.get("held_props") or []) if _txt(h)] if isinstance(info, Mapping) else []
            # the ledger state of this beat wins over a hold carried from an earlier shot
            held = [h for h in held if not any(n and n in h.lower() for n in stated)]
            if held:
                states.append(f"{nm.get(cid, cid)} holds {' and '.join(held)}")
    looks = {names[pid]: _look(by_id[pid]) for pid in sorted(seen) if pid in by_id and _look(by_id[pid])}
    not_yet: List[str] = []
    here_no = _beat_no(beat)
    text = " ".join([_txt(shot.get("opening_state"))] + list(wardrobe(shot, bible).values())).lower()
    if here_no is not None and text.strip():
        for pid, p in by_id.items():
            nos = [_beat_no(k) for k in tracked(p)]
            if not nos or any(n is None for n in nos) or min(n for n in nos if n is not None) <= here_no:
                continue   # a chapter window or an earlier beat: the prop may already be in the story
            if named(p, text):
                not_yet.append(names[pid])
    return {"states": states, "looks": looks, "not_yet": not_yet}


def people(shot: Mapping[str, Any], bible: Any = None) -> bool:
    """False for a still the keyframe composer draws without anybody (the same test as its clause: a state insert, a
    prop insert at rest, an empty set, an authored insert without a hand under ``insert_still_v1``): its card names no
    cast and no wardrobe."""
    from .keyframe_composer import _HAND_RE, _NO_HAND_RE
    from .kf_staging import is_insert_item
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    insert_on = isinstance(rules, Mapping) and rules.get("insert_still_v1") is True
    stage = shot.get("staging") if isinstance(shot.get("staging"), Mapping) else {}
    state_insert = stage.get("kind") == "state_insert"
    source_action = stage.get("kind") == "source_action"
    prop_insert = shot.get("cutaway_type") == "prop_insert"
    rest_insert = bool(isinstance(shot.get("blocking"), Mapping) and shot.get("prop_at_rest") and prop_insert
                       and not state_insert and not source_action)
    authored_insert = bool(insert_on and not (prop_insert or state_insert or source_action)
                           and is_insert_item(dict(shot)))
    primary = shot.get("primary_character_id")
    said = _NO_HAND_RE.sub(" ", f"{shot.get('opening_state') or ''} {shot.get('action_summary') or ''}")
    insert_hand = bool(authored_insert and primary and _HAND_RE.search(said))
    empty = (not shot.get("characters_present") and not primary and not state_insert and not prop_insert
             and not authored_insert)
    return not (state_insert or rest_insert or empty or (authored_insert and not insert_hand))


def still_clause(shot: Mapping[str, Any], bible: Any, lock: Optional[Mapping[str, str]], people: bool = True,
                 beats: Optional[Set[str]] = None) -> str:
    """The one "Continuity lock" sentence of a keyframe prompt ("" when there is nothing to lock). ``people=False`` (an
    insert or an empty set drawn without anybody) leaves the wardrobe out."""
    nm = _names(bible)
    parts: List[str] = []
    tod = _txt((lock or {}).get("time_of_day")).rstrip(".")
    if tod:
        parts.append(f"time of day: {tod} (the light must read as {tod})")
    for cid, w in (wardrobe(shot, bible).items() if people else ()):
        parts.append(f"{nm.get(cid, cid)} wears {w.rstrip('.')}")
    pr = props(shot, bible, beats)
    parts += [s.rstrip(".") for s in pr["states"]]
    if pr["not_yet"]:
        parts.append(f"not in the story yet, never drawn here: {', '.join(pr['not_yet'])}")
    if not parts:
        return ""
    return "Continuity lock (wins over any other light, clothing or prop wording above): " + "; ".join(parts) + "."


def card(shot: Mapping[str, Any], bible: Any, lock: Optional[Mapping[str, str]],
         beats: Optional[Set[str]] = None) -> Dict[str, Any]:
    """The field list the judge compares one keyframe against. A still drawn without anybody (``people``) lists no
    cast and no wardrobe."""
    nm = _names(bible)
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
    who = []
    with_people = people(shot, bible)
    for cid in (_in_frame(shot) if with_people else []):
        m = marks.get(cid) if isinstance(marks.get(cid), Mapping) else {}
        who.append(f"{nm.get(cid, cid)}" + (f" screen-{m['side']}" if m.get("side") else ""))
    edge_side = blk.get("edge_side") if isinstance(blk.get("edge_side"), Mapping) else {}
    for cid in ([str(c) for c in (blk.get("edge") or [])] if with_people and who else []):
        # presence_edge_v1: the compiler draws this partner partly in frame at an edge (ship1 S036: a card without
        # them made the judge RESTAGE a correct still)
        m = marks.get(cid) if isinstance(marks.get(cid), Mapping) else {}
        side = edge_side.get(cid) or m.get("side")
        who.append(f"{nm.get(cid, cid)} partly in frame at the " + (f"screen-{side} " if side else "")
                   + "edge (shoulder / side of head)")
    locs = {str(x.get("id")): x for x in ((bible or {}).get("locations") or []) if isinstance(x, dict)}
    loc = locs.get(str(shot.get("location"))) or {}
    facts = blk.get("set_facts") if isinstance(blk.get("set_facts"), list) else (loc.get("set_facts") or [])
    pr = props(shot, bible, beats)
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else {}
    cs2_people = bool(isinstance(rules, Mapping) and rules.get("cinema_staging_v2") is True and with_people)
    card_action = (
        _txt(shot.get("opening_state")) or _txt(shot.get("action_summary"))
        if cs2_people and shot.get("canonical_kf_override")
        else _txt(shot.get("action_summary"))
    )
    out = {
        "framing": _txt(shot.get("framing")),
        "in_frame": who or (["nobody"] if with_people or not _in_frame(shot) else []),
        "opening": _txt(shot.get("opening_state")),
        "action": card_action,
        "place": _txt(shot.get("location_name")) or _txt(loc.get("name")) or str(shot.get("location") or ""),
        "set_facts": [_txt(f) for f in facts[:4] if _txt(f)],
        "time_of_day": _txt((lock or {}).get("time_of_day")) or "not authored",
        "wardrobe": {nm.get(c, c): w for c, w in wardrobe(shot, bible).items()} if with_people else {},
        "props": [] if cs2_people else pr["states"],
        "prop_looks": {} if cs2_people else pr["looks"],
        "not_in_story_yet": pr["not_yet"],
    }
    return {k: v for k, v in out.items() if v not in ("", [], {})}


# ---- plan-card contradictions (preprod review, code measures only) -----------------------------------------------------
_SIDE = r"\bscreen[- ](left|right)\b|\b(left|right) of (?:the )?frame\b|\bframe[- ](left|right)\b"
_SIDE_RE = re.compile(_SIDE, re.I)
# a side after a look / turn / move / "from" is a direction, not where the person stands
_NOT_POSITION_RE = re.compile(r"\b(?:look\w*|gaz\w*|fac(?:e|es|ing)|turn\w*|glanc\w*|star(?:e|es|ing)|eyes?|"
                              r"toward|towards|aim\w*|point\w*|walk\w*|mov\w*|head(?:s|ing)?|run\w*|exit\w*|"
                              r"cross\w*|from|lean\w*|reach\w*|step\w*)\b[^,;.]{0,40}?(?:" + _SIDE + ")", re.I)


def _name_res(bible: Any) -> Dict[str, "re.Pattern[str]"]:
    out = {}
    for c in ((bible or {}).get("characters") or []):
        if not (isinstance(c, dict) and c.get("id")):
            continue
        full = _txt(c.get("name"))
        words = [w for w in {full, full.split(" ")[0] if full else ""} if w and len(w) > 2]
        if words:
            out[str(c["id"])] = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sorted(words, key=len,
                                                                                            reverse=True)) + r")\b")
    return out


def opening_sides(text: str, names: Mapping[str, "re.Pattern[str]"]) -> Dict[str, str]:
    """{character id: "left" | "right"} where the opening PLACES a named person: per clause, a screen side owned by the
    last name before it (a side after a look / turn / move is a direction and is skipped). A person given both sides
    is left out."""
    out: Dict[str, set] = {}
    for clause in re.split(r"[,;.]", _NOT_POSITION_RE.sub(" ", text or "")):
        hits = sorted((m.start(), cid) for cid, rx in names.items() for m in rx.finditer(clause))
        for m in _SIDE_RE.finditer(clause):
            owner = [cid for pos, cid in hits if pos < m.start()]
            if owner:
                out.setdefault(owner[-1], set()).add(next(g for g in m.groups() if g).lower())
    return {c: next(iter(v)) for c, v in out.items() if len(v) == 1}


CARD_SIDE = "CARD_SIDE_CONTRADICTION"
CARD_PRESENCE = "CARD_PRESENCE_CONTRADICTION"


def card_conflicts(manifest: Mapping[str, Any], bible: Any) -> List[Dict[str, Any]]:
    """WARN rows ``{class, severity, beat_id, shot_id, text, ref}`` for compiled shot cards that contradict themselves
    (ship1 S027: mark right, opening "at screen-left"; S036: Andre marked and drawn at the edge, the card lists Bryce
    only). Empty with the flag off. Code measures; the director round decides the fix. Checks: a blocking mark's screen
    side against the side the opening places the same person; a person marked (not off-frame) or named in the opening
    who is not in ``in_frame``; a person in ``in_frame`` with no mark."""
    if not enabled(bible):
        return []
    names = _name_res(bible)
    nm = _names(bible)
    rows: List[Dict[str, Any]] = []
    for s in _ordered(manifest):
        blk = s.get("blocking") if isinstance(s.get("blocking"), Mapping) else None
        if blk is None or not isinstance(blk.get("in_frame"), list):
            continue
        sid, beat = str(s["shot_id"]), s.get("beat_id")
        in_frame = [str(c) for c in blk["in_frame"]]
        off = {str(c) for c in (blk.get("off_frame") or [])} | {str(c) for c in (blk.get("edge") or [])}
        marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
        opening = _txt(s.get("opening_state"))

        def row(code: str, tag: str, text: str) -> None:
            rows.append({"class": code, "severity": "WARN", "beat_id": beat, "shot_id": sid, "text": text,
                         "ref": f"{code}:{sid}:{tag}"})
        for cid, side in opening_sides(opening, names).items():
            m = marks.get(cid) if isinstance(marks.get(cid), Mapping) else {}
            if m.get("side") in ("left", "right") and m["side"] != side:
                row(CARD_SIDE, cid, f"{sid}: {nm.get(cid, cid)} is marked screen-{m['side']} but the opening places "
                    f"them screen-{side}; the still follows one and the continuity judge the other. Make them agree.")
        for cid in marks:
            if str(cid) not in in_frame and str(cid) not in off:
                row(CARD_PRESENCE, f"mark:{cid}", f"{sid}: {nm.get(str(cid), cid)} has a blocking mark but is not in "
                    f"in_frame, off_frame or edge (the still may draw them at the edge while the card lists "
                    f"{', '.join(nm.get(c, c) for c in in_frame) or 'nobody'}). List them or drop the mark.")
        for cid, rx in names.items():
            if rx.search(opening) and cid not in in_frame and cid not in off and cid not in marks:
                row(CARD_PRESENCE, f"opening:{cid}", f"{sid}: the opening names {nm.get(cid, cid)}, who is not in "
                    f"in_frame. Add them to the shot or take them out of the opening.")
        for cid in in_frame:
            if cid not in marks:
                row(CARD_PRESENCE, f"nomark:{cid}", f"{sid}: {nm.get(cid, cid)} is in in_frame with no blocking mark "
                    f"(no screen side for the still or the judge).")
    return rows


# ---- rows, windows, stills ---------------------------------------------------------------------------------------------
def _abs(project: Path, raw: str) -> Optional[Path]:
    """``raw`` resolved strictly inside the film (``design_check.resolve_in_film_path``: CWD-independent, legacy
    prefix-relative paths, no escape through ``..`` or a junction); None when it escapes."""
    from .design_check import resolve_in_film_path
    hit = resolve_in_film_path(Path(project), raw)
    return Path(hit) if isinstance(hit, str) and hit else None


def _kf_targets(project: Path) -> Dict[str, Path]:
    """keyframe_key -> the design target of its scene keyframe (``design_stills.json``); {} when unreadable."""
    data = _read(Path(project) / "design_stills.json")
    out: Dict[str, Path] = {}
    for it in data.get("items") or []:
        if isinstance(it, dict) and it.get("kf_id") and it.get("design_target") \
                and str(it.get("design_kind") or "plate") == "plate":
            p = _abs(project, str(it["design_target"]))
            if p is not None:
                out[str(it["kf_id"])] = p
    return out


def _still_path(project: Path, shot: Mapping[str, Any], kf: Mapping[str, Path]) -> Optional[Path]:
    """The keyframe still of the shot. A chained shot (take_chaining) whose first frame is now a frame of the previous
    take is judged on its own scene keyframe: the verdict stays bound to the keyframe, not to a take frame."""
    ff = _txt(shot.get("first_frame_path"))
    if not ff:
        return None
    chain = shot.get("chain") if isinstance(shot.get("chain"), Mapping) else {}
    applied = chain.get("applied") if isinstance(chain.get("applied"), Mapping) else {}
    p: Optional[Path] = _abs(project, ff)
    if applied.get("ref") and Path(str(applied["ref"])).name == Path(ff).name:
        p = kf.get(str(shot.get("keyframe_key") or ""))
    return p if p is not None and p.is_file() else None


def rows(project: Path, manifest: Mapping[str, Any], bible: Any,
         only: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """[{"scene", "shots": [ids in story order], "stills": {id: path}, "windows": [{"ctx", "judged"}]}]. Only shots with
    a still on disk take a tile (``only`` restricts them further). A window = up to ``MAX_JUDGED`` consecutive judged
    tiles + the tile before them (the previous window's last tile; for the first window the still of the last earlier
    shot in story order that has one), so both sides of every cut are on one sheet."""
    from .scene_row_review import scene_rows
    want = set(only) if only else None
    ordered = _ordered(manifest)
    order = [str(s["shot_id"]) for s in ordered]
    have: Dict[str, Path] = {}
    kf = _kf_targets(project)
    for s in ordered:
        p = _still_path(project, s, kf)
        if p is not None:
            have[str(s["shot_id"])] = p
    out: List[Dict[str, Any]] = []
    for key, shots in scene_rows(manifest, bible):
        ids = [str(s["shot_id"]) for s in shots]
        judged = [i for i in ids if i in have and (want is None or i in want)]
        if not judged:
            continue
        first = order.index(judged[0])
        ctx = next((order[k] for k in range(first - 1, -1, -1) if order[k] in have), None)
        windows = []
        for a in range(0, len(judged), MAX_JUDGED):
            chunk = judged[a:a + MAX_JUDGED]
            windows.append({"ctx": ctx, "judged": chunk})
            ctx = chunk[-1]
        tiles = set(judged) | {w["ctx"] for w in windows if w["ctx"]}
        out.append({"scene": key, "shots": ids, "stills": {i: have[i] for i in tiles}, "windows": windows})
    return out


def _binding(win: Mapping[str, Any], stills: Mapping[str, Path]) -> Dict[str, Any]:
    tiles = ([win["ctx"]] if win.get("ctx") else []) + list(win["judged"])
    return {"tiles": tiles, "ctx": win.get("ctx"), "judged": list(win["judged"]),
            "still_sha256": {t: _sha(stills[t]) for t in tiles}}


def _window_prompt(win: Mapping[str, Any], by_id: Mapping[str, Any], bible: Any, locks: Mapping[str, Any],
                   beats: Mapping[str, Set[str]]) -> str:
    tiles = ([win["ctx"]] if win.get("ctx") else []) + list(win["judged"])
    cards = {sid: card(by_id[sid], bible, locks.get(sid), beats.get(sid)) for sid in tiles}
    return build_prompt(win["judged"], cards, win.get("ctx"))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- judge -------------------------------------------------------------------------------------------------------------
_PROMPT = """You are the continuity supervisor of a live-action drama. The attached contact sheet shows the KEYFRAME
stills of one scene in story order, three tiles per line. Each tile is labelled "<n> <shot id>"; a tile labelled
"<n> <shot id> CONTEXT" is the still just before them, shown only so the first cut can be judged: do not judge it.
Every still is the FIRST FRAME of its video shot: the action on its card has NOT happened yet. A fist not yet raised,
a walk not yet begun is fine; judge the opening and whether the action can still start from this frame.

Fail a check ONLY for a contradiction that would break the cut for an audience or make the card's action impossible.
Small differences in pose, gesture, camera height, hand position or how a prop is held are NOT failures.
For every JUDGED tile compare the image with ITS card below and with the tile before it:
- opening: "fail" only for the wrong people or the wrong number of people, a person on the other screen side than
  "in_frame" says (a side flip), or a posture that blocks the action (seated / lying when the action starts walking
  or driving, turned away when the action needs the face).
- action: "fail" only when the action has already happened or is made impossible (a person who must drive away is
  shown staying behind while the vehicle leaves; the thing the action needs is missing or somewhere else).
- time: "fail" when the light reads as another time of day than the card's time_of_day (night vs golden hour vs
  daylight), or changes against the tile before it while the cards author no change.
- wardrobe: "fail" when a person wears clearly other clothes than the card's wardrobe, or a garment / accessory
  appears or disappears against the tile before it while the cards author no change.
- props: "fail" when a prop is held by the wrong person, a prop changes its look against "prop_looks" or the tile
  before it (colour, material, shape), something in "not_in_story_yet" is visible, or a prop the opening / action
  needs is missing.
- place: "fail" when the set is another place than "place" / "set_facts" or the tile before it (indoors vs outdoors,
  another building) and no card shows the move.
- framing: "fail" only when the shot size is off by two or more classes (a planned face close-up drawn as a wide or
  full shot); one class tighter or looser is "ok".
Each check is "ok", "fail" (you can see the contradiction) or "unclear" (the image cannot show it). A difference the
cards themselves author is not a failure.

If no contact sheet image is attached or you cannot see it, answer exactly {{"error": "no image"}} and judge nothing.
Otherwise answer with ONE JSON object and nothing else:
{{"tiles": {{"<shot id>": {{"verdict": "PASS" or "RESTAGE", "checks": {{{checks}}}, "reason": "<for RESTAGE: one sentence naming what is wrong and what the redrawn still must show; empty for PASS>"}}}}}}
List every judged shot id exactly once: {judged}. PASS only when every check is "ok".

Cards (JSON, by shot id):
{cards}
"""


def build_prompt(judged: Sequence[str], cards: Mapping[str, Any], ctx: Optional[str]) -> str:
    checks = ", ".join(f'"{c}": "ok|fail|unclear"' for c in CHECKS)
    body: Dict[str, Any] = {}
    if ctx and ctx in cards:
        body[f"{ctx} (CONTEXT, not judged)"] = cards[ctx]
    body.update({sid: cards[sid] for sid in judged})
    return _PROMPT.format(checks=checks, judged=", ".join(judged), cards=json.dumps(body, ensure_ascii=False, indent=1))


def _no_dup(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def parse(text: Optional[str], judged: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """{shot id: {"verdict", "checks", "reason", "failed"}} for the judged ids the answer settles; an id missing from the
    result has NO verdict. The whole answer must be the one JSON object with only judged ids (else nothing is settled).
    Per tile: every check present with a known value; any ``fail`` or a RESTAGE -> RESTAGE (needs a reason, else no
    verdict); no fail but an ``unclear`` -> UNCLEAR; PASS only when the model says PASS and every check is ``ok``."""
    if not isinstance(text, str):
        return {}
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()).strip()
    if not (s.startswith("{") and s.endswith("}")):
        return {}
    try:
        obj = json.loads(s, object_pairs_hook=_no_dup)
    except ValueError:
        return {}
    if not isinstance(obj, dict) or set(obj) != {"tiles"}:
        return {}   # e.g. {"error": "no image"} next to tiles: a judge that says it is blind settles nothing
    tiles = obj.get("tiles")
    if not isinstance(tiles, dict) or any(k not in judged for k in tiles):
        return {}   # an id that was not asked for: the answer is not about this sheet
    out: Dict[str, Dict[str, Any]] = {}
    for sid in judged:
        t = tiles.get(sid)
        if not isinstance(t, dict):
            continue
        verdict = str(t.get("verdict") or "").strip().upper()
        checks = t.get("checks") if isinstance(t.get("checks"), dict) else None
        if verdict not in ("PASS", "RESTAGE") or checks is None:
            continue
        norm = {c: str(checks.get(c) or "").strip().lower() for c in CHECKS}
        if any(v not in CHECK_VALUES for v in norm.values()):
            continue
        extra = [c for c in checks if c not in CHECKS and str(checks[c] or "").strip().lower() != "ok"]
        reason = _txt(t.get("reason"))[:400]
        failed = [c for c, v in norm.items() if v == "fail"]
        if extra and verdict == "PASS" and not failed:
            continue   # a check outside the rubric that is not "ok": no PASS on an answer we cannot read whole
        unclear = any(v == "unclear" for v in norm.values())
        if failed or (verdict == "RESTAGE" and not unclear):
            if not reason:
                continue   # a redraw must know what to fix
            out[sid] = {"verdict": "RESTAGE", "checks": norm, "reason": reason, "failed": failed}
        elif unclear:   # nothing seen to fail: no redraw is paid for a check the image cannot show
            out[sid] = {"verdict": "UNCLEAR", "checks": norm, "failed": [],
                        "reason": reason or "unclear: " + ", ".join(c for c, v in norm.items() if v == "unclear")}
        else:
            out[sid] = {"verdict": "PASS", "checks": norm, "reason": "", "failed": []}
    return out


def sheet(win: Mapping[str, Any], stills: Mapping[str, Path], out: Path) -> Path:
    from .inrun_judge import _open, compose
    tiles = ([(win["ctx"], True)] if win.get("ctx") else []) + [(s, False) for s in win["judged"]]
    labelled = [(_open(stills[sid]), f"{n} {sid}" + (" CONTEXT" if is_ctx else ""))
                for n, (sid, is_ctx) in enumerate(tiles, 1)]
    bad = [sid for (sid, _c), (im, _l) in zip(tiles, labelled) if im is None]
    if bad:
        raise ValueError(f"TILE_UNREADABLE: {', '.join(bad)}")   # a blank tile is never judged
    out.parent.mkdir(parents=True, exist_ok=True)
    return compose([labelled[i:i + SHEET_COLS] for i in range(0, len(labelled), SHEET_COLS)], out)


def codex_judge(prompt: str, image: Optional[Path] = None, timeout: int = TIMEOUT_S) -> Optional[str]:
    """One read-only Codex exec with the sheet (absolute path; a missing sheet is no call): its last message, or None
    unless the CLI exits 0 (a quota / auth / model error that still leaves a last message is no answer)."""
    from .take_chaining import codex_text
    if image is not None:
        image = Path(os.path.abspath(image))
        if not image.is_file():
            return None
    return codex_text(prompt, image=image, timeout=timeout, require_rc0=True)


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: Mapping[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _safe(key: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in key)[:80] or "scene"


def _load(project: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    manifest = json.loads((Path(project) / "shots_manifest.json").read_text(encoding="utf-8"))
    bible = json.loads((Path(project) / "story_bible.json").read_text(encoding="utf-8"))
    return manifest, bible


def check(project: Path, manifest: Mapping[str, Any], bible: Any,
          only: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """{"rows": [{"scene", "shots"}], "shots": {id: {"status", "why", "scene"}}} for every shot that has a still: PASS |
    RESTAGE | UNCLEAR (a current recorded verdict), STALE (recorded for another window or other still bytes) or
    UNJUDGED; advisory mode: SC_ADVISORY_KEPT for a shot not PASS whose current still was ``keep``-ed. Nothing is
    written. A shot without a still on disk is absent (its still is not made yet)."""
    doc = _read(Path(project) / VERDICT_FILE)
    rec = doc.get("shots") or {}
    kept = (doc.get("kept") or {}) if advisory(bible) else {}
    rws = rows(project, manifest, bible, only)
    by_id = {str(s["shot_id"]): s for s in _ordered(manifest)}
    locks, beats = time_locks(manifest, bible), row_beats(manifest, bible)
    shots: Dict[str, Dict[str, Any]] = {}
    for r in rws:
        for win in r["windows"]:
            bind = _binding(win, r["stills"])
            digest = _digest(_window_prompt(win, by_id, bible, locks, beats))
            for sid in win["judged"]:
                v = rec.get(sid) if isinstance(rec.get(sid), dict) else None
                if v is None or not v.get("verdict"):
                    shots[sid] = {"status": "UNJUDGED", "why": "no continuity verdict", "scene": r["scene"]}
                elif (v.get("scene") != r["scene"] or v.get("tiles") != bind["tiles"]
                      or v.get("ctx") != bind["ctx"] or v.get("judged") != bind["judged"]
                      or v.get("still_sha256") != bind["still_sha256"] or v.get("prompt_sha256") != digest
                      or v.get("prompt_version") != PROMPT_VERSION):
                    shots[sid] = {"status": "STALE", "why": "a still or the row changed after the verdict",
                                  "scene": r["scene"]}
                elif str(v.get("verdict")) not in VERDICTS:
                    shots[sid] = {"status": "UNJUDGED", "why": f"unknown verdict {v.get('verdict')!r}",
                                  "scene": r["scene"]}
                elif not vision_runner.valid_record(v):
                    shots[sid] = {"status": "UNJUDGED", "why": "incomplete reviewer receipt", "scene": r["scene"]}
                else:
                    shots[sid] = {"status": str(v["verdict"]), "why": _txt(v.get("reason"))[:300], "scene": r["scene"]}
                shots[sid]["sha"] = bind["still_sha256"].get(sid, "")
                k = kept.get(sid) if isinstance(kept.get(sid), dict) else None
                if (k is not None and shots[sid]["status"] != "PASS"
                        and k.get("still_sha256") == bind["still_sha256"].get(sid)):
                    shots[sid] = {"status": KEPT, "why": f"{k.get('cause')}: {_txt(k.get('reason'))}"[:300],
                                  "scene": r["scene"], "sha": bind["still_sha256"].get(sid, "")}
    return {"rows": [{"scene": r["scene"], "shots": r["shots"]} for r in rws], "shots": shots}


def keep(project: Path, ids: Sequence[str], reason: str, cause: str,
         expect: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Advisory mode: record the CURRENT keyframe of each listed shot as SC_ADVISORY_KEPT (bound to its still bytes; a
    redrawn still is no longer kept). Refused (nothing written) unless ``advisory``."""
    project = Path(os.path.abspath(project))
    manifest, bible = _load(project)
    if not advisory(bible):
        return {"ok": False, "code": "ADVISORY_OFF"}
    stills: Dict[str, Path] = {}
    for r in rows(project, manifest, bible):
        stills.update(r["stills"])
    missing = [i for i in ids if i not in stills]
    if missing:
        return {"ok": False, "code": "NO_STILL", "missing": missing}
    shas = {i: _sha(stills[i]) for i in ids}
    moved = [i for i in ids if expect is not None and expect.get(i) != shas[i]]
    if moved:   # the decision was made on other bytes: never keep a still nobody looked at
        return {"ok": False, "code": "STILL_CHANGED", "changed": moved}
    path = project / VERDICT_FILE
    data = _read(path)
    data.setdefault("kept", {})
    for sid in ids:
        data["kept"][sid] = {"cause": str(cause)[:40], "reason": _txt(reason)[:400], "still_sha256": shas[sid],
                             "at": _now()}
    data["version"] = VERSION
    _write(path, data)
    return {"ok": True, "code": "KEPT", "kept": list(ids)}


def judge_scene(project: Path, scene: str, *, only: Optional[Sequence[str]] = None,
                runner: Optional[Callable[..., Optional[str]]] = None, timeout: int = TIMEOUT_S,
                force: bool = False) -> Dict[str, Any]:
    """Judge the windows of ``scene`` that hold a shot without a current verdict (``force``: every window). One reviewer
    call per window; each settled tile is recorded bound to its window. Returns {"ok", "code", "scene", "shots": {id:
    {"status", "reason"}}, "calls"}: code JUDGED (every tile got a verdict), PARTIAL / NO_VERDICT (some / all tiles got
    none: their status is NO_VERDICT and any old record of them is dropped), NOTHING_TO_JUDGE, UNKNOWN_SCENE, FLAG_OFF."""
    project = Path(os.path.abspath(project))
    manifest, bible = _load(project)
    if not enabled(bible):
        return {"ok": False, "code": "FLAG_OFF", "reason": f"world_rules.{FLAG} is not true"}
    row = next((r for r in rows(project, manifest, bible, only) if r["scene"] == scene), None)
    if row is None:
        return {"ok": False, "code": "UNKNOWN_SCENE", "scene": scene}
    from .inrun_judge import codex_model

    external = runner is None and vision_runner.configured()
    default_provenance = {}
    if runner is not None:
        default_provenance = {"backend": "callable", "model": "injected-runner", "model_source": "unreported"}
    elif not external:
        runner = codex_judge
        default_provenance = {"backend": "codex", "model": codex_model(), "model_source": "configured_default"}
    by_id = {str(s["shot_id"]): s for s in _ordered(manifest)}
    locks, beats = time_locks(manifest, bible), row_beats(manifest, bible)
    cur = check(project, manifest, bible, only)["shots"]
    path = project / VERDICT_FILE
    result: Dict[str, Dict[str, Any]] = {}
    calls = asked = 0
    for w_i, win in enumerate(row["windows"]):
        if not force and all(cur.get(s, {}).get("status") in VERDICTS + (KEPT,) for s in win["judged"]):
            result.update({s: {"status": cur[s]["status"], "reason": cur[s]["why"], "sha": cur[s].get("sha", "")}
                           for s in win["judged"]})
            continue
        asked += 1
        bind = _binding(win, row["stills"])
        prompt = _window_prompt(win, by_id, bible, locks, beats)
        out = project / SHEET_DIR / f"{_safe(scene)}_w{w_i + 1}.jpg"
        raw: Optional[str] = None
        provenance = default_provenance
        why_none = "REVIEWER_NO_OUTPUT" if external else "CODEX_NO_OUTPUT"
        t0 = time.monotonic()
        try:
            sheet(win, row["stills"], out)
            sheet_sha = _sha(out)
        except Exception as exc:   # noqa: BLE001 - an unreadable tile is no verdict, and no call is made
            sheet_sha, why_none = "", str(exc)[:200] if str(exc).startswith("TILE_UNREADABLE") else \
                f"SHEET_ERROR: {type(exc).__name__}"
        if sheet_sha:
            try:
                if external:
                    reply = vision_runner.review(prompt, [out], timeout=timeout)
                    if reply is not None:
                        raw, provenance = reply
                else:
                    raw = runner(prompt, image=out, timeout=timeout)
            except Exception:   # noqa: BLE001 - a runner error is no verdict
                raw = None
            calls += 1
            if raw:
                why_none = "UNPARSEABLE_OR_INCOMPLETE"
        got = parse(raw, win["judged"]) if sheet_sha else {}
        # the sheet and every still must still be the bytes the verdict was given on
        if got and (_sha(out) != sheet_sha
                    or any(_sha(row["stills"][t]) != bind["still_sha256"][t] for t in bind["tiles"])):
            got, why_none = {}, "STILL_CHANGED_DURING_JUDGE"
        stamp = {"at": _now(), **provenance, "prompt_version": PROMPT_VERSION,
                 "prompt_sha256": _digest(prompt),
                 "sheet": str(Path(SHEET_DIR) / out.name), "sheet_sha256": sheet_sha,
                 "latency_s": round(time.monotonic() - t0, 1)}
        data = _read(path)
        data.setdefault("shots", {})
        for sid in win["judged"]:
            g = got.get(sid)
            if g is None:
                result[sid] = {"status": "NO_VERDICT", "reason": why_none, "sha": bind["still_sha256"].get(sid, "")}
                data["shots"].pop(sid, None)   # an old verdict never stands in for a failed judge call
                continue
            data["shots"][sid] = {"verdict": g["verdict"], "reason": g["reason"], "checks": g["checks"],
                                  "failed": g["failed"], "scene": scene, **bind, **stamp}
            result[sid] = {"status": g["verdict"], "reason": g["reason"], "sha": bind["still_sha256"].get(sid, "")}
        data["version"] = VERSION
        _write(path, data)
    if not asked:
        code = "NOTHING_TO_JUDGE"
    elif all(v["status"] != "NO_VERDICT" for v in result.values()):
        code = "JUDGED"
    elif any(v["status"] != "NO_VERDICT" for v in result.values()):
        code = "PARTIAL"
    else:
        code = "NO_VERDICT"
    return {"ok": code in ("JUDGED", "NOTHING_TO_JUDGE"), "code": code, "scene": scene, "shots": result,
            "calls": calls}


def video_block(project: Path, manifest: Mapping[str, Any], bible: Any, ids: Sequence[str]) -> Dict[str, str]:
    """{shot id: why} for the listed video shots that may NOT be sent: no still on disk, or a continuity status other
    than a current PASS (advisory mode: or SC_ADVISORY_KEPT). {} when the flag is off."""
    if not enabled(bible):
        return {}
    st = check(project, manifest, bible)["shots"]
    ok = ("PASS", KEPT) if advisory(bible) else ("PASS",)
    out: Dict[str, str] = {}
    for sid in ids:
        s = st.get(sid)
        if s is None:
            out[sid] = "no keyframe still on disk to judge"
        elif s["status"] not in ok:
            out[sid] = f"{s['status']}: {s['why']}"[:200]
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m muse_studio.core.still_continuity")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="continuity status of every shot that has a still (read-only)")
    c.add_argument("project_dir")
    c.add_argument("--shots", default="", help="comma-separated shot ids (default: all)")
    j = sub.add_parser("judge", help="judge the stale windows of one scene row (one reviewer call per window)")
    j.add_argument("project_dir")
    j.add_argument("--scene", required=True)
    j.add_argument("--shots", default="", help="comma-separated shot ids to restrict the row to (replay)")
    j.add_argument("--force", action="store_true", help="judge every window even when its verdicts are current")
    j.add_argument("--timeout", type=int, default=TIMEOUT_S)
    k = sub.add_parser("keep", help="advisory mode: keep the current keyframes of shots that did not PASS")
    k.add_argument("project_dir")
    k.add_argument("--shots", required=True)
    k.add_argument("--cause", required=True)
    k.add_argument("--reason", default="")
    k.add_argument("--expect-sha", default="", help="the still SHA-256 the decision was made on (one shot)")
    a = ap.parse_args(argv)
    only = [s.strip() for s in a.shots.split(",") if s.strip()] or None
    try:
        if a.cmd == "check":
            manifest, bible = _load(Path(a.project_dir))
            res = ({"ok": True, "code": "OK", **check(Path(a.project_dir), manifest, bible, only)} if enabled(bible)
                   else {"ok": False, "code": "FLAG_OFF"})
        elif a.cmd == "keep":
            ids = only or []
            res = keep(Path(a.project_dir), ids, a.reason, a.cause,
                       expect={ids[0]: a.expect_sha} if a.expect_sha and len(ids) == 1 else None)
        else:
            res = judge_scene(Path(a.project_dir), a.scene, only=only, timeout=a.timeout, force=a.force)
    except Exception as exc:   # noqa: BLE001 - unreadable evidence = no verdict; the caller holds the video
        res = {"ok": False, "code": "STILL_CONTINUITY_ERROR", "reason": f"{type(exc).__name__}: {exc}"[:300]}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
