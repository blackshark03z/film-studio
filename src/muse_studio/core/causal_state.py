"""Causal state and treatment hand-off for the screenplay compiler (2026-11-26 whole-pipeline review, findings 2/3/5,
M3/M4). Pure functions; the only I/O is reading ``treatment.md`` next to the project.

Two flags, both default OFF and both only JSON ``true`` in ``story_bible.world_rules``:

- ``causal_state_v1`` - every shot gets ``state_in`` / ``state_out`` (entity id -> state text). ``state_in`` of a shot
  is ``state_out`` of the shot before it (film-wide carry); a ``props_ledger`` beat entry is the state at the END of
  that beat, so it lands in ``state_out``, never in the keyframe. The keyframe gets ``state_in`` only; the video prompt
  describes the change from ``state_in`` to ``state_out``.
- ``treatment_v1`` - ``treatment.md`` governs post camera motion (a locked-off restraint makes every shot
  ``post_camera_motion=static``) and which shots are the climax (``is_climax_closeup``), instead of line length.

Ungated (manifest metadata and warnings only, never a compiled prompt): ``dependent_actions`` lint
(``MULTI_DEPENDENT_ACTION``) and the copy of a beat's generability rating into its manifest shot.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

CAUSAL_FLAG = "causal_state_v1"
TREATMENT_FLAG = "treatment_v1"

STATE_IN_OVERRIDE = "STATE_IN_OVERRIDE"          # an authored state_in differs from the carried state_out
STATE_CHAPTER_RESET = "STATE_CHAPTER_RESET"      # a chapter-window ledger entry resets a prop at a chapter start
STATE_FIRST_AT_CHANGE = "STATE_FIRST_AT_CHANGE"  # a prop's first ledger state is the result of this beat's action
MULTI_DEPENDENT_ACTION = "MULTI_DEPENDENT_ACTION"
TREATMENT_POST_LOCKED = "TREATMENT_POST_LOCKED"  # an explicit beat post_camera_motion overridden by a locked-off rule

LEVELS = ("GREEN", "AMBER", "RED", "UNKNOWN")


def _flag(bible: Mapping[str, Any], key: str) -> bool:
    rules = bible.get("world_rules")
    return isinstance(rules, Mapping) and rules.get(key) is True


def causal_enabled(bible: Mapping[str, Any]) -> bool:
    return _flag(bible, CAUSAL_FLAG)


def treatment_enabled(bible: Mapping[str, Any]) -> bool:
    return _flag(bible, TREATMENT_FLAG)


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).strip().rstrip(".")


# ------------------------------------------------------------------------------------------------- state_in/state_out
def _authored(beat: Mapping[str, Any], key: str) -> Dict[str, str]:
    raw = beat.get(key)
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): _norm(v) for k, v in raw.items() if str(k).strip() and _norm(v)}


GAP_FILL_CLASSES = ("establish", "time", "arrival")


def effective_prop_beat_id(beat: Mapping[str, Any]) -> Optional[str]:
    """Beat id used for prop-window matching in both ``causal_state.resolve`` and ``ScreenplayCompiler._match_props``.

    Explicit ``prop_source_beat_id`` always wins. Inserted ``director_pass`` gap-fills (``establish``/``time``/``arrival``)
    carry the anchor beat number in ``beat_id`` (e.g. ``B610__dp_arrival1``), so returning ``None`` keeps them from
    matching the anchor beat's prop window while preserving chapter-window resets and carried state."""
    explicit = beat.get("prop_source_beat_id")
    if explicit:
        return str(explicit)
    dp = beat.get("director_pass")
    if isinstance(dp, Mapping) and dp.get("inserted") is True and dp.get("class") in GAP_FILL_CLASSES:
        return None
    bid = beat.get("beat_id")
    return str(bid) if bid else None


