"""Causal state and treatment hand-off for the screenplay compiler (2026-11-26 whole-pipeline review, findings 2/3/5,
M3/M4). Pure functions; the only I/O is reading ``treatment.md`` next to the project.

Two flags, both default OFF and both only JSON ``true`` in ``story_bible.world_rules``:

- ``causal_state_v1`` - every shot gets ``state_in`` / ``state_out`` (entity id -> state text). ``state_in`` of a shot
  is ``state_out`` of the shot before it (film-wide carry); a ``props_ledger`` beat entry is the state at the END of
  that beat, so it lands in ``state_out``, never in the keyframe. The keyframe gets ``state_in`` only; the video prompt
  describes the change from ``state_in`` to ``state_out``.
- ``treatment_v1`` - ``treatment.md`` governs post camera motion (a locked-off restraint makes every shot
  ``post_camera_motion=static``) and which shots are the climax (``is_climax_closeup``), instead of line length.

- ``character_state_v1`` (needs ``causal_state_v1``) - a per-character ledger ``characters[].character_state``
  (``{window: {injury|wet|dirty|wardrobe: text}}``, windows like ``props_ledger.state_tracking``) is carried like a prop
  (state keys ``<character id>.<attribute>``, reset only by an authored entry such as ``"none"``); the keyframe state
  merges per attribute (the opening state wins only on what it names, H12); ``multi_action_warning`` also counts ordered
  state changes (H11). See the "character state" block at the end of this module.

Ungated (manifest metadata and warnings only, never a compiled prompt): ``dependent_actions`` lint
(``MULTI_DEPENDENT_ACTION``) and the copy of a beat's generability rating into its manifest shot.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from . import kf_staging
except ImportError:  # pragma: no cover - legacy flat import path
    from core import kf_staging

CAUSAL_FLAG = "causal_state_v1"
TREATMENT_FLAG = "treatment_v1"
CHARACTER_FLAG = "character_state_v1"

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


# Pre-anchor / transition director_pass fills happen BEFORE the anchor beat's moment (or in transit between places),
# so they must not match the anchor beat's prop window; AT-anchor fills ("listener", "onlooker", "chain_step",
# "prop_insert") happen during / immediately on the anchor moment and inherit its prop window.
GAP_FILL_CLASSES = ("establish", "time", "arrival", "travel", "bridge", "movement")


def effective_prop_beat_id(beat: Mapping[str, Any]) -> Optional[str]:
    """Beat id used for prop-window matching in both ``causal_state.resolve`` and ``ScreenplayCompiler._match_props``.

    Explicit ``prop_source_beat_id`` always wins. Inserted pre-anchor / transition ``director_pass`` gap-fills
    (``GAP_FILL_CLASSES``) carry the anchor beat number in ``beat_id`` (e.g. ``B610__dp_arrival1``), so returning
    ``None`` keeps them from matching the anchor beat's prop window while preserving chapter-window resets and
    carried state. AT-anchor fills (``listener``/``onlooker``/``chain_step``/``prop_insert``) inherit the anchor."""
    explicit = beat.get("prop_source_beat_id")
    if explicit:
        return str(explicit)
    dp = beat.get("director_pass")
    if isinstance(dp, Mapping) and dp.get("inserted") is True and dp.get("class") in GAP_FILL_CLASSES:
        return None
    bid = beat.get("beat_id")
    return str(bid) if bid else None


# WP-MF2 (world_rules.mf_pipeline_v2, default OFF; the same key as preprod.MF2_KEY)
MF2_KEY = "mf_pipeline_v2"
MF_BRIDGE_TAG = "__mf_bridge"
_BEAT_KEY_RE = re.compile(r"^(?:beat|b)[_\-\s]*\d+", re.IGNORECASE)


def window_matcher(bible: Mapping[str, Any], match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]
                   ) -> Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]:
    """`match_window`, unchanged unless MF2 is on. With MF2 a director-added bridge beat (``B005__mf_bridge1``, placed
    AFTER B005) is a beat of its own: only its exact id, or a beat range that runs past its parent (``B003-B010``,
    not ``B003-B005``), is its beat window. Its parent's single-beat window (``B005``: the END state of B005) never
    matches it, so the bridge carries B005's state_out instead of re-reading B005's window first. Chapter windows
    are unchanged."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    if not (isinstance(rules, Mapping) and rules.get(MF2_KEY) is True):
        return match_window

    def match(win_key: str, chapter_id: Optional[str], beat_id: Optional[str]) -> Tuple[bool, bool]:
        bid = str(beat_id or "").strip()
        if MF_BRIDGE_TAG not in bid:
            return match_window(win_key, chapter_id, beat_id)
        wk = str(win_key or "").strip()
        if wk.upper() == bid.upper():
            return True, False
        _, ch_hit = match_window(wk, chapter_id, None)
        if "__" in wk or not _BEAT_KEY_RE.match(wk):
            return False, ch_hit
        nums = [int(x) for x in re.findall(r"\d+", wk)]
        parent = re.search(r"\d+", bid)
        if parent and len(nums) >= 2 and nums[0] <= int(parent.group(0)) < nums[-1]:
            return True, False
        return False, ch_hit
    return match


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
    match_window = window_matcher(bible, match_window)
    ledger = [p for p in (bible.get("props_ledger") or []) if isinstance(p, Mapping) and p.get("id")]
    cur: Dict[str, str] = {}
    reset_done: set = set()
    char_ledger = _char_ledger(bible) if character_state_enabled(bible) else []
    holder_ledger = _holder_ledger(bible) if prop_holder_enabled(bible) else []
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
        if char_ledger:  # character_state_v1: per-character attributes, carried like props
            _char_ledger_step(char_ledger, b, chapter, key, match_window, s_in, ledger_out, warnings, reset_done)
        if holder_ledger:  # prop_holder_v1: who holds each tracked prop, carried like its state
            _holder_ledger_step(holder_ledger, b, chapter, key, match_window, s_in, ledger_out, warnings, reset_done)
        for k, v in _authored(b, "state_in").items():
            if k in s_in and s_in[k] != v:
                warnings.append({"code": STATE_IN_OVERRIDE, "entity": k, "carried": s_in[k], "authored": v})
            s_in[k] = v
        s_out = dict(s_in)
        s_out.update(ledger_out)
        s_out.update(_authored(b, "state_out"))
        changed = [k for k in s_out if k in s_in and s_in[k] != s_out[k]]
        out.append({"state_in": s_in, "state_out": s_out, "changed": changed, "warnings": warnings})
        if prop_holder_enabled(bible) and any(k.endswith(_HOLDER_SUFFIX) for k in s_out):
            # a still names a holder only when that character is in the beat
            out[-1]["present"] = [str(x) for x in (b.get("characters_present") or [])]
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
                        opening_state: str = "", per_attribute: bool = False) -> str:
    """The starting-state sentence for the keyframe: ``state_in`` of the relevant entities, minus those the authored
    opening state already names (the opening state wins: it is the first frame as directed).
    ``per_attribute`` (character_state_v1, H12): the opening state wins only on the attributes it names, so "holding
    the jar" no longer drops "jar cracked"."""
    parts = []
    for eid in relevant:
        if holder_key(eid, bible):  # prop_holder_v1: said with its prop, below
            continue
        parts.extend(_holder_keyframe(eid, state, bible, opening_state))
        val = (state.get("state_in") or {}).get(eid)
        if not val:
            continue
        if per_attribute:
            part = _attribute_part(eid, val, bible, opening_state)
            if part:
                parts.append(part)
            continue
        ent = entity(eid, bible)
        if opening_state and mentions(opening_state, ent):
            continue
        parts.append(f"{entity_label(eid, bible)}: {val}")
    return "; ".join(parts)


