"""T5 director pass (phase A): beats -> directed beats, between beats.json and compile.

Deterministic rules that think like a director on the Muse beat schema:

* scene geography: an establishing shot for each new location (per chapter) or time jump, one travel
  direction per pair of places, character screen sides kept inside a scene;
* event chains: cause -> action -> result, with skipped steps detected from the beat text;
* gap-fill shots (establish, time, movement, arrival, chain step, listener, onlooker, prop insert), silent,
  no new story event and no new line, capped at ``max_fill_ratio`` of the source beats;
* a shot-size budget per scene (CU share, CU runs, face share, dialogue master first);
* ``lead_face_required`` hints for the T2 framing gate (wides, backs and inserts carry identity by
  costume and continuity, not by the face).

The module is standalone: it reads beats + story bible dicts and returns new beats plus a report. It never
touches files except through ``main`` (which refuses to write over its input). An optional ``drafter``
callable (LLM, behind ``DirectorPassConfig.use_drafter``) may draft a missing chain step; every draft must
quote an exact excerpt of an existing beat, or it is rejected.

Vocabulary is shared with the existing grammar: shot sizes follow ``narrative.director``
(``ShotSize``) plus the coverage names of ``drama.coverage`` (MASTER/TWO_SHOT/OTS/SINGLE/
REACTION); inserted shots reuse the ``cutaway_type`` / ``shot_role`` values of ``core.staging``.
"""

from __future__ import annotations

import argparse
import contextvars
import copy
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from studio_face import scene_boundary as _sb

SCHEMA_VERSION = "director-pass-v1"

# --------------------------------------------------------------------------------------------- shot sizes

SIZE_CLASSES = ("ECU", "CU", "MCU", "MS", "OTS", "TWO", "MWS", "WS", "EWS", "INSERT", "UNKNOWN")
CLOSE = frozenset({"ECU", "CU"})
FACE = frozenset({"ECU", "CU", "MCU"})
OPEN = frozenset({"OTS", "TWO", "MWS", "WS", "EWS", "INSERT"})
WIDE = frozenset({"MWS", "WS", "EWS"})
ESTABLISHING = frozenset({"WS", "EWS"})   # a medium wide shows a person, not the geography

FRAMING_LENS = {
    "Wide Establishing Shot": 24, "Wide Shot": 28, "Wide Group Shot": 28, "Medium Wide Shot": 35,
    "Medium Two-Shot": 35, "Over-the-shoulder Medium Shot": 50, "Medium Shot": 50,
    "Medium Close-up": 85, "Insert Shot": 100,
}


def size_class(framing: Any) -> str:
    """Map a free-text Muse framing to one size class."""
    f = str(framing or "").lower()
    if not f.strip():
        return "UNKNOWN"
    if "insert" in f or "macro" in f:
        return "INSERT"
    if "over-the-shoulder" in f or "over the shoulder" in f or re.search(r"\bots\b", f):
        return "OTS"
    if "extreme close" in f or re.search(r"\becu\b", f):
        return "ECU"
    if "extreme wide" in f or "extreme long" in f:
        return "EWS"
    if "medium wide" in f or "medium long" in f or "full shot" in f:
        return "MWS"
    if "wide" in f or "establishing" in f or "long shot" in f:
        return "WS"
    if "two-shot" in f or "two shot" in f or "group" in f:
        return "TWO"
    if "medium close" in f or re.search(r"\bmcu\b", f):
        return "MCU"
    if "close" in f:
        return "CU"
    if "medium" in f or "cowboy" in f:
        return "MS"
    return "UNKNOWN"


# --------------------------------------------------------------------------------------------- lexicons

_DETERMINER_START = re.compile(r"\s+(?:the|a|an|her|his|their|its|my|this|that)\b", re.I)
_NEW_PLACE_LINE = re.compile(r"(?:In|At|Inside|Outside|Across)\b")
_VEHICLE = re.compile(r"\b(?:car|taxi|truck|van|bus)\b", re.I)
_TIME_CUE = _sb.TIME_CUE   # one pattern for every stage (moved unchanged to studio_face.scene_boundary)
_ARRIVE = re.compile(
    r"\b(?:arriv\w*|enter\w*|walk\w*|step\w* (?:in|onto|into|out|off|up)|appear\w*|approach\w*|come\w* (?:in|into)|"
    r"push\w* (?:in|out|through)|turn\w* the corner|run\w*|hurr\w*|rush\w*|stride\w*)\b",
    re.I,
)
_EXIT = re.compile(r"\b(?:walk\w* (?:out|away|back|off)|leav\w*|exit\w*|turn\w* and walk\w*|head\w* (?:out|back))\b", re.I)
_CROSS = re.compile(r"\b(?:cross\w*|circl\w*|walk\w* around|moves? to the other side|swap\w* places)\b", re.I)
_CROWD = re.compile(r"\b(?:passengers|crowd|onlookers|bystanders|people (?:watch|stare|turn)|the cabin|cabin goes|"
                    r"waiting passengers|the whole room|the room goes|spectators|audience)\b", re.I)

# Physical event chain verbs (present form -> past forms). Present tense = the step is shown.
_ACTION_VERBS: Dict[str, Tuple[str, ...]] = {
    "grab": ("grabbed",), "snatch": ("snatched",), "rip": ("ripped",), "yank": ("yanked",),
    "tear": ("tore", "torn"), "pull": ("pulled",), "shove": ("shoved",), "push": ("pushed",),
    "slap": ("slapped",), "hit": ("hit",), "strike": ("struck",), "punch": ("punched",),
    "throw": ("threw", "thrown"), "toss": ("tossed",), "drop": ("dropped",), "knock": ("knocked",),
    "kick": ("kicked",), "smash": ("smashed",), "break": ("broke", "broken"), "unclip": ("unclipped",),
    "hand": ("handed",), "give": ("gave", "given"), "take": ("took", "taken"), "remove": ("removed",),
    "snap": ("snapped",), "fling": ("flung",), "spill": ("spilled", "spilt"),
}
_CONTACT_VERBS = frozenset({"grab", "snatch", "rip", "yank", "tear", "shove", "push", "slap", "hit", "strike",
                            "punch", "kick"})
_RELEASE_VERBS = frozenset({"throw", "toss", "drop", "knock", "fling", "spill", "smash", "break"})
_SETUP = re.compile(r"\b(?:lung\w*|reach\w* (?:out|for|toward|towards)|reaching|step\w* (?:closer|toward|towards|in)|"
                    r"lean\w* in|advanc\w*|approach\w*|raises? (?:a|her|his|their|one) (?:hand|arm|fist)|"
                    r"closes? the distance|inches from|moves? toward)\b", re.I)
_RESULT = re.compile(r"\b(?:on the (?:floor|carpet|ground|counter|table|desk)|hits the|lands?|falls?|lies|lying|"
                     r"red line|mark on|bruise|broken|snapped|torn|spilled|scattered|now holds|empty)\b", re.I)
_RESULT_ONLY = re.compile(r"\b(?:has|have|had) (?:just |already )?(\w+)\b|\balready (\w+ed)\b", re.I)
# chain_fill_v1: the object of a release / reach, read from the beat text and matched against the props ledger.
# Precision first: only a plainly stated action gets a fill; anything hedged, aimed at someone, picked up again or
# (for a reach) not confirmed by the ledger stays a finding.
_HEDGED = re.compile(
    r"[\"“”]|n't\b|\b(?:not|never|no|without|if|unless|until|before|after|when|whether|though|or|instead|almost|nearly|"
    r"barely|about|going|ready|can|could|will|would|may|might|must|should|lets?|lest|has|have|had|said|told|tries|"
    r"tried|means?|meant|mimes?|mimed|miming|(?:threaten|pretend|want|imagin|dream|remember|pictur|say|ask|tell|stop|"
    r"refus|fear|expect|wish|plan|decid|fake|feint|motion|gestur|prepar|begin|start|seem|appear|try|photo|video|"
    r"flashback|recall|describ|story|fantas)\w*|in (?:his|her|their|my|\w+'s) (?:mind|head|memory)|"
    r"how|each|every|whenever|always|usually|often|sometimes|who|which|that)\b", re.I)
# what may follow a released object in its sentence: only a direction that leaves it lying about (not "to Ivan",
# "into her bag", "on the hook", and no further clause that could qualify the action)
_OPEN_TAIL = re.compile(r"(?:\s+(?:down|away|aside|hard|on purpose|(?:toward|towards|at|across|off|from) the \w+|"
                        r"to the (?:floor|ground)))*\s*", re.I)
# words that show (or may show) what became of a released object
_AFTERMATH = re.compile(
    r"\b(?:it|them|catch\w*|caught|pick\w*|retriev\w*|recover\w*|grab\w*|snatch\w*|(?:takes?|taking|took)\s+(?:the|his|her|their)|taken|pocket\w*|"
    r"hands (?:it|the)|hold\w*|held|sav(?:e|es|ed|ing)|scoop\w*|gather\w*|finds?|found|bounc\w*|"
    r"miss(?:es|ed|ing)?|instead|intercept\w*|seiz\w*|snag\w*|trap\w*|pluck(?:s|ed|ing)?|mid[- ]?air)\b", re.I)
# the take of a reached prop shown or handed over on screen
_OTHER_TAKE = re.compile(r"\b(?:pick\w*|takes?|taking|took|lifts? (?:it|the)|catch\w*|caught|hands|handed|gives?|gave|"
                         r"passes|passed|offers?|slides|pushes)\b", re.I)
_PARTICLE = r"(?:(?:down|over|away|aside|off|out|up)\s+)?"
_OBJECT_DET = r"(?:the|a|an|her|his|their|its|my|this|that|\w+'s)"
_OBJECT_END = (r"(?=\s*(?:[.,;:!?]|$)|\s+(?:and|but|on|from|in|into|inside|off|onto|to|toward|towards|across|down|away|"
               r"aside|over|with|as|while|then|that|without|before|after|at|beside|near)\b)")
_HANDLING = re.compile(r"\b(?:%s|lift|hold|pick|grip|catch|seize)(?:s|es|ing)?\b(?=\s+%s%s\s)"
                       % ("|".join(_ACTION_VERBS), _PARTICLE, _OBJECT_DET), re.I)
# between the handled object and "it" only "off Ivan's shoulder", "with one hand", "and" may stand (no other object)
_CARRIED_OVER = re.compile(r"(?:\s+(?:off|from|out of|with|in|on|of|up)\s+(?:the|a|an|her|his|their|its|one|both|\w+'s)"
                           r"(?:\s+(?!and\b|then\b)\w+){1,2}?)*\s*,?(?:\s*\b(?:and|then)\b)*\s*", re.I)
_REACH_FOR = re.compile(r"\breaches\b(?:\s+out)?\s+(?:for|toward|towards)\b", re.I)
_PLACE_STATE = re.compile(r"(?:in|on|under|beside|near|at|by|behind|against|across|into)\b", re.I)
_IN_MOTION = re.compile(r"\b(?:\w*air\w*|mid[- ]?\w+|flight|fly\w*|flies|fall\w*|tumbl\w*|sail\w*|spin\w*|roll\w*|"
                        r"slid\w*|mov\w*|motion|transit|way|toward\w*|heading)\b", re.I)
_IN_SOMEONES_HAND = re.compile(r"\b(?:held|holds?|holding|gripped|worn|wears|carried)\b|'s\b", re.I)
_BUSINESS = re.compile(
    r"\b(?:walk\w*|turn\w*|lean\w*|hold\w*|holding|step\w*|look\w*|glanc\w*|lift\w*|lower\w*|set\w*|pick\w*|"
    r"point\w*|fold\w*|sit\w*|sits|stand\w*|work\w*|typ\w*|pour\w*|adjust\w*|straighten\w*|jab\w*|scan\w*|"
    r"raise\w*|nod\w*|shak\w*|smil\w*|laugh\w*|glar\w*|stare\w*|tilt\w*|shift\w*|pac\w*|read\w*|writ\w*|"
    r"drive\w*|wip\w*|tap\w*|grip\w*|press\w*|pull\w*|push\w*|gestur\w*|extend\w*|cross\w*|breath\w*|"
    r"handset|phone|headset|radio|eyes|jaw|hand|palm|finger|shoulder)\b",
    re.I,
)
_PEAK = re.compile(
    r"\b(?:tears?|wet|snaps?|freez\w*|frozen|mouth opens|no sound|breath\w*|exhal\w*|swallow\w*|blink\w*|"
    r"trembl\w*|crack\w*|whisper\w*|silence|silent|jaw tightens|colou?r drains|burns|realis\w*|realiz\w*|"
    r"decides|stares?|vein|flushed|still|sinks?|drains?)\b",
    re.I,
)
_TITLES = {"captain", "officer", "judge", "miss", "mr", "mrs", "ms", "dr", "the", "first", "lead", "agent"}
# A name made of these words is a role, not a person ("Gate Agent", "OCC Dispatcher", "Brianna's Mother").
_ROLE_NOUNS = {"agent", "dispatcher", "passenger", "mother", "father", "teen", "hopeful", "guard", "nurse",
               "driver", "clerk", "waiter", "reporter", "attendant", "man", "woman", "boy", "girl", "stranger"}


def _is_role_name(name: str) -> bool:
    return any(w.lower().strip(".'") in _ROLE_NOUNS for w in name.split())


# --------------------------------------------------------------------------------------------- config / model

LEGACY_FILL_TRIM_S: Dict[str, float] = {
    "establish": 4.0, "time": 4.0, "movement": 4.5, "arrival": 4.0, "chain_step": 3.0,
    "listener": 3.0, "onlooker": 3.0, "prop_insert": 2.5,
}
REQUEST_10S_FILL_TRIM_S: Dict[str, float] = {
    "establish": 6.0, "time": 5.0, "movement": 7.0, "arrival": 6.0, "chain_step": 4.0,
    "listener": 3.5, "onlooker": 3.5, "prop_insert": 3.0,
}
# fill classes that the compiler treats as a short use of the 10 s clip (reaction / insert cutaways, close framing)
SHORT_USE_FILLS = frozenset({"listener", "onlooker", "prop_insert"})


@dataclass
class DirectorPassConfig:
    max_fill_ratio: float = 0.25          # hard cap of added shots vs source beats
    target_fill_ratio: float = 0.15       # informational lower target (never padded to reach it)
    cu_share_max: float = 0.25            # CU+ECU per scene
    face_share_max: float = 0.50          # MCU+CU+ECU per scene (matches compiler MCU_CU_OVERLOAD)
    cu_run_max: int = 2                   # consecutive CU/ECU
    tight_run_max: int = 3                # consecutive MCU/CU/ECU (matches compiler audit_coverage)
    establish_window: int = 2             # an open wide in the first N beats of a run establishes it
    monologue_run: int = 3                # same speaker lines in a row before a listener shot is due
    min_scene_beats_for_budget: int = 4
    adjust_framing: bool = True
    fill_gaps: bool = True
    mark_lead_face: bool = True
    use_drafter: bool = False             # LLM step for chain gaps a rule cannot fill
    frozen_beat_ids: frozenset = frozenset()   # beats with approved stills: never re-framed
    fill_trim_s: Dict[str, float] = field(default_factory=lambda: dict(LEGACY_FILL_TRIM_S))
    # opt-in project (`world_rules.muse_request_10s`): a fill requests the 10 s clip like every shot and keeps its
    # configured trim (no 4.5 clamp); the legacy 5 s fill is unchanged for every other project
    request_10s: bool = False
    take_beat_ids: frozenset = frozenset()   # line_split_v1: beats with a recorded take (never newly split)

    @classmethod
    def for_request_10s(cls, **overrides: Any) -> "DirectorPassConfig":
        """Config of a 10 s-request project: longer fill trims, 10 s fill requests."""
        kw: Dict[str, Any] = {"request_10s": True, "fill_trim_s": dict(REQUEST_10S_FILL_TRIM_S)}
        kw.update(overrides)
        return cls(**kw)


# "bridge" is planned only with world_rules.blocking_v1 on (two-shot bridge between crossing singles)
# "travel" (the leave / road shots of a mapped trip) only exists with location_graph_v1 on
FILL_PRIORITY = ("time", "establish", "chain_step", "movement", "travel", "arrival", "bridge", "listener", "onlooker",
                 "prop_insert")


def _fill_rank() -> Dict[str, float]:
    """Rank of each fill class. ``group`` (gap_g2_v1 only) sits between arrival and bridge; the OFF tuple is unchanged
    and no OFF path creates a ``group`` fill."""
    rank: Dict[str, float] = {c: i for i, c in enumerate(FILL_PRIORITY)}
    rank["group"] = rank["arrival"] + 0.5
    return rank


@dataclass
class _Fill:
    cls: str
    before_index: int            # insert before this source index (len(beats) = append)
    anchor_beat_id: str
    reason: str
    beat: Dict[str, Any]
    source_excerpt: str = ""
    source_beat_id: str = ""
    turn: bool = False           # scene_turn_v1: the reaction to the scene's turn line (planned last, placed first in its slot)
    trailing: bool = False       # chain_fill_v1: completes the beat before it (placed ahead of everything in its slot)


# --------------------------------------------------------------------------------------------- helpers

