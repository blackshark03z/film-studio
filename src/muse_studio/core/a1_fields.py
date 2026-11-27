"""Opt-in preprod story state (``world_rules.a1_fields_v1``, NEXT-12 A1+): per scene ``story_day`` and
``value_shift``, per beat ``knows`` / ``reveals`` (which character learns which story fact).

The bible answer lists the facts (``knowledge_facts``), every chunk answer fills the scene and beat fields, ``finish``
copies them onto the beats, the review gate checks them in film order and the director fixes them with ``story_fields``.
"""
from __future__ import annotations

import json
import re
from itertools import groupby
from typing import Any, Dict, List, Mapping, Optional, Sequence

FLAG = "a1_fields_v1"
OP = "story_fields"
LEDGER = "knowledge_facts"
CALENDAR = "story_calendar"
SCENE_KEYS = ("story_day", "value_shift")
KNOWLEDGE_KEYS = ("knows", "reveals")
# beat keys the director's ``story_fields`` op writes
OP_KEYS = SCENE_KEYS + ("is_flashback",)
BEAT_KEYS = OP_KEYS + KNOWLEDGE_KEYS

MISSING = "STORY_FIELDS_MISSING"
DAY_CONFLICT = "STORY_DAY_CONFLICT"
DAY_ORDER = "STORY_DAY_ORDER"
KNOWN_EARLY = "KNOWN_BEFORE_REVEAL"
CODES = (MISSING, DAY_CONFLICT, DAY_ORDER, KNOWN_EARLY)

_FACT_ID = r"FACT_[A-Z0-9_]+"
_TEXT = {"type": "string", "minLength": 1}

BIBLE_RULES = """\
- `a1_fields_v1`: `knowledge_facts` lists each piece of information the story turns on that somebody does not know at
  first (a secret, a plan, a debt, who someone is): `{"id": "FACT_X", "text": "one plain sentence"}`, [] when there is
  none. `story_calendar`: one `{"chapter_id": "...", "story_day": 1}` per chapter, the day its present-time action
  starts (day 1 = the first present-time day).
"""