def end_sentence(text: Any, on: bool = False) -> str:
    """``text`` closed with a full stop. With ``on`` (craft_s2_v1) a sentence already ending in . ! ? or an ellipsis gets
    no second one; off, the legacy ``f"{text}."`` byte for byte."""
    if not on:
        return f"{text}."
    t = str(text or "").rstrip()
    return t if t.endswith((".", "!", "?", "…")) else t + "."


def video_state_note(eid: str, state: Mapping[str, Any], bible: Mapping[str, Any], opening_state: str = "") -> str:
    """The video-prompt line for one relevant entity: the start, and the change to ``state_out`` if any."""
    if holder_key(eid, bible):  # prop_holder_v1: said with its prop
        return ""
    held = _holder_video(eid, state, bible, opening_state)  # "" with the flag off
    s2 = (bible.get("world_rules") or {}).get("craft_s2_v1") is True   # craft_s2_v1: no double period
    if character_key(eid, bible):  # character_state_v1: "<character id>.<attribute>"
        return _char_video_note(eid, state, bible, opening_state)
    label = entity_label(eid, bible)
    s_in = (state.get("state_in") or {}).get(eid)
    s_out = (state.get("state_out") or {}).get(eid)
    named = bool(opening_state) and mentions(opening_state, entity(eid, bible))
    start = "as in the opening frame" if named else (s_in or "")
    if s_in and s_out and s_in != s_out:
        return (f"Prop continuity ({label}): at the start of the shot {start}; the on-screen action changes it to: "
                f"{end_sentence(s_out, s2)}{held}")
    if s_in:
        note = end_sentence(start, s2) if not named else "stays as in the opening frame."
        return f"Prop continuity ({label}): {note}{held}"
    if s_out:
        return f"Prop continuity ({label}): by the end of the shot: {end_sentence(s_out, s2)}{held}"
    return f"Prop detail: {end_sentence(label, s2)}{held}"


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


def multi_action_warning(beat: Mapping[str, Any], state_changes: bool = False) -> Optional[str]:
    """``MULTI_DEPENDENT_ACTION (<beat>): ...`` when one shot carries more than one dependent physical action.
    ``state_changes`` (character_state_v1, H11): ordered state changes ("opens", "drops", "spills") count too."""
    text = str(beat.get("action_summary") or "")
    verbs = dependent_actions(text)
    if state_changes:
        verbs = _ordered_events(text)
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


# treatment_scope_v1 (default OFF): a lock that names a section, or is negated, is not a film-wide lock
_SECTION_SCOPE_RE = re.compile(
    r"^\s*(?:[-*>]\s*)?(?:(?:scene|sc|act|beat|chapter|ch|band|section|sequence)\s*[A-Za-z]?\d+|B[A-Z]?\d+|\d+\s*[-\u2013]\s*\d+\s*:)"
    r"|\b(?:in|for|during|within|inside|at)\s+(?:the\s+)?(?:(?!(?:every|each|all|any|whole|entire)\b)\w+\s+){0,2}"
    r"(?:scenes?|sequences?|acts?|beats?|chapters?|bands?|sections?|"
    r"finale|climax|opening|prologue|epilogue|flashback|dream|montage)\b"
    r"|\b(?:scene|act|beat|chapter|band|section)s?\s+[A-Za-z]?\d+\b",
    re.IGNORECASE,
)
_NEGATED_LOCK_RE = re.compile(
    r"\b(?:not|isn['\u2019]?t|is\s+no|aren['\u2019]?t|never(?:\s+(?:a|an|is|be|been))?|nothing\s+like)\s+(?:\w+\s+){0,2}"
    r"(?:locked[- ]?off|static)\b|\bno\s+(?:locked[- ]?off|static)\b|\bnon[- ]static\b",
    re.IGNORECASE,
)


def _is_global_locked_rule(line: str, scoped: bool = False) -> bool:
    clauses = re.split(r"(?:[.!?;]+|,\s*(?:and|but|or|while|yet)\b)(?![^()]*\))", str(line or ""), flags=re.IGNORECASE)
    if scoped and _SECTION_SCOPE_RE.search(str(line or "")):
        return False   # the line is about one scene / band / section, not the film
    return any(bool(_LOCKED_RE.search(cl)) and not bool(_CONDITIONAL_LOCK_RE.search(cl))
               and not (scoped and _NEGATED_LOCK_RE.search(cl)) for cl in clauses)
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


def _seq(val: Any) -> List[Any]:
    return list(val) if isinstance(val, (list, tuple)) else []


def _rule_texts(data: Mapping[str, Any]) -> List[str]:
    g = data.get("grammar") if isinstance(data.get("grammar"), Mapping) else {}
    raw = _seq(data.get("restraint_rules")) + _seq(g.get("restraint_rules"))
    return [str(r.get("rule") if isinstance(r, Mapping) else r) for r in raw if r]


def _ids_from(text: str) -> List[str]:
    out = [f"{a}-{b}" for a, b in _RANGE_RE.findall(text)]
    rest = _RANGE_RE.sub(" ", text)
    out += _BEAT_RE.findall(rest) + _CH_RE.findall(rest)
    return out