def resolve(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]],
            match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]) -> List[Dict[str, Any]]:
    """Per beat (same order as ``beats``): ``{"state_in", "state_out", "changed", "warnings"}``.

    Rules, in order, per beat (key = ``effective_prop_beat_id(beat)``):
      1. ``state_in`` = ``state_out`` of the previous beat (film-wide).
      2. Ledger, per prop: a beat-window entry is the END state -> ``state_out``; if the prop had no known state yet,
         the entry also establishes ``state_in`` (nothing on screen caused it). A chapter-window entry, on the first
         beat of that chapter that has no beat entry, resets the prop: ``state_in`` = ``state_out`` = that value.
      3. Authored ``beat.state_in`` overrides (a differing carried value is a ``STATE_IN_OVERRIDE`` warning), authored
         ``beat.state_out`` overrides last. Keys are entity ids (``PROP_*`` from the ledger, ``CHAR_*`` for
         wet/hurt/held states).
    ``changed`` = ids whose known ``state_in`` differs from ``state_out``.
    """
    ledger = [p for p in (bible.get("props_ledger") or []) if isinstance(p, Mapping) and p.get("id")]
    cur: Dict[str, str] = {}
    reset_done: set = set()
    out: List[Dict[str, Any]] = []
    for b in beats:
        key = effective_prop_beat_id(b)
        chapter = str(b.get("chapter_id") or "CH01")
        s_in = dict(cur)
        ledger_out: Dict[str, str] = {}
        warnings: List[Dict[str, Any]] = []
        for p in ledger:
            pid = str(p["id"])
            beat_val = ch_val = None
            for win, val in (p.get("state_tracking") or {}).items():
                bm, cm = match_window(str(win), chapter, key)
                if bm and beat_val is None:
                    beat_val = _norm(val)
                if cm and ch_val is None:
                    ch_val = _norm(val)
            if beat_val:
                ledger_out[pid] = beat_val
                if pid not in s_in:
                    action = str(b.get("action_summary") or "")
                    if mentions(action, p) and changes_object(action):
                        # first ledger entry on the beat whose action changes the prop: that entry is the result,
                        # the start is unknown -> the still must not show it (author state_in / opening_state)
                        warnings.append({"code": STATE_FIRST_AT_CHANGE, "entity": pid, "message": (
                            f"first ledger state '{beat_val}' is the result of this beat's action; the start is "
                            "unknown, author beat state_in or an earlier ledger entry")})
                    else:
                        s_in[pid] = beat_val
            elif ch_val and (pid, chapter) not in reset_done:
                reset_done.add((pid, chapter))
                if pid in s_in and s_in[pid] != ch_val:
                    warnings.append({"code": STATE_CHAPTER_RESET, "entity": pid, "carried": s_in[pid], "reset": ch_val})
                s_in[pid] = ch_val
        for k, v in _authored(b, "state_in").items():
            if k in s_in and s_in[k] != v:
                warnings.append({"code": STATE_IN_OVERRIDE, "entity": k, "carried": s_in[k], "authored": v})
            s_in[k] = v
        s_out = dict(s_in)
        s_out.update(ledger_out)
        s_out.update(_authored(b, "state_out"))
        changed = [k for k in s_out if k in s_in and s_in[k] != s_out[k]]
        out.append({"state_in": s_in, "state_out": s_out, "changed": changed, "warnings": warnings})
        cur = s_out
    return out


def _entity_terms(entity: Mapping[str, Any]) -> List[str]:
    terms = [str(k).strip().lower() for k in (entity.get("keywords") or []) if str(k).strip()]
    name = str(entity.get("name") or "").strip().lower()
    if name:
        terms.append(name)
        terms.extend(t for t in re.findall(r"[a-z]+", name) if len(t) >= 4)
    return list(dict.fromkeys(terms))


def mentions(text: str, entity: Mapping[str, Any]) -> bool:
    """True when ``text`` names the entity (keyword, name or a >= 4-letter word of the name)."""
    low = (text or "").lower()
    for t in _entity_terms(entity):
        if (" " in t and t in low) or (" " not in t and re.search(rf"\b{re.escape(t)}(?:es|s)?\b", low)):
            return True
    return False


def entity_label(eid: str, bible: Mapping[str, Any]) -> str:
    for p in bible.get("props_ledger") or []:
        if isinstance(p, Mapping) and str(p.get("id")) == eid:
            return str(p.get("description") or p.get("name") or eid).strip()
    for c in bible.get("characters") or []:
        if isinstance(c, Mapping) and str(c.get("id")) == eid:
            return str(c.get("name") or eid).strip()
    return eid


def entity(eid: str, bible: Mapping[str, Any]) -> Mapping[str, Any]:
    for coll in ("props_ledger", "characters"):
        for e in bible.get(coll) or []:
            if isinstance(e, Mapping) and str(e.get("id")) == eid:
                return e
    return {"id": eid}


