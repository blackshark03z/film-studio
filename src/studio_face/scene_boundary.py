"""One scene boundary for every stage that has to know where a scene starts (NEXT-9, flag ``scene_boundary_v1``).

Before this module director_pass, blocking, take_chaining and scene_row_review each decided it their own way, so a
return to a location after a time jump kept its state, its chain and its review row in one stage and not in another.
``opens_scene`` is the single rule; ``runs`` and ``scene_ids`` are derived from it, so the stages cannot disagree.

Flag: ``story_bible.world_rules.scene_boundary_v1`` (JSON ``true`` only), default OFF. With the flag off no stage calls
anything here except for the shared time-cue pattern (``TIME_CUE`` is the director_pass pattern, moved unchanged).

The rule, for item ``i`` against item ``i - 1`` (beats or shots, in story order):

1. The first item starts a scene. Two items of one ``beat_id`` (several shots of a beat) are one scene.
   A stamped opening time / establish / chain-step fill and its anchor also stay together.
2. A hard break always starts a scene, even inside one authored ``scene_id``: the item opens a new time (a time cue at
   the start of its ``action_summary``, our own time-wide fill, or ``continuity.time_jump``), the flashback flag flips,
   a non-empty authored ``scene_card_overlay`` differs from the previous item's, or ``transition_in`` is a real transition (not
   a cut and not an intercut / parallel / cross-cut).
3. Otherwise an authored ``scene_id`` decides: equal ids are one scene (an intercut location change stays inside it),
   different ids (or one authored and one not) are two.
4. Otherwise the scene changes with the (chapter, location) pair.

``scene_ids`` names each scene: its authored ``scene_id`` (a later scene that reuses an id gets ``<id>~2``, ``~3``),
else the ``beat_id`` (shot: ``beat_id`` or ``shot_id``) of its first item, else ``#<position>``.
Suffixes skip IDs already present in the input, so generated and authored scene IDs never collide.

Neutral leaf module: no ``film_pipeline`` / ``muse_studio`` imports.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "scene_boundary_v1"
SEP = "~"   # between an authored scene id and the repeat counter of a later scene that reuses it

# A time jump that opens a beat. (Moved unchanged from director_pass.)
TIME_CUE = re.compile(
    r"\b(?:(?:\w+|\d+) (?:minutes?|hours?|days?|weeks?|months?|years?) (?:later|after|behind)"
    r"|later|that (?:evening|night|morning|afternoon)|next (?:morning|day|week|evening)|the following \w+"
    r"|within \d+ (?:hours?|days?)|at \d{1,2}:\d{2}|late at night|at (?:dawn|sunrise|sunset|dusk|night)"
    r"|in the (?:morning|evening)|meanwhile)\b",
    re.I,
)
_INTERCUT = re.compile(r"intercut|parallel|cross-?cut", re.I)

BeatOf = Optional[Callable[[Mapping[str, Any]], Optional[Mapping[str, Any]]]]


def enabled(bible: Any) -> bool:
    """JSON ``true`` only (a string / 1 does not count)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _t(v: Any) -> str:
    return "" if v is None else " ".join(str(v).split())


def time_cue(item: Mapping[str, Any]) -> Optional["re.Match[str]"]:
    """A time jump that opens the item ("Three hours later, ..."); a cue deep in the sentence is not one."""
    m = TIME_CUE.search(_t(item.get("action_summary")))
    return m if m and m.start() <= 24 else None


def _fill_class(item: Mapping[str, Any]) -> str:
    dp = item.get("director_pass") if isinstance(item.get("director_pass"), Mapping) else {}
    return str(dp.get("class") or "") if dp.get("inserted") else ""


def opens_time(items: Sequence[Mapping[str, Any]], i: int) -> bool:
    """Item i starts a new time: our own time wide, or a time cue not already opened by that wide."""
    if _fill_class(items[i]) == "time":
        return True
    return bool(time_cue(items[i])) and not (i and _fill_class(items[i - 1]) == "time")


def _beat(item: Mapping[str, Any], beat_of: BeatOf) -> Mapping[str, Any]:
    """The authored beat behind an item (the item itself when it is a beat or has no beat)."""
    b = beat_of(item) if beat_of else None
    return b if isinstance(b, Mapping) else item


def _loc(item: Mapping[str, Any]) -> str:
    return _t(item.get("location") or item.get("location_id"))