def _climax_from_json(data: Mapping[str, Any]) -> List[str]:
    ids: List[str] = [str(x) for x in _seq(data.get("climax_beats"))]
    scenes = data.get("scenes")
    items = list(scenes.values()) if isinstance(scenes, Mapping) else _seq(scenes)
    for sc in items:
        if not isinstance(sc, Mapping) or "CLIMAX" not in str(sc.get("function") or "").upper():
            continue
        for k in ("beats", "chapters"):
            ids += [str(x) for x in _seq(sc.get(k))]
        if sc.get("beat_range"):
            ids += _ids_from(str(sc["beat_range"]))
    for row in _seq(data.get("emotional_curve")):
        if isinstance(row, Mapping) and re.search(r"\bclimax\b", json.dumps(row), re.IGNORECASE):
            ids += [str(x) for x in _seq(row.get("beats"))]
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


def read_treatment(project_dir: Optional[Path], scoped: bool = False) -> Dict[str, Any]:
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
    locked = next((r for r in rules if _is_global_locked_rule(r, scoped)), None)
    if locked is None:  # prose rule outside the JSON block (fenced code removed)
        prose = re.sub(r"```.*?```", "", text, flags=re.S)
        locked = next((ln.strip() for ln in prose.splitlines() if _is_global_locked_rule(ln, scoped)), None)
    climax = _climax_from_json(data)
    source = "json" if climax else ""
    if not climax:
        climax = _climax_from_markdown(text)
        source = "markdown" if climax else ""
    return {"path": str(path), "locked_off": bool(locked), "locked_rule": locked, "climax": climax,
            "climax_source": source}


# ------------------------------------------------------------------------ chapter charge (gap_g3_v1, F03)
# `emotional_curve` rows used to be read only to find "climax" ids. A per-chapter charge (0..1) now also comes from an
# optional number on the row or from the words of its note; a chapter with no signal gets no charge (never guessed).
GAP_G3_FLAG = "gap_g3_v1"
_CHARGE_KEYS = ("charge", "intensity", "tension", "level")
_CHARGE_WORDS = (
    (1.0, re.compile(r"\b(?:peak|climax|climactic|breaking|devastat\w*|explod\w*|explosi\w*|shatter\w*)\b", re.I)),
    (0.8, re.compile(r"\b(?:confront\w*|rupture|fear|rage|dread|terror|panic|violent|violence)\b", re.I)),
    (0.6, re.compile(r"\b(?:tense|tension|rising|uneasy|doubt\w*|anger|angry|suspense|anxious)\b", re.I)),
    (0.2, re.compile(r"\b(?:calm|quiet|tender|settle\w*|release|relief|resolution|rest|peace\w*|gentle)\b", re.I)),
)


def gap_g3_enabled(bible: Mapping[str, Any]) -> bool:
    return _flag(bible, GAP_G3_FLAG)


def _charge_value(row: Mapping[str, Any]) -> Optional[float]:
    for key in _CHARGE_KEYS:
        v = row.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            continue
        v = float(v)
        return min(1.0, v if v <= 1 else v / 10 if v <= 10 else v / 100 if v <= 100 else 1.0)
    return None


def _charge_of_text(text: str) -> Optional[float]:
    for value, rx in _CHARGE_WORDS:
        if rx.search(text or ""):
            return value
    return None


def chapter_charge(data: Mapping[str, Any], text: str = "") -> Dict[str, float]:
    """``{chapter_id: charge 0..1}`` from the treatment's ``emotional_curve`` rows (JSON block), else from the
    'Emotional Curve' markdown section lines that name a ``CHn``. A chapter with no number and no matching word is absent."""
    out: Dict[str, float] = {}
    for row in _seq(data.get("emotional_curve")):
        if not isinstance(row, Mapping) or not row.get("chapter_id"):
            continue
        v = _charge_value(row)
        if v is None:
            v = _charge_of_text(" ".join(str(row.get(k) or "") for k in ("note", "emotion", "label")))
        if v is not None:
            out[str(row["chapter_id"])] = v
    if not out and text:
        in_curve = False
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                in_curve = bool(re.search(r"curve", line, re.I))
                continue
            if line.lstrip().startswith("```"):
                in_curve = False
            ids = _CH_RE.findall(line) if in_curve else []
            v = _charge_of_text(line) if ids else None
            if v is not None:
                for cid in ids:
                    out.setdefault(cid, v)
    return out


def charge_band(charge: Optional[float]) -> str:
    """'high' (>= 0.7), 'low' (<= 0.3), 'mid', or '' when there is no charge."""
    if charge is None:
        return ""
    return "high" if charge >= 0.7 else "low" if charge <= 0.3 else "mid"


def read_charge(project_dir: Optional[Path]) -> Dict[str, Any]:
    """``{"charge": {chapter: 0..1}, "peak": [chapter ids]}`` from ``<project>/treatment.md``; ``peak`` is set only when
    the top charge is >= 0.8 and no row says "climax" (so the treatment's own climax always wins). Empty without a
    treatment or a readable curve."""
    if project_dir is None:
        return {}
    path = Path(project_dir) / "treatment.md"
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    data = _json_block(text)
    charge = chapter_charge(data, text)
    if not charge:
        return {}
    top = max(charge.values())
    peak = [c for c, v in charge.items() if v == top] if top >= 0.8 and not (
        _climax_from_json(data) or _climax_from_markdown(text)) else []
    return {"charge": charge, "peak": peak}


# ------------------------------------------------------------------------------- shot grammar (WP-I, shot_grammar_v1)
# The treatment's grammar table (`grammar.bands[].movement`, `scenes.<id>.grammar_band`) and its camera rules
# ("slow push on arrivals") become a camera motion / angle per non-dialogue shot. Static on dialogue stays the default,
# an authored beat value always wins and a global locked-off restraint rule wins over every motion.
GRAMMAR_FLAG = "shot_grammar_v1"
_MOVE_RX = (("slow push in", re.compile(r"\bpush(?:es|ing)?(?:[- ]?in)?\b|\bdolly(?:ing)?[- ]in\b", re.I)),
            ("slow pull out", re.compile(r"\bpull(?:s|ing)?[- ]?(?:out|back)\b|\bdolly(?:ing)?[- ]out\b", re.I)),
            ("slow pan", re.compile(r"\bpan(?:s|ning)?\b", re.I)),
            ("slow tilt up", re.compile(r"\btilt(?:s|ing)?(?:[- ]?up)?\b", re.I)))