def keyframe_state_text(state: Mapping[str, Any], relevant: Sequence[str], bible: Mapping[str, Any],
                        opening_state: str = "") -> str:
    """The starting-state sentence for the keyframe: ``state_in`` of the relevant entities, minus those the authored
    opening state already names (the opening state wins: it is the first frame as directed)."""
    parts = []
    for eid in relevant:
        val = (state.get("state_in") or {}).get(eid)
        if not val:
            continue
        ent = entity(eid, bible)
        if opening_state and mentions(opening_state, ent):
            continue
        parts.append(f"{entity_label(eid, bible)}: {val}")
    return "; ".join(parts)


def video_state_note(eid: str, state: Mapping[str, Any], bible: Mapping[str, Any], opening_state: str = "") -> str:
    """The video-prompt line for one relevant entity: the start, and the change to ``state_out`` if any."""
    label = entity_label(eid, bible)
    s_in = (state.get("state_in") or {}).get(eid)
    s_out = (state.get("state_out") or {}).get(eid)
    named = bool(opening_state) and mentions(opening_state, entity(eid, bible))
    start = "as in the opening frame" if named else (s_in or "")
    if s_in and s_out and s_in != s_out:
        return f"Prop continuity ({label}): at the start of the shot {start}; the on-screen action changes it to: {s_out}."
    if s_in:
        return f"Prop continuity ({label}): {start}." if not named else f"Prop continuity ({label}): stays as in the opening frame."
    if s_out:
        return f"Prop continuity ({label}): by the end of the shot: {s_out}."
    return f"Prop detail: {label}."


CAUSAL_NO_OPENING_STATE = "CAUSAL_NO_OPENING_STATE"


def keyframe_context(kf_state_in: str, action: str, opening_state: str, changes_state: bool) -> Tuple[str, str]:
    """``(sentence for the still, warning code or "")``. The still shows the frame BEFORE the action: the starting
    state, never the action text when that action changes a state (its result words would be drawn). An action that
    changes nothing may still describe the pose when no opening state is authored."""
    parts = [f"Starting state (first frame, before the action): {kf_state_in}."] if kf_state_in else []
    if opening_state:
        return " ".join(parts), ""
    if changes_state or changes_object(action):
        return " ".join(parts), CAUSAL_NO_OPENING_STATE
    if action:
        parts.append(f"Scene context: {action}")
    return " ".join(parts), ""


# ------------------------------------------------------------------------------------------- multi dependent action
# Contact verbs that transfer force to another body or object: each one depends on the body or object being where the
# previous one left it, so two of them in one shot are two chained physical events the model must order correctly.
_CONTACT = (
    r"kick|shove|push|swat|slap|punch|hit|strike|struck|knock|throw|threw|thrown|hurl|toss|grab|snatch|yank|wrench|"
    r"twist|tackle|trip|slam|smash|shatter|pin|headbutt|choke|catch|caught|flip|wrestle|jab|stomp"
)
_CONTACT_RE = re.compile(rf"\b(?:{_CONTACT})(?:s|es|e?d|ing|[bdgmnpt](?:ed|ing))?\b", re.IGNORECASE)
# not force on a body/object: "eyes lock onto", "hits the mark", "catches sight", "throws a glance"
_NOT_CONTACT_RE = re.compile(
    r"\b(?:catch(?:es|ing)?|caught)\s+(?:sight|his breath|her breath|their breath|a glimpse)\b|"
    r"\b(?:throw(?:s|ing)?|threw)\s+(?:a\s+)?(?:glance|look)\b|\bhit(?:s|ting)?\s+(?:the\s+)?mark\b|"
    r"\bpush(?:es|ing|ed)?\s+(?:forward|on|through|past|open)\b|"
    r"\bjab(?:s|bed|bing)?\s+(?:a|his|her|their)\s+finger\b",
    re.IGNORECASE,
)
# a determiner or possessive right before the match makes it a noun ("his jab", "a kick")
_DETERMINERS = frozenset("a an the his her their its my your our one of this that each every another".split())
# "throws a jab", "throws a combination of punches", "throws his head back": "throws" is a light verb there
_LIGHT_THROW_RE = re.compile(
    r"^(?:\s+[a-z',-]+){0,4}?\s+(?:punch|punches|jab|jabs|kick|kicks|cross|hook|combination|strike|blow|glance|look|"
    r"head|elbow|uppercut)\b", re.IGNORECASE)