def _authored(item: Mapping[str, Any], beat: Mapping[str, Any]) -> str:
    return _t(beat.get("scene_id") or item.get("scene_id"))


def _beat_id(item: Mapping[str, Any]) -> str:
    return _t(item.get("beat_id"))


def _transition(item: Mapping[str, Any], beat: Mapping[str, Any]) -> str:
    tr = item.get("scene_transition_in", item.get("transition_in"))
    if beat is not item and item.get("is_flashback") and not _t(beat.get("transition_in")):
        tr = "cut"   # a shot's compiler default (flashback dissolve) is not an authored time cut
    return _t(tr).lower()


def _flashback(item: Mapping[str, Any]) -> bool:
    # Match the compiler's authored chapter-title shorthand as well as the explicit flag.
    return bool(item.get("is_flashback")) or "flashback" in str(item.get("chapter_title") or "").lower()


def _time_jump(item: Mapping[str, Any], beat: Mapping[str, Any]) -> bool:
    """The beat's ``continuity.time_jump``; a compiled shot carries it as ``time_jump`` (scene_boundary_v1 compile)."""
    cont = beat.get("continuity") if isinstance(beat.get("continuity"), Mapping) else {}
    return bool(cont.get("time_jump") or item.get("time_jump"))


def _overlay(item: Mapping[str, Any], beat: Mapping[str, Any]) -> str:
    # Compiled location labels are display-only; only an authored card opens a scene.
    return _t(item.get("scene_card_overlay_authored", item.get("scene_card_overlay") or beat.get("scene_card_overlay")))


def opens_scene(items: Sequence[Mapping[str, Any]], i: int, beat_of: BeatOf = None) -> bool:
    """True when ``items[i]`` starts a new scene (see the module docstring)."""
    if i <= 0:
        return True
    cur, prev = items[i], items[i - 1]
    cb, pb = _beat(cur, beat_of), _beat(prev, beat_of)
    cid, pid = _beat_id(cur), _beat_id(prev)
    if cid and cid == pid:
        return False   # several shots of one beat
    dp = prev.get("director_pass")
    if (isinstance(dp, Mapping) and dp.get("inserted") and dp.get("class") in ("time", "establish", "chain_step")
            and cid and cid == _t(dp.get("anchor_beat_id"))
            and _authored(cur, cb) == _authored(prev, pb) and _loc(cur) == _loc(prev)):
        return False   # the stamped opening fill already opened its anchor's scene
    # --- hard breaks
    if opens_time(items, i) or _time_jump(cur, cb):
        return True
    if _flashback(cur) != _flashback(prev):
        return True
    overlay = _overlay(cur, cb)
    if overlay and overlay != _overlay(prev, pb):
        return True
    tr = _transition(cur, cb)
    if tr not in ("", "cut") and not _INTERCUT.search(tr):
        return True
    # --- place
    sc, sp = _authored(cur, cb), _authored(prev, pb)
    if sc or sp:
        return sc != sp
    return (_t(cur.get("chapter_id")), _loc(cur)) != (_t(prev.get("chapter_id")), _loc(prev))


def runs(items: Sequence[Mapping[str, Any]], beat_of: BeatOf = None) -> List[Tuple[int, int]]:
    """Index ranges ``[start, end)`` of consecutive items in one scene."""
    out: List[Tuple[int, int]] = []
    start = 0
    for i in range(1, len(items) + 1):
        if i == len(items) or opens_scene(items, i, beat_of):
            if items:
                out.append((start, i))
            start = i
    return out


def scene_ids(items: Sequence[Mapping[str, Any]], beat_of: BeatOf = None) -> List[str]:
    """One scene id per item (index-aligned), unique per scene, stable across stages."""
    ids: List[str] = []
    segments = runs(items, beat_of)
    raw_ids = []
    for start, _ in segments:
        first = items[start]
        raw_ids.append(_authored(first, _beat(first, beat_of)) or _beat_id(first)
                       or _t(first.get("shot_id")) or f"#{start + 1}")
    reserved = set(raw_ids)
    used = set()
    counters: Dict[str, int] = {}
    for (start, end), raw in zip(segments, raw_ids):
        sid = raw
        while sid in used or (sid != raw and sid in reserved):
            counters[raw] = counters.get(raw, 1) + 1
            sid = f"{raw}{SEP}{counters[raw]}"
        used.add(sid)
        ids.extend([sid] * (end - start))
    return ids