_ANGLE_RX = (("low-angle", re.compile(r"\blow[- ]angle\b", re.I)), ("high-angle", re.compile(r"\bhigh[- ]angle\b", re.I)),
             ("overhead", re.compile(r"\boverhead\b|\btop[- ]down\b", re.I)), ("eye-level", re.compile(r"\beye[- ]level\b", re.I)))
_NEGATED_RX = re.compile(r"\b(?:never|no|not|don't|do not|without|avoid\w*|nothing)\b", re.I)
_STATIC_RX = re.compile(r"\b(?:static|locked|lock-off|still|none)\b", re.I)
_TRIGGERS = (("arrival", re.compile(r"\barriv\w*", re.I)), ("establishing", re.compile(r"\bestablish\w*", re.I)),
             ("entrance", re.compile(r"\bentran\w*|\benter(?:s|ing)?\b", re.I)))
_ARRIVAL_ACTION = re.compile(r"\b(?:arriv\w*|enters?|entering|walks? in|steps? in|pulls? up|approach\w*)\b", re.I)


def grammar_enabled(bible: Mapping[str, Any]) -> bool:
    return _flag(bible, GRAMMAR_FLAG)


def scope_enabled(bible: Mapping[str, Any]) -> bool:
    """treatment_scope_v1: section-scoped and negated lock lines do not lock the whole film."""
    return _flag(bible, "treatment_scope_v1")


def _first_hit(text: str, table: Sequence[Tuple[str, "re.Pattern[str]"]]) -> Optional[str]:
    return next((name for name, rx in table if rx.search(text)), None)


def _band_move(text: Any) -> Optional[str]:
    """The motion a grammar band's `movement` text asks for; None for static / "motivated only" / unclear."""
    s = str(text or "")
    if not s or _STATIC_RX.search(s) or _NEGATED_RX.search(s):
        return None   # "slow push or locked" stays locked: the conservative reading
    return _first_hit(s, _MOVE_RX)


def read_grammar(project_dir: Optional[Path], scoped: bool = False) -> Dict[str, Any]:
    """``{"locked_off", "rules", "bands", "scene_band"}`` from ``<project>/treatment.md``; empty dict without a treatment.

    ``rules`` = camera rules that ask for something ("slow push on arrivals", "low angle on the establishing shot"):
    ``{"on": arrival | establishing | entrance, "move": ..., "angle": ...}``. Prohibitions ("never handheld") are not rules."""
    treat = read_treatment(project_dir, scoped)
    if not treat:
        return {}
    data = _json_block(Path(treat["path"]).read_text(encoding="utf-8", errors="replace"))
    grammar = data.get("grammar") if isinstance(data.get("grammar"), Mapping) else {}
    bands_raw = grammar.get("bands") if isinstance(grammar.get("bands"), list) else []
    camera_raw = grammar.get("camera_rules") if isinstance(grammar.get("camera_rules"), list) else []
    rules: List[Dict[str, str]] = []
    texts = _rule_texts(data) + [str(r.get("rule") if isinstance(r, Mapping) else r)
                                 for r in camera_raw if r]
    for text in texts:
        # one rule line may hold a request and a prohibition ("Slow push on arrivals; never handheld."): judge per clause
        for clause in re.split(r"[.;!?]+\s+|[.;!?]+$|,\s*(?=(?:and|but|never|no|not|without)\b)", text, flags=re.I):
            on, move, angle = _first_hit(clause, _TRIGGERS), _first_hit(clause, _MOVE_RX), _first_hit(clause, _ANGLE_RX)
            if on and (move or angle) and not _NEGATED_RX.search(clause):
                rules.append({k: v for k, v in (("on", on), ("move", move), ("angle", angle)) if v})
    bands = {str(b["id"]): _band_move(b.get("movement")) for b in bands_raw
             if isinstance(b, Mapping) and b.get("id")}
    scenes = data.get("scenes")
    items = [(str(k), v) for k, v in scenes.items()] if isinstance(scenes, Mapping) else [
        (str(v.get("id") or v.get("scene_id") or ""), v) for v in _seq(scenes) if isinstance(v, Mapping)]
    scene_band = {k: bands[str(v["grammar_band"])] for k, v in items
                  if isinstance(v, Mapping) and str(v.get("grammar_band") or "") in bands and bands[str(v["grammar_band"])]}
    return {"locked_off": treat["locked_off"], "rules": rules, "scene_band": scene_band}


def shot_camera(grammar: Mapping[str, Any], beat: Mapping[str, Any], framing: str, eligible: bool = True,
                new_scene: bool = False) -> Dict[str, str]:
    """``{"motion", "angle"}`` the grammar asks for on this shot ({} when nothing). A dialogue beat, an insert / cutaway
    (`eligible` False) and a locked-off treatment get no motion; the caller keeps any authored beat value."""
    out: Dict[str, str] = {}
    if not grammar or not eligible or beat.get("dialogue"):
        return out
    text = f"{beat.get('action_summary') or ''} {beat.get('shot_role') or ''}"
    triggers = set()
    if "wide" in str(framing or "").lower() or str(beat.get("shot_role") or "").strip().lower() == "establishing":
        triggers.add("establishing")
    if _ARRIVAL_ACTION.search(text) or (new_scene and "establishing" in triggers):   # the first wide of a place is its arrival
        triggers.update(("arrival", "entrance"))
    for rule in grammar.get("rules") or []:
        if rule["on"] in triggers:
            for key in ("move", "angle"):
                if rule.get(key) and (key == "angle" or not grammar.get("locked_off")):
                    out.setdefault("motion" if key == "move" else "angle", rule[key])
    if "motion" not in out and not grammar.get("locked_off"):
        move = (grammar.get("scene_band") or {}).get(str(beat.get("scene_id") or ""))
        if move:
            out["motion"] = move
    return out


def in_windows(windows: Sequence[str], beat_id: Optional[str], chapter_id: Optional[str],
               match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]) -> bool:
    parent = str(beat_id).split("__")[0] if beat_id else beat_id  # director_pass / staging splits match the parent
    for w in windows:
        bm, cm = match_window(str(w), chapter_id, parent)
        if bm or cm:
            return True
    return False