def dependent_actions(text: str) -> List[str]:
    """Contact verbs in an action text, in order (each occurrence once; nouns and light verbs skipped)."""
    clean = _NOT_CONTACT_RE.sub(" ", text or "")
    out = []
    for m in _CONTACT_RE.finditer(clean):
        word = m.group(0).lower()
        before = re.findall(r"[a-z']+", clean[:m.start()].lower())[-1:]
        if before and before[0] in _DETERMINERS:
            continue
        if re.match(r"(?:throw|threw|toss)", word) and _LIGHT_THROW_RE.match(clean[m.end():]):
            continue
        out.append(word)
    return out


# verbs that change an object's state without (or beyond) a force verb: "pushes open the gate", "drops the cup"
_CHANGE_RE = re.compile(
    r"\b(?:open(?:s|ed|ing)?|clos(?:e|es|ed|ing)|shut(?:s|ting)?|drop(?:s|ped|ping)?|tip(?:s|ped|ping)?|"
    r"spill(?:s|ed|ing)?|spilt|break(?:s|ing)?|broke|fill(?:s|ed|ing)?|empt(?:y|ies|ied|ying)|tear(?:s|ing)?|tore|"
    r"plac(?:e|es|ed|ing)|(?:pick(?:s|ed|ing)?|lift(?:s|ed|ing)?) up|(?:put(?:s|ting)?|set(?:s|ting)?) down)\b",
    re.IGNORECASE)


def changes_object(text: str) -> bool:
    """True when an action text has a contact verb or a state-changing verb (open, drop, spill, pick up...)."""
    return bool(dependent_actions(text) or _CHANGE_RE.search(text or ""))


def multi_action_warning(beat: Mapping[str, Any]) -> Optional[str]:
    """``MULTI_DEPENDENT_ACTION (<beat>): ...`` when one shot carries more than one dependent physical action."""
    verbs = dependent_actions(str(beat.get("action_summary") or ""))
    if len(verbs) < 2:
        return None
    bid = beat.get("beat_id") or beat.get("shot_id") or "?"
    return (f"{MULTI_DEPENDENT_ACTION} ({bid}): {len(verbs)} dependent physical actions in one shot "
            f"({', '.join(verbs)}); split into one shot per action or restage so the effect follows a visible cause.")


# ---------------------------------------------------------------------------------------------------- generability
def beat_generability(beat: Mapping[str, Any], multi_action: bool) -> Optional[Dict[str, Any]]:
    """The beat's rating as the manifest carries it (``{"level", "reason", "source"}``), bumped to AMBER when the
    lint found chained physical actions in a GREEN beat. None when the beat has no rating (UNKNOWN stays UNKNOWN)."""
    raw = beat.get("generability")
    if isinstance(raw, Mapping):
        level = str(raw.get("level") or "").strip().upper()
        reasons = raw.get("reasons")
        reasons = "; ".join(str(r) for r in reasons) if isinstance(reasons, (list, tuple)) else str(reasons or "")
        reason = str(raw.get("reason") or reasons or "").strip()
    elif isinstance(raw, str) and raw.strip():
        level, reason = raw.strip().upper(), ""
    else:
        return None
    if level not in LEVELS:
        return None
    reason = reason or str(beat.get("risk_note") or beat.get("generability_reason") or "").strip()
    out: Dict[str, Any] = {"level": level, "reason": reason, "source": "beat"}
    raw_takes = raw.get("takes") if isinstance(raw, Mapping) else None
    has_takes = isinstance(raw_takes, int) and not isinstance(raw_takes, bool) and raw_takes >= 1
    if has_takes:
        out["takes"] = int(raw_takes)
    if multi_action and level == "GREEN":
        out.update(level="AMBER", reason=(reason + "; " if reason else "") + "split or restage: "
                   + MULTI_DEPENDENT_ACTION, source="beat+compiler-lint")
    return out


# ------------------------------------------------------------------------------------------------------- treatment
_LOCKED_RE = re.compile(
    r"locked[- ]?off|static (?:tripod|camera)|tripod shots? only|camera never moves|camera does not move|"
    r"no camera (?:move|movement)s?\b(?!\s+without)|never move the camera",
    re.IGNORECASE,
)
_CONDITIONAL_LOCK_RE = re.compile(
    r"\b(?:without\s+(?:a\s+)?motivat\w*|unless\s+motivat\w*|(?:on|for|in)\s+locked[- ]?off\s+shots?)\b",
    re.IGNORECASE,
)