def _t(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _text(b: Dict[str, Any]) -> str:
    return " ".join(x for x in (_t(b.get("action_summary")), _t(b.get("camera_angle"))) if x)


def _is_dialogue(b: Dict[str, Any]) -> bool:
    return bool(_t(b.get("dialogue")))


def _is_silent(b: Dict[str, Any]) -> bool:
    return not _t(b.get("dialogue")) and not _t(b.get("narration"))


def _scene_key(b: Dict[str, Any]) -> str:
    return _t(b.get("scene_id")) or _t(b.get("location")) or "SCENE"


def _contract(b: Dict[str, Any]) -> Dict[str, Any]:
    """The interaction contract as a dict. P0-style beats carry a dict; preproduction writes a STRING (and the
    addressee / listener_anchor / listener_side at beat level): the string form yields no keys here."""
    return b.get("contract") if isinstance(b.get("contract"), dict) else {}


_CONTRACT_KV = re.compile(r"(?:^|;)\s*(addressee|listener)\s*=\s*([^;]*)", re.I)
_CONTRACT_ARROW = re.compile(r"^\s*([^;=]*?)\s*->\s*([^;]*)")
_SCREEN_SIDE = re.compile(r"\bscreen[- ](left|right)\b", re.I)


def _string_contract(b: Dict[str, Any]) -> Dict[str, str]:
    """addressee / listener text of a STRING contract. Two authored forms:
    AP1  "addressee=Andre off screen-right; listener=OFFSCREEN_ANCHORED (Andre at fence on screen-right); gaze=..."
    P0   "Speaker -> Listener; <mode>; listener ANCHOR side; gaze ..."."""
    contract = b.get("contract")
    if not isinstance(contract, str) or not contract.strip():
        return {}
    out = {k.lower(): v.strip() for k, v in _CONTRACT_KV.findall(contract) if v.strip()}
    if "addressee" not in out:
        m = _CONTRACT_ARROW.match(contract)
        if m and m.group(2).strip():
            out["addressee"] = m.group(2).strip()
    return out


def _addressee(b: Dict[str, Any]) -> Optional[str]:
    """The authored addressee TEXT (an id, a name or a phrase); `_addressee_id` resolves it."""
    value = _contract(b).get("addressee")
    value = value if isinstance(value, str) and value else b.get("addressee")
    value = value if isinstance(value, str) and value else _string_contract(b).get("addressee")
    return value if isinstance(value, str) and value else None


def _addressee_id(b: Dict[str, Any], cast: "_Cast") -> Optional[str]:
    """The addressee as a character id of the bible, or None. Phrases such as "phone audience and Andre off
    screen-right" resolve to the first character named that is not the speaker; the addressee does NOT have to be in
    characters_present (an off-frame listener is still the listener)."""
    text = _addressee(b)
    if not text:
        return None
    if text in cast.by_id:
        return text
    speaker = cast.resolve(_t(b.get("speaker")))
    for _, cid in cast.mentioned(text):
        if cid != speaker:
            return cid
    return None


def _addressee_side(b: Dict[str, Any], marks: Optional[Dict[str, Dict[str, Any]]] = None,
                    cid: Optional[str] = None) -> Optional[str]:
    """Screen side of an off-frame addressee: authored listener_side, then a dict contract's listener_anchor.side,
    then the string contract, then the blocking mark."""
    side = _SIDE_WORD.search(str(b.get("listener_side") or ""))
    if side:
        return side.group(1).lower()
    anchor = _contract(b).get("listener_anchor")
    side = _SIDE_WORD.search(str(anchor.get("side") or "")) if isinstance(anchor, dict) else None
    if side:
        return side.group(1).lower()
    sc = _string_contract(b)
    for key in ("addressee", "listener"):
        m = _SCREEN_SIDE.search(sc.get(key, ""))
        if m:
            return m.group(1).lower()
    mark = (marks or {}).get(cid or "") if cid else None
    if isinstance(mark, dict) and mark.get("side") in ("left", "right"):
        return mark["side"]
    return None


def _listener_anchor(b: Dict[str, Any], cast: Optional["_Cast"] = None) -> Dict[str, Any]:
    """{mode, character, side} from a dict contract or from the beat-level string fields."""
    anchor = _contract(b).get("listener_anchor")
    if isinstance(anchor, dict):
        return anchor
    mode = anchor if isinstance(anchor, str) and anchor else b.get("listener_anchor")
    if not (isinstance(mode, str) and mode):
        lst = _string_contract(b).get("listener", "")
        m = re.match(r"\s*([A-Z][A-Z_]+)\b", lst)
        mode = m.group(1) if m else None
    out: Dict[str, Any] = {}
    if isinstance(mode, str) and mode:
        out["mode"] = mode
    addressee = _addressee_id(b, cast) if cast is not None else _addressee(b)
    side = _addressee_side(b)
    if side:
        out["side"] = side
    if out.get("side") and addressee:
        out["character"] = addressee
    return out


_SIDE_WORD = re.compile(r"\b(left|right)\b", re.I)


def _contract_mode(b: Dict[str, Any]) -> str:
    """How the line reaches the listener (phone / video / voice / off-screen), from either contract form."""
    contract = b.get("contract")
    if isinstance(contract, dict):
        return str(contract.get("mode") or "").lower()
    parts = [str(b.get("addressee") or "")]
    if isinstance(contract, str):   # "Speaker -> Listener; <mode>; listener ANCHOR side; gaze ...; props ..."
        parts += [p for p in contract.split(";")[1:]
                  if not re.match(r"\s*(?:listener|gaze|props)\b", p, re.I)]
    return " ".join(parts).lower()


def _is_remote(b: Dict[str, Any]) -> bool:
    """The line reaches the listener from elsewhere (same test as the arrival fill): nobody to share a frame with."""
    return bool(re.search(r"phone|remote|voice|video|\bPA\b|called|off-screen", _contract_mode(b), re.I))


class _Cast:
    """Name / id lookup for characters of the bible."""

    def __init__(self, bible: Dict[str, Any]):
        self.by_id: Dict[str, Dict[str, Any]] = {}
        self.tokens: List[Tuple[str, str]] = []   # (lowercase phrase, id), longest first
        self.persona = ((bible.get("world_rules") or {}).get("persona_v1")) is True   # persona_v1: default OFF
        self.addressee = ((bible.get("world_rules") or {}).get("addressee_v1")) is True   # addressee_v1: default OFF
        for c in bible.get("characters") or []:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            cid = c["id"]
            self.by_id[cid] = c
            phrases = {cid.lower(), re.sub(r"^char_", "", cid.lower()).replace("_", " ")}
            if not _is_role_name(_t(c.get("name"))):   # role names match only as a whole phrase
                for tok in re.findall(r"[A-Za-z][A-Za-z'-]+", _t(c.get("name"))):
                    if tok.lower() not in _TITLES and len(tok) > 2:
                        phrases.add(tok.lower())
            name = _t(c.get("name")).lower()
            if name:
                phrases.add(name)
            for p in phrases:
                if p:
                    self.tokens.append((p, cid))
        self.tokens.sort(key=lambda x: -len(x[0]))

    def name(self, cid: str) -> str:
        c = self.by_id.get(cid) or {}
        full = _t(c.get("name"))
        if not full:
            return re.sub(r"^CHAR_", "", cid).replace("_", " ").title()
        if _is_role_name(full):
            head, *rest = full.split()
            tail = " ".join(w.lower() for w in rest)
            return f"{head} {tail}".strip() if head.endswith("'s") else f"the {full.lower()}"
        words = [w for w in full.split() if w.lower().strip(".") not in _TITLES]
        return words[0] if words else full

    def resolve(self, text: str) -> Optional[str]:
        low = _t(text).lower()
        if not low:
            return None
        for phrase, cid in self.tokens:
            if phrase == low or re.search(rf"\b{re.escape(phrase)}\b", low):
                return cid
        return None

    def last_mention(self, text: str) -> Optional[Tuple[int, str]]:
        """(end position, id) of the last character mention in text."""
        low = text.lower()
        best: Optional[Tuple[int, str]] = None
        for phrase, cid in self.tokens:
            for m in re.finditer(rf"\b{re.escape(phrase)}\b", low):
                if best is None or m.end() > best[0]:
                    best = (m.end(), cid)
        return best

    def mentioned(self, text: str) -> List[Tuple[int, str]]:
        """(position, id) of character mentions in text."""
        low = text.lower()
        found: Dict[str, int] = {}
        for phrase, cid in self.tokens:
            m = re.search(rf"\b{re.escape(phrase)}\b", low)
            if m and (cid not in found or m.start() < found[cid]):
                found[cid] = m.start()
        return sorted((pos, cid) for cid, pos in found.items())


def _time_cue(b: Dict[str, Any]) -> Optional["re.Match[str]"]:
    """A time jump that opens the beat ("Three hours later, ..."); a cue deep in the sentence is not one."""
    m = _TIME_CUE.search(_t(b.get("action_summary")))
    return m if m and m.start() <= 24 else None


def _fill_class(b: Dict[str, Any]) -> str:
    dp = b.get("director_pass") if isinstance(b.get("director_pass"), dict) else {}
    return str(dp.get("class") or "") if dp.get("inserted") else ""


def _opens_time(beats: List[Dict[str, Any]], i: int) -> bool:
    """Beat i starts a new time: our own time wide, or a time cue not already opened by that wide."""
    if _fill_class(beats[i]) == "time":
        return True
    return bool(_time_cue(beats[i])) and not (i and _fill_class(beats[i - 1]) == "time")


# scene_boundary_v1 (default OFF): set for the duration of ``validate`` / ``run_director_pass`` when the film's flag is on.
# Then every run / scene / establishing decision below reads the shared boundary (``studio_face.scene_boundary``).
_SB_ON: "contextvars.ContextVar[bool]" = contextvars.ContextVar("director_pass_scene_boundary_v1", default=False)


def _stamp_scenes(beats: List[Dict[str, Any]]) -> None:
    """scene_boundary_v1: write the shared scene id into every beat's ``scene_id`` (in place; callers pass their own
    copies). Idempotent: a beat that already carries the id keeps it, so ``_scene_key`` and the fills copied from an
    anchor (``_base_fill`` copies ``scene_id``) agree with the shared boundary."""
    for b, sid in zip(beats, _sb.scene_ids(beats)):
        b.setdefault("authored_scene_id", b.get("scene_id") or "")
        b["scene_id"] = sid


def _runs(beats: List[Dict[str, Any]]) -> List[Tuple[int, int]]:
    """Index ranges [start, end) of consecutive beats at one location, chapter and time."""
    if _SB_ON.get():
        return _sb.runs(beats)
    runs: List[Tuple[int, int]] = []
    start = 0
    for i in range(1, len(beats) + 1):
        if i == len(beats) or _opens_time(beats, i) or (
            _t(beats[i].get("location")), _t(beats[i].get("chapter_id"))
        ) != (_t(beats[start].get("location")), _t(beats[start].get("chapter_id"))):
            if beats:
                runs.append((start, i))
            start = i
    return runs


def _verb_present(verb: str) -> str:
    if verb.endswith(("sh", "ch", "ss", "x", "z", "o")):
        return verb + "es"
    return verb + "s"


def _shown_actions(text: str) -> List[str]:
    """Action verbs shown in the present tense (not as an already-finished result)."""
    low = text.lower()
    shown = []
    for verb in _ACTION_VERBS:
        for m in re.finditer(rf"\b{verb}(?:s|es|ing)?\b", low):
            before = low[max(0, m.start() - 16):m.start()]
            if re.search(r"\b(?:has|have|had)\s+(?:just\s+|already\s+)?$", before):
                continue
            if verb == "hand" and not re.search(r"\bhands?\s+(?:it|the|her|his|him|over|back)\b", low[m.start():m.start() + 20]):
                continue  # "hand" as a noun
            shown.append(verb)
            break
    return shown


def _finished_actions(text: str) -> List[Tuple[str, str, int, int]]:
    """(verb, past form, start, end) for 'has just tossed' style results whose action may never be shown."""
    out = []
    for m in _RESULT_ONLY.finditer(text):
        word = (m.group(1) or m.group(2) or "").lower()
        for verb, pasts in _ACTION_VERBS.items():
            if word in pasts:
                out.append((verb, word, m.start(), m.end()))
    return out


def chain_fill_enabled(bible: Dict[str, Any]) -> bool:
    return ((bible or {}).get("world_rules") or {}).get("chain_fill_v1") is True   # only JSON true


def setup_fill_enabled(bible: Dict[str, Any]) -> bool:
    """setup_fill_v1: a contact action on a person gets an approach shot first. Needs chain_fill_v1; only JSON true."""
    return chain_fill_enabled(bible) and ((bible or {}).get("world_rules") or {}).get("setup_fill_v1") is True


def gap_g2_enabled(bible: Optional[Dict[str, Any]]) -> bool:
    """gap_g2_v1 (WP G2): strand-scoped blocking, a group fill for 3+ people, the size-reversal finding and the
    dialogue lead_face rule. Only JSON true; off = none of its branches runs."""
    return ((bible or {}).get("world_rules") or {}).get("gap_g2_v1") is True


def gap_g7b_enabled(bible: Optional[Dict[str, Any]]) -> bool:
    """gap_g7b_v1 (WP G7b): the insert validator (an entrance in an insert whose opening already holds the actor, a
    silent listener insert with no spoken line). Only JSON true; off = none of its branches runs."""
    return ((bible or {}).get("world_rules") or {}).get("gap_g7b_v1") is True


def presence_widen_enabled(bible: Dict[str, Any]) -> bool:
    """presence_widen_v1: a Medium Close-up single that hides a present partner the neighbouring cuts show is widened to
    a two-shot. Needs blocking_v1 (the presence comes from its scene state); only JSON true."""
    rules = (bible or {}).get("world_rules") or {}
    return rules.get("blocking_v1") is True and rules.get("presence_widen_v1") is True


def line_split_enabled(bible: Dict[str, Any]) -> bool:
    """line_split_v1: a line too long for one clip is split and the rest plays over the listener. Only JSON true."""
    return ((bible or {}).get("world_rules") or {}).get("line_split_v1") is True


def _ledger(bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [p for p in bible.get("props_ledger") or [] if isinstance(p, dict) and p.get("id") and _t(p.get("name"))]


def _prop_words(p: Dict[str, Any]) -> List[str]:
    return [w for w in [_t(p.get("name")).lower()] + [str(k).strip().lower() for k in p.get("keywords") or []] if w]


def _the(name: str) -> str:
    return name if re.match(rf"{_OBJECT_DET}\s", name, re.I) else f"the {name}"


def _head_noun(name: str) -> str:
    """"mug" for "coffee mug", "bag" for "bag of money"."""
    return (re.split(r"\s+(?:of|with|for)\s+|\s*\(", name.lower())[0].split() or [""])[-1]


def _slug(ident: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"^(?:prop|char)_", "", str(ident).lower()))


def _object_prop(rest: str, props: List[Dict[str, Any]]) -> Optional[Tuple[Dict[str, Any], int]]:
    """(prop, end offset) when the object phrase that opens `rest` is a ledger prop. The phrase ends in the prop's head
    noun ("the coffee" is not the coffee mug), only the prop's own words stand before it, and nothing follows it
    inside the phrase ("the phone cord" is not the phone)."""
    hits: Dict[str, Tuple[Dict[str, Any], int]] = {}
    for p in props:
        words = _prop_words(p)
        own = "|".join(sorted({re.escape(t) for w in words for t in w.split()}, key=len, reverse=True))
        head = _head_noun(_t(p.get("name")))
        for w in words:
            if w.split()[-1] != head:
                continue
            m = re.match(rf"\s+{_PARTICLE}{_OBJECT_DET}\s+(?:(?:{own})\s+){{0,2}}?{re.escape(w)}{_OBJECT_END}", rest, re.I)
            if m and m.end() > hits.get(str(p["id"]), (p, 0))[1]:
                hits[str(p["id"])] = (p, m.end())
    longest = max((end for _, end in hits.values()), default=0)
    best = [h for h in hits.values() if h[1] == longest]
    return best[0] if len(best) == 1 else None   # "her mug" with two mugs in the ledger names neither


def _plainly_done(before: str, cast: "_Cast") -> bool:
    """`before` is the sentence up to a verb: nothing in it hedges the action, and a person (or "and", "then", a comma)
    stands right before the verb."""
    if _HEDGED.search(before):
        return False
    lead = re.sub(r"(?:\s+\w+ly)+$", "", before.rstrip())
    if re.search(r"(?:,|\b(?:and|then|he|she|they))$", lead, re.I):
        return True
    mention = cast.last_mention(lead)
    return bool(mention) and mention[0] == len(lead)


def _released_prop(text: str, verb: str, props: List[Dict[str, Any]],
                   cast: "_Cast") -> Optional[Tuple[Dict[str, Any], str]]:
    """(prop, exact excerpt) of a plainly stated release of a ledger prop: its direct object, or "it" / "them" standing
    for the object of the last handling verb earlier in the sentence. A release aimed at a person or into something
    does not count."""
    for m in re.finditer(rf"\b{_verb_present(verb)}\b", text, re.I):
        before = text[:m.start()]
        sentence_start = max(before.rfind(c) for c in ".;!?") + 1
        sentence = text[sentence_start:m.start()]
        if not _plainly_done(sentence, cast):
            continue
        rest = text[m.end():]
        if re.match(r"\s+(?:off|out|up)\b" if verb == "knock" else r"\s+(?:over|off|out|up)\b", rest, re.I):
            continue
        hit = _object_prop(rest, props)
        if hit:
            prop, start, stop = hit[0], m.start(), m.end() + hit[1]
        else:
            pronoun = re.match(rf"\s+{_PARTICLE}(?:it|them)\b", rest, re.I)
            handled = list(_HANDLING.finditer(sentence))
            if not (pronoun and handled):
                continue
            hit = _object_prop(sentence[handled[-1].end():], props)
            if not hit or not _CARRIED_OVER.fullmatch(sentence[handled[-1].end() + hit[1]:]):
                continue
            prop, start, stop = hit[0], sentence_start + handled[-1].start(), m.end() + pronoun.end()
        tail = re.split(r"[.;!?]", text[stop:])[0]
        if not _OPEN_TAIL.fullmatch(tail):
            continue
        if verb == "knock" and not re.search(r"\b(?:over|off|from|out of|down)\b", re.split(r"[.;!?]", rest)[0], re.I):
            continue   # "knocks the mug twice" moves nothing
        return prop, text[start:stop].strip()
    return None


def _reached_prop(beats, i: int, start: int, end: int, props: List[Dict[str, Any]],
                  cast: "_Cast") -> Optional[Tuple[str, Dict[str, Any], str]]:
    """(actor id, prop, exact excerpt) when beat i ends on "<Name> reaches for the <prop>", the props ledger puts the
    prop in that person's hand in one of the next two shots, and no shot shows how it got there."""
    text = _t(beats[i].get("action_summary"))
    for m in _REACH_FOR.finditer(text):
        hit = _object_prop(text[m.end():], props)
        if not hit or not re.fullmatch(r"\s*[.!]?\s*", text[m.end() + hit[1]:]):
            continue   # "... but misses": the beat says what happened to the reach
        before = re.split(r"[.;!?]", text[:m.start()])[-1]
        subject = re.sub(r"\s+(?:slowly|quickly|quietly|suddenly|then)$", "", before.strip(), flags=re.I).lower()
        actor = next((cid for phrase, cid in cast.tokens if phrase == subject), None)
        if not actor:
            continue
        names = "|".join(sorted((re.escape(p) for p, c in cast.tokens if c == actor), key=len, reverse=True))
        held = re.compile(rf"\bin\s+(?:{names})'s\s+(?:\w+\s+)?(?:hands?|grip|fist|fingers|palms?)\b|"
                          rf"\b(?:held|gripped|carried)\s+(?:by|in)\s+(?:{names})\b(?!')", re.I)
        tracking = hit[0].get("state_tracking") or {}
        state_of = lambda j: _t(tracking.get(beats[j].get("beat_id")))
        if any(held.search(state_of(j)) for j in range(max(start, i - 1), i + 1)):
            continue   # already in hand: nothing is missing
        for j in range(i + 1, min(end, i + 3)):
            if _OTHER_TAKE.search(_t(beats[j].get("action_summary"))):
                break
            state = state_of(j)
            if state:
                if held.search(state) and not re.search(r"\b(?:not|no longer|never)\b", state, re.I):
                    return actor, hit[0], text[m.start():m.end() + hit[1]].strip()
                break
    return None


def _peak_score(b: Dict[str, Any], is_last: bool) -> int:
    text = f"{_t(b.get('action_summary'))} {_t(b.get('subtext'))}"
    score = 2 * len(_PEAK.findall(text))
    if _is_silent(b):
        score += 1
    if is_last:
        score += 1
    line = _t(b.get("dialogue"))
    if line and (len(line.split()) <= 5 or "!" in line):
        score += 1
    return score


def addressee_of(b: Dict[str, Any], bible: Dict[str, Any], speaker: Optional[str],
                 scene_cast: Iterable[str] = ()) -> Tuple[Optional[str], Optional[str]]:
    """(addressee, authored screen side) of a dialogue beat under `addressee_v1`: a character id, a token ("SELF",
    "CROWD", "PHONE:<who>") or None. An authored addressee is never replaced by the default ("-> no one" stays None)."""
    from . import addressee as _addr
    text = _addressee(b)
    if text is None:
        target = _addr.resolve(speaker, b.get("characters_present") or [], list(scene_cast))[0]
    elif _addr.is_token(text) and not text.startswith("OFFSCREEN:"):
        target = text
    else:
        target = _addressee_id(b, _Cast(bible)) or (text if _addr.is_token(text) else None)
    return (None if target == speaker else target), _addressee_side(b)


def _listener_of(b: Dict[str, Any], cast: _Cast, tokens: bool = False) -> Optional[str]:
    """The character the line is spoken to: the resolved addressee id, kept even when it is off-frame (not in
    characters_present); without an addressee, the only other person in frame. `tokens` (`addressee_v1`): a line
    authored to SELF / VO / CROWD / PHONE: has no listener to cut to."""
    if tokens:
        from . import addressee as _addr
        text = _addressee(b)
        if _addr.is_token(text) and not text.startswith("OFFSCREEN:"):
            return None
    speaker = cast.resolve(_t(b.get("speaker")))
    addressee = _addressee_id(b, cast)
    if addressee and addressee != speaker:
        return addressee
    present = [c for c in b.get("characters_present") or [] if c != speaker]
    return present[0] if len(present) == 1 else None


# --------------------------------------------------------------------------------------------- scene turn (WP-F)

def scene_turn_enabled(bible: Optional[Dict[str, Any]]) -> bool:
    """Scene turn direction is enabled by JSON true in scene_turn_v1 or craft_s2_v1."""
    rules = (bible or {}).get("world_rules") or {}
    return rules.get("scene_turn_v1") is True or rules.get("craft_s2_v1") is True


def _authored_turn(b: Dict[str, Any]) -> bool:
    v = b.get("scene_turn")
    return v is True or (isinstance(v, str) and v.strip().lower() in ("true", "yes", "1"))


def scene_turns(beats: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """scene key -> {"index", "beat_id", "source"}: the turn beat of each scene. The authored `scene_turn: true` on a
    beat wins (the first one of the scene); otherwise the beat with the highest `_peak_score` (earliest on a tie)."""
    out: Dict[str, Dict[str, Any]] = {}
    for scene, idx in _scenes(beats).items():
        turn = next((i for i in idx if _authored_turn(beats[i])), None)
        source = "authored"
        if turn is None:
            turn, source = max(idx, key=lambda i: (_peak_score(beats[i], i == idx[-1]), -i)), "peak"
        out[scene] = {"index": turn, "beat_id": beats[turn].get("beat_id"), "source": source}
    return out


def scene_turn_findings(beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """WARN on missing/duplicate authored turns after chunks have been joined into scenes."""
    rows = []
    for scene, idx in _scenes(beats).items():
        turns = sum(beats[i].get("scene_turn") is True for i in idx)
        if turns != 1:
            rows.append(_finding("SCENE_TURN_COUNT", beats[idx[0]],
                                 f"{scene}: {turns} authored turns; author exactly one scene_turn: true"))
    return rows


# ------------------------------------------------------------------------------ G05: cross-route scene drama contract

SCENE_DRAMA_FLAG = "scene_drama_contract_v1"
_INVISIBLE_INTERNAL_RE = re.compile(
    r"\b(?:feels?|felt|feeling|thinks?|thought|thinking|wonders?|wondered|wondering|"
    r"realizes?|realized|realizing|remembers?|remembered|imagines?|imagined|imagining|"
    r"dreams?|dreamed|wishes?|wished|pretends?|pretended|fantasizes?|silently\s+decides?|internally|"
    r"in\s+his\s+mind|in\s+her\s+mind|in\s+their\s+mind|deep\s+down|knows\s+inside)\b",
    re.IGNORECASE,
)
_NOMINAL_NOUN_DRAMA_RE = re.compile(
    r"\b(?:(?:his|her|their|my|your|our|the|a|an|both|two|bare|empty|open|closed|pocketed|visible|with|in|on|by|from|of)\s+"
    r"(?:hands?|tears?|locks?|steps?|turns?|looks?|glances?|holds?|pauses?|stops?|rings?|clicks?|cuts?|breaks?|"
    r"drops?|picks?|draws?|signs?|passes?|pulls?|pushes?|slams?|waves?|nods?|shakes?|stares?|grips?|presses?|"
    r"taps?|knocks?|stamps?|seals?|checks?|reads?|counts?|measures?|blocks?|bends?)"
    r"|(?:his|her|their|my|your|our|the|a|an)\s+"
    r"(?:(?:cold|warm|hot|wet|dry|old|new|rusty|brass|iron|steel|silver|gold|heavy|light|pale|bare|empty|"
    r"open|closed|locked|broken|small|large|tiny|dark|quiet|silent|still|scarred|weathered|trembling|shaking|"
    r"clenched|folded|tucked|pocketed|bitter|stale|salty|sharp|dull|soft|hard|raw|red|blue|white|black|grey|gray|"
    r"own|both|two|left|right)\s+){1,2}"
    r"(?:hands?|tears?|locks?|rings?|keys?|looks?|glances?|steps?|turns?)"
    r"|hands?\s+(?:in|inside|on|at|by|behind|out|stay|remain|rest|resting|kept|tucked|folded|clenched|visible|heavy|trembling|shaking|still))\b",
    re.IGNORECASE,
)
_NEGATED_OR_IMAGINED_ACTION_RE = re.compile(
    r"(?:\b(?:imagines?|imagined|imagining|dreams?|dreamed|wishes?|wished|pretends?|pretended|fantasizes?|"
    r"remembers?\s+(?:how|when|that|if|whether|she|he|they)|thinks?\s+(?:about|of|that|how|whether|if|she|he|they)|"
    r"wonders?\s+(?:how|when|if|whether)|"
    r"(?:considers?|considered|considering|debates?|debated|ponders?|pondered|contemplates?|contemplated|"
    r"decides?|decided|hopes?|hoped|fears?|feared|dreads?|dreaded|suspects?|believes?|expects?|intends?|plans?|"
    r"refuses?|refused|refusing|declines?|declined|hesitates?|hesitated|"
    r"unsure|uncertain|undecided|doubtful|reluctant)"
    r"\s+(?:whether|if|how|when|why|that|about|of|to)|"
    r"(?:has|have|had)\s+no\s+(?:intention|plan|desire|will)\s+to)\b[^.;!?]*"
    r"|\b(?:never|not|hardly|barely|scarcely|doesn't|does\s+not|didn't|did\s+not|don't|do\s+not|"
    r"cannot|can't|won't|will\s+not|wouldn't|would\s+not|couldn't|could\s+not|fails?\s+to|unable\s+to)\s+"
    r"(?:[a-z]+\s+){0,2}[a-z]+\b)",
    re.IGNORECASE,
)
_OBSERVABLE_VERB_RE = re.compile(
    r"\b(?:walks?|steps?|strides?|paces?|turns?|opens?|closes?|shuts?|locks?|unlocks?|signs?|writes?|draws?|"
    r"hands?|gives?|passes?|slides?|nudges?|shoves?|sets?|places?|puts?|takes?|removes?|lifts?|lowers?|drops?|picks?|"
    r"tears?|rips?|cuts?|breaks?|crushes?|burns?|strikes?|slams?|throws?|tosses?|catches?|grabs?|grips?|seizes?|"
    r"presses?|taps?|knocks?|flips?|switches?|pours?|wipes?|brushes?|hangs?|stamps?|seals?|fastens?|unfastens?|"
    r"carries?|brings?|checks?|reads?|scans?|inspects?|examines?|counts?|measures?|blocks?|kneels?|crouches?|bends?|"
    r"points?|gestures?|waves?|nods?|shakes?|glances?|looks?|stares?|leans?|sits?|stands?|rises?|exits?|"
    r"enters?|reaches?|pulls?|pushes?|clicks?|rings?|speaks?|says?|asks?|whispers?|holds?|"
    r"rests?|waits?|freezes?|pauses?|stops?|crosses?|folds?|unfolds?|tucks?|clenches?|fumbles?)\b",
    re.IGNORECASE,
)


def scene_drama_enabled(bible: Optional[Dict[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance((bible or {}).get("world_rules"), dict) else {}
    return rules.get(SCENE_DRAMA_FLAG) is True


def _norm_drama_text(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        return "; ".join(str(x).strip() for x in val if str(x).strip())
    return ""


def _scene_drama_entry(scene_key: str, sc_beats: Sequence[Dict[str, Any]], bible: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    b_map = (bible or {}).get("scene_drama") if isinstance((bible or {}).get("scene_drama"), dict) else {}
    raw_sc_id = str(sc_beats[0].get("scene_id") or "").strip() if sc_beats else ""
    entry: Dict[str, Any] = {}
    for k_try in (raw_sc_id, scene_key):
        if k_try and isinstance(b_map.get(k_try), dict):
            entry = dict(b_map[k_try])
            break
    if not entry and isinstance((bible or {}).get("scenes"), list):
        for sc in bible["scenes"]:
            if isinstance(sc, dict) and str(sc.get("scene_id") or "").strip() in (raw_sc_id, scene_key):
                entry = dict(sc)
                break
    # Merge beat-level overrides / fallbacks so SRT, CS handoff, and Fountain routes all resolve cleanly
    obj = _norm_drama_text(entry.get("objective")) or next(
        (_norm_drama_text(b.get("scene_objective") or b.get("objective")) for b in sc_beats if _norm_drama_text(b.get("scene_objective") or b.get("objective"))),
        "",
    )
    obs = _norm_drama_text(entry.get("obstacle")) or next(
        (_norm_drama_text(b.get("scene_obstacle") or b.get("obstacle")) for b in sc_beats if _norm_drama_text(b.get("scene_obstacle") or b.get("obstacle"))),
        "",
    )
    vs = entry.get("value_shift") or next((b.get("value_shift") for b in sc_beats if isinstance(b.get("value_shift"), dict)), None)
    has_vs_change = (
        isinstance(vs, dict)
        and bool(str(vs.get("from") or "").strip())
        and bool(str(vs.get("to") or "").strip())
        and str(vs.get("from")).strip().lower() != str(vs.get("to")).strip().lower()
    )
    authored_turns = sum(1 for b in sc_beats if _authored_turn(b) or (b.get("is_scene_turn") is True))
    raw_turn_desc = _norm_drama_text(entry.get("turn"))
    has_meaningful_turn_desc = len(raw_turn_desc) >= 8 and len(re.findall(r"[A-Za-z]{2,}", raw_turn_desc)) >= 2
    has_turn = (
        authored_turns >= 1
        or has_meaningful_turn_desc
        or has_vs_change
    )
    aud_before = _norm_drama_text(entry.get("audience_before")) or next(
        (_norm_drama_text(b.get("audience_before") or b.get("knows")) for b in sc_beats if _norm_drama_text(b.get("audience_before") or b.get("knows"))),
        "",
    )
    aud_after = _norm_drama_text(entry.get("audience_after")) or next(
        (_norm_drama_text(b.get("audience_after") or b.get("reveals")) for b in reversed(sc_beats) if _norm_drama_text(b.get("audience_after") or b.get("reveals"))),
        "",
    )
    explicit_perceptible = _norm_drama_text(entry.get("perceptible_action"))
    beat_actions = [
        " ".join(str(b.get(k) or "") for k in ("perceptible_action", "performance", "action_summary")).strip()
        for b in sc_beats
    ]
    all_act_text = " ".join([explicit_perceptible] + beat_actions).strip()
    norm_act_text = all_act_text.replace("\u2019", "'").replace("\u2018", "'").replace("\u2032", "'")
    scrubbed_act = _NOMINAL_NOUN_DRAMA_RE.sub(" ", _NEGATED_OR_IMAGINED_ACTION_RE.sub(" ", norm_act_text))
    has_observable_action = bool(_OBSERVABLE_VERB_RE.search(scrubbed_act))
    only_invisible_internal = bool(all_act_text) and bool(_INVISIBLE_INTERNAL_RE.search(all_act_text)) and not has_observable_action
    return {
        "scene_id": raw_sc_id or scene_key,
        "objective": obj,
        "obstacle": obs,
        "authored_turns": authored_turns,
        "has_turn": has_turn,
        "audience_before": aud_before,
        "audience_after": aud_after,
        "has_observable_action": has_observable_action,
        "only_invisible_internal": only_invisible_internal,
    }


def validate_scene_drama_contract(
    beats: List[Dict[str, Any]],
    bible: Optional[Dict[str, Any]] = None,
    *,
    severity: str = "HARD",
) -> List[Dict[str, Any]]:
    """Audit G05: verify every scene defines objective, obstacle, single dramatic turn, perceptible on-camera action,
    and an audience knowledge shift (`audience_before -> audience_after`) across all routes."""
    out: List[Dict[str, Any]] = []
    if not beats:
        return out
    by_scene: Dict[str, List[Dict[str, Any]]] = {}
    for b in beats:
        sk = str(b.get("scene_id") or _scene_key(b))
        by_scene.setdefault(sk, []).append(b)
    for sk, sc_beats in by_scene.items():
        first_b = sc_beats[0]
        info = _scene_drama_entry(sk, sc_beats, bible)
        if not info["objective"]:
            out.append(_finding("SCENE_OBJECTIVE_MISSING", first_b, f"{sk}: missing scene objective", severity=severity))
        if not info["obstacle"]:
            out.append(_finding("SCENE_OBSTACLE_MISSING", first_b, f"{sk}: missing scene obstacle", severity=severity))
        if not info["has_turn"]:
            out.append(_finding("SCENE_TURN_MISSING", first_b, f"{sk}: missing authored scene turn or non-trivial value_shift", severity=severity))
        elif info["authored_turns"] > 1:
            out.append(_finding(
                "SCENE_TURN_DUPLICATE", first_b,
                f"{sk}: {info['authored_turns']} authored scene turns; author exactly one scene_turn: true",
                severity=severity,
            ))
        if info["only_invisible_internal"] or not info["has_observable_action"]:
            out.append(_finding(
                "SCENE_PERCEPTIBLE_ACTION_INVISIBLE", first_b,
                f"{sk}: scene relies on invisible internal states or lacks concrete observable on-camera action",
                severity=severity,
            ))
        if (
            not info["audience_before"]
            or not info["audience_after"]
            or info["audience_before"].lower() == info["audience_after"].lower()
        ):
            out.append(_finding(
                "SCENE_AUDIENCE_KNOWLEDGE_FLAT", first_b,
                f"{sk}: missing or unchanged audience_before -> audience_after knowledge delta",
                severity=severity,
            ))
    return out


def build_cold_scene_brief(beats: Sequence[Dict[str, Any]], bible: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build a blind-reader scene packet (G05) containing ONLY visible/audible beat elements plus declared
    audience-before/after claims, strictly stripping hidden `subtext`, `director_notes`, and `truth_graph`."""
    by_scene: Dict[str, List[Dict[str, Any]]] = {}
    for b in beats:
        sk = str(b.get("scene_id") or _scene_key(b))
        by_scene.setdefault(sk, []).append(b)
    scenes_out: List[Dict[str, Any]] = []
    for sk, sc_beats in by_scene.items():
        info = _scene_drama_entry(sk, sc_beats, bible)
        visible_beats = [
            {
                "beat_id": b.get("beat_id"),
                "location": b.get("location"),
                "framing": b.get("framing"),
                "characters_present": list(b.get("characters_present") or []),
                "opening_state": b.get("opening_state") or "",
                "action_summary": b.get("action_summary") or "",
                "speaker": b.get("speaker"),
                "dialogue": b.get("dialogue") or "",
                "voiceover_text": b.get("voiceover_text") if str(b.get("audio_mode") or "").upper() == "HYBRID_VO" else "",
            }
            for b in sc_beats
        ]
        scenes_out.append({
            "scene_id": sk,
            "claimed_objective": info["objective"],
            "claimed_obstacle": info["obstacle"],
            "claimed_audience_before": info["audience_before"],
            "claimed_audience_after": info["audience_after"],
            "beats": visible_beats,
        })
    return {"schema_version": 1, "blind_reader_mode": True, "stripped_fields": ["subtext", "director_notes", "truth_graph"], "scenes": scenes_out}


# --------------------------------------------------------------------------------------------- statistics

def size_histogram(beats: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    hist = Counter(size_class(b.get("framing")) for b in beats)
    return {k: hist.get(k, 0) for k in SIZE_CLASSES if hist.get(k, 0)}


def stats(beats: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(beats) or 1
    hist = size_histogram(beats)
    close = sum(hist.get(k, 0) for k in CLOSE)
    face = sum(hist.get(k, 0) for k in FACE)
    open_ = sum(hist.get(k, 0) for k in OPEN)
    return {
        "shots": len(beats),
        "histogram": hist,
        "cu_share": round(close / n, 3),
        "face_share": round(face / n, 3),
        "open_share": round(open_ / n, 3),
        "max_cu_run": _max_run(beats, CLOSE),
        "max_tight_run": _max_run(beats, FACE),
    }


def _max_run(beats: List[Dict[str, Any]], classes: frozenset) -> int:
    best = cur = 0
    prev_run_key = None
    for b in beats:
        key = _scene_key(b) if _SB_ON.get() else (_t(b.get("location")), _t(b.get("chapter_id")))
        if key != prev_run_key:
            cur = 0
        prev_run_key = key
        cur = cur + 1 if size_class(b.get("framing")) in classes else 0
        best = max(best, cur)
    return best


# --------------------------------------------------------------------------------------------- validators

def _finding(code: str, beat: Optional[Dict[str, Any]], detail: str, severity: str = "WARN", **extra) -> Dict[str, Any]:
    row = {"code": code, "severity": severity, "beat_id": (beat or {}).get("beat_id"),
           "scene": _scene_key(beat) if beat else None, "detail": detail}
    row.update(extra)
    return row


def validate(beats: List[Dict[str, Any]], bible: Dict[str, Any],
             config: Optional[DirectorPassConfig] = None) -> List[Dict[str, Any]]:
    """Deterministic directing findings on a beat list (read-only)."""
    if _sb.enabled(bible) and not _SB_ON.get():   # scene_boundary_v1: judge on the shared boundary, never mutate the input
        stamped = [dict(b) for b in beats]
        _stamp_scenes(stamped)
        token = _SB_ON.set(True)
        try:
            return validate(stamped, bible, config)
        finally:
            _SB_ON.reset(token)
    cfg = config or DirectorPassConfig()
    cast = _Cast(bible)
    findings: List[Dict[str, Any]] = []
    findings += _check_size_budget(beats, cfg)
    findings += _check_runs(beats, cfg)
    craft_s2 = (bible.get("world_rules") or {}).get("craft_s2_v1") is True
    findings += _check_jump_cuts(beats, craft_s2)
    if craft_s2:
        findings += scene_turn_findings(beats)
    findings += _check_establishing(beats, cfg)
    findings += _check_screen_direction(beats, cast)
    # silent fills (wides, listeners, inserts) do not break a cause -> action -> result window
    findings += _check_chains([b for b in beats if _fill_class(b) in ("", "chain_step")], cast)
    findings += _check_dialogue(beats, cast, cfg)
    if ((bible.get("world_rules") or {}).get("addressee_v1")) is True:   # only JSON true; off = nothing imported
        findings += _check_addressee(beats)
    if gap_g2_enabled(bible):   # gap_g2_v1 (C08): an unmotivated run of size reversals inside one scene + strand
        from . import blocking as _blocking
        for row in _blocking.size_progression(bible, beats):
            first = next((b for b in beats if b.get("beat_id") == row["beat_id"]), None)
            findings.append(_finding("SIZE_REVERSAL", first, row["why"], beats=row["beats"], sizes=row["sizes"]))
    return findings


def _check_addressee(beats) -> List[Dict[str, Any]]:
    """addressee_v1: a line with three or more people in frame and no authored addressee is never guessed."""
    from . import addressee as _addr
    return [_finding("ADDRESSEE_AMBIGUOUS", b, "dialogue with 3+ people in frame and no addressee: no gaze line")
            for b in beats if _is_dialogue(b) and _addressee(b) is None and _addr.ambiguous_beats([b])]


def _scenes(beats: List[Dict[str, Any]]) -> Dict[str, List[int]]:
    out: Dict[str, List[int]] = {}
    for i, b in enumerate(beats):
        out.setdefault(_scene_key(b), []).append(i)
    return out


def _check_size_budget(beats, cfg) -> List[Dict[str, Any]]:
    rows = []
    for scene, idx in _scenes(beats).items():
        if len(idx) < cfg.min_scene_beats_for_budget:
            continue
        sizes = [size_class(beats[i].get("framing")) for i in idx]
        cu = sum(s in CLOSE for s in sizes)
        face = sum(s in FACE for s in sizes)
        if cu / len(idx) > cfg.cu_share_max:
            rows.append(_finding("CU_BUDGET", beats[idx[0]],
                                 f"{scene}: CU/ECU {cu}/{len(idx)} > {int(cfg.cu_share_max * 100)}%"))
        if face / len(idx) > cfg.face_share_max:
            rows.append(_finding("FACE_SHARE", beats[idx[0]],
                                 f"{scene}: MCU/CU/ECU {face}/{len(idx)} > {int(cfg.face_share_max * 100)}%"))
    return rows


def _check_runs(beats, cfg) -> List[Dict[str, Any]]:
    rows = []
    for start, end in _runs(beats):
        cu = tight = 0
        for i in range(start, end):
            s = size_class(beats[i].get("framing"))
            cu = cu + 1 if s in CLOSE else 0
            tight = tight + 1 if s in FACE else 0
            if cu == cfg.cu_run_max + 1:
                rows.append(_finding("CU_RUN", beats[i], f"{cu} CU/ECU in a row"))
            if tight == cfg.tight_run_max + 1:
                rows.append(_finding("TIGHT_RUN", beats[i], f"{tight} MCU/CU/ECU in a row"))
    return rows


def _check_jump_cuts(beats, craft_s2: bool = False) -> List[Dict[str, Any]]:
    rows = []
    for i in range(1, len(beats)):
        a, b = beats[i - 1], beats[i]
        if craft_s2:
            from studio_face.kf_drift import planned_step
            sa, sb = planned_step(a.get("framing")), planned_step(b.get("framing"))
            if (_same_setup(a, b) and _scene_key(a) == _scene_key(b)
                    and _t(a.get("chapter_id")) == _t(b.get("chapter_id"))
                    and sa is not None and sb is not None and abs(sa - sb) < 2):
                rows.append(_finding("JUMP_CUT", b, "same setup/subject: change size by at least two rungs "
                                     "or change the camera angle"))
            continue
        if _same_setup(a, b) and _t(a.get("framing")).lower() == _t(b.get("framing")).lower() \
                and _t(a.get("chapter_id")) == _t(b.get("chapter_id")):
            rows.append(_finding("JUMP_CUT", b, f"same person, same place, same '{_t(b.get('framing'))}' twice"))
    return rows


def _needs_establishing(beats, runs) -> List[Tuple[int, int, str]]:
    """(run start, run end, why) for runs that open a new place (per chapter) or a new time."""
    out = []
    seen: Dict[str, set] = {}
    for start, end in runs:
        b = beats[start]
        chapter, loc = _t(b.get("chapter_id")), _t(b.get("location"))
        time_cue = _time_cue(b)
        new_place = loc not in seen.setdefault(chapter, set())
        seen[chapter].add(loc)
        if time_cue:
            out.append((start, end, f"time jump '{time_cue.group(0)}'"))
        elif _SB_ON.get() and isinstance(b.get("continuity"), dict) and b["continuity"].get("time_jump"):
            out.append((start, end, "time jump (continuity.time_jump)"))
        elif new_place:
            out.append((start, end, "first time at this location in the chapter"))
    return out


def _established(beats, start, end, window) -> bool:
    return any(size_class(beats[i].get("framing")) in ESTABLISHING for i in range(start, min(end, start + window)))


def _check_establishing(beats, cfg) -> List[Dict[str, Any]]:
    rows = []
    for start, end, why in _needs_establishing(beats, _runs(beats)):
        if not _established(beats, start, end, cfg.establish_window):
            rows.append(_finding("MISSING_ESTABLISHING", beats[start],
                                 f"{_t(beats[start].get('location'))}: {why}; no wide in the first "
                                 f"{cfg.establish_window} shots"))
    return rows


_SIDE = re.compile(r"(screen|frame)[- ](left|right)", re.I)


def _sides(b: Dict[str, Any], cast: _Cast) -> Dict[str, str]:
    """Character -> screen side declared by this beat (camera_angle, action text, listener anchor)."""
    sides: Dict[str, str] = {}
    for field_name in ("camera_angle", "action_summary"):
        text = _t(b.get(field_name))
        for sentence in re.split(r"[.;]", text):
            for m in _SIDE.finditer(sentence):
                last = cast.last_mention(sentence[:m.start()])
                if not last:
                    continue
                between = sentence[last[0]:m.start()]
                if re.search(
                    r"\b(?:look\w*|gaz\w*|glanc\w*|star(?:e|es|ed|ing)|watch\w*|peer\w*|"
                    r"eyes|toward|towards|reach\w*|points?|nod\w*|gesture\w*|face\w*|facing|arm|hand)\b",
                    between,
                    re.I,
                ):
                    continue   # a gaze or a reach toward a side, not where the character stands
                sides[last[1]] = m.group(2).lower()
    anchor = _listener_anchor(b, cast)
    if anchor.get("character") and str(anchor.get("side", "")).lower() in ("left", "right"):
        sides.setdefault(anchor["character"], str(anchor["side"]).lower())
    return sides


def _check_screen_direction(beats, cast) -> List[Dict[str, Any]]:
    rows = []
    for scene, idx in _scenes(beats).items():
        known: Dict[str, str] = {}
        for i in idx:
            b = beats[i]
            if _CROSS.search(_t(b.get("action_summary"))):
                known.clear()  # the shot walks the audience across the line
            for cid, side in _sides(b, cast).items():
                if cid in known and known[cid] != side:
                    rows.append(_finding("SCREEN_DIRECTION_FLIP", b,
                                         f"{cast.name(cid)} was screen-{known[cid]}, now screen-{side} "
                                         f"with no crossing shot", character_id=cid))
                known[cid] = side
    return rows


def _check_chains(beats, cast) -> List[Dict[str, Any]]:
    rows = []
    for start, end in _runs_by_scene(beats):
        for i in range(start, end):
            b = beats[i]
            text = _t(b.get("action_summary"))
            window_before = [_t(beats[j].get("action_summary")) for j in range(max(start, i - 3), i)]
            for verb, past, _, _ in _finished_actions(text):
                if not any(verb in _shown_actions(t) for t in window_before + [text]):
                    rows.append(_finding("CHAIN_RESULT_WITHOUT_ACTION", b,
                                         f"'{past}' is shown only as a finished result; the action itself is "
                                         f"never on screen", verb=verb))
            shown = _shown_actions(text)
            if _SETUP.search(text) and not shown:
                later = [beats[j] for j in range(i + 1, min(end, i + 3))]
                if not any(_shown_actions(_t(x.get("action_summary"))) for x in later):
                    rows.append(_finding("CHAIN_SETUP_WITHOUT_ACTION", b,
                                         "a setup (approach/lunge/reach) is never followed by the action "
                                         "in the next shots"))
            for verb in shown:
                if verb in _CONTACT_VERBS:
                    prev = window_before[-1:] if window_before else []
                    if not _SETUP.search(text) and not any(_SETUP.search(t) for t in prev):
                        rows.append(_finding("CHAIN_ACTION_WITHOUT_SETUP", b,
                                             f"'{verb}' with no approach/reach shown before it", verb=verb))
                if verb in _RELEASE_VERBS and _result_missing(beats, i, end, verb):
                    rows.append(_finding("CHAIN_ACTION_WITHOUT_RESULT", b,
                                         f"'{verb}' with no visible result in the next shots", verb=verb))
    return rows


def _result_missing(beats, i: int, end: int, verb: str) -> bool:
    """Beat i releases something and neither it nor the next shots show what became of it."""
    later_text = " ".join(_t(beats[j].get("action_summary")) for j in range(i, min(end, i + 4)))
    after_verb = _t(beats[i].get("action_summary")).lower().split(verb, 1)[-1]
    obj = re.search(r"\bthe ([a-z]+(?: [a-z]+)?)", after_verb)
    obj_seen = bool(obj) and later_text.lower().count(obj.group(1)) > 1
    return not _RESULT.search(later_text) and not obj_seen


def _runs_by_scene(beats) -> List[Tuple[int, int]]:
    """Ranges of consecutive beats in one scene id (intercut location changes stay in the scene)."""
    out = []
    start = 0
    for i in range(1, len(beats) + 1):
        if i == len(beats) or _scene_key(beats[i]) != _scene_key(beats[start]):
            if beats:
                out.append((start, i))
            start = i
    return out


def _check_dialogue(beats, cast, cfg) -> List[Dict[str, Any]]:
    rows = []
    for start, end in _runs(beats):
        lines = [i for i in range(start, end) if _is_dialogue(beats[i])]
        if len(lines) >= 3 and len({_t(beats[i].get("speaker")) for i in lines}) >= 2:
            first = lines[0]
            if not any(size_class(beats[j].get("framing")) in OPEN for j in range(start, first + 1)):
                rows.append(_finding("DIALOGUE_NO_MASTER", beats[first],
                                     "dialogue exchange opens on a single; no master/two-shot/OTS first"))
        same = 0
        prev_speaker = None
        for i in range(start, end):
            b = beats[i]
            if _is_dialogue(b):
                spk = _t(b.get("speaker"))
                same = same + 1 if spk == prev_speaker else 1
                prev_speaker = spk
                if same == cfg.monologue_run:
                    rows.append(_finding("LONG_MONOLOGUE_NO_LISTENER", b,
                                         f"{same} lines in a row from {spk or 'one speaker'} without the listener"))
                action = _t(b.get("action_summary"))
                if len(action.split()) <= 8 and not _BUSINESS.search(_strip_names(action, cast)):
                    rows.append(_finding("TALKING_HEAD", b, f"line with no physical business: '{action}'",
                                         severity="INFO"))
            else:
                if prev_speaker and _listener_shown(b, prev_speaker, cast):
                    same = 0
                    prev_speaker = None
    return rows


def _strip_names(text: str, cast: _Cast) -> str:
    out = text
    for phrase, _ in cast.tokens:
        out = re.sub(rf"\b{re.escape(phrase)}\b", " ", out, flags=re.I)
    return out


def _listener_shown(b: Dict[str, Any], speaker: str, cast: _Cast) -> bool:
    spk = cast.resolve(speaker)
    present = [c for c in b.get("characters_present") or [] if c != spk]
    return bool(present) or size_class(b.get("framing")) in OPEN


# --------------------------------------------------------------------------------------------- the pass

def story_fields_enabled(bible: Optional[Dict[str, Any]]) -> bool:
    """`world_rules.a1_fields_v1` is JSON true (any other value, or a missing key, is OFF)."""
    return (((bible or {}).get("world_rules") or {}).get("a1_fields_v1")) is True


def run_director_pass(
    beats: List[Dict[str, Any]],
    bible: Dict[str, Any],
    config: Optional[DirectorPassConfig] = None,
    drafter: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Return {beats, added, adjusted, rejected, findings_before, findings_after, stats_before, stats_after}."""
    if _sb.enabled(bible) and not _SB_ON.get():   # scene_boundary_v1: the whole pass reads the shared boundary
        token = _SB_ON.set(True)
        try:
            return run_director_pass(beats, bible, config, drafter)
        finally:
            _SB_ON.reset(token)
    cfg = config or DirectorPassConfig()
    cast = _Cast(bible)
    source = [copy.deepcopy(b) for b in beats if not (b.get("director_pass") or {}).get("inserted")]
    if _SB_ON.get():
        _stamp_scenes(source)   # scene_boundary_v1: each beat carries its shared scene id; fills copy it from their anchor
    split_before = _restore_split_lines(source)   # line_split_v1: every planner sees the whole line
    findings_before = validate(source, bible, cfg)
    stats_before = stats(source)

    turns = scene_turns(source) if scene_turn_enabled(bible) else None   # scene_turn_v1; None = off
    adjusted: List[Dict[str, Any]] = []
    if cfg.adjust_framing:
        adjusted += _rebalance(source, cast, cfg, turns)
    if cfg.mark_lead_face:
        adjusted += _mark_lead_face(source, bible, cast)

    fills: List[_Fill] = []
    rejected: List[Dict[str, Any]] = []
    if cfg.fill_gaps:
        fills = _plan_fills(source, bible, cast, cfg, drafter, rejected)
    cap = max(1, int(len(source) * cfg.max_fill_ratio)) if cfg.max_fill_ratio > 0 else 0  # a tiny scene still gets its wide
    rank = _fill_rank()
    # an approved shot (its id has a still or a take) has first claim on the cap, so a new fill never pushes it out
    new_fills = turns is not None or chain_fill_enabled(bible)   # scene_turn_v1 / chain_fill_v1; off = HEAD order
    frozen_ids = cfg.frozen_beat_ids if new_fills else frozenset()
    ordered = sorted(fills, key=lambda f: (0 if f.beat["beat_id"] in frozen_ids else 1, rank[f.cls],
                                           0 if f.turn else 1, f.before_index))
    kept, dropped = ordered[:cap], ordered[cap:]
    for f in dropped:
        rejected.append({"class": f.cls, "anchor_beat_id": f.anchor_beat_id, "reason": "fill cap reached"})
    if turns is not None:
        _keep_climax_whole(source, kept, {v["index"] for v in turns.values()}, cfg, adjusted)

    out = _merge(source, kept, cfg)
    if gap_g2_enabled(bible):
        _inherit_strand(out)   # before anything reads the blocking of the merged beats
    if cfg.adjust_framing and presence_widen_enabled(bible):   # presence_widen_v1 (needs blocking_v1); --no-adjust keeps framing
        adjusted += _widen_hidden(out, bible, cfg, rejected, {v["beat_id"] for v in (turns or {}).values()})
    added = [{
        "beat_id": f.beat["beat_id"], "class": f.cls, "anchor_beat_id": f.anchor_beat_id,
        "framing": f.beat["framing"], "action_summary": f.beat["action_summary"], "reason": f.reason,
        **({"source_excerpt": f.source_excerpt, "source_beat_id": f.source_beat_id} if f.source_excerpt else {}),
    } for f in sorted(kept, key=lambda f: out.index(f.beat))]
    if line_split_enabled(bible) or split_before:   # after the fills: a spoken part is never dropped by the fill cap
        out = _split_long_lines(out, source, bible, cast, cfg, split_before, added, rejected)
        if gap_g2_enabled(bible):
            _inherit_strand(out)
    validator_rows: List[Dict[str, Any]] = []
    if gap_g7b_enabled(bible):   # gap_g7b_v1: no insert contradicts its own opening state, no silent insert speaks
        out = _validate_inserts(out, source, bible, cast, added, rejected, validator_rows)
    if story_fields_enabled(bible):   # a1_fields_v1: every inserted shot carries its anchor's day and value shift
        from . import a1_fields as _a1
        _a1.inherit_fills(out)
    findings_after = validate(out, bible, cfg)
    n_src = len(source) or 1
    if len(kept) > cap:
        findings_after.append(_finding("FILL_CAP_EXCEEDED", None, f"{len(kept)}/{n_src} added"))
    report = {
        "schema_version": SCHEMA_VERSION,
        "beats": out,
        "added": added,
        "adjusted": adjusted,
        "rejected": rejected,
        "fill_ratio": round(len(kept) / n_src, 3),
        "findings_before": findings_before,
        "findings_after": findings_after,
        "stats_before": stats_before,
        "stats_after": stats(out),
    }
    if gap_g7b_enabled(bible):
        report["insert_validator"] = validator_rows
    if turns is not None:
        report["scene_turns"] = [{"scene": k, "beat_id": v["beat_id"], "source": v["source"]} for k, v in turns.items()]
    if story_fields_enabled(bible):
        report["value_shifts"] = _a1.scene_values(out)
    return report


# ------------------------------------------------------------------------------- insert validator (gap_g7b_v1)

_NO_SPEECH = re.compile(r"\b(?:does(?: not|n't) speak|never speaks?|says nothing)\b", re.I)


def _present_before(source: List[Dict[str, Any]], blk_states, index: Dict[str, int], anchor_id: str) -> set:
    """Who blocking holds in the scene BEFORE the anchor beat (the authored opening cast and anyone carried in), minus the
    people the previous beat sends off. Empty when blocking is off or the anchor opens its scene."""
    i = index.get(anchor_id)
    if not blk_states or i is None or i == 0 or blk_states[i - 1].get("scene") != blk_states[i].get("scene"):
        return set()
    gone = {str(c) for c in ((source[i - 1].get("blocking") or {}).get("exits") or [])}
    return {c for c in blk_states[i - 1].get("present") or [] if c not in gone}


def _validate_inserts(out: List[Dict[str, Any]], source: List[Dict[str, Any]], bible: Dict[str, Any], cast: "_Cast",
                      added: List[Dict[str, Any]], rejected: List[Dict[str, Any]],
                      rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """gap_g7b_v1 (L86, L89): check every inserted shot against the opening state its still is composed from.

    * arrival insert: its still (and the anchor's approved still) already holds the arriving actor in place, so a prompt
      that has them walk in makes the model add a second copy or a stranger. Dropped when blocking already holds the
      actor in the scene before the anchor (authored cast), else rewritten as an in-place action. Both are recorded.
    * listener insert: silent by contract, it carries no speaker or line and its prompt says the character does not
      speak (a model told only "mouth closed" invented speech).
    """
    blk_states = None
    if ((bible.get("world_rules") or {}).get("blocking_v1")) is True:
        from . import blocking as _blocking
        blk_states = _blocking.resolve(bible, source)
    index = {str(b.get("beat_id")): i for i, b in enumerate(source)}
    loc_names = {str(l.get("id")): _t(l.get("name")) for l in bible.get("locations") or [] if isinstance(l, dict)}
    result: List[Dict[str, Any]] = []
    for b in out:
        dp = b.get("director_pass") or {}
        cls = dp.get("class") if dp.get("inserted") else None
        who = [str(c) for c in b.get("characters_present") or []]
        if cls == "arrival" and len(who) == 1 and _ARRIVE.search(_t(b.get("action_summary"))):
            actor = who[0]
            anchor_id = str(dp.get("anchor_beat_id") or "")
            if actor in _present_before(source, blk_states, index, anchor_id):
                reason = "the actor is already in the scene's opening state (blocking); an entrance would add a second copy"
                rejected.append({"class": "arrival", "anchor_beat_id": anchor_id, "reason": reason})
                rows.append({"beat_id": b.get("beat_id"), "class": cls, "outcome": "dropped", "reason": reason})
                added[:] = [a for a in added if a.get("beat_id") != b.get("beat_id")]
                continue
            where = loc_names.get(_t(b.get("location"))) or _t(b.get("location")) or "the scene"
            before = _t(b.get("action_summary"))
            b["action_summary"] = (f"{cast.name(actor)} is already in {where}, still, in the same place and posture as "
                                   f"in the next shot, looking ahead, alone in frame.")
            dp["entrance_rewritten"] = True
            reason = "the insert's opening state already holds the actor in place; the entrance became an in-place action"
            rows.append({"beat_id": b.get("beat_id"), "class": cls, "outcome": "rewritten", "reason": reason,
                         "before": before, "after": b["action_summary"]})
            for a in added:
                if a.get("beat_id") == b.get("beat_id"):
                    a["action_summary"] = b["action_summary"]
        elif cls == "listener":
            changed = [k for k in ("speaker", "dialogue", "narration") if b.get(k)]
            for k in changed:
                b[k] = None
            action = _t(b.get("action_summary"))
            if not _NO_SPEECH.search(action):
                name = cast.name(who[0]) if who else "The listener"
                b["action_summary"] = f"{action.rstrip('. ')}. {name} does not speak and says nothing."
                changed.append("action_summary")
                for a in added:
                    if a.get("beat_id") == b.get("beat_id"):
                        a["action_summary"] = b["action_summary"]
            if changed:
                rows.append({"beat_id": b.get("beat_id"), "class": cls, "outcome": "silenced",
                             "reason": "a silent reaction insert carries no spoken line and says the character does not speak",
                             "fields": changed})
        result.append(b)
    if len(result) != len(out):
        for n, b in enumerate(result, 1):
            b["order"] = n
    return result


# ----------------------------------------------------------------------------------- framing adjustments

# Tightness of a size class (higher = closer). The pass may only move a beat to a LOOSER (or equal) class: Owner rule,
# never tighten a framing.
TIGHTNESS = {"EWS": 0, "WS": 1, "MWS": 2, "TWO": 3, "OTS": 3, "INSERT": 3, "MS": 4, "UNKNOWN": 4,
             "MCU": 5, "CU": 6, "ECU": 7}


def tightness(framing: Any) -> int:
    """Tightness of a framing string for never-tighten comparisons. A two-shot / OTS carries its own size qualifier
    ("Close Two-shot" is a close framing of two faces, tighter than a Medium Shot); a bare or medium two-shot keeps its
    rank (wider than a single Medium Shot)."""
    size = size_class(framing)
    rank = TIGHTNESS.get(size, 4)
    if size not in ("TWO", "OTS"):
        return rank
    # the qualifier = the framing without its two-shot / OTS words, read with the same size classes
    q = _TWO_OTS_WORDS.sub(" ", str(framing or "").lower())
    qs = size_class(q)
    if qs == "UNKNOWN" and re.search(r"\bcu\b", q):
        qs = "CU"
    if qs == "CU" and not re.search(r"close[\s-]?up|\bcu\b", q):
        qs = "MCU"                    # a bare "close" two-shot / OTS: faces at MCU size, tighter than a Medium Shot
    if qs in ("UNKNOWN", "MS", "TWO", "OTS"):
        return rank                   # bare or medium two-shot / OTS keeps its class rank
    return TIGHTNESS[qs]


_TWO_OTS_WORDS = re.compile(r"over[\s-]the[\s-]shoulder|\bots\b|two[\s-]shot|\bgroup\b")


def _set_framing(b: Dict[str, Any], framing: str, reason: str, rows: List[Dict[str, Any]],
                 allow_tighten: bool = False) -> bool:
    old = b.get("framing")
    if tightness(framing) > tightness(old) and not allow_tighten:
        return False   # never tighten (the scene turn is the one beat the pass may tighten: scene_turn_v1)
    b["framing"] = framing
    if framing in FRAMING_LENS:
        b["lens_mm"] = FRAMING_LENS[framing]
    b.setdefault("director_pass", {}).setdefault("adjusted", []).append(
        {"field": "framing", "before": old, "after": framing, "reason": reason})
    rows.append({"beat_id": b.get("beat_id"), "field": "framing", "before": old, "after": framing, "reason": reason})
    return True


def _can_touch(b: Dict[str, Any], cfg: DirectorPassConfig) -> bool:
    return (b.get("beat_id") not in cfg.frozen_beat_ids and not b.get("staging")
            and not b.get("cutaway_type"))


def _same_setup(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Same place and the same single person: an equal framing between them is a jump cut."""
    ca, cb = a.get("characters_present") or [], b.get("characters_present") or []
    return ((not _SB_ON.get() or _scene_key(a) == _scene_key(b))
            and _t(a.get("location")) == _t(b.get("location")) and len(ca) == 1 and ca == cb
            and _t(a.get("camera_angle")).lower() == _t(b.get("camera_angle")).lower())


def _loosen(beats: List[Dict[str, Any]], i: int) -> Optional[str]:
    """A looser framing for beat i that does not repeat a neighbour's framing on the same person."""
    b = beats[i]
    anchor = _listener_anchor(b)
    options = ["Medium Shot", "Medium Wide Shot"]
    if _is_dialogue(b) and anchor.get("mode") == "OTS_FOREGROUND":
        options.insert(0, "Over-the-shoulder Medium Shot")
    blocked = {_t(beats[j].get("framing")).lower() for j in (i - 1, i + 1)
               if 0 <= j < len(beats) and _same_setup(b, beats[j])}
    return next((f for f in options if f.lower() not in blocked), None)


def _widen_hidden(beats: List[Dict[str, Any]], bible: Dict[str, Any], cfg: DirectorPassConfig,
                  rejected: List[Dict[str, Any]], turn_ids: set) -> List[Dict[str, Any]]:
    """presence_widen_v1 (L001 / S08): a Medium Close-up single keeps a person who is in the scene off-frame, while a
    shot within two cuts shows the two together - the cut makes the partner pop in and out (preprod WARN
    PRESENCE_CUT_HIDDEN). The beat becomes a Medium Two-Shot of the subject and that partner (subject first), the
    looser size the Owner rule allows. Left alone: a line of dialogue (a lip-sync close stays a close), the scene's turn,
    a Close-up / Extreme Close-up (deliberate), frozen / staged / cutaway / reverse / moving beats, a partner already in
    a two-shot beside it (it would repeat), and a pair the blocking marks put on one side (PAIR_FACES_AWAY)."""
    from . import blocking as _blocking
    from . import preprod_axis as _axis

    states = _blocking.resolve(bible, beats)
    chars = {str(c.get("id")): c for c in bible.get("characters") or [] if isinstance(c, dict) and c.get("id")}
    rows: List[Dict[str, Any]] = []

    def shows(k: int, a: str, o: str) -> bool:
        tier = _blocking.tier(beats[k].get("framing"))
        cp = [str(c) for c in beats[k].get("characters_present") or []]
        if tier == "wide":
            return {a, o} <= set(states[k].get("present") or [])
        return (tier == "two" or len(cp) >= 2) and {a, o} <= set(cp)

    for i, b in enumerate(beats):
        cp = [str(c) for c in b.get("characters_present") or []]
        bk = b.get("blocking") if isinstance(b.get("blocking"), dict) else {}
        if (_fill_class(b) or size_class(b.get("framing")) != "MCU" or len(cp) != 1 or _is_dialogue(b)
                or not _can_touch(b, cfg) or b.get("beat_id") in turn_ids
                or _t(b.get("camera_side")).lower() == "reverse" or bk.get("moves") or bk.get("enters")
                or bk.get("exits")):
            continue
        subject = cp[0]
        hidden = [c for c in states[i].get("present") or [] if c != subject]
        if not hidden:
            continue
        partner = next((o for k in (i - 1, i + 1, i - 2, i + 2)
                        if 0 <= k < len(beats) and states[k].get("scene") == states[i].get("scene")
                        for o in hidden if shows(k, subject, o)), None)
        if not partner:
            continue
        pair = {subject, partner}
        if any(0 <= j < len(beats) and size_class(beats[j].get("framing")) == "TWO"
               and pair <= set(beats[j].get("characters_present") or []) for j in (i - 1, i + 1)):
            continue   # a two-shot of the pair right beside it: a second one would be a jump cut
        a, o = chars.get(subject), chars.get(partner)
        if a is not None and o is not None:
            if _axis.scene_axis_enabled(bible):
                away = _axis.scene_pair_faces_away(a, o, states[i].get("marks"))[2]
            else:
                away = _axis.pair_faces_away(*_axis.pair_placement(a, o))
            if away:
                rejected.append({"class": "presence_widen", "anchor_beat_id": b.get("beat_id"),
                                 "reason": f"{partner} would stand on the same side as {subject}: no two-shot written"})
                continue
        before = list(b.get("characters_present") or [])
        if not _set_framing(b, "Medium Two-Shot", f"{partner} stands in the scene and shows with {subject} in a shot "
                            "within 2 cuts: widened so the partner does not pop in and out", rows):
            continue
        b["characters_present"] = [subject, partner]
        b["director_pass"]["adjusted"].append({"field": "characters_present", "before": before,
                                               "after": list(b["characters_present"]),
                                               "reason": "presence_widen_v1: the partner joins the two-shot"})
        rows.append({"beat_id": b.get("beat_id"), "field": "characters_present", "before": before,
                     "after": list(b["characters_present"]), "reason": "presence_widen_v1: the partner joins the two-shot"})
    return rows


_TURN_SIZES = (("ECU", "Extreme Close-up"), ("CU", "Close-up"), ("MCU", "Medium Close-up"))   # closest first
_TURN_BOOST = 1000   # scene_turn_v1: the turn beat outranks every other peak when the pass picks which close-up to keep


def _tighten_turn(beats: List[Dict[str, Any]], idx: List[int], t: int, cfg: DirectorPassConfig,
                  rows: List[Dict[str, Any]]) -> None:
    """scene_turn_v1: the turn beat takes the closest size the scene already uses on a person. The one place the pass
    tightens: only a Medium / Medium Close-up / Close-up single, never a frozen / staged / cutaway beat or an
    over-the-shoulder anchor. A neighbouring shot of the same person at that size gives it up to the turn; when it
    cannot (approved / staged), or an untouchable close-up elsewhere already is the scene's climax, nothing moves."""
    b = beats[t]
    if not _can_touch(b, cfg) or len(b.get("characters_present") or []) != 1:
        return
    if size_class(b.get("framing")) not in ("MS", "MCU", "CU") or _listener_anchor(b).get("mode") == "OTS_FOREGROUND":
        return
    people = [i for i in idx if i != t and beats[i].get("characters_present") and not beats[i].get("cutaway_type")]
    sizes = {size_class(beats[i].get("framing")) for i in people}
    found = next((row for row in _TURN_SIZES if row[0] in sizes), None)
    if found is None or TIGHTNESS[found[0]] <= tightness(b.get("framing")):
        return
    cls, target = found
    n = idx.index(t)
    near = set(idx[max(0, n - 1):n + 2])
    if cls in CLOSE and any(i not in near and size_class(beats[i].get("framing")) in CLOSE
                            and not _can_touch(beats[i], cfg) for i in people):
        return
    clash = [j for j in (t - 1, t + 1) if 0 <= j < len(beats) and _scene_key(beats[j]) == _scene_key(b)
             and _same_setup(b, beats[j]) and size_class(beats[j].get("framing")) == cls]
    before = b.get("framing")
    b["framing"] = target   # the neighbours are loosened against the size the turn is about to take
    looser = {j: _loosen(beats, j) if _can_touch(beats[j], cfg) else None for j in clash}
    b["framing"] = before
    if not all(looser.values()):
        return   # would cut to the same size of the same person
    for j, framing in looser.items():
        _set_framing(beats[j], framing, "scene turn: the neighbouring shot of the same person gives its size to the turn",
                     rows)
    if _set_framing(b, target, "scene turn: the closest size of the scene lands on the turn", rows, allow_tighten=True):
        b["lens_mm"] = FRAMING_LENS.get(target, 100 if cls == "ECU" else 85)


def _keep_climax_whole(beats: List[Dict[str, Any]], kept: List["_Fill"], turn_idx: set, cfg: DirectorPassConfig,
                       rows: List[Dict[str, Any]]) -> None:
    """scene_turn_v1: a fill that lands between two close-ups would make the climax two runs. The close-ups on the side
    without the turn are loosened; when one of them is approved / staged, a listener fill takes the close size."""
    def run_from(k: int, step: int, scene: str) -> List[int]:
        out: List[int] = []
        while 0 <= k < len(beats) and _scene_key(beats[k]) == scene and size_class(beats[k].get("framing")) in CLOSE:
            out.append(k)
            k += step
        return out

    for f in sorted(kept, key=lambda f: f.before_index):
        j = f.before_index
        if not 0 < j < len(beats) or _scene_key(beats[j - 1]) != _scene_key(beats[j]):
            continue
        left = run_from(j - 1, -1, _scene_key(beats[j]))
        right = run_from(j, 1, _scene_key(beats[j]))
        if not left or not right:
            continue
        lose = left if turn_idx.intersection(right) else right
        if not turn_idx.intersection(lose) and all(_can_touch(beats[k], cfg) for k in lose):
            for k in lose:
                framing = _loosen(beats, k)
                if framing:
                    _set_framing(beats[k], framing, "one climax close-up run per scene: the run ends at the inserted shot",
                                 rows)
        elif f.cls == "listener":
            f.beat["framing"], f.beat["lens_mm"] = "Close-up", 85


def _rebalance(beats: List[Dict[str, Any]], cast: _Cast, cfg: DirectorPassConfig,
               turns: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """`turns` (scene_turn_v1 only; None = off): the turn beat of each scene is tightened to the scene's closest size,
    wins every close-up / face-share / run choice, and the scene keeps one climax run of close-ups."""
    rows: List[Dict[str, Any]] = []
    turn_idx = {v["index"] for v in (turns or {}).values()}

    def peak(i: int, is_last: bool) -> int:
        return _peak_score(beats[i], is_last) + (_TURN_BOOST if i in turn_idx else 0)

    # 1. dialogue master first: an exchange that opens on a single opens on a two-shot instead
    for start, end in _runs(beats):
        lines = [i for i in range(start, end) if _is_dialogue(beats[i])]
        if len(lines) < 3 or len({_t(beats[i].get("speaker")) for i in lines}) < 2:
            continue
        first = lines[0]
        if any(size_class(beats[j].get("framing")) in OPEN for j in range(start, first + 1)):
            continue
        b = beats[first]
        if len(b.get("characters_present") or []) >= 2 and _can_touch(b, cfg):
            _set_framing(b, "Medium Two-Shot", "dialogue master first: geography before singles", rows)

    for scene, idx in _scenes(beats).items():
        last = idx[-1]
        if turns and scene in turns:
            _tighten_turn(beats, idx, turns[scene]["index"], cfg, rows)
        score = {i: peak(i, i == last) for i in idx}
        # 2. CU budget: keep the strongest peaks, loosen the rest
        cu = [i for i in idx if size_class(beats[i].get("framing")) in CLOSE]
        allowed = max(1, int(len(idx) * cfg.cu_share_max)) if len(idx) >= cfg.min_scene_beats_for_budget else 1
        if len(cu) > allowed:
            keep = set(sorted(cu, key=lambda i: (-score[i], i))[:allowed])
            for i in cu:
                if i not in keep and _can_touch(beats[i], cfg) and _loosen(beats, i):
                    _set_framing(beats[i], _loosen(beats, i),
                                 f"CU budget {allowed}/{len(idx)} in {scene}: close-up saved for stronger peaks", rows)
        if turns is not None:   # scene_turn_v1: one climax run of close-ups per scene (the turn's, else the strongest)
            pos = {i: n for n, i in enumerate(idx)}
            groups: List[List[int]] = []
            for i in idx:
                if size_class(beats[i].get("framing")) not in CLOSE:
                    continue
                if groups and pos[groups[-1][-1]] + 1 == pos[i]:
                    groups[-1].append(i)
                else:
                    groups.append([i])
            if groups:
                # an approved / staged close-up cannot be loosened, so its run has to be the one that stays
                climax = max(groups, key=lambda g: (
                    any(beats[i].get("beat_id") in cfg.frozen_beat_ids or bool(beats[i].get("staging")) for i in g),
                    max(score[i] for i in g), -g[0]))
                for g in (g for g in groups if g is not climax):
                    for i in g:
                        new_framing = _loosen(beats, i) if _can_touch(beats[i], cfg) else None
                        if new_framing:
                            _set_framing(beats[i], new_framing,
                                         f"one climax close-up run per scene in {scene}: the other close-ups are loosened",
                                         rows)
                keep_run = list(climax)
                while len(keep_run) > cfg.cu_run_max:   # shorten at an end here: the run limiter would split the run
                    ends = [i for i in (keep_run[0], keep_run[-1])
                            if i not in turn_idx and _can_touch(beats[i], cfg) and _loosen(beats, i)]
                    if not ends:
                        break
                    j = min(ends, key=lambda k: (score[k], k))
                    _set_framing(beats[j], _loosen(beats, j),
                                 f"climax close-up run over {cfg.cu_run_max} in {scene}", rows)
                    keep_run.remove(j)
        # 3. face share: loosen the weakest MCUs
        if len(idx) >= cfg.min_scene_beats_for_budget:
            limit = int(len(idx) * cfg.face_share_max)
            face = [i for i in idx if size_class(beats[i].get("framing")) in FACE]
            for i in sorted(face, key=lambda i: (score[i], i)):
                if len([j for j in idx if size_class(beats[j].get("framing")) in FACE]) <= limit:
                    break
                if i in turn_idx:
                    continue
                if size_class(beats[i].get("framing")) == "MCU" and _can_touch(beats[i], cfg) and _loosen(beats, i):
                    _set_framing(beats[i], _loosen(beats, i),
                                 f"face share over {int(cfg.face_share_max * 100)}% in {scene}", rows)
    # 4. runs: break CU runs > cu_run_max and tight runs > tight_run_max at the weakest shot
    for classes, limit, label in ((CLOSE, cfg.cu_run_max, "CU run"), (FACE, cfg.tight_run_max, "tight run")):
        for start, end in _runs(beats):
            changed = True
            while changed:
                changed = False
                run: List[int] = []
                for i in range(start, end + 1):
                    if i < end and size_class(beats[i].get("framing")) in classes:
                        run.append(i)
                        continue
                    if len(run) > limit:
                        free = [j for j in run if j not in turn_idx and _can_touch(beats[j], cfg) and _loosen(beats, j)]
                        cand = [j for j in run[1:-1] or run if j in free]
                        if not cand and turn_idx.intersection(run):
                            cand = free   # only the turn sits inside the run: take an end
                        if cand:
                            j = min(cand, key=lambda k: (peak(k, False), k))
                            _set_framing(beats[j], _loosen(beats, j), f"{label} over {limit}", rows)
                            changed = True
                            break
                    run = []
    return rows


def _dialogue_off_face(b: Dict[str, Any], chars: List[Dict[str, Any]], film_lead: Optional[str],
                       counts: Dict[str, int]) -> Optional[str]:
    """gap_g2_v1: why a dialogue beat cannot show the face of its shot lead (``shot_lead``, the face the gates check,
    speaking or not), so the strict face gate must not demand it; or None. Evidence only, never a guess: the lead's own
    shoulder in an OTS, the lead seen from behind, or a side-on camera on the lead. Never for a close framing (ECU /
    CU / MCU), a camera the framing gate has already restaged, or a beat that gate is going to restage."""
    from studio_face.characters import shot_lead
    from . import framing_gate as _fg   # private helpers of a module this one does not own; lazy, flag-on only

    if size_class(b.get("framing")) in ("ECU", "CU", "MCU"):
        return None
    lead = shot_lead(b, chars, film_lead, counts)
    if not lead:
        return None
    camera = _t(b.get("camera_angle"))
    if _fg._RESTAGED_RE.search(camera):
        return None   # the final camera shows the face, whatever the beat text still says
    if lead == film_lead and _fg.assess(b, film_lead, chars)["verdict"] == _fg.RESTAGE:
        return None   # the gate will turn the camera to the face; an unprovenanced false here would stop it
    present = [str(c) for c in b.get("characters_present") or []]
    names = _fg._names(lead, chars)
    name_re = "(?:" + "|".join(re.escape(n) for n in names) + ")"
    frame_text = " ".join(_t(b.get(k)) for k in ("framing", "camera_angle", "action_summary"))
    if size_class(b.get("framing")) == "OTS" and re.search(
            r"\bover (?:the )?" + name_re + r"'s (?:left |right )?shoulder\b", frame_text, re.I):
        return "OTS over the lead's own shoulder"
    if any(_fg._lead_back(t, lead, present, chars) for t in (_t(b.get("opening_state")), _t(b.get("action_summary")))):
        return "lead seen from behind"
    if _fg._SIDE_ON_RE.search(camera) and not any(n in camera.lower() for n in _fg._other_names(b, lead, chars)):
        return "side-on camera on the lead"
    return None


def _mark_lead_face(beats: List[Dict[str, Any]], bible: Optional[Dict[str, Any]] = None,
                    cast: Optional["_Cast"] = None) -> List[Dict[str, Any]]:
    """Wides / inserts / backs without a line: identity rides on costume + continuity, not the face. With gap_g2_v1 a
    dialogue beat whose framing cannot show its lead's face is marked too (``_dialogue_off_face``)."""
    rows = []
    g2 = bible is not None and cast is not None and gap_g2_enabled(bible)
    if g2:
        from studio_face.characters import human_counts, lead_character

        chars = [c for c in bible.get("characters") or [] if isinstance(c, dict)]
        film_lead, counts = lead_character(beats, chars, bible=bible), human_counts(beats, chars)
    for b in beats:
        if "lead_face_required" in b:
            continue
        if _is_dialogue(b):
            why = _dialogue_off_face(b, chars, film_lead, counts) if g2 else None
            if why:
                b["lead_face_required"] = False
                rows.append({"beat_id": b.get("beat_id"), "field": "lead_face_required", "before": None,
                             "after": False, "reason": f"dialogue, {why}: the lead's face is not shown"})
            continue
        size = size_class(b.get("framing"))
        back = re.search(r"\b(?:from behind|back to (?:the )?camera|walks? away|over (?:his|her|their) shoulder)\b",
                         _text(b), re.I)
        if size in WIDE or size == "INSERT" or back:
            b["lead_face_required"] = False
            rows.append({"beat_id": b.get("beat_id"), "field": "lead_face_required", "before": None,
                         "after": False, "reason": f"{size}{' from behind' if back else ''}: identity by costume"})
    return rows


# ------------------------------------------------------------------------------------------- gap fills

def _base_fill(anchor: Dict[str, Any], cls: str, n: int, cfg: DirectorPassConfig, *, framing: str,
               action: str, characters: List[str], reason: str, lead_face: bool,
               generability: Tuple[str, str], location: Optional[str] = None,
               series: Optional[str] = None) -> Dict[str, Any]:
    bid = f"{anchor.get('beat_id') or 'B'}__dp_{series or cls}{n}"
    sid = f"{anchor.get('shot_id') or bid}__dp_{series or cls}{n}"
    beat = {
        k: anchor[k] for k in ("chapter_id", "chapter_title", "scene_id", "location", "wardrobe_override")
        if k in anchor
    }
    if _SB_ON.get():
        beat.update({k: anchor[k] for k in ("is_flashback", "authored_scene_id") if k in anchor})
    if location and location != anchor.get("location"):
        beat["location"] = location
    else:
        # same place as the anchor: keep its time of day. Without it the compiler falls back to the location's
        # lighting_mood, which may name several conditions ("flat overcast daylight; warm porch bulb at night") and
        # gave a daylight arrival between two night shots (AP1 S505__dp_arrival1).
        beat.update({k: anchor[k] for k in ("lighting_mood", "color_mood", "time_of_day_lock") if anchor.get(k)})
    t0 = anchor.get("source_start_s")
    beat.update({
        "beat_id": bid, "shot_id": sid, "characters_present": characters, "speaker": None,
        "framing": framing, "lens_mm": FRAMING_LENS.get(framing, 50),
        "action_summary": action[:1].upper() + action[1:],
        "dialogue": None, "camera_motion": "static", "post_camera_motion": "static",
        "source_start_s": t0, "source_end_s": t0,
        "source_reference": "director_pass gap-fill (no source line)",
        "generability": {"level": generability[0], "reason": generability[1]},
        "lead_face_required": lead_face,
        "director_pass": {"inserted": True, "class": cls, "anchor_beat_id": anchor.get("beat_id"),
                          "reason": reason, "story_event": False, "new_dialogue": False},
    })
    trim = float(cfg.fill_trim_s.get(cls, 3.5))
    if cfg.request_10s:
        # opt-in project: every shot requests 10 s and the used window is the configured trim (no 4.5 clamp). A
        # listener / onlooker / prop insert is a short use by role, so it carries no authored duration (a `duration_s: 10`
        # on it would raise BEAT_DURATION_CLAMPED); the others are long uses of the 10 s clip.
        beat["target_trim_duration_s"] = trim
        if cls not in SHORT_USE_FILLS:
            beat["duration_s"] = 10
    else:
        # explicit short use (the compiler still requests a 10 s clip): T1 `long_shots` would otherwise read a bare short
        # trim as a legacy default (trim <= 4.5)
        beat["duration_s"], beat["target_trim_duration_s"] = 5, min(trim, 4.5)
    if cls == "establish" or cls == "time":
        beat["shot_role"] = "establishing"
    elif cls == "listener":
        beat["shot_role"], beat["cutaway_type"] = "reaction", "reaction"
    elif cls == "prop_insert":
        beat["shot_role"], beat["cutaway_type"] = "insert", "prop_insert"
    return beat


def _loc(bible: Dict[str, Any], loc_id: str) -> Dict[str, Any]:
    return next((l for l in bible.get("locations") or [] if isinstance(l, dict) and l.get("id") == loc_id), {})


def _first_sentence(text: str) -> str:
    text = _t(text)
    return re.split(r"(?<=[.;:])\s", text, 1)[0].rstrip(".;:") if text else ""


def _listener_in_scene(beats, blk_states, start: int, i: int, listener: str, scene: Optional[str] = None) -> bool:
    """The off-frame addressee of beat i is physically in the scene. Presence AT this beat: blocking presence (arrivals
    and exits) when on, else everyone shown so far in the run (never a later arrival); `scene` limits the run to the
    beats of that scene."""
    if blk_states and i < len(blk_states):
        in_scene = set(blk_states[i].get("present") or [])
    else:
        in_scene = {c for j in range(start, i + 1) if scene is None or _scene_key(beats[j]) == scene
                    for c in beats[j].get("characters_present") or []}
    return listener in in_scene


def _listener_fill_args(b, i: int, listener: str, spk_id: Optional[str], spk: str, cast: _Cast,
                        blk_states) -> Dict[str, Any]:
    """Framing / action of the silent listener shot for the line of beat i."""
    side = None
    if listener not in (b.get("characters_present") or []):   # off-frame addressee: keep its side
        marks = (blk_states[i].get("marks") if blk_states and i < len(blk_states) else None)
        side = _addressee_side(b, marks, listener)
    where = (f" from screen-{side}, eyes toward screen-{'left' if side == 'right' else 'right'} "
             f"where the speaker stands" if side else ", eyes on the speaker")
    rest = "a small shift of weight"
    if cast.persona:   # persona_v1 (WP-R): the listener's own reaction rule replaces the stock behaviour
        from . import persona as _persona
        tone = " ".join(str(b.get(k) or "") for k in ("subtext", "acting_note", "tone", "action_summary"))
        rest = _persona.reaction_rule(cast.by_id.get(listener), tone) or rest
    return dict(framing="Medium Shot",
                action=(f"{cast.name(listener)} listens to {cast.name(spk_id) if spk_id else 'the speaker'} "
                        f"without speaking{where}, mouth closed, {rest}."),
                characters=[listener], lead_face=True, generability=("GREEN", "silent listener, nothing held"))


# a line carried from elsewhere. Not "off-screen": that also names where an addressee in the room stands, and whether
# the listener is in the scene is checked on its own.
_TURN_REMOTE = re.compile(r"phone|remote|voice|video|\bPA\b|called", re.I)


def _plan_turn_reactions(beats, runs, turns, cast, blk_states, fills, add) -> None:
    """scene_turn_v1: the turn line of a scene that is spoken TO someone gets that person's silent reaction right
    after it, unless the reaction is already on screen (the listener is in the two-shot / OTS, the next beat is the
    listener alone, a listener fill is already planned there) or the line is a phone / off-screen one."""
    for scene, t in turns.items():
        i = t["index"]
        b = beats[i]
        if not _is_dialogue(b) or _TURN_REMOTE.search(_contract_mode(b)):
            continue
        spk = _t(b.get("speaker"))
        listener = _listener_of(b, cast, tokens=cast.addressee)
        if not listener:
            continue
        present = b.get("characters_present") or []
        if listener in present and size_class(b.get("framing")) in ("TWO", "OTS"):
            continue   # both faces are in the shot already
        start = next((s0 for s0, e0 in runs if s0 <= i < e0), i)
        if listener not in present and not _listener_in_scene(beats, blk_states, start, i, listener, scene):
            continue
        nxt = beats[i + 1] if i + 1 < len(beats) and _scene_key(beats[i + 1]) == scene else None
        if nxt is not None and not _is_dialogue(nxt) and list(nxt.get("characters_present") or []) == [listener]:
            continue   # the next shot is the listener alone
        if any(f.cls == "listener" and f.before_index == i + 1 and f.beat.get("characters_present") == [listener]
               for f in fills):   # a listener shot before the line is not the reaction to it
            continue
        spk_id = cast.resolve(spk)
        f = add("listener", i + 1, b,
                f"scene turn ({t['source']}): {cast.name(spk_id) if spk_id else spk or 'the speaker'} speaks to "
                f"{cast.name(listener)}; the reaction is shown", series="turn_listener",
                **_listener_fill_args(b, i, listener, spk_id or None, spk, cast, blk_states))
        f.turn = True
        f.beat["director_pass"]["scene_turn"] = True


def _plan_fills(beats, bible, cast, cfg, drafter, rejected) -> List[_Fill]:
    fills: List[_Fill] = []
    counter: Counter = Counter()
    blk_states: Optional[List[Dict[str, Any]]] = None
    if ((bible.get("world_rules") or {}).get("blocking_v1")) is True:   # only JSON true; off = nothing imported
        from . import blocking as _blocking
        blk_states = _blocking.resolve(bible, beats)
    lgraph = None
    if ((bible.get("world_rules") or {}).get("location_graph_v1")) is True:   # only JSON true; off = nothing imported
        from . import location_graph as _lg
        lgraph = _lg.load(bible)

    def add(cls, before, anchor, reason, **kw) -> _Fill:
        series = kw.get("series") or cls   # ids are numbered per (anchor, series)
        counter[(anchor.get("beat_id"), series)] += 1
        excerpt = kw.pop("source_excerpt", "")
        src = kw.pop("source_beat_id", "")
        f = _Fill(cls, before, anchor.get("beat_id"), reason,
                  _base_fill(anchor, cls, counter[(anchor.get("beat_id"), series)], cfg, reason=reason, **kw),
                  excerpt, src)
        if lgraph is not None and anchor.get("time_of_day"):  # location_graph_v1: a fill keeps its anchor's time
            f.beat.setdefault("time_of_day", anchor["time_of_day"])
        fills.append(f)
        return f

    runs = _runs(beats)
    need_est = {start: why for start, _, why in _needs_establishing(beats, runs)}
    travel: Dict[Tuple[str, str], str] = {}

    for k, (start, end) in enumerate(runs):
        first = beats[start]
        loc_id = _t(first.get("location"))
        loc = _loc(bible, loc_id)
        loc_name = _t(loc.get("name")) or loc_id
        # movement between places: a character leaves the previous run and opens this one
        prev = runs[k - 1] if k else None
        mover = None
        trip = None
        if prev and lgraph is not None:   # location_graph_v1: a mapped trip, any chapter: leave / road / arrive
            last_prev = beats[prev[1] - 1]
            pair = (_t(last_prev.get("location")), loc_id)
            trip = _lg.plan_trip(lgraph, bible, cast.name, last_prev, first, time_cue=bool(_time_cue(first)),
                                 shown_exit=bool(_EXIT.search(_t(last_prev.get("action_summary")))),
                                 shown_arrive=bool(_ARRIVE.search(_t(first.get("action_summary")))),
                                 fallback_direction=travel.get(pair) or (
                                     "right-to-left" if travel.get(pair[::-1]) == "left-to-right" else "left-to-right"))
            if trip and trip.get("direction"):
                travel[pair] = trip["direction"]
            for spec in (trip or {}).get("fills") or []:
                spec = dict(spec)
                cls_, at, why = spec.pop("cls"), spec.pop("at"), spec.pop("reason")
                anchor = last_prev if at == "from" else first
                f = add(cls_, start, anchor, why, **spec)
                if spec.get("location") and spec["location"] != _t(anchor.get("location")) and anchor.get("scene_id"):
                    # the road is its own scene: one scene never changes place (preprod LOCATION_JUMP)
                    f.beat["scene_id"] = f"{_t(anchor.get('scene_id'))}__{spec['location']}"
            if trip and trip["establishes"]:
                continue  # the arrive wide also establishes the place
        if trip is None and prev and _t(beats[prev[0]].get("chapter_id")) == _t(first.get("chapter_id")) \
                and not _time_cue(first):
            last_prev = beats[prev[1] - 1]
            shared = [c for c in first.get("characters_present") or [] if c in (last_prev.get("characters_present") or [])]
            same_scene = _scene_key(first) == _scene_key(last_prev)   # the FULL scene id, never a prefix
            new_place_line = _NEW_PLACE_LINE.match(_t(first.get("action_summary")))
            if shared and same_scene and not new_place_line \
                    and not _ARRIVE.search(_t(first.get("action_summary"))) \
                    and not _EXIT.search(_t(last_prev.get("action_summary"))):
                mover = shared[0]
        established = _established(beats, start, end, cfg.establish_window)
        if mover:
            from_loc = _t(beats[prev[0]].get("location"))
            from_name = _t(_loc(bible, from_loc).get("name")) or from_loc
            pair = (from_loc, loc_id)
            direction = (lgraph.direction(from_loc, loc_id) if lgraph is not None else None) or travel.get(pair) or (
                "right-to-left" if travel.get((loc_id, from_loc)) == "left-to-right" else "left-to-right")
            travel[pair] = direction
            enter_side = "left" if direction == "left-to-right" else "right"
            add("movement", start, first,
                f"{cast.name(mover)} is at {from_name} in one shot and at {loc_name} in the next with no "
                f"movement between; travel kept {direction}",
                framing="Wide Shot",
                action=(f"{cast.name(mover)} {'gets into' if _VEHICLE.search(loc_name) else 'walks into'} "
                        f"{loc_name} from screen-{enter_side}, moving {direction.replace('-', ' ')}, seen full "
                        f"figure from a distance."),
                characters=[mover], lead_face=False, generability=("GREEN", "walk in a wide, no prop handling"))
            continue  # the movement wide also establishes the place
        if start in need_est and not established:
            why = need_est[start]
            time_cue = _time_cue(first)
            cls = "time" if time_cue else "establish"
            look = _first_sentence(loc.get("look_verbatim")) or loc_name
            light = _t(loc.get("lighting_mood"))
            when = f", {time_cue.group(0).lower()}" if time_cue else ""
            add(cls, start, first, f"{loc_name}: {why}; the scene opens on a single with no geography",
                framing="Wide Establishing Shot",
                action=(f"Establishing view of {loc_name}{when}: {look}"
                        f"{'; ' + light if light else ''}. No lead character in frame."),
                characters=[], lead_face=False, generability=("GREEN", "empty set, no people, no prop handling"))

        # arrivals: a character joins mid-run without being shown arriving
        recent = set()
        here = (loc_id, _t(first.get("chapter_id")))
        for r in runs[:k]:   # anyone already seen at this place in this chapter is not arriving
            if (_t(beats[r[0]].get("location")), _t(beats[r[0]].get("chapter_id"))) == here:
                for j in range(*r):
                    recent.update(beats[j].get("characters_present") or [])
                    recent.update(cid for _, cid in cast.mentioned(_text(beats[j])))
        for r in runs[max(0, k - 2):k]:
            for j in range(*r):
                recent.update(beats[j].get("characters_present") or [])
        present_so_far = set(first.get("characters_present") or [])
        present_so_far.update(cid for _, cid in cast.mentioned(_text(first)))
        for i in range(start + 1, end):
            b = beats[i]
            for cid in b.get("characters_present") or []:
                if cid in present_so_far or cid in recent:
                    continue
                if _ARRIVE.search(_t(b.get("action_summary"))):
                    continue   # the beat already shows the arrival
                mode = _contract_mode(b)
                if re.search(r"phone|remote|voice|video|\bPA\b|called|off-screen", mode, re.I):
                    continue   # heard from elsewhere, not walking in
                add("arrival", i, b, f"{cast.name(cid)} appears mid-scene without being shown arriving",
                    framing="Wide Shot",
                    # the fill frames the arriver alone: "the others" made the model invent an extra person
                    action=f"{cast.name(cid)} walks into {loc_name} alone and stops, looking ahead.",
                    characters=[cid], lead_face=False, generability=("GREEN", "walk in a wide"))
            present_so_far.update(b.get("characters_present") or [])
            present_so_far.update(cid for _, cid in cast.mentioned(_text(b)))

        # listener during a long run of lines from one speaker
        same, prev_spk = 0, None
        for i in range(start, end):
            b = beats[i]
            if not _is_dialogue(b):
                if prev_spk and _listener_shown(b, prev_spk, cast):
                    same, prev_spk = 0, None
                continue
            spk = _t(b.get("speaker"))
            same = same + 1 if spk == prev_spk else 1
            prev_spk = spk
            if same == cfg.monologue_run:
                listener = _listener_of(b, cast, tokens=((bible.get("world_rules") or {}).get("addressee_v1")) is True)
                if listener and listener not in (b.get("characters_present") or []):
                    # an off-frame addressee is shot only when the scene has them physically there (a line to
                    # someone never in the scene - a phone call, a name in the air - gets no listener shot).
                    listener = listener if _listener_in_scene(beats, blk_states, start, i, listener) else None
                if listener:
                    spk_id = cast.resolve(spk)
                    add("listener", i, b,
                        f"{same} lines in a row from {cast.name(spk_id) if spk_id else spk}; the listener is "
                        f"never seen taking them in",
                        **_listener_fill_args(b, i, listener, spk_id or None, spk, cast, blk_states))
                    same, prev_spk = 0, None

    groups: List[Tuple[int, set]] = []
    if blk_states and gap_g2_enabled(bible):   # gap_g2_v1 (S11): a group shot for 3+ people; a bridge it covers is skipped
        groups = _plan_groups(beats, blk_states, bible, cast, add)
    if blk_states:
        _plan_bridges(beats, runs, blk_states, bible, cast, add, groups)
    chain_props = _ledger(bible) if chain_fill_enabled(bible) else None   # None = off
    _plan_chain_fills(beats, cast, cfg, drafter, rejected, add, chain_props, story_fields_enabled(bible))
    _plan_onlookers(beats, runs, bible, add)
    _plan_prop_inserts(beats, bible, add)
    if chain_props:   # after the older planners: a result insert never renumbers the id of another fill
        _plan_result_fills(beats, chain_props, cast, cfg, fills, add)
    if setup_fill_enabled(bible):   # setup_fill_v1; after the older planners, ids follow the content (series)
        _plan_setup_fills(beats, cast, fills, rejected, add)
    if scene_turn_enabled(bible):   # last: a turn reaction never renumbers the id of another fill
        _plan_turn_reactions(beats, runs, scene_turns(beats), cast, blk_states, fills, add)
    return fills


def _plan_chain_fills(beats, cast, cfg, drafter, rejected, add, props=None, story=False) -> None:
    for start, end in _runs_by_scene(beats):
        for i in range(start, end):
            b = beats[i]
            text = _t(b.get("action_summary"))
            window_before = [_t(beats[j].get("action_summary")) for j in range(max(start, i - 3), i)]
            for verb, past, s0, s1 in _finished_actions(text):
                if any(verb in _shown_actions(t) for t in window_before):
                    continue
                clause_end = re.search(r"[.;]", text[s1:])
                rest = text[s1:s1 + clause_end.start()] if clause_end else text[s1:]
                ments = [cid for pos, cid in cast.mentioned(text[:s0])]
                actor = ments[-1] if ments else None
                if not actor or not _DETERMINER_START.match(rest):
                    rejected.append({"class": "chain_step", "anchor_beat_id": b.get("beat_id"),
                                     "reason": f"'{past}': actor or object not found in the text"})
                    continue
                excerpt = text[s0:s1 + len(rest)].strip()
                action = f"{cast.name(actor)} {_verb_present(verb)}{rest.rstrip(',')}."
                add("chain_step", i, b,
                    f"'{excerpt}' shows only the result; the action is shown first (cause -> action -> result)",
                    framing="Medium Wide Shot", action=action, characters=[actor], lead_face=False,
                    generability=("AMBER", "hand action on a prop; framed medium wide so hands stay small"),
                    source_excerpt=excerpt, source_beat_id=b.get("beat_id"))
            if _SETUP.search(text) and not _shown_actions(text):
                later = [beats[j] for j in range(i + 1, min(end, i + 3))]
                if any(_shown_actions(_t(x.get("action_summary"))) for x in later):
                    continue
                reached = _reached_prop(beats, i, start, end, props, cast) if props else None   # chain_fill_v1
                if reached:
                    actor, prop, excerpt = reached
                    f = add("chain_step", i + 1, b,
                            f"'{excerpt}' is never completed on screen; the action is shown",
                            series=f"reach_{_slug(actor)}_{_slug(prop.get('id'))}_",   # id follows the content
                            framing="Medium Wide Shot",
                            action=f"{cast.name(actor)} takes hold of {_the(_t(prop.get('name')))}.",
                            characters=[actor], lead_face=False,
                            generability=("AMBER", "hand action on a prop; framed medium wide so hands stay small"),
                            source_excerpt=excerpt, source_beat_id=b.get("beat_id"))
                    f.trailing = True
                    continue
                if not (cfg.use_drafter and drafter):
                    rejected.append({"class": "chain_step", "anchor_beat_id": b.get("beat_id"),
                                     "reason": "setup without action: no rule can name the missing step "
                                               "(drafter off)"})
                    continue
                context = {"kind": "chain_gap", "setup_beat": b, "following": later, "scene_beats": beats[start:end]}
                if story:   # a1_fields_v1: what the scene turns, so the drafted step serves it
                    context["value_shift"] = b.get("value_shift")
                draft = drafter(context)
                ok, why = _check_draft(draft, beats)
                if not ok:
                    rejected.append({"class": "chain_step", "anchor_beat_id": b.get("beat_id"),
                                     "reason": f"draft rejected: {why}"})
                    continue
                actor = cast.resolve(draft["action_summary"]) or (b.get("characters_present") or [None])[0]
                add("chain_step", i + 1, b,
                    f"setup without action: the missing step is shown (drafted, grounded in "
                    f"{draft['source_beat_id']})",
                    framing="Medium Wide Shot", action=draft["action_summary"].strip(),
                    characters=[actor] if actor else [], lead_face=False,
                    generability=("AMBER", "drafted chain step; review before stills"),
                    source_excerpt=draft["source_excerpt"], source_beat_id=draft["source_beat_id"])


_KICK_VERBS = frozenset({"kick"})


def _who(cast, cid: str) -> str:
    """The name a fill sentence uses: ``cast.name`` unless it is a dangling possessive ("Bryce's" for "Bryce's Student")."""
    n = cast.name(cid)
    return _t((cast.by_id.get(cid) or {}).get("name")) or n if n.endswith("'s") else n


def _contact_target(text: str, verb: str, present: List[str], cast) -> Optional[Tuple[str, str]]:
    """(actor id, target id) when ``verb`` is a finite contact verb of one present character acting on another present
    character in the same clause ("Bryce rips the towel off Andre's shoulder"); None for an object, a noun use ("dust
    kicking up", "tears on her face", "a gavel strike") or a target who is not in the shot."""
    for m in re.finditer(rf"\b{verb}(?:s|es)?\b", text, flags=re.I):
        clause = text[m.end():]
        end = re.search(r"[.;]", clause)
        clause = clause[:end.start()] if end else clause
        head = re.split(r"[.;]", text[:m.start()])[-1]
        # the actor is named in the same comma clause as the verb ("..., tears on her face" has no subject of its own)
        who = cast.last_mention(head.rsplit(",", 1)[-1])
        if not who or who[1] not in present:
            continue
        actor = who[1]
        target = next((cid for _, cid in cast.mentioned(clause) if cid != actor and cid in present), None)
        if target:
            return actor, target
    return None


def _plan_setup_fills(beats, cast, fills, rejected, add) -> None:
    """setup_fill_v1 (needs chain_fill_v1): CHAIN_ACTION_WITHOUT_SETUP has no model to ask, so the approach is written
    from the beat itself: one shot directly before a contact verb (grab / rip / slap / push / kick ...) with the actor
    closing the distance to the person it lands on. Nothing here invents story: the two people and the verb are the
    beat's own; the fill shows only the step before. The text carries the `closes the distance` setup cue, so the check
    clears."""
    for start, end in _runs_by_scene(beats):
        for i in range(start, end):
            b = beats[i]
            if _fill_class(b):
                continue
            text = _t(b.get("action_summary"))
            if _SETUP.search(text) or (i > start and _SETUP.search(_t(beats[i - 1].get("action_summary")))):
                continue
            if any(f.before_index == i and f.cls == "chain_step" for f in fills):
                continue   # a chain step already opens this cut
            present = [str(c) for c in b.get("characters_present") or []]
            for verb in _shown_actions(text):
                if verb not in _CONTACT_VERBS:
                    continue
                pair = _contact_target(text, verb, present, cast)
                if not pair:
                    rejected.append({"class": "chain_step", "anchor_beat_id": b.get("beat_id"),
                                     "reason": f"'{verb}' has no person on both ends of the contact; no approach written"})
                    continue
                actor, target = pair
                step = ("sets the weight on the back foot" if verb in _KICK_VERBS else "one hand drawing back")
                joiner = " and " if verb in _KICK_VERBS else ", "
                add("chain_step", i, b, f"'{verb}' with no approach shown before it; the approach is shown",
                    series=f"setup_{verb}_",   # id follows the content
                    framing="Medium Wide Shot",
                    action=f"{_who(cast, actor)} closes the distance to {_who(cast, target)}{joiner}{step}.",
                    characters=[actor, target], lead_face=False,
                    generability=("AMBER", "approach before a contact; framed medium wide so hands stay small"),
                    source_excerpt=verb, source_beat_id=b.get("beat_id"))
                break


def _plan_result_fills(beats, props, cast, cfg, fills, add) -> None:
    """chain_fill_v1: a ledger prop is thrown / dropped / broken and neither the next shots nor the rest of the beat
    show what became of it: one insert of the object directly after the action. A landing needs the props ledger to
    name the resting place right after the action; a smashed or broken object needs no place."""
    for start, end in _runs_by_scene(beats):
        for i in range(start, end):
            b = beats[i]
            text = _t(b.get("action_summary"))
            later = [_t(beats[j].get("action_summary")) for j in range(i + 1, min(end, i + 4))]
            if any(f.cls == "prop_insert" and f.before_index == i + 1 for f in fills):
                continue   # one object insert per cut
            for verb in _shown_actions(text):
                # a spill leaves the liquid, not the ledger object, so it gets no insert
                released = (_released_prop(text, verb, props, cast)
                            if verb in _RELEASE_VERBS - {"spill"} and _result_missing(beats, i, end, verb) else None)
                if not released:
                    continue
                prop, excerpt = released
                rest = text.split(excerpt, 1)[-1]
                if _HEDGED.search(rest):
                    continue   # the rest of the beat qualifies it
                after = " ".join([rest] + later).lower()
                if _AFTERMATH.search(after) or any(re.search(rf"\b{re.escape(w)}\b", after) for w in _prop_words(prop)):
                    continue   # seen or handled again: the result may be on screen, or differ
                name = _the(_t(prop.get("name")))
                head = _head_noun(_t(prop.get("name")))
                plural = head.endswith("s") and not head.endswith("ss")
                # only the state right after the action: a later one may follow from events in between
                tracking = prop.get("state_tracking") or {}
                state = _t(tracking.get(beats[i + 1].get("beat_id"))) if i + 1 < end else ""
                state = re.sub(r"^gone\b[,;]?\s*", "", state, flags=re.I)
                if _IN_SOMEONES_HAND.search(state):
                    continue   # the ledger says someone has it right after: no object left lying
                if verb in ("smash", "break"):
                    result = f"{name} {'lie' if plural else 'lies'} broken"
                elif _PLACE_STATE.match(state) and not _IN_MOTION.search(state):
                    result = f"{name} {'land' if plural else 'lands'}, {state.rstrip('.')}"
                else:
                    continue   # no resting place in the ledger: it may have been caught or still be moving
                f = add("chain_step", i + 1, b, f"'{excerpt}' has no visible result; the object is shown",
                        series=f"result_{verb}_{_slug(prop.get('id'))}_",   # id follows the content
                        framing="Insert Shot",
                        action=f"Insert: {result}. Framed tight on the object; no hands, no face in frame.",
                        characters=[], lead_face=False, generability=("GREEN", "object alone at rest"),
                        source_excerpt=excerpt, source_beat_id=b.get("beat_id"))
                f.trailing = True
                f.beat["shot_role"], f.beat["cutaway_type"] = "insert", "prop_insert"
                if cfg.request_10s:
                    f.beat.pop("duration_s", None)   # an insert is a short use by role (see _base_fill)
                break


def _check_draft(draft: Any, beats: List[Dict[str, Any]]) -> Tuple[bool, str]:
    if not isinstance(draft, dict):
        return False, "no draft"
    for key in ("action_summary", "source_excerpt", "source_beat_id"):
        if not _t(draft.get(key)):
            return False, f"missing {key}"
    if _t(draft.get("dialogue")) or _t(draft.get("narration")):
        return False, "a gap-fill may not carry a line"
    src = next((b for b in beats if b.get("beat_id") == draft["source_beat_id"]), None)
    if not src:
        return False, "source beat not found"
    haystack = " ".join(_t(src.get(k)) for k in ("action_summary", "dialogue", "narration"))
    if draft["source_excerpt"] not in haystack:
        return False, "excerpt is not an exact substring of the source beat"
    return True, ""


_SINGLE_TIERS = ("tight", "medium", "ots")


def _single_subject(b: Dict[str, Any], cast: _Cast) -> Optional[str]:
    """The one character a dialogue single frames (None = not a single)."""
    from . import blocking as _blocking

    present = [str(c) for c in b.get("characters_present") or []]
    if len(present) > 1 or _blocking.tier(b.get("framing")) not in _SINGLE_TIERS:
        return None
    return present[0] if present else cast.resolve(_t(b.get("speaker")))


def _plan_bridges(beats, runs, blk_states, bible, cast, add, groups=()) -> None:
    """blocking_v1 only: two consecutive dialogue singles of different speakers on opposite sides of the line, with
    no shot earlier in the run that shows both of them together (a wide shows everyone present; a two-shot / OTS
    its own cast), get one bridge two-shot at the cut between them - the geography the cut across the line needs.
    At most one bridge per run (the first pair that lacks one); the fill cap still applies."""
    from . import blocking as _blocking

    for start, end in runs:
        for i in range(start, end - 1):
            a, b = beats[i], beats[i + 1]
            if not (_is_dialogue(a) and _is_dialogue(b)) or _is_remote(a) or _is_remote(b):
                continue   # a phone / video / off-screen line has no partner to stand beside
            ca, cb = _single_subject(a, cast), _single_subject(b, cast)
            if not ca or not cb or ca == cb:
                continue
            # both sides at the cut (the state the bridge is inserted into), not where speaker A started beat i
            marks = blk_states[i + 1].get("marks") or {}
            sa = (marks.get(ca) or {}).get("side")
            sb = (marks.get(cb) or {}).get("side")
            if not sa or not sb or sa == sb:
                continue
            if not {ca, cb} <= set(blk_states[i + 1].get("present") or []):
                continue   # not in the scene together at the cut (one left): nothing to bridge

            def shows_both(j: int) -> bool:
                t = _blocking.tier(beats[j].get("framing"))
                if t == "wide":
                    return {ca, cb} <= set(blk_states[j].get("present") or [])
                return t in ("two", "ots") and {ca, cb} <= set(beats[j].get("characters_present") or [])

            if any(shows_both(j) for j in range(start, i + 1)):
                continue   # this pair already has its geography; a later pair may not
            if any(start < bi <= i + 1 and {ca, cb} <= who for bi, who in groups):
                continue   # a planned group shot (gap_g2_v1) at or before the cut shows both
            left, right = (ca, cb) if sa == "left" else (cb, ca)
            # at the cut itself: after any arrival fill of the second speaker (same slot, arrival ranks first)
            add("bridge", i + 1, b,
                f"dialogue cuts from {cast.name(ca)} (screen-{sa}) to {cast.name(cb)} (screen-{sb}) across the line "
                f"with no two-shot of them together in the scene",
                framing="Medium Two-Shot",
                action=(f"{cast.name(left)} on screen-left and {cast.name(right)} on screen-right face each other "
                        f"mid-conversation, neither speaking, both in frame."),
                characters=[left, right], lead_face=False,
                generability=("GREEN", "two people facing each other, nothing held"))
            break


def _plan_groups(beats, blk_states, bible, cast, add) -> List[Tuple[int, set]]:
    """gap_g2_v1 (S11): one Wide Group Shot after the first beat of a scene + strand that ends with 3+ people, when no
    wide / 3-person shot follows it; cast and sides are those the beat ends on. The cast is capped (the video cast cap);
    the rest stay off frame. Returns [(before_index, cast set)] so the bridge planner does not repeat the geography."""
    from . import blocking as _blocking

    planned: List[Tuple[int, set]] = []
    for row in _blocking.group_gaps(bible, beats, blk_states):
        t = row["index"]
        anchor = beats[t]
        who = row["present"][:_blocking.GROUP_CAST_MAX]
        sides = {c: (row["marks"].get(c) or {}).get("side") for c in who}
        parts = [f"{cast.name(c)} {'on screen-' + sides[c] if sides[c] else 'in frame'}" for c in who]
        add("group", t + 1, anchor,
                f"{len(row['present'])} people are in the scene and no wide shot shows them together",
                framing="Wide Group Shot",
                action=(f"The group together in one frame: {', '.join(parts)}. All in frame, nobody speaking."),
                characters=who, lead_face=False,
                generability=("GREEN", "everyone in frame, none speaking, nothing held"))
        planned.append((t + 1, set(who)))
    return planned


def _plan_onlookers(beats, runs, bible, add) -> None:
    for start, end in runs:
        crowd_here = any(_CROWD.search(_text(beats[j])) for j in range(start, end))
        if not crowd_here:
            continue
        for i in range(start, end):
            b = beats[i]
            text = _t(b.get("action_summary"))
            if not (_SETUP.search(text) and re.search(r"\b(?:lung|shov|push|grab|slap|yell|shout|scream)\w*", text, re.I)):
                continue
            nxt = beats[i + 1:i + 3]
            if any(size_class(x.get("framing")) in ("TWO", "WS", "EWS") and _CROWD.search(_text(x)) for x in nxt):
                continue
            m = _CROWD.search(" ".join(_text(beats[j]) for j in range(start, end)))
            who = m.group(0) if m else "onlookers"
            who = re.sub(r"^the ", "", who)
            loc_name = _t(_loc(bible, _t(b.get("location"))).get("name")) or "the room"
            add("onlooker", i + 1, b, "a physical confrontation in front of a crowd with no crowd reaction after it",
                framing="Wide Group Shot",
                action=f"Around {loc_name}, the {who} turn toward the commotion and fall silent; nobody moves.",
                characters=[], lead_face=False, generability=("GREEN", "group reaction, no lead, nothing held"))


def _plan_prop_inserts(beats, bible, add) -> None:
    props = [p for p in bible.get("props_ledger") or [] if isinstance(p, dict) and p.get("id")]
    for start, end in _runs(beats):
        for i in range(start, end):
            b = beats[i]
            if not _is_dialogue(b):
                continue
            line = _t(b.get("dialogue")).lower()
            for p in props:
                words = [_t(p.get("name")).lower()] + [str(k).lower() for k in p.get("keywords") or []]
                if not any(w and re.search(rf"\b{re.escape(w)}\b", line) for w in words):
                    continue
                near = range(max(start, i - 2), min(end, i + 3))
                if any(_is_silent(beats[j]) and any(w and w in _t(beats[j].get("action_summary")).lower()
                                                     for w in words) for j in near):
                    continue
                tracking = p.get("state_tracking") or {}
                state = next((tracking[beats[j].get("beat_id")] for j in range(i, start - 1, -1)
                              if beats[j].get("beat_id") in tracking), "")
                if not state:
                    continue  # no known resting place: an insert would invent one
                add("prop_insert", i + 1, b, f"the line names the {p.get('name')} but it is never shown",
                    framing="Insert Shot",
                    action=f"Insert: {state}. Framed tight on the object; no hands, no face in frame.",
                    characters=[], lead_face=False, generability=("GREEN", "object alone at rest"))


def _inherit_strand(beats: List[Dict[str, Any]]) -> None:
    """gap_g2_v1: an inserted shot stays on its anchor's authored ``strand`` (same place only), so it never opens or
    pollutes another strand of the scene."""
    authored = {str(b.get("beat_id")): b for b in beats if not (b.get("director_pass") or {}).get("inserted")}
    for b in beats:
        mark = b.get("director_pass") or {}
        a = authored.get(str(mark.get("anchor_beat_id"))) if mark.get("inserted") else None
        if a is not None and "strand" in a and b.get("location") == a.get("location"):
            b["strand"] = a["strand"]


def _merge(source: List[Dict[str, Any]], fills: List[_Fill], cfg: DirectorPassConfig) -> List[Dict[str, Any]]:
    by_index: Dict[int, List[_Fill]] = {}
    for f in fills:
        by_index.setdefault(f.before_index, []).append(f)
    rank = _fill_rank()
    order_in_slot = {"travel": -1, "time": 0, "establish": 0, "movement": 1, "arrival": 2, "bridge": 2,
                     "group": 2, "chain_step": 3,
                     "listener": 4, "onlooker": 5, "prop_insert": 6}
    out: List[Dict[str, Any]] = []
    for i in range(len(source) + 1):
        # a scene-turn reaction follows its line directly: before the next scene's establishing shot
        for f in sorted(by_index.get(i, []), key=lambda f: (-3 if f.trailing else -2 if f.turn else order_in_slot[f.cls],
                                                            rank[f.cls])):
            out.append(f.beat)
        if i < len(source):
            out.append(source[i])
    for n, b in enumerate(out, 1):
        b["order"] = n
    return out


# ----------------------------------------------------------------------------- long lines (line_split_v1)

LINE_SPLIT_KEY = "line_split"   # on a split source beat: {"full_dialogue", "parts"}


def _restore_split_lines(source: List[Dict[str, Any]]) -> frozenset:
    """Give every split source beat (a frozen one comes back as it was directed) its whole line again; returns the ids
    of those beats."""
    done = set()
    for b in source:
        mark = b.pop(LINE_SPLIT_KEY, None)
        if isinstance(mark, dict) and _t(mark.get("full_dialogue")):
            b["dialogue"] = mark["full_dialogue"]
            done.add(str(b.get("beat_id")))
    return frozenset(done)


def _line_parts(b: Dict[str, Any], cfg: DirectorPassConfig) -> Optional[List[str]]:
    """None when the line fits its clip. Otherwise the parts: the first one fits what the clip has left after the beat's
    `pre_action`, each later one a whole clip. [] when no split keeps every word and fits."""
    from . import dialogue_budget   # local imports: both modules sit above this one
    from .screenplay_compiler import ScreenplayCompiler
    from .script_ingestor import ScriptIngestor
    line = _t(b.get("dialogue"))
    room = dialogue_budget.CLIP_S - ScreenplayCompiler.pre_action_plan(b, cfg.request_10s)[0]

    def fits(text: str, clip_s: float) -> bool:
        return ScreenplayCompiler.estimate_dialogue_timing(text, clip_s)["status"] == "FITS"

    if not line or fits(line, room):
        return None
    cleaned = re.sub(r"\s+", " ", line).strip('"“”')
    head = (ScriptIngestor._split_long_dialogue(cleaned, room) or [""])[0]
    rest = cleaned[len(head):].strip()
    parts = [head] + (ScriptIngestor._split_long_dialogue(rest) if rest else [])
    whole = " ".join(parts).split() == cleaned.split()
    ok = len(parts) > 1 and whole and fits(head, room) and all(fits(p, dialogue_budget.CLIP_S) for p in parts[1:])
    return parts if ok else []


def _split_listener(b, i: int, source, runs, cast: _Cast, blk_states) -> Optional[str]:
    """The on-screen listener of a split line: its addressee, a character of the bible who is physically there. None for
    a remote (phone / voice) line, a line to nobody and an addressee who is not in the scene."""
    if _TURN_REMOTE.search(_contract_mode(b)):
        return None
    listener = _listener_of(b, cast, tokens=cast.addressee)
    if not listener or listener not in cast.by_id or listener == cast.resolve(_t(b.get("speaker"))):
        return None
    if listener in [str(c) for c in (b.get("blocking") or {}).get("exits") or []]:
        return None   # leaves at the end of this beat: not there for the rest of the line
    if listener in (b.get("characters_present") or []):
        return listener
    start = next((s0 for s0, e0 in runs if s0 <= i < e0), i)
    return listener if _listener_in_scene(source, blk_states, start, i, listener, _scene_key(b)) else None


def _split_beat(anchor, i: int, n: int, part: str, listener: Optional[str], cast: _Cast, cfg: DirectorPassConfig,
                blk_states) -> Dict[str, Any]:
    """The shot that carries part `n + 1` of a split line: the listener on camera with the speaker's voice over them
    (`on_camera_listener`), else the speaker going on, never tighter than before."""
    speaker = _t(anchor.get("speaker"))
    spk_id = cast.resolve(speaker)
    reason = f"line too long for one clip: part {n + 1} of {speaker or 'the speaker'}'s line"
    if listener:
        args = _listener_fill_args(anchor, i, listener, spk_id, speaker, cast, blk_states)
    else:
        framing = anchor.get("framing") or "Medium Shot"
        args = dict(framing="Medium Shot" if tightness(framing) > TIGHTNESS["MS"] else framing,
                    action=f"{cast.name(spk_id) if spk_id else speaker or 'The speaker'} keeps talking, same place "
                           f"and posture.",
                    characters=[c for c in anchor.get("characters_present") or []
                                if c not in [str(x) for x in (anchor.get("blocking") or {}).get("exits") or []]],
                    lead_face=True, generability=("GREEN", "same set-up as the line it continues"))
    beat = _base_fill(anchor, "line_split", n, cfg, reason=reason, series="split", **args)
    for key in ("duration_s", "target_trim_duration_s"):   # the line sets the length, as on any dialogue shot
        beat.pop(key, None)
    keys = ("subtext", "tone", "time_of_day", "is_flashback", "addressee", "addressee_side", "listener_side",
            "prop_source_beat_id")
    if not listener:   # same set-up as the anchor: its contract and gaze still hold
        keys += ("contract", "listener_anchor", "gaze")
    beat.update({k: copy.deepcopy(anchor[k]) for k in keys if k in anchor})
    beat.update({"speaker": anchor.get("speaker"), "dialogue": part,
                 "source_end_s": anchor.get("source_end_s", anchor.get("source_start_s"))})
    beat["director_pass"]["line_part"] = n + 1
    if listener:
        beat.pop("wardrobe_override", None)   # it dresses the speaker, not the listener
        beat["on_camera_listener"] = listener
        beat["addressee"] = listener
    return beat


def _split_long_lines(out, source, bible, cast: _Cast, cfg: DirectorPassConfig, split_before: frozenset,
                      added: List[Dict[str, Any]], rejected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Split every over-long line in place and put the shots of the later parts right after it. A beat with a take is
    never newly split, and one that was already split stays split whatever the flag says now."""
    blk_states: Optional[List[Dict[str, Any]]] = None
    if ((bible.get("world_rules") or {}).get("blocking_v1")) is True:   # only JSON true; off = nothing imported
        from . import blocking as _blocking
        blk_states = _blocking.resolve(bible, source)
    runs = _runs(source)
    index = {str(b.get("beat_id")): i for i, b in enumerate(source)}
    on = line_split_enabled(bible)
    result: List[Dict[str, Any]] = []
    for b in out:
        result.append(b)
        bid = str(b.get("beat_id"))
        if (b.get("director_pass") or {}).get("inserted") or not _is_dialogue(b):
            continue
        taken = bid in cfg.take_beat_ids
        if not (bid in split_before if taken else on):
            if not (taken and on and _line_parts(b, cfg) is not None):
                continue
            rejected.append({"class": "line_split", "anchor_beat_id": bid,
                             "reason": "line too long, but the beat has a take: left whole"})
            continue
        parts = _line_parts(b, cfg)
        if parts is None:
            continue
        if not parts:
            rejected.append({"class": "line_split", "anchor_beat_id": bid,
                             "reason": "line too long and no split keeps every word and fits"})
            continue
        i = index[bid]
        listener = _split_listener(b, i, source, runs, cast, blk_states)
        extra = [_split_beat(b, i, n, part, listener, cast, cfg, blk_states) for n, part in enumerate(parts[1:], 1)]
        b[LINE_SPLIT_KEY] = {"full_dialogue": b["dialogue"], "parts": len(parts)}
        b["dialogue"] = parts[0]
        result.extend(extra)
        added.extend({"beat_id": x["beat_id"], "class": "line_split", "anchor_beat_id": bid, "framing": x["framing"],
                      "action_summary": x["action_summary"], "reason": x["director_pass"]["reason"]} for x in extra)
    for n, b in enumerate(result, 1):
        b["order"] = n
    position = {str(b.get("beat_id")): n for n, b in enumerate(result)}
    added.sort(key=lambda a: position[str(a["beat_id"])])
    return result


# --------------------------------------------------------------------------------------------- CLI

def summary_lines(report: Dict[str, Any]) -> List[str]:
    sb, sa = report["stats_before"], report["stats_after"]
    by_class = Counter(a["class"] for a in report["added"])
    fb = Counter(f["code"] for f in report["findings_before"])
    fa = Counter(f["code"] for f in report["findings_after"])
    lines = [
        f"shots {sb['shots']} -> {sa['shots']} (added {len(report['added'])}, fill ratio {report['fill_ratio']})",
        f"histogram before {sb['histogram']}",
        f"histogram after  {sa['histogram']}",
        f"cu_share {sb['cu_share']} -> {sa['cu_share']}; face_share {sb['face_share']} -> {sa['face_share']}; "
        f"max CU run {sb['max_cu_run']} -> {sa['max_cu_run']}",
        f"added by class {dict(by_class)}",
        f"framing adjusted {sum(1 for a in report['adjusted'] if a['field'] == 'framing')}; "
        f"lead_face_required=false marked {sum(1 for a in report['adjusted'] if a['field'] == 'lead_face_required')}",
        f"findings before {dict(fb)}",
        f"findings after  {dict(fa)}",
    ]
    return lines


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="T5 director pass (dry run): beats -> directed beats + report")
    ap.add_argument("--beats", required=True, type=Path)
    ap.add_argument("--bible", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path, help="directed beats JSON (never the input file)")
    ap.add_argument("--report", type=Path, help="full report JSON")
    ap.add_argument("--max-fill-ratio", type=float, default=0.25)
    ap.add_argument("--no-adjust", action="store_true")
    ap.add_argument("--no-fill", action="store_true")
    args = ap.parse_args(argv)
    if args.out.resolve() == args.beats.resolve() or (args.report and args.report.resolve() == args.beats.resolve()):
        print("ERROR: --out/--report must not overwrite --beats", file=sys.stderr)
        return 2
    raw = json.loads(args.beats.read_text(encoding="utf-8"))
    beats = raw if isinstance(raw, list) else raw.get("beats", [])
    bible = json.loads(args.bible.read_text(encoding="utf-8"))
    cfg = DirectorPassConfig(max_fill_ratio=args.max_fill_ratio, adjust_framing=not args.no_adjust,
                             fill_gaps=not args.no_fill)
    report = run_director_pass(beats, bible, cfg)
    out_beats = report.pop("beats")
    args.out.write_text(json.dumps(out_beats if isinstance(raw, list) else {**raw, "beats": out_beats},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for line in summary_lines(report):
        print(line)
    print(f"out {args.out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