# ------------------------------------------------------------------------------------- character state (WP-E, flagged)
# ``characters[].character_state = {window: {injury|wet|dirty|wardrobe: text}}``: the same windows as a prop's
# ``state_tracking`` (a beat window is the END state of that beat, a chapter window resets at the chapter's first beat).
# Each attribute is one state key ``<character id>.<attribute>`` in ``state_in`` / ``state_out``; it is carried film-wide
# and changes only through an authored entry. An entry that clears the attribute ("none", "healed", "dry", "clean")
# is stored as ``CLEARED``.
CHAR_ATTRS = ("injury", "wet", "dirty", "wardrobe")
CLEARED = "none"
_CLEAR_RE = re.compile(r"^(?:none|nothing|clear(?:ed)?|healed|dry(?: again)?|dried|clean(?:ed(?: up)?)?|gone|"
                       r"no longer (?:injured|hurt|wounded|wet|dirty))$", re.IGNORECASE)
_ATTR_RX = {
    "injury": re.compile(r"\b(?:injur\w*|wound\w*|gash\w*|bleed\w*|blood\w*|bruis\w*|black eye|limp(?:s|ing)?|swollen|"
                         r"scar(?:s|red)?|bandag\w*|sprain\w*|hurt|(?:a|his|her|their|deep|small) cut|"
                         r"cut (?:on|over|above|below|across)|(?:split|cut|bloody) lip|"
                         r"broken (?:nose|arm|leg|rib|ribs|hand|finger|jaw|wrist))\b", re.IGNORECASE),
    "wet": re.compile(r"\b(?:wet|soak\w*|drench\w*|damp|dripping|sodden|dry|dried)\b", re.IGNORECASE),
    "dirty": re.compile(r"\b(?:dirt\w*|mud\w*|dust\w*|soot\w*|grim\w*|stain\w*|filth\w*|clean\w*)\b", re.IGNORECASE),
    "wardrobe": re.compile(r"\b(?:torn|tears?|rip(?:s|ped)?|unbutton\w*|button(?:s|ed)|stain\w*|rumpled|crumpled|creased|"
                           r"frayed|undone|sleeves?|collar|shirtless|barefoot|half[- ]open|missing)\b", re.IGNORECASE),
}
# what an ACTION does to each attribute (the first ledger entry on such a beat is a result, not a start)
_ATTR_CAUSE_RX = {
    "injury": re.compile(r"\b(?:hits?|punch\w*|slap\w*|strik\w*|struck|cuts?|slash\w*|stab\w*|falls?|fell|slips?|trips?|"
                         r"crash\w*|knock\w*|bleed\w*|wound\w*|shot|burns?|burned)\b", re.IGNORECASE),
    "wet": re.compile(r"\b(?:falls?|fell|div\w*|plung\w*|splash\w*|soak\w*|drench\w*|pour\w*|dous\w*|wad\w*|swim\w*|"
                      r"jumps? into|rain\w*|showers?|(?:gets?|got|getting) (?:\w+ )?wet)\b", re.IGNORECASE),
    "dirty": re.compile(r"\b(?:falls?|fell|slips?|rolls?|mud\w*|dirt\w*|dust\w*|crawl\w*|smear\w*|spill\w*)\b",
                        re.IGNORECASE),
    "wardrobe": re.compile(r"\b(?:chang\w*|puts? on|takes? off|remov\w*|rips?|ripped|tears?|tore|dons?|strips?|dress\w*|"
                           r"undress\w*)\b", re.IGNORECASE),
}
_HOLD_FAMILY_RE = re.compile(r"\b(?:held|hold\w*|grip\w*|carr\w*|clutch\w*|grasp\w*|hands?)\b", re.IGNORECASE)
# not a state change: "opens his eyes", "opens her mouth"
_BODY_OPEN_RE = re.compile(r"\bopen(?:s|ed|ing)?\s+(?:his|her|their|my|your|its)\s+(?:eyes?|mouth|hands?|fists?|arms?)\b",
                           re.IGNORECASE)


_SERIES_ID_RE = re.compile(r"^b[a-z][_\-]?\d+", re.IGNORECASE)  # an inserted beat ("BA05")
_STOP_WORDS = frozenset("the and his her its their with from into over onto for off out but not are was has had one two "
                        "still".split())
_COPULAS = frozenset("is are was were stays stay remains remain stands stand sits sit lies lie half wide".split())
_TITLES = frozenset("mrs miss sir the old young".split())


def character_state_enabled(bible: Mapping[str, Any]) -> bool:
    """``character_state_v1`` works on top of ``causal_state_v1``: both must be JSON true."""
    return causal_enabled(bible) and _flag(bible, CHARACTER_FLAG)


def is_cleared(value: Any) -> bool:
    return value == CLEARED


def _char_ledger(bible: Mapping[str, Any]) -> List[Tuple[str, Mapping[str, Any], str, Dict[str, str]]]:
    """``[(character id, character, attribute, {window: text})]`` in bible order; unknown attributes are ignored."""
    out: List[Tuple[str, Mapping[str, Any], str, Dict[str, str]]] = []
    prop_ids = {str(p.get("id")) for p in bible.get("props_ledger") or [] if isinstance(p, Mapping)}
    for c in bible.get("characters") or []:
        raw = c.get("character_state") if isinstance(c, Mapping) else None
        if not isinstance(raw, Mapping) or not c.get("id"):
            continue
        per_attr: Dict[str, Dict[str, str]] = {}
        for win, attrs in raw.items():
            if not isinstance(attrs, Mapping):
                continue
            for attr, val in attrs.items():
                attr, text = str(attr).strip().lower(), _norm(val)
                if attr in CHAR_ATTRS and text:
                    per_attr.setdefault(attr, {})[str(win)] = CLEARED if _CLEAR_RE.match(text) else text
        out.extend((str(c["id"]), c, attr, per_attr[attr]) for attr in CHAR_ATTRS
                   if attr in per_attr and f"{c['id']}.{attr}" not in prop_ids)
    return out


def _char_attr_changes(action: str, attr: str) -> bool:
    """True when the beat's action text causes this attribute to change (so the ledger entry is its result)."""
    if attr == "injury" and dependent_actions(action):
        return True
    return bool(_ATTR_CAUSE_RX[attr].search(action or ""))