def _is_global_locked_rule(line: str) -> bool:
    clauses = re.split(r"(?:[.!?;]+|,\s*(?:and|but|or|while|yet)\b)(?![^()]*\))", str(line or ""), flags=re.IGNORECASE)
    return any(bool(_LOCKED_RE.search(cl)) and not bool(_CONDITIONAL_LOCK_RE.search(cl)) for cl in clauses)
_RANGE_RE = re.compile(r"\b(B[A-Z]?\d+)\s*(?:[-–—]|to)\s*(B[A-Z]?\d+)\b")
_BEAT_RE = re.compile(r"\bB[A-Z]?\d+\b")
_CH_RE = re.compile(r"\bCH\d+\b")


def _json_block(text: str) -> Dict[str, Any]:
    for m in reversed(list(re.finditer(r"```json\s*(.*?)```", text, re.S))):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}


def _rule_texts(data: Mapping[str, Any]) -> List[str]:
    raw = list(data.get("restraint_rules") or []) + list(((data.get("grammar") or {}) if isinstance(
        data.get("grammar"), Mapping) else {}).get("restraint_rules") or [])
    return [str(r.get("rule") if isinstance(r, Mapping) else r) for r in raw if r]


def _ids_from(text: str) -> List[str]:
    out = [f"{a}-{b}" for a, b in _RANGE_RE.findall(text)]
    rest = _RANGE_RE.sub(" ", text)
    out += _BEAT_RE.findall(rest) + _CH_RE.findall(rest)
    return out


def _climax_from_json(data: Mapping[str, Any]) -> List[str]:
    ids: List[str] = [str(x) for x in data.get("climax_beats") or []]
    scenes = data.get("scenes")
    items = list(scenes.values()) if isinstance(scenes, Mapping) else list(scenes or [])
    for sc in items:
        if not isinstance(sc, Mapping) or "CLIMAX" not in str(sc.get("function") or "").upper():
            continue
        for k in ("beats", "chapters"):
            ids += [str(x) for x in sc.get(k) or []]
        if sc.get("beat_range"):
            ids += _ids_from(str(sc["beat_range"]))
    for row in data.get("emotional_curve") or []:
        if isinstance(row, Mapping) and re.search(r"\bclimax\b", json.dumps(row), re.IGNORECASE):
            ids += [str(x) for x in row.get("beats") or []]
            if row.get("chapter_id"):
                ids.append(str(row["chapter_id"]))
    return ids


def _climax_from_markdown(text: str) -> List[str]:
    """Lines of the 'Emotional Curve' section that say 'climax' and name beat ids / ranges / chapters."""
    ids: List[str] = []
    in_curve = False
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            in_curve = bool(re.search(r"emotional\s+curve|curve", line, re.IGNORECASE))
            continue
        if line.lstrip().startswith("```"):
            in_curve = False
        if in_curve and re.search(r"\bclimax\b", line, re.IGNORECASE):
            ids += _ids_from(line)
    return ids


def read_treatment(project_dir: Optional[Path]) -> Dict[str, Any]:
    """``{"path", "locked_off", "locked_rule", "climax", "climax_source"}`` from ``<project>/treatment.md``; empty
    dict when there is no treatment."""
    if project_dir is None:
        return {}
    path = Path(project_dir) / "treatment.md"
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    data = _json_block(text)
    rules = _rule_texts(data)
    locked = next((r for r in rules if _is_global_locked_rule(r)), None)
    if locked is None:  # prose rule outside the JSON block (fenced code removed)
        prose = re.sub(r"```.*?```", "", text, flags=re.S)
        locked = next((ln.strip() for ln in prose.splitlines() if _is_global_locked_rule(ln)), None)
    climax = _climax_from_json(data)
    source = "json" if climax else ""
    if not climax:
        climax = _climax_from_markdown(text)
        source = "markdown" if climax else ""
    return {"path": str(path), "locked_off": bool(locked), "locked_rule": locked, "climax": climax,
            "climax_source": source}


def in_windows(windows: Sequence[str], beat_id: Optional[str], chapter_id: Optional[str],
               match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]) -> bool:
    parent = str(beat_id).split("__")[0] if beat_id else beat_id  # director_pass / staging splits match the parent
    for w in windows:
        bm, cm = match_window(str(w), chapter_id, parent)
        if bm or cm:
            return True
    return False