CHUNK_RULES = """\
- `a1_fields_v1` (story state). Add a top-level `scenes` list with exactly one entry per `scene_id` you use:
  `{"scene_id": "...", "story_day": 1, "value_shift": {"from": "...", "to": "..."}}`. `story_day`: the day the scene
  happens on, counted like the bible's `story_calendar` (a later day is a larger integer); a flashback gets its own
  earlier day (0 or negative allowed) and every one of its beats carries `is_flashback`: true. `value_shift`: what the
  scene turns, 1-4 words each ("trusted" -> "suspected").
  On a beat, only where it happens: `reveals` = who LEARNS a fact in this beat; `knows` = who shows or acts on a fact
  they already have: `[{"character": "CHAR_X", "fact": "FACT_Y"}]`, fact ids from the bible's `knowledge_facts`. A
  character learns a fact once: never `reveals` it to someone who already learned it or `knows` it earlier in the story.
"""


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _text(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _is_day(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_shift(v: Any) -> bool:
    return isinstance(v, Mapping) and _text(v.get("from")) and _text(v.get("to"))


def _shift(v: Mapping[str, Any]) -> Dict[str, str]:
    return {"from": v["from"].strip(), "to": v["to"].strip()}


def pairs(value: Any) -> List[Dict[str, str]]:
    """The well-formed ``{character, fact}`` rows of a knows / reveals list, once each, in order."""
    out: List[Dict[str, str]] = []
    for row in value if isinstance(value, list) else []:
        if isinstance(row, Mapping) and _text(row.get("character")) and _text(row.get("fact")):
            pair = {"character": row["character"], "fact": row["fact"]}
            if pair not in out:
                out.append(pair)
    return out


def fact_ids(bible: Mapping[str, Any]) -> List[str]:
    rows = bible.get(LEDGER)
    return [f["id"] for f in rows if isinstance(f, Mapping) and _text(f.get("id"))] if isinstance(rows, list) else []


def _pair_errors(key: str, value: Any, chars: Sequence[str], facts: Sequence[str]) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        return [f"{key} must be a list of {{character, fact}}"]
    return [f"{key} entry {row!r} needs a bible CHAR id and a knowledge_facts id" for row in value
            if not (isinstance(row, Mapping) and row.get("character") in chars and row.get("fact") in facts)]


# ------------------------------------------------------------------------------------------------ schemas + answers
def add_bible_schema(schema: Dict[str, Any]) -> None:
    schema["properties"][LEDGER] = {"type": "array", "items": {
        "type": "object", "required": ["id", "text"],
        "properties": {"id": {"type": "string", "pattern": f"^{_FACT_ID}$"}, "text": _TEXT}}}
    schema["properties"][CALENDAR] = {"type": "array", "items": {
        "type": "object", "required": ["chapter_id", "story_day"],
        "properties": {"chapter_id": _TEXT, "story_day": {"type": "integer"}}}}
    schema["required"] = [*schema["required"], LEDGER]


def add_chunk_schema(schema: Dict[str, Any]) -> None:
    schema["properties"]["scenes"] = {"type": "array", "minItems": 1, "items": {
        "type": "object", "required": ["scene_id", *SCENE_KEYS],
        "properties": {"scene_id": _TEXT, "story_day": {"type": "integer"},
                       "value_shift": {"type": "object", "required": ["from", "to"],
                                       "properties": {"from": _TEXT, "to": _TEXT}}}}}
    schema["required"] = [*schema["required"], "scenes"]
    rows = {"type": "array", "items": {
        "type": "object", "required": ["character", "fact"],
        "properties": {"character": {"type": "string", "pattern": "^CHAR_"},
                       "fact": {"type": "string", "pattern": f"^{_FACT_ID}$"}}}}
    schema["properties"]["beats"]["items"]["properties"].update({k: rows for k in KNOWLEDGE_KEYS})


def bible_issues(ans: Mapping[str, Any]) -> List[str]:
    """Errors of the bible answer's fact ledger (``story_calendar`` is a hint for the chunk agents: not checked)."""
    rows = ans.get(LEDGER)
    if not isinstance(rows, list):
        return [f"bible: {LEDGER} must be a list ([] when the story hides nothing)"]
    errors: List[str] = []
    seen: set = set()
    for row in rows:
        fid = row.get("id") if isinstance(row, Mapping) else None
        if not isinstance(fid, str) or not re.fullmatch(_FACT_ID, fid):
            errors.append(f"bible: bad fact id {fid!r}")
            continue
        if fid in seen:
            errors.append(f"bible: duplicate id {fid}")
        seen.add(fid)
        if not _text(row.get("text")):
            errors.append(f"bible: {fid} missing text")
    return errors


def chunk_issues(ans: Mapping[str, Any], chunk_id: str, bible: Mapping[str, Any]) -> List[str]:
    """Shape errors of one chunk answer's story fields (the cross-scene rules are the review gate's: ``review_rows``)."""
    errors: List[str] = []
    rows = ans.get("scenes")
    if not isinstance(rows, list):
        errors.append(f"{chunk_id}: scenes must be a list with one entry per scene_id")
        rows = []
    listed: set = set()
    for n, row in enumerate(rows, start=1):
        tag = f"{chunk_id} scenes[{n}]"
        if not isinstance(row, Mapping) or not _text(row.get("scene_id")):
            errors.append(f"{tag}: needs scene_id")
            continue
        if row["scene_id"] in listed:
            errors.append(f"{tag}: scene_id {row['scene_id']!r} listed twice")
        listed.add(row["scene_id"])
        if not _is_day(row.get("story_day")):
            errors.append(f"{tag}: story_day must be an integer")
        if not _is_shift(row.get("value_shift")):
            errors.append(f"{tag}: value_shift needs non-empty from and to")
    chars = [c.get("id") for c in bible.get("characters") or [] if isinstance(c, Mapping)]
    facts = fact_ids(bible)
    unlisted: List[str] = []
    for n, beat in enumerate(ans.get("beats") or [], start=1):
        if not isinstance(beat, Mapping):
            continue
        sid = beat.get("scene_id")
        if _text(sid) and sid not in listed and sid not in unlisted:
            unlisted.append(sid)
        for key in KNOWLEDGE_KEYS:
            errors.extend(f"{chunk_id} beat {n}: {e}" for e in _pair_errors(key, beat.get(key), chars, facts))
    if unlisted:
        errors.append(f"{chunk_id}: scenes has no entry for scene_id {', '.join(map(repr, unlisted))}")
    return errors


# ------------------------------------------------------------------------------------------------ finish
def bible_extra(ans: Any) -> Dict[str, Any]:
    """The story_bible.json keys the flag adds, from the bible answer."""
    ans = ans if isinstance(ans, Mapping) else {}
    rows = ans.get(LEDGER) if isinstance(ans.get(LEDGER), list) else []
    out: Dict[str, Any] = {LEDGER: [{"id": f["id"], "text": str(f.get("text") or "").strip()} for f in rows
                                    if isinstance(f, Mapping) and _text(f.get("id"))]}
    if isinstance(ans.get(CALENDAR), list):
        out[CALENDAR] = list(ans[CALENDAR])
    return out


def scene_entries(ans: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    """{answer-local scene_id: its well-formed ``scenes`` entry}."""
    rows = ans.get("scenes") if isinstance(ans.get("scenes"), list) else []
    return {r["scene_id"]: r for r in rows if isinstance(r, Mapping) and _text(r.get("scene_id"))
            and _is_day(r.get("story_day")) and _is_shift(r.get("value_shift"))}


def attach(raw: Sequence[Dict[str, Any]]) -> None:
    """``finish``: set ``_a1`` (the beat's story fields) on every raw beat from its ``_scene`` and ``_story`` entry.
    A scene cut at a chunk edge turns from its first part's ``from`` to its last part's ``to``; each part keeps its own
    ``story_day``, so two parts that disagree are reported (STORY_DAY_CONFLICT) instead of silently settled."""
    parts: Dict[Any, List[Mapping[str, Any]]] = {}
    for b in raw:
        if b.get("_story"):
            parts.setdefault(b["_scene"], []).append(b["_story"])
    for b in raw:
        out: Dict[str, Any] = {}
        entry = b.get("_story")
        if entry:
            whole = parts[b["_scene"]]
            out["story_day"] = entry["story_day"]
            out["value_shift"] = _shift({"from": whole[0]["value_shift"]["from"], "to": whole[-1]["value_shift"]["to"]})
        for key in KNOWLEDGE_KEYS:
            got = pairs(b.get(key))
            if got:
                out[key] = got
        b["_a1"] = out


# ------------------------------------------------------------------------------------------------ beat shape changes
def strip_knowledge(beat: Dict[str, Any]) -> None:
    """A later part of a split beat: the learning happens once, on the first part."""
    for key in KNOWLEDGE_KEYS:
        beat.pop(key, None)


def union_knowledge(beat: Dict[str, Any], group: Sequence[Mapping[str, Any]]) -> None:
    for key in KNOWLEDGE_KEYS:
        got = pairs([row for b in group for row in b.get(key) or []])
        if got:
            beat[key] = got
        else:
            beat.pop(key, None)


def merge_conflict(group: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Why merging ``group`` into one beat would move knowledge in story time, else None."""
    if len({b["story_day"] for b in group if _is_day(b.get("story_day"))}) > 1:
        why = "are on different story days"
    elif len({bool(b.get("is_flashback")) for b in group}) > 1:
        why = "mix flashback and present time"
    else:
        return None
    return f"{why}: a merged beat has one story time (change it with `{OP}` first, or do not merge)"


def copy_scene(beat: Dict[str, Any], source: Mapping[str, Any], keys: Sequence[str] = OP_KEYS) -> None:
    """Make ``beat`` carry the scene-level story keys of ``source`` (a beat of the same scene)."""
    for key in keys:
        if key in source:
            beat[key] = dict(source[key]) if isinstance(source[key], Mapping) else source[key]
        else:
            beat.pop(key, None)


# ------------------------------------------------------------------------------------------------ director pass
def refresh_frozen(inp: Sequence[Dict[str, Any]], source: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """A frozen beat enters the pass as it was directed then; its story fields still come from the source beats."""
    now = {str(b.get("beat_id")): b for b in source}
    out: List[Dict[str, Any]] = []
    for b in inp:
        src = now.get(str(b.get("beat_id")))
        if src is not None and src is not b:
            b = dict(b)
            copy_scene(b, src, BEAT_KEYS)
        out.append(b)
    return out


def inherit_fills(beats: Sequence[Dict[str, Any]]) -> None:
    """A shot the director pass inserted plays in its anchor's scene: it carries that scene's day, value shift and
    flashback mark."""
    by_id = {str(b.get("beat_id")): b for b in beats}
    for b in beats:
        mark = b.get("director_pass") or {}
        anchor = by_id.get(str(mark.get("anchor_beat_id"))) if mark.get("inserted") else None
        if anchor is not None:
            copy_scene(b, anchor, OP_KEYS)


def _scene_key(beat: Mapping[str, Any]) -> str:
    return str(beat.get("scene_id") or beat.get("beat_id"))


def _scenes(beats: Sequence[Mapping[str, Any]]) -> Dict[str, List[Any]]:
    """{scene id: [(film index, beat)]} in order of first appearance."""
    out: Dict[str, List[Any]] = {}
    for i, b in enumerate(beats):
        out.setdefault(_scene_key(b), []).append((i, b))
    return out


def scene_values(beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """One row per scene for the director-pass report: its story day and value shift."""
    out: List[Dict[str, Any]] = []
    for key, group in _scenes(beats).items():
        row: Dict[str, Any] = {"scene": key, "beat_id": group[0][1].get("beat_id")}
        for k in SCENE_KEYS:
            row[k] = next((b[k] for _, b in group if k in b), None)
        out.append(row)
    return out


# ------------------------------------------------------------------------------------------------ review gate
def review_rows(beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Film-wide story checks, one row ({class, beat_id, ref, text}) per problem.

    * every scene has ``story_day`` and ``value_shift``, and one day;
    * ``story_day`` never goes back in film order (also when a scene id comes back after another scene), flashback
      scenes (every beat ``is_flashback``) aside;
    * a ``reveals`` pair is not already learned or known earlier in story time: an earlier day, or the same day and
      earlier in the film (inside one scene, or between two scenes neither of which is a flashback)."""
    rows: List[Dict[str, Any]] = []

    def add(code: str, beat: Mapping[str, Any], ref: str, text: str) -> None:
        rows.append({"class": code, "beat_id": beat.get("beat_id"), "ref": ref,
                     "text": f"{text} (patch op `{OP}`)"})

    events: List[Dict[str, Any]] = []
    flashbacks = set()
    for key, group in _scenes(beats).items():
        flashback = all(b.get("is_flashback") for _, b in group)
        if flashback:
            flashbacks.add(key)
        for _, b in group:
            lacking = [k for k, ok in (("story_day", _is_day), ("value_shift", _is_shift)) if not ok(b.get(k))]
            if lacking:
                add(MISSING, b, key, f"scene {key}: {' and '.join(lacking)} missing on {b.get('beat_id')}")
                break
        for i, b in group:
            for kind in KNOWLEDGE_KEYS:
                events.extend({"i": i, "beat": b, "scene": key, "flashback": flashback, "kind": kind,
                               "pair": (p["character"], p["fact"])} for p in pairs(b.get(kind)))
        dated = [b for _, b in group if _is_day(b.get("story_day"))]
        if not dated:
            continue
        day = dated[0]["story_day"]
        other = next((b for b in dated if b["story_day"] != day), None)
        if other is not None:
            add(DAY_CONFLICT, other, key, f"scene {key} has story_day {day} on {dated[0].get('beat_id')} and "
                                          f"{other['story_day']} on {other.get('beat_id')}: one scene, one day")

    previous: Optional[Any] = None
    for key, run in groupby(beats, key=_scene_key):   # film order: one run per uninterrupted stretch of a scene
        dated = [b for b in run if _is_day(b.get("story_day"))]
        if not dated or key in flashbacks:
            continue
        day = dated[0]["story_day"]
        if previous is not None and day < previous[1]:
            add(DAY_ORDER, dated[0], key,
                f"scene {key} is on story day {day} but follows scene {previous[0]} on day {previous[1]}: story_day "
                "never goes back unless the scene is a flashback (is_flashback); correct whichever is wrong")
        previous = (key, day)

    def earlier(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
        day_a, day_b = a["beat"].get("story_day"), b["beat"].get("story_day")
        if _is_day(day_a) and _is_day(day_b):
            if day_a != day_b:
                return day_a < day_b
            if a["scene"] != b["scene"] and (a["flashback"] or b["flashback"]):
                return a["kind"] == "reveals" and a["i"] < b["i"]   # no story order known: two reveals still clash
        return a["i"] < b["i"]

    events.sort(key=lambda e: e["i"])
    for e in events:
        if e["kind"] != "reveals":
            continue
        first = next((x for x in events if x["pair"] == e["pair"] and x["i"] != e["i"] and earlier(x, e)), None)
        if first is not None:
            who, fact = e["pair"]
            add(KNOWN_EARLY, e["beat"], f"{who}.{fact}",
                f"{e['beat'].get('beat_id')} reveals {fact} to {who}, who already {first['kind']} it on "
                f"{first['beat'].get('beat_id')}: a character learns a fact once")
    return rows


# ------------------------------------------------------------------------------------------------ model-first director
def apply_op(bible: Mapping[str, Any], beats: List[Dict[str, Any]], op: Mapping[str, Any],
             answering: bool) -> Optional[str]:
    """``story_fields``: ``story_day`` / ``value_shift`` / ``is_flashback`` set the whole scene of ``beat_id``;
    ``knows`` / ``reveals`` replace that beat's list. Returns why the op cannot be applied, else None. A replayed patch
    does nothing once the flag is off."""
    if not answering and not enabled(bible):
        return None
    beat = next((b for b in beats if b.get("beat_id") == op.get("beat_id")), None)
    if beat is None:
        return f"beat {op.get('beat_id')} does not exist"
    if not any(k in op for k in BEAT_KEYS):
        return f"{OP} needs at least one of {BEAT_KEYS}"
    if "story_day" in op and not _is_day(op["story_day"]):
        return "story_day must be an integer"
    if "value_shift" in op and not _is_shift(op["value_shift"]):
        return "value_shift needs non-empty from and to"
    if "is_flashback" in op and not isinstance(op["is_flashback"], bool):
        return "is_flashback must be true or false"
    chars = [c.get("id") for c in bible.get("characters") or [] if isinstance(c, Mapping)]
    for key in KNOWLEDGE_KEYS:
        if key in op:
            errors = _pair_errors(key, op[key], chars, fact_ids(bible)) if op[key] is not None else \
                [f"{key} must be a list ([] clears it)"]
            if errors:
                return errors[0]
    sid = beat.get("scene_id")
    scene = [b for b in beats if b.get("scene_id") == sid] if sid else [beat]
    for b in scene:
        if "story_day" in op:
            b["story_day"] = op["story_day"]
        if "value_shift" in op:
            b["value_shift"] = _shift(op["value_shift"])
        if op.get("is_flashback") is True:
            b["is_flashback"] = True
        elif op.get("is_flashback") is False:
            b.pop("is_flashback", None)
    for key in KNOWLEDGE_KEYS:
        if key in op:
            beat[key] = pairs(op[key])
            if not beat[key]:
                del beat[key]
    return None


def task_lines(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]]) -> List[str]:
    """The director task's story-state section."""
    facts = [f"- {f['id']} = {f.get('text')}" for f in bible.get(LEDGER) or []
             if isinstance(f, Mapping) and _text(f.get("id"))]
    lines = ["## Story state (per scene: story_day and value_shift; per beat: knows / reveals)", "",
             "Facts:", *(facts or ["- none"]), "", "Scenes in film order:"]
    for key, group in _scenes(beats).items():
        row = next((b for _, b in group if "value_shift" in b), group[0][1])
        shift = row.get("value_shift") if _is_shift(row.get("value_shift")) else None
        flashback = " (flashback)" if all(b.get("is_flashback") for _, b in group) else ""
        turn = f"{shift['from']} -> {shift['to']}" if shift else "-"
        lines.append(f"- {key} [{', '.join(str(b.get('beat_id')) for _, b in group)}] "
                     f"story_day={row.get('story_day', '-')} value_shift: {turn}{flashback}")
        for _, b in group:
            said = [f"{k} {p['character']}:{p['fact']}" for k in KNOWLEDGE_KEYS for p in pairs(b.get(k))]
            if said:
                lines.append(f"    {b.get('beat_id')}: {'; '.join(said)}")
    sample = {"op": OP, "beat_id": "B001", "story_day": 1, "value_shift": {"from": "...", "to": "..."},
              "is_flashback": False, "knows": [{"character": "CHAR_X", "fact": "FACT_Y"}], "reveals": []}
    lines += ["", "Rules: story_day never goes back from scene to scene unless the scene is a flashback; one scene has "
              "one day; a character never `reveals`-learns a fact they learned or knew earlier. Patch with the op below "
              "(give only the keys you change; story_day / value_shift / is_flashback apply to the whole scene of "
              "beat_id; knows / reveals replace that beat's list, [] clears it):", json.dumps(sample)]
    return lines