def _char_ledger_step(ledger: Sequence[Tuple[str, Mapping[str, Any], str, Dict[str, str]]], beat: Mapping[str, Any],
                      chapter: str, key: str, match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]],
                      s_in: Dict[str, str], ledger_out: Dict[str, str], warnings: List[Dict[str, Any]],
                      reset_done: set) -> None:
    """One beat of the character ledger, same rules as the prop ledger in ``resolve``: a beat-window entry is the END
    state (``ledger_out``); with no known state yet it also starts the beat unless the beat's own action causes that
    kind of change (``STATE_FIRST_AT_CHANGE``); a chapter-window entry resets at the chapter's first beat without one."""
    action = str(beat.get("action_summary") or "")
    present = {str(x) for x in (beat.get("characters_present") or [])}
    for cid, char, attr, windows in ledger:
        eid = f"{cid}.{attr}"
        beat_val, ch_val = window_values(windows, chapter, key, match_window)
        if beat_val:
            ledger_out[eid] = beat_val
            if eid not in s_in:
                if (cid in present or mentions(action, char)) and _char_attr_changes(action, attr):
                    warnings.append({"code": STATE_FIRST_AT_CHANGE, "entity": eid, "character": True, "message": (
                        f"first ledger state '{beat_val}' is the result of this beat's action; the start is "
                        "unknown, author beat state_in or an earlier ledger entry")})
                else:
                    s_in[eid] = beat_val
        elif ch_val and (eid, chapter) not in reset_done:
            reset_done.add((eid, chapter))
            if eid in s_in and s_in[eid] != ch_val:
                warnings.append({"code": STATE_CHAPTER_RESET, "entity": eid, "carried": s_in[eid], "reset": ch_val})
            s_in[eid] = ch_val


def character_state_ids(state: Mapping[str, Any], chars_present: Sequence[str]) -> List[str]:
    """The ``<character id>.<attribute>`` keys of ``state_in`` / ``state_out`` that belong to characters in the shot."""
    present = {str(c) for c in chars_present or []}
    keys = list(dict.fromkeys(list(state.get("state_in") or {}) + list(state.get("state_out") or {})))
    return [k for k in keys if k.rpartition(".")[0] in present and k.rpartition(".")[2] in CHAR_ATTRS]


def character_attr_values(values: Mapping[str, Any], cid: str) -> Dict[str, Optional[str]]:
    """``{attribute: text or None}`` of one character from a ``state_in`` / ``state_out`` dict (None = cleared)."""
    out: Dict[str, Optional[str]] = {}
    for k, v in (values or {}).items():
        base, _, attr = str(k).rpartition(".")
        if base == cid and attr in CHAR_ATTRS:
            out[attr] = None if is_cleared(v) else str(v)
    return out


def _char_name(cid: str, bible: Mapping[str, Any]) -> str:
    return str(entity(cid, bible).get("name") or cid).strip()


def _name_tokens(bible: Mapping[str, Any]) -> set:
    toks: set = set()
    for coll in ("characters", "props_ledger"):
        for e in bible.get(coll) or []:
            if isinstance(e, Mapping):
                toks.update(t[:4] for t in re.findall(r"[a-z]+", str(e.get("name") or "").lower()) if len(t) >= 3)
    return toks


def _content_words(text: str, skip: set) -> set:
    words = (w for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 3 and w not in _STOP_WORDS)
    return {w[:4] for w in words} - skip


def _clause_named(clause: str, opening: str, skip: set) -> bool:
    """The opening state speaks about this clause: both hold something, or they share a content word."""
    if _HOLD_FAMILY_RE.search(clause) and _HOLD_FAMILY_RE.search(opening):
        return True
    return bool(_content_words(clause, skip) & _content_words(opening, skip))


def _attribute_part(eid: str, val: str, bible: Mapping[str, Any], opening_state: str) -> str:
    """One entry of the keyframe's starting-state sentence, per attribute: a character attribute is dropped when the
    opening state names that attribute; a prop's state loses only the clauses the opening state names."""
    key = character_key(eid, bible)
    if key:
        cid, attr = key
        if is_cleared(val) or opening_names_attr(opening_state, cid, attr, bible):
            return ""
        return f"{_char_name(cid, bible)} ({_attr_label(attr)}): {val}"
    ent = entity(eid, bible)
    label = entity_label(eid, bible)
    if not opening_state or not mentions(opening_state, ent):
        return f"{label}: {val}"
    skip = _name_tokens(bible)
    kept = [c for c in (x.strip() for x in re.split(r";|,|\band\b", val)) if c and not _clause_named(c, opening_state, skip)]
    return f"{label}: {'; '.join(kept)}" if kept else ""


def _char_video_note(eid: str, state: Mapping[str, Any], bible: Mapping[str, Any], opening_state: str = "") -> str:
    """The video-prompt line for one character attribute (``video_state_note`` for a ``<character id>.<attribute>``)."""
    cid, attr = eid.rsplit(".", 1)
    label = f"{_char_name(cid, bible)}, {_attr_label(attr)}"
    raw_in = (state.get("state_in") or {}).get(eid)
    s_out = (state.get("state_out") or {}).get(eid)
    s_in = None if is_cleared(raw_in) else raw_in
    named = opening_names_attr(opening_state, cid, attr, bible)
    start = "as in the opening frame" if named else (s_in or "")
    if s_out and s_out != raw_in:
        end = "it is gone" if is_cleared(s_out) else s_out
        if s_in or named:
            return (f"Character continuity ({label}): at the start of the shot {start}; "
                    f"the on-screen action changes it to: {end}.")
        return f"Character continuity ({label}): by the end of the shot: {end}."
    if s_in:
        return f"Character continuity ({label}): {start}."
    return ""


def _ordered_events(text: str) -> List[str]:
    """H11: contact verbs and ordered state changes ("opens", "drops", "spills", ...) of an action text, each occurrence
    once. ``multi_action_warning`` warns on two or more."""
    events = list(dependent_actions(text))
    clean = _BODY_OPEN_RE.sub(" ", text or "")
    for m in _CHANGE_RE.finditer(clean):
        word = m.group(0).lower()
        if word in ("open", "empty"):  # the bare form reads as an adjective ("the open gate", "an empty bucket")
            continue
        prev = re.search(r"([a-z']+)[\s-]+$", clean[:m.start()].lower())
        before = prev.group(1) if prev else ""
        if before in _DETERMINERS or (before in _COPULAS and not word.endswith("ing")):
            continue  # "the closed door", "the gate stays closed", "half-filled"
        events.append(word)
    return events


def character_key(eid: str, bible: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """``(character id, attribute)`` when ``eid`` is a character-ledger key and the flag is on, else None (a prop whose
    id carries a dot stays a prop)."""
    if not character_state_enabled(bible):
        return None
    cid, _, attr = str(eid).rpartition(".")
    if attr not in CHAR_ATTRS:
        return None
    if any(isinstance(p, Mapping) and str(p.get("id")) == str(eid) for p in bible.get("props_ledger") or []):
        return None
    known = any(isinstance(c, Mapping) and str(c.get("id")) == cid for c in bible.get("characters") or [])
    return (cid, attr) if known else None


def _attr_label(attr: str) -> str:
    """The outfit belongs to ``wardrobe_by_chapter``; the ledger's ``wardrobe`` is its condition (torn, unbuttoned)."""
    return "wardrobe condition" if attr == "wardrobe" else attr


def _char_name_rx(char: Mapping[str, Any]) -> Optional["re.Pattern[str]"]:
    name = str(char.get("name") or "").strip()
    parts = [name] + [w for w in re.findall(r"[A-Za-z']+", name) if len(w) >= 3 and w.lower() not in _TITLES]
    parts = [re.escape(p) for p in dict.fromkeys(parts) if p]
    return re.compile(rf"\b(?:{'|'.join(parts)})\b", re.IGNORECASE) if parts else None


def opening_names_attr(opening: str, cid: str, attr: str, bible: Mapping[str, Any]) -> bool:
    """True when the opening state speaks about this attribute of THIS character."""
    return bool(opening_attr_sentence(opening, cid, attr, bible))


def opening_attr_sentence(opening: str, cid: str, attr: str, bible: Mapping[str, Any]) -> str:
    """The opening-state sentence about this attribute of this character, else "". An attribute word belongs to the
    name right after it ("a wet Bryce"), else the nearest name before it, else the first one after it; a sentence that
    names nobody counts for everyone."""
    if not opening or attr not in _ATTR_RX:
        return ""
    patterns = [(str(c.get("id")), _char_name_rx(c)) for c in bible.get("characters") or [] if isinstance(c, Mapping)]
    for sentence in re.split(r"[.;!?]+", opening):
        for m in _ATTR_RX[attr].finditer(sentence):
            named = [(n.start(), who) for who, rx in patterns if rx for n in rx.finditer(sentence)]
            if not named:
                return sentence.strip()
            attached = [x for x in named if x[0] >= m.end() and not sentence[m.end():x[0]].strip()]
            before = [x for x in named if x[0] < m.start()]
            if (attached[0] if attached else max(before) if before else min(named))[1] == cid:
                return sentence.strip()
    return ""


def state_changes(state: Mapping[str, Any]) -> bool:
    """True when the beat changes a state: a known ``state_in`` differs from ``state_out``, or a character attribute
    first appears as the result of this beat's action (the still must not show the action then)."""
    return bool(state.get("changed")) or any(
        (w.get("character") or w.get("holder")) and w.get("code") == STATE_FIRST_AT_CHANGE
        for w in state.get("warnings") or [])


# ------------------------------------------------------------------------------------- prop holder (WP-S, flagged)
# ``props_ledger[].holder_tracking`` = ``{window: character id | "none"}``, windows like ``state_tracking``. The holder is
# carried as the state key ``<prop id>.holder`` and changes only through an authored entry.
HOLDER_FLAG = "prop_holder_v1"
NOBODY = "none"
_HOLDER_SUFFIX = ".holder"
_TAKE_GIVE_RE = re.compile(
    r"\b(?:takes?|took|taking|grabs?|grabbed|grabbing|snatch\w*|picks?\b[^.;]{0,30}?\bup|picked\b[^.;]{0,30}?\bup|"
    r"picking up|lifts?|lifted|catch(?:es|ing)?|caught|receiv\w*|accept\w*|seiz\w*|retriev\w*|pockets|pocketed|"
    r"pulls? out|pulled out|draws? out|drew out|fetch\w*|collects?|collected|gathers? up|brings?|brought|steals?|stole|"
    r"gives?|gave|giving|handed|handing|hands? (?:over|him|her|them|it|the|a|an|[A-Z]\w+)|passes|passed|passing|"
    r"toss\w*|throws?|threw|offers?|offered|slides?|slid|delivers?|delivered|returns?|returned|presses\b[^.;]{0,30}?"
    r"\binto)\b", re.IGNORECASE)
_RELEASE_RE = re.compile(
    r"\b(?:drops?|dropped|dropping|puts?\b[^.;]{0,30}?\bdown|sets?\b[^.;]{0,30}?\b(?:down|aside|on)|places?|placed|"
    r"lays?|laid|leaves?|left (?:it|the|a|his|her)|releases?|released|lets? go|throws?|threw|thrown|toss\w*|hurls?|"
    r"hurled|discards?|discarded|loses|lost|abandons?|abandoned|returns?|returned)\b", re.IGNORECASE)
_LET_GO_RE = re.compile(r"\b(?:thrown|hurled|discarded|dropped)\b", re.IGNORECASE)
_NOT_TRANSFER_RE = re.compile(
    r"\b(?:takes?|took|taking|gives?|gave|throws?|threw)\s+(?:a|an|another|one)\s+(?:\w+\s+)?(?:step|breath|seat|look|"
    r"glance|nod|smile|pause|moment)s?\b", re.IGNORECASE)


def prop_holder_enabled(bible: Mapping[str, Any]) -> bool:
    """``prop_holder_v1`` works on top of ``causal_state_v1``: both must be JSON true."""
    return causal_enabled(bible) and _flag(bible, HOLDER_FLAG)


def window_values(windows: Mapping[str, str], chapter: str, key: str,
                  match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]]
                  ) -> Tuple[Optional[str], Optional[str]]:
    """``(value of this beat's own window, value of its chapter window)``. An inserted series beat ("BA05") takes only
    the window written with its id: "B5" is another beat."""
    beat_val = ch_val = None
    for win, val in windows.items():
        bm, cm = match_window(str(win), chapter, key)
        if bm and _SERIES_ID_RE.match(key) and str(win).strip().upper() != key.strip().upper():
            bm = False
        if bm and beat_val is None:
            beat_val = val
        if cm and ch_val is None:
            ch_val = val
    return beat_val, ch_val


def holder_windows(prop: Mapping[str, Any]) -> Dict[str, str]:
    """``{window: holder}`` of one prop; the words for "no holder" are stored as ``NOBODY``."""
    raw = prop.get("holder_tracking")
    if not isinstance(raw, Mapping):
        return {}
    out: Dict[str, str] = {}
    for win, val in raw.items():
        text = holder_value(val) if isinstance(val, str) else ""
        if text:
            out[str(win)] = text
    return out


def holder_value(val: Any) -> str:
    """A holder as stored: the character id, or ``NOBODY`` for the words that mean "no holder"."""
    text = _norm(val) if val else ""
    return NOBODY if text.lower() in (NOBODY, "nobody", "no one") else text


def _holder_ledger(bible: Mapping[str, Any]) -> List[Tuple[str, Mapping[str, Any], Dict[str, str]]]:
    return [(str(p["id"]), p, holder_windows(p)) for p in bible.get("props_ledger") or []
            if isinstance(p, Mapping) and p.get("id")]  # no windows: only a beat-authored holder is carried


def holder_state_key(pid: str) -> str:
    return f"{pid}{_HOLDER_SUFFIX}"


def holder_key(eid: str, bible: Mapping[str, Any]) -> Optional[str]:
    """The prop id when ``eid`` is that prop's holder key and the flag is on, else None."""
    if not prop_holder_enabled(bible) or not str(eid).endswith(_HOLDER_SUFFIX):
        return None
    pid = str(eid)[:-len(_HOLDER_SUFFIX)]
    known = any(isinstance(p, Mapping) and str(p.get("id")) == pid for p in bible.get("props_ledger") or [])
    return pid if known else None


def shows_handover(beat: Mapping[str, Any], prop: Mapping[str, Any], holder: str) -> bool:
    """True when one sentence of the beat's action names the prop with a verb that moves it to ``holder`` (a character
    who is in the beat), or that lets go of it (``holder`` = ``NOBODY``)."""
    if holder != NOBODY and holder not in {str(c) for c in beat.get("characters_present") or []}:
        return False
    verbs = _RELEASE_RE if holder == NOBODY else _TAKE_GIVE_RE
    text = _NOT_TRANSFER_RE.sub(" ", str(beat.get("action_summary") or ""))
    return any(mentions(s, prop) and verbs.search(s) for s in re.split(r"[.;!?]+", text))


def _holder_ledger_step(ledger: Sequence[Tuple[str, Mapping[str, Any], Dict[str, str]]], beat: Mapping[str, Any],
                        chapter: str, key: str,
                        match_window: Callable[[str, Optional[str], Optional[str]], Tuple[bool, bool]],
                        s_in: Dict[str, str], ledger_out: Dict[str, str], warnings: List[Dict[str, Any]],
                        reset_done: set) -> None:
    """One beat of the holder ledger, same rules as the prop ledger in ``resolve``."""
    action = str(beat.get("action_summary") or "")
    for pid, prop, windows in ledger:
        eid = holder_state_key(pid)
        beat_val, ch_val = window_values(windows, chapter, key, match_window)
        if beat_val:
            ledger_out[eid] = beat_val
            if eid not in s_in:
                if shows_handover(beat, prop, beat_val):
                    warnings.append({"code": STATE_FIRST_AT_CHANGE, "entity": eid, "holder": True, "message": (
                        f"first holder '{beat_val}' is the result of this beat's action; the start is unknown, "
                        "author beat state_in or an earlier holder_tracking entry")})
                else:
                    s_in[eid] = beat_val
        elif ch_val and (eid, chapter) not in reset_done:
            reset_done.add((eid, chapter))
            if eid in s_in and s_in[eid] != ch_val:
                warnings.append({"code": STATE_CHAPTER_RESET, "entity": eid, "carried": s_in[eid], "reset": ch_val})
            s_in[eid] = ch_val
        end_state = _authored(beat, "state_out").get(pid) or ledger_out.get(pid)
        if not beat_val and eid in s_in and _let_go(end_state):
            ledger_out[eid] = NOBODY  # the beat's own prop state says it was thrown / dropped / left the scene


def _let_go(state: Any) -> bool:
    """True when a prop state says nobody holds it any more."""
    if not state:
        return False
    return kf_staging.is_gone(state) or any(
        _LET_GO_RE.search(c) and not _HOLD_FAMILY_RE.search(c) and not re.search(r"\b(?:not|never|almost|nearly)\b", c, re.IGNORECASE)
        for c in re.split(r"[.;]", str(state)))


def _holder_phrase(state: Mapping[str, Any], field: str, pid: str, bible: Mapping[str, Any]) -> str:
    """"held by <Name>" / "held by nobody"; "" when unknown, when the holder is not in the beat (naming them would draw
    them) or when the prop's own state says it left the scene."""
    values = state.get(field) or {}
    holder = holder_value(values.get(holder_state_key(pid)))
    if not holder or kf_staging.is_gone(values.get(pid)):
        return ""
    if holder == NOBODY:
        return "held by nobody"
    if holder not in (state.get("present") or []):
        return ""
    return f"held by {_char_name(holder, bible)}"


def _holder_keyframe(eid: str, state: Mapping[str, Any], bible: Mapping[str, Any], opening_state: str) -> List[str]:
    if not prop_holder_enabled(bible):
        return []
    prop = entity(eid, bible)
    phrase = _holder_phrase(state, "state_in", eid, bible)
    if not phrase or mentions(opening_state, prop):  # the directed first frame wins on a prop it names
        return []
    return [f"{str(prop.get('name') or eid).strip()} {phrase}"]


def _holder_video(eid: str, state: Mapping[str, Any], bible: Mapping[str, Any], opening_state: str) -> str:
    if not prop_holder_enabled(bible):
        return ""
    prop = entity(eid, bible)
    start = _holder_phrase(state, "state_in", eid, bible)
    end = _holder_phrase(state, "state_out", eid, bible)
    if start and mentions(opening_state, prop):
        start_text = "as in the opening frame"
    else:
        start_text = start
    name = str(prop.get("name") or eid).strip()
    if start and end and start != end:
        return f" Holder ({name}): at the start {start_text}; by the end {end}."
    if start:
        return f" Holder ({name}): {start_text}."
    if end:
        return f" Holder ({name}): by the end {end}."
    return ""
