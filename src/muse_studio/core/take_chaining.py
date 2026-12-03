"""Take chaining + continuity state (WP-S3). Flag: ``story_bible.world_rules.take_chaining_v1`` (missing/false = OFF).

What it does: derives per-shot continuity facts (time/light/weather, wet/dirty/injury, held props), writes one
"Continuity" sentence into the compiled prompt, plans which adjacent same-scene shots chain, and (``refresh``) appends the
last frame of an ACCEPTED predecessor take as the last extra ref of its successor. ``check`` writes an advisory
adjacency report. Muse "continue from clip" (option B) is an UNVERIFIED stub and is never chosen.

Invariants: flag OFF = nothing here runs beyond ``enabled`` (refresh/check refuse, no file written); an accepted take
(passed clip whose fingerprint still matches) and an in-flight shot are never modified; chain frames are
content-addressed (clip sha + frame time) and never overwritten; the manifest is written only under the film-ledger lock.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from studio_face import scene_boundary as _sb
    from . import causal_state as _causal
    from .design_check import MANIFEST_NAME, _sha256, outstanding_wave_conflicts, render_fingerprint, resolve_paths
    from .film_ledger_lock import film_ledger_lock
    from . import gap_g1 as _g1
    from .screenplay_compiler import ScreenplayCompiler
except ImportError:  # pragma: no cover - legacy flat import path
    from studio_face import scene_boundary as _sb
    from core import causal_state as _causal
    from core.design_check import MANIFEST_NAME, _sha256, outstanding_wave_conflicts, render_fingerprint, resolve_paths
    from core.film_ledger_lock import film_ledger_lock
    from core import gap_g1 as _g1
    from core.screenplay_compiler import ScreenplayCompiler

VERSION = "take_chaining/1"
# bump when the fact derivation changes: an accepted/sent shot whose continuity sentence an older derivation wrote is
# re-derived (a derivation fix is a design change); an in-flight shot stays frozen (AP1: the tear/speech leak)
DERIVATION = 5   # 3: single-quoted speech, speech-free time/weather, possessive bearer, "eyes" as a verb;
                 # 4: a speech verb drops the rest of its sentence, "and" never moves the bearer, "eyes that";
                 # 5: a sentence that is a single-quoted line on its own is speech
FLAG = "take_chaining_v1"
# chain_first_frame_v1 (WP D2, missing/false = OFF): a chained shot STARTS from the previous take's last used frame
# (first_frame_path = chain frame, the planned keyframe is set aside) and its opening-state sentence is written from that
# same file by a describer (model); only shots inside one continuous moment (same angle) chain in this mode.
FIRST_FRAME_FLAG = "chain_first_frame_v1"
DESCRIBER_KEY = "chain_first_frame_describer"  # "neutral" = never call the model, write the neutral opening line
MAX_CHAIN_DEPTH = 2  # shots per run including the root; world_rules.take_chaining_max_depth overrides (int >= 2)
PAIRS_KEY = "take_chaining_pairs"  # "all" disables the action -> consequence pair filter
DEPTH_KEY = "take_chaining_max_depth"
VIDEO_MAX_IMAGES = 4  # first frame + extra refs
CHAIN_DIR = ("assets", "chain")
REPORT_NAME = "chain_continuity_report.json"
OPTION_B = ("UNVERIFIED: Muse continue-from-clip / last-frame input not verified (3C probe: no text-only ask in the "
            "lane; Muse ignored a locked-off camera and role mapping on 3-beat chains); the lane passes image inputs only "
            "(batch_packager.py:373). Never chosen.")


def option_b(*_args: Any, **_kwargs: Any) -> Dict[str, Any]:
    """Stub for Muse continue-from-clip: always UNVERIFIED, never chosen (option A is the only chain route)."""
    return {"status": "UNVERIFIED", "chosen": False, "reason": OPTION_B}

LUMA_DELTA_MAX = 0.12
RB_DELTA_MAX = 0.15
HIST_CORR_MIN = 0.6

_TOD_ORDER = ("dawn", "morning", "midday", "afternoon", "golden hour", "dusk", "evening", "night")
_WEATHER_ORDER = (
    ("rain", ("rain", "rainy", "raining", "rains")), ("drizzle", ("drizzle", "drizzling")), ("snow", ("snow", "snowing", "snowy")),
    ("fog", ("fog", "foggy")), ("mist", ("mist", "misty")), ("wind", ("wind", "windy")), ("storm", ("storm", "stormy")),
    ("overcast", ("overcast",)), ("clear", ("sunny", "clear")),
)
_INDOOR_RX = re.compile(r"\b(?:barn|room|hall|interior)\b", re.I)
_WET = ("wet", "soaked", "drenched", "dripping", "rain-soaked", "sweat-soaked", "sweaty", "damp")
_DIRTY = ("mud", "muddy", "dirty", "dusty", "grimy", "smeared", "filthy", "mud-streaked")
_INJURY = ("bruise", "bruised", "bleeding", "blood", "bloody", "cut lip", "swollen", "limping", "limp", "bandaged")
_HOLD_RX = re.compile(r"\b(?:held|holding|holds|grips|gripping|gripped|carries|carrying|clutch(?:es|ed|ing)?)\b", re.I)
_CLAUSE_SPLIT = re.compile(r";|,\s|(?<=[.!?])\s+")
# AP1: "looks up with wet eyes and asks it quietly" is a tear, not a soaked character, and a clause that speaks must
# never enter a prompt as a fact (the model read it aloud as a line)
_TEAR_RX = re.compile(r"\b(?:eyes?|eyelids?|tears?|tearful|teary|crying|cries|cried|weep(?:s|ing)?|wept|sob(?:s|bing)?)\b",
                      re.I)
_SPEECH_RX = re.compile(r"\b(?:asks?|asked|asking|says?|said|saying|answers?|answered|replies|replied|whispers?|whispered|"
                        r"shouts?|shouted|tells?|told|speaks?|spoke|murmurs?|murmured|mutters?|muttered|calls? out|"
                        r"called out)\b", re.I)
# double / typographic double quotes only: single quotes are never paired, an apostrophe ("farmers' coats", "don't")
# cannot be told from a quote (Codex AP1 fixes-6 M3); a single-quoted line is caught by its speech verb instead
_QUOTED_RX = re.compile(r"\"[^\"]*\"|“[^”]*”")
# a single quote that closes a spoken line: right after its end punctuation ("... soaked.'"), never inside a word
_SINGLE_CLOSE_RX = re.compile(r"[.!?,]['’](?!\w)")
# a whole sentence that opens on a single quote and closes on '. or .' is a spoken line with no speech verb
# ("'The farmers' coats are soaked.'"); an inner apostrophe ("farmers' ") does not close it (Codex AP1 fix6c Medium)
_SINGLE_LINE_RX = re.compile(r"(?:^|(?<=[.!?])|(?<=[.!?]['’\"”]))(\s*)['‘].*?(?:[.!?]['’]|['’][.!?])(?!\w)", re.S)
# "eyes" followed by an object is the verb ("eyes the barn"), not a tear marker
# (determiners only: "wet eyes that glisten" / "eyes it" read as a tear, fixes-6 M5)
_EYE_OBJECT_RX = re.compile(r"(?:the|a|an|his|her|their|its|my|our|your|him|them)", re.I)
_POSSESSIVE_RX = re.compile(r"\b(?:his|her|their)\b", re.I)
# not "and": "Andre lifts Mia and her soaked coat" is Mia's coat (fixes-6 M4)
_PREPOSITIONS = {"with", "by", "in", "on", "at", "to", "for", "from", "using", "under", "over", "against", "into",
                 "onto"}
_CLAUSE_MAX = 80
ANGLE_CHANGE = "angle change: not one continuous moment"


# ------------------------------------------------------------------------------------------------------- small helpers
def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return bool(rules.get(FLAG)) if isinstance(rules, dict) else False


def first_frame_mode(bible: Any) -> bool:
    """Chain flag ON and ``chain_first_frame_v1`` ON."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return enabled(bible) and bool(rules.get(FIRST_FRAME_FLAG))


def _angle_key(shot: Mapping[str, Any]) -> Tuple[str, ...]:
    """Camera set-up of a shot: framing, angle, lens and camera line (lower-cased). Equal keys = one continuous view."""
    return tuple("" if shot.get(k) is None else _txt(str(shot.get(k))).lower()
                 for k in ("framing", "camera_angle", "lens_mm", "camera"))


def _words_rx(words: Tuple[str, ...], strict: bool = False) -> "re.Pattern[str]":
    alts = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    if strict:  # a hyphen glues words: "rain-soaked" is not weather
        return re.compile(rf"(?<![\w-])(?:{alts})(?![\w-])", re.I)
    return re.compile(rf"\b(?:{alts})\b", re.I)


_TOD_RX = [(w, _words_rx((w,))) for w in _TOD_ORDER]
_WEATHER_RX = [(label, _words_rx(words, strict=True)) for label, words in _WEATHER_ORDER]
_FACT_RX = {"wet": _words_rx(_WET), "dirty": _words_rx(_DIRTY), "injury": _words_rx(_INJURY)}


def _txt(value: Any) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def _order_sorted(shots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def key(pair: Tuple[int, Dict[str, Any]]) -> Tuple[float, int]:
        order = pair[1].get("order")
        return (float(order) if isinstance(order, (int, float)) and not isinstance(order, bool) else float(pair[0]), pair[0])
    return [s for _, s in sorted(enumerate(shots), key=key)]


def _characters(shot: Mapping[str, Any]) -> List[str]:
    return [str(c) for c in (shot.get("characters_present") or []) if c]


def _basename(raw: Any) -> str:
    return str(raw).replace("\\", "/").rsplit("/", 1)[-1]


def _is_anchor(raw: Any) -> bool:
    text = str(raw).replace("\\", "/")
    return "assets/anchors" in text or _basename(text).startswith("CHAR_")


def _is_plate(raw: Any) -> bool:
    name = _basename(raw)
    return not _is_anchor(raw) and ("__master_plate" in name or name.startswith("LOC_"))


def _name_rx(info: Mapping[str, Any], cid: str) -> "re.Pattern[str]":
    name = _txt(info.get("name")) or cid
    names = {name, name.split(" ")[0]}
    alts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True) if n)
    return re.compile(rf"\b(?:{alts})\b", re.I)


def _explicit(cont: Mapping[str, Any], key: str) -> Tuple[bool, Any]:
    """(present, value): a key set to None is absent; False / "" are present and clear the fact."""
    if isinstance(cont, Mapping) and key in cont and cont[key] is not None:
        return True, cont[key]
    return False, None


def _as_text(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return _txt(value) or None
    return None if value is None or value is False else (_txt(str(value)) or None)


def _keyword_tod(text: str) -> Optional[str]:
    for word, rx in _TOD_RX:
        if rx.search(text):
            return word
    return None


def _keyword_weather(text: str) -> Optional[str]:
    for label, rx in _WEATHER_RX:
        if rx.search(text):
            return label
    return None


def _unspoken(text: str) -> str:
    """``text`` without speech: after a speech verb the rest of its sentence is dropped, up to the next . ! or ? outside
    a double quote (a double-quoted line closing on its own end punctuation ends the sentence too); a line opened by a
    single quote right after the verb runs to its closing quote (``_SINGLE_CLOSE_RX``), or to the end of the text.
    The verb itself is kept, so the clause split still drops the whole speaking clause (fail-safe, fixes-6 finding 6).
    Double-quoted lines anywhere are dropped too, and so is a sentence that is a single-quoted line on its own
    (``_SINGLE_LINE_RX``). Codex AP1 fixes-6 M3, fix6c Medium."""
    text = _SINGLE_LINE_RX.sub(r"\1 . ", text)
    out: List[str] = []
    pos = 0
    while True:
        m = _SPEECH_RX.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos:m.end()])
        i = m.end()
        lead = re.match(r"[\s,:;]*['‘]", text[i:])
        if lead:
            close = _SINGLE_CLOSE_RX.search(text, i + lead.end())
            i = close.end() if close else len(text)
        else:
            closing = ""
            while i < len(text):
                ch = text[i]
                i += 1
                if closing:
                    if ch == closing:
                        if text[i - 2] in ".!?":
                            break
                        closing = ""
                elif ch in "\"“":
                    closing = "\"" if ch == "\"" else "”"
                elif ch in ".!?":
                    break
        out.append(" . ")
        pos = i
    return _QUOTED_RX.sub(" ", "".join(out))


def _tear_next_to(clause: str, match: "re.Match[str]", before_words: int = 3, after_words: int = 2) -> bool:
    """A tear/eye word close to the fact word ("wet eyes", "eyes red and wet", "eyes wet with tears"): a tear, not a
    fact. A tear word further on in the clause ("soaked and his eyes scan the barn") does not cancel the fact."""
    before = clause[:match.start()].split()[-before_words:]
    rest = clause[match.end():].split()
    words = before + [match.group(0)] + rest[:after_words]
    follow = words + rest[after_words:after_words + 1]
    for i, word in enumerate(words):
        core = word.strip(".,;:!?\"'()")
        hit = _TEAR_RX.search(core)
        if not hit:
            continue
        if core.lower() in ("eye", "eyes") and i + 1 < len(follow) and \
                _EYE_OBJECT_RX.fullmatch(follow[i + 1].strip(".,;:!?\"'()")):
            continue   # "soaked and eyes the barn": the verb (Codex AP1 fixes-6 M5)
        return True
    return False


def _bearer(clause: str, at: int, name_res: Mapping[str, "re.Pattern[str]"], in_shot: Sequence[str]) -> Optional[str]:
    """The character who bears a fact found at ``at``: the in-shot name nearest before it ("Mia watches Andre limp" ->
    Andre), else the first in-shot name after it, else the only character in the shot. A possessive pronoun between
    that name and the fact points back to the clause subject: "Andre lifts Mia with his bruised wrist" -> Andre
    (Codex AP1 fixes-6 M4)."""
    spans = sorted((nm.start(), nm.end(), cid) for cid, nrx in name_res.items() if cid in in_shot
                   for nm in nrx.finditer(clause))
    before = [(start, end, cid) for start, end, cid in spans if start < at]
    if before:
        _start, end, cid = before[-1]
        subject = before[0][2]
        pron = _POSSESSIVE_RX.search(clause, end, at)
        # "lifts Mia with his ...": only prepositions between the object and the pronoun -> the pronoun is the
        # subject's; "Mia watches Andre rub his wrist" has a verb there -> Andre's own
        if subject != cid and pron and all(w.lower() in _PREPOSITIONS for w in clause[end:pron.start()].split()):
            return subject
        return cid
    if spans:
        return spans[0][2]
    return in_shot[0] if len(in_shot) == 1 else None


def _trim_clause(clause: str, match: "re.Match[str]") -> str:
    clause = clause.strip(" .")
    if len(clause) <= _CLAUSE_MAX:
        return clause
    start = max(0, min(match.start() - 10, len(clause) - _CLAUSE_MAX))
    return clause[start:start + _CLAUSE_MAX].strip(" .,")


def _prop_state(prop: Mapping[str, Any], chapter_id: str, beat_id: Optional[str],
                match: Callable = ScreenplayCompiler._match_window_key) -> Tuple[Optional[str], Optional[str]]:
    """(text, kind) with the compiler's window rule (``_match_props``): first beat-matched value, else first chapter-matched."""
    beat_val = chap_val = None
    tracking = prop.get("state_tracking")
    for key, val in (tracking.items() if isinstance(tracking, dict) else ()):
        beat_hit, chap_hit = match(str(key), chapter_id, beat_id)
        if beat_hit and beat_val is None:
            beat_val = str(val)
        if chap_hit and chap_val is None:
            chap_val = str(val)
    if beat_val is not None:
        return beat_val, "beat"
    if chap_val is not None:
        return chap_val, "chapter"
    return None, None


def _holder(text: str, chars: Mapping[str, Mapping[str, Any]], name_res: Mapping[str, "re.Pattern[str]"]) -> Optional[str]:
    """The character named in a prop state text that is also shown holding it (earliest name wins), else None."""
    best: Optional[Tuple[int, str]] = None
    for cid, rx in name_res.items():
        m = rx.search(text)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), cid)
    if best is None:
        return None
    first = (_txt(chars[best[1]].get("name")) or best[1]).split(" ")[0]
    in_hand = re.search(rf"\bin (?:his|her|{re.escape(first)}'s) hand", text, re.I)
    return best[1] if (_HOLD_RX.search(text) or in_hand) else None


# ----------------------------------------------------------------------------------------------------- continuity state
def continuity_states(bible: Mapping[str, Any], beats: List[Dict[str, Any]], shots: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Pure: ``{shot_id: state}`` for ``shots`` taken in (order, original index) order."""
    bible = bible if isinstance(bible, dict) else {}
    beats_by_id = {str(b["beat_id"]): b for b in (beats or []) if isinstance(b, dict) and b.get("beat_id") is not None}
    chars = {str(c["id"]): c for c in bible.get("characters") or [] if isinstance(c, dict) and c.get("id")}
    locs = {str(x["id"]): x for x in bible.get("locations") or [] if isinstance(x, dict) and x.get("id")}
    props = [p for p in bible.get("props_ledger") or [] if isinstance(p, dict)]
    match_window = _causal.window_matcher(bible, ScreenplayCompiler._match_window_key)
    name_res = {cid: _name_rx(info, cid) for cid, info in chars.items()}

    states: Dict[str, Dict[str, Any]] = {}
    prev: Optional[Dict[str, Any]] = None
    prev_state: Optional[Dict[str, Any]] = None
    scene_no = 0
    persist: Dict[str, Dict[str, Any]] = {}
    held: Dict[str, List[str]] = {}
    # causal_state_v1 (default OFF): a shot starts in its state_in; what its own action causes (an action-derived
    # wet/dirty/injury fact, a later ledger beat window) is the END state and reaches the next shot, not this one.
    _rules = bible.get("world_rules")
    causal = isinstance(_rules, dict) and _rules.get("causal_state_v1") is True
    character_ledger = causal and _causal.character_state_enabled(bible)  # WP-E: per-character state keys in state_in
    # shot_design_v1 (WP D1, default OFF): the opening state is the one position statement; no blocking mark here
    one_position = isinstance(_rules, dict) and _rules.get("shot_design_v1") is True
    derivation = DERIVATION + 1 if isinstance(_rules, dict) and _rules.get(_causal.MF2_KEY) is True else DERIVATION
    scene_props: set = set()
    # gap_g1_v1 (default OFF): weather authored per scene / location variant outranks the keyword inference below
    g1_on = _g1.enabled(bible)
    g1_scene_weather = _g1.scene_weather_map(bible, list(beats or [])) if g1_on else {}
    ordered = _order_sorted(list(shots))
    # scene_boundary_v1 (default OFF): where a scene starts is the shared helper's call (a time jump, a scene-card overlay,
    # an authored scene_id), the same as director_pass / blocking / scene_row_review. A chain or state still never crosses
    # a change of place, so a location / chapter change also starts a scene here.
    sb_opens: Optional[List[bool]] = None
    if _sb.enabled(bible):
        sb_opens = [_sb.opens_scene(ordered, i, lambda s: beats_by_id.get(str(s.get("beat_id")))) for i in range(len(ordered))]

    for shot_i, shot in enumerate(ordered):
        shot_causal = causal and isinstance(shot.get("state_in"), dict)
        sid = str(shot.get("shot_id"))
        chapter_id = str(shot.get("chapter_id") or "")
        location = str(shot.get("location") or "")
        beat = beats_by_id.get(str(shot.get("beat_id"))) or {}
        cont = beat.get("continuity") if isinstance(beat.get("continuity"), dict) else {}

        # --- scene break
        transition = shot.get("transition_in")
        if shot.get("is_flashback") and beat and not beat.get("transition_in"):
            transition = "cut"  # the compiler's default flashback dissolve is not an authored time cut
        overlay = _txt(shot.get("scene_card_overlay"))
        new_scene = (
            prev is None
            or chapter_id != str(prev.get("chapter_id") or "") or location != str(prev.get("location") or "")
            or (_txt(transition).lower() not in ("", "cut"))
            or (bool(overlay) and overlay != _txt(prev.get("scene_card_overlay")))
            or bool(shot.get("is_flashback")) != bool(prev.get("is_flashback"))
            or bool(cont.get("time_jump"))
        )
        if sb_opens is not None:
            new_scene = sb_opens[shot_i] or prev is None or chapter_id != str(prev.get("chapter_id") or "")                 or location != str(prev.get("location") or "")
        if new_scene:
            scene_no += 1
            held = {}
            scene_props = set()
        inherit = None if (new_scene or prev_state is None) else prev_state

        loc = locs.get(location) or {}
        # quoted lines and speaking clauses are dialogue: "It will rain at night" is no night and no rain (fixes-6 M3)
        acted = [c for c in _CLAUSE_SPLIT.split(_unspoken(" . ".join(
            _txt(shot.get(k)) for k in ("opening_state", "action_summary")))) if c.strip() and not _SPEECH_RX.search(c)]
        shot_text = " ".join([_txt(shot.get("lighting_mood"))] + acted)
        loc_text = " ".join(_txt(loc.get(k)) for k in ("look_verbatim", "lighting_mood"))

        # --- time of day / light / weather
        present, val = _explicit(cont, "time_of_day")
        tod = _as_text(val) if present else (_keyword_tod(shot_text) or _keyword_tod(loc_text) or (inherit or {}).get("time_of_day"))
        present, val = _explicit(cont, "light")
        light = _as_text(val) if present else (_txt(shot.get("lighting_mood")) or _txt(loc.get("lighting_mood"))
                                               or (inherit or {}).get("light") or None)
        present, val = _explicit(cont, "weather")
        if present:
            weather = _as_text(val)
        else:
            weather = _g1.authored_weather(bible, shot, beat, g1_scene_weather) if g1_on else None
            weather = weather or _keyword_weather(f"{_txt(loc.get('look_verbatim'))} {shot_text}")
            if weather is None and _INDOOR_RX.search(_txt(loc.get("look_verbatim"))):
                weather = "indoors, dry"
            weather = weather or (inherit or {}).get("weather")

        # --- per-character facts
        in_shot = _characters(shot)
        derived: Dict[str, Dict[str, str]] = {}
        deferred: Dict[str, Dict[str, str]] = {}  # causal: facts the shot's action causes (end state)
        # quoted speech is a line, never a fact, wherever the clause split puts it (`Andre whispers, "I am soaked."`)
        sources = ([(_txt(shot.get("opening_state")), derived), (_txt(shot.get("action_summary")), deferred)]
                   if shot_causal else
                   [(f"{_txt(shot.get('opening_state'))}. {_txt(shot.get('action_summary'))}", derived)])
        for src_text, sink in sources:
            for clause in _CLAUSE_SPLIT.split(_unspoken(src_text)):
                if not clause.strip() or _SPEECH_RX.search(clause):
                    continue
                for kind, rx in _FACT_RX.items():
                    m = next((x for x in rx.finditer(clause) if kind == "dirty" or not _tear_next_to(clause, x)), None)
                    if not m:
                        continue
                    who = _bearer(clause, m.start(), name_res, in_shot)
                    # causal: the action's fact is the end state, so an opening fact of the same kind does not block it
                    if who and kind not in sink.setdefault(who, {}) and (
                            sink is deferred or kind not in derived.get(who, {})):
                        sink[who][kind] = _trim_clause(clause, m)

        # --- held props (ledger windows: a beat window may change them, a chapter window only on a scene's first shot)
        beat_ref = _txt(beat.get("prop_source_beat_id")) or (str(shot["beat_id"]) if shot.get("beat_id") else None)
        later_holds: List[Tuple[str, Optional[str]]] = []  # causal: ledger beat windows = end of this shot
        for prop in props:
            text, kind = _prop_state(prop, chapter_id, beat_ref, match_window)
            if kind is None or (kind == "chapter" and not new_scene):
                continue
            pname = _txt(prop.get("name")) or _txt(prop.get("id"))
            if not pname:
                continue
            who = _holder(text or "", chars, name_res)
            # causal: a beat window is the end state, except the first sighting of a prop whose start the resolver
            # knows (it is in state_in); a prop absent from state_in starts unknown, so its window waits too
            if shot_causal and kind == "beat" and (
                    pname in scene_props or _txt(prop.get("id")) not in shot["state_in"]):
                later_holds.append((pname, who))
                scene_props.add(pname)  # tracked from here on: its later windows are end states too
                continue
            scene_props.add(pname)
            for lst in held.values():
                while pname in lst:
                    lst.remove(pname)
            if who:
                held.setdefault(who, []).append(pname)

        out_chars: Dict[str, Dict[str, Any]] = {}
        for cid in in_shot:
            info = chars.get(cid) or {}
            wtext = _txt(shot.get("wardrobe_resolved")) if len(in_shot) == 1 else (
                _txt(ScreenplayCompiler._resolve_chapter_wardrobe(info, chapter_id, shot.get("beat_id"))) if info else "")
            wid = hashlib.sha1(wtext.encode("utf-8")).hexdigest()[:8] if wtext else None
            p = persist.get(cid)
            if p is None:
                p = persist[cid] = {"wid": wid, "scene": scene_no, "wet": None, "dirty": None, "injury": None}
            elif p["scene"] != scene_no:
                if p["wid"] != wid:
                    p["wet"] = p["dirty"] = None
                p["scene"] = scene_no
            p["wid"] = wid
            ex_chars = cont.get("characters") if isinstance(cont.get("characters"), dict) else {}
            ex = ex_chars.get(cid) if isinstance(ex_chars.get(cid), dict) else {}
            ledger_attrs = (_causal.character_attr_values(
                {k: v for k, v in shot["state_in"].items() if _causal.character_key(k, bible)}, cid)
                            if shot_causal and character_ledger else {})  # character_state_v1: authored, carried
            opening = _txt(shot.get("opening_state"))
            for kind in ("wet", "dirty", "injury"):
                present, val = _explicit(ex, kind)
                if present:
                    p[kind] = _as_text(val)
                elif kind in ledger_attrs:  # the authored opening state wins on what it names for this character
                    named = _causal.opening_attr_sentence(opening, cid, kind, bible)
                    p[kind] = derived.get(cid, {}).get(kind) if named else ledger_attrs[kind]
                    if named and kind == "injury" and not p[kind]:  # an injury word the take parser does not know
                        p[kind] = named
                elif kind in derived.get(cid, {}):
                    p[kind] = derived[cid][kind]
            present, val = _explicit(ex, "held_props")
            if present:
                held[cid] = [_txt(v) for v in val if _txt(v)] if isinstance(val, (list, tuple)) else []
            out_chars[cid] = {
                "name": _txt(info.get("name")) or cid, "wardrobe_id": wid, "wardrobe": wtext or None,
                "wet": p["wet"], "dirty": p["dirty"], "injury": p["injury"], "held_props": list(held.get(cid, [])),
            }
            if ledger_attrs.get("wardrobe") and not _causal.opening_names_attr(opening, cid, "wardrobe", bible):
                out_chars[cid]["wardrobe_state"] = ledger_attrs["wardrobe"]  # condition of the outfit above
            if isinstance(shot.get("blocking"), Mapping) and not one_position:  # blocking_v1: the mark held
                from muse_studio.core.blocking import positions
                pos = positions(shot["blocking"]).get(cid)
                if pos:
                    out_chars[cid]["position"] = pos

        if shot_causal:  # the end state of this shot is the start of the next one
            for cid, facts in deferred.items():
                p = persist.get(cid)
                if p is not None:
                    for kind, val in facts.items():
                        p[kind] = val
            for pname, who in later_holds:
                for lst in held.values():
                    while pname in lst:
                        lst.remove(pname)
                if who:
                    held.setdefault(who, []).append(pname)

        state = {
            "version": VERSION, "derivation": derivation, "scene_key": [chapter_id, location, scene_no],
            "time_of_day": tod, "light": light, "weather": weather, "characters": out_chars,
        }
        states[sid] = state
        prev, prev_state = shot, state
    return states


def continuity_sentence(state: Mapping[str, Any]) -> str:
    """The one prompt sentence for ``state`` ("" when there are no facts)."""
    def clean(value: Any) -> str:
        return _txt(value).rstrip(". ")

    parts: List[str] = []
    for label, key in (("time of day", "time_of_day"), ("light", "light"), ("weather", "weather")):
        if clean(state.get(key)):
            parts.append(f"{label}: {clean(state.get(key))}")
    for cid, info in (state.get("characters") or {}).items():
        bits = [clean(info.get(k)) for k in ("injury", "wet", "dirty") if clean(info.get(k))]
        if clean(info.get("wardrobe_state")):  # character_state_v1 only (absent otherwise)
            bits.append("wardrobe condition " + clean(info.get("wardrobe_state")))
        items = [clean(h) for h in info.get("held_props") or [] if clean(h)]
        if items:
            bits.append("holding " + " and ".join(items))
        if clean(info.get("position")):  # blocking_v1 only (absent otherwise)
            bits.append(clean(info.get("position")))
        if bits:
            parts.append(f"{clean(info.get('name')) or cid}: {', '.join(bits)}")
    return f"Continuity (visible facts, keep exactly): {'; '.join(parts)}." if parts else ""


def continuity_still_facts(shot: Mapping[str, Any]) -> str:
    """The same sentence for a still prompt (S2), from the shot's recorded ``continuity`` block, else ""."""
    cont = shot.get("continuity")
    return continuity_sentence(cont) if isinstance(cont, dict) else ""


# ------------------------------------------------------------------------------------------------------- chain planning
def _chain_block(prev_id: Optional[str], decision: str, reason: str, depth: int) -> Dict[str, Any]:
    return {"version": VERSION, "prev_shot_id": prev_id, "decision": decision, "reason": reason, "option_b": OPTION_B,
            "depth": depth, "applied": None, "waiting": None}


def _scene_key(shot: Mapping[str, Any], states: Optional[Mapping[str, Any]]) -> List[Any]:
    sid = str(shot.get("shot_id"))
    if states and sid in states:
        return list(states[sid].get("scene_key") or [])
    cont = shot.get("continuity")
    if isinstance(cont, dict) and cont.get("scene_key"):
        return list(cont["scene_key"])
    return [shot.get("chapter_id"), shot.get("location"), None]


def _rules(bible: Any) -> Tuple[int, str]:
    """(max chain depth, pair mode) from ``world_rules``; invalid values fall back to the defaults."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    rules = rules if isinstance(rules, dict) else {}
    depth = rules.get(DEPTH_KEY)
    depth = depth if isinstance(depth, int) and not isinstance(depth, bool) and depth >= 2 else MAX_CHAIN_DEPTH
    return depth, ("all" if str(rules.get(PAIRS_KEY) or "").strip().lower() == "all" else "filtered")


def _state_of(shot: Mapping[str, Any], states: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    sid = str(shot.get("shot_id"))
    if states and sid in states:
        return states[sid]
    cont = shot.get("continuity")
    return cont if isinstance(cont, dict) else {}


def _state_change(prev_state: Mapping[str, Any], next_state: Mapping[str, Any], shared: List[str]) -> Optional[str]:
    for cid in shared:
        a, b = (prev_state.get("characters") or {}).get(cid) or {}, (next_state.get("characters") or {}).get(cid) or {}
        for field in ("wet", "dirty", "injury", "held_props", "wardrobe_state"):
            if (a.get(field) or None) != (b.get(field) or None):
                return f"state change: {cid} {field}"
    return None


def chain_plan(shots: List[Dict[str, Any]], states: Optional[Mapping[str, Any]] = None, *,
               max_depth: int = MAX_CHAIN_DEPTH, pairs: str = "filtered", same_angle: bool = False
               ) -> Dict[str, Dict[str, Any]]:
    """Pure: ``{shot_id: chain block}`` for ``shots`` taken in (order, original index) order.

    ``depth``: 1 = root/unchained, 2 = first chained shot, ... a shot whose predecessor already sits at ``max_depth``
    re-anchors (NONE). ``pairs="filtered"`` (default) chains only an action -> immediate consequence or a state change.
    ``same_angle`` (first-frame mode): a camera set-up change is not one continuous moment and never chains."""
    plan: Dict[str, Dict[str, Any]] = {}
    prev: Optional[Dict[str, Any]] = None
    prev_depth = 1
    for shot in _order_sorted(list(shots)):
        sid = str(shot.get("shot_id"))
        if prev is None:
            plan[sid] = _chain_block(None, "NONE", "first shot", 1)
            prev, prev_depth = shot, 1
            continue
        pid = str(prev.get("shot_id"))
        mine, theirs = _characters(shot), _characters(prev)
        role, prev_role = shot.get("shot_role"), prev.get("shot_role")
        reason, why = None, "same scene, characters within the previous shot's"
        if _scene_key(shot, states) != _scene_key(prev, states):
            reason = "scene break"
        elif not mine:
            reason = "no characters in shot"
        elif not set(mine) <= set(theirs):
            reason = "characters not in previous shot"
        elif prev.get("design_kind"):
            reason = "previous is a design still"
        elif same_angle and _angle_key(shot) != _angle_key(prev):
            reason = ANGLE_CHANGE
        elif prev_depth >= max_depth:
            reason = "depth cap: re-anchor on keyframe/anchor refs"
        elif pairs != "all":
            if "establishing" in (role, prev_role):
                reason = "establishing shot"
            elif role == "dialogue" and prev_role == "dialogue":
                reason = "dialogue exchange"
            elif prev_role == "reaction_or_action":
                why = "action -> consequence"
            else:
                why = _state_change(_state_of(prev, states), _state_of(shot, states), [c for c in mine if c in theirs]) or ""
                if not why:
                    reason = "no action consequence or state change"
        if reason:
            plan[sid] = _chain_block(pid, "NONE", reason, 1)
            prev_depth = 1
        else:
            prev_depth += 1
            plan[sid] = _chain_block(pid, "CHAIN", why, prev_depth)
        prev = shot
    return plan


def chain_dependencies(shots: List[Dict[str, Any]]) -> Dict[str, Optional[str]]:
    """``{shot_id: prev shot id}`` where the shot chains, else None. Uses a shot's recorded ``chain`` block when present."""
    fallback = chain_plan(shots) if any(not isinstance(s.get("chain"), dict) for s in shots) else {}
    deps: Dict[str, Optional[str]] = {}
    for shot in _order_sorted(list(shots)):
        sid = str(shot.get("shot_id"))
        block = shot.get("chain") if isinstance(shot.get("chain"), dict) else fallback.get(sid) or {}
        deps[sid] = block.get("prev_shot_id") if block.get("decision") == "CHAIN" else None
    return deps


# --------------------------------------------------------------------------------------------- prompt / ref manipulation
def _insert_sentence(prompt: str, sentence: str) -> str:
    """Before the first ``[0-`` (single space), else appended; invertible by ``_remove_piece``."""
    if not sentence or sentence in prompt:
        return prompt
    at = prompt.find("[0-")
    if at == 0:
        return f"{sentence} {prompt}"
    if at > 0 and prompt[at - 1] == " ":
        return f"{prompt[:at]}{sentence} {prompt[at:]}"
    return f"{prompt} {sentence}"


def _remove_piece(prompt: str, sentence: str) -> str:
    """Undo an insertion/append of ``sentence``: removes ``" " + sentence`` once (or a leading ``sentence + " "``)."""
    if not sentence:
        return prompt
    if " " + sentence in prompt:
        return prompt.replace(" " + sentence, "", 1)
    if prompt.startswith(sentence + " "):
        return prompt[len(sentence) + 1:]
    return prompt


def _chain_sentence(image_no: int) -> str:
    return (f"Image {image_no} is the last frame of the previous shot: match its light, wardrobe, wet or dirty state and "
            f"held props; do not copy its framing, pose or camera position, and add nobody from it.")


def _strip_chain(shot: Mapping[str, Any]) -> Dict[str, Any]:
    """Deep copy with the recorded ``chain.applied`` removed (ref out, dropped ref back at its index, sentence once)."""
    out = copy.deepcopy(dict(shot))
    chain = out.get("chain")
    applied = chain.get("applied") if isinstance(chain, dict) else None
    if isinstance(applied, dict) and applied.get("ref") and applied.get("mode") == "first_frame":
        out["first_frame_path"] = applied.get("dropped_first_frame")
        prompt, new = out.get("compiled_prompt") or "", applied.get("opening_new") or ""
        if applied.get("opening_old") is not None and new in prompt:
            prompt = prompt.replace(new, applied["opening_old"], 1)
        elif applied.get("opening_inserted"):
            prompt = _remove_piece(prompt, new)
        out["compiled_prompt"] = prompt
        chain["applied"] = None
    elif isinstance(applied, dict) and applied.get("ref"):
        refs = list(out.get("extra_refs") or [])
        for i in range(len(refs) - 1, -1, -1):
            if refs[i] == applied["ref"]:
                del refs[i]
                break
        if applied.get("dropped_ref") is not None and applied.get("dropped_index") is not None:
            refs.insert(int(applied["dropped_index"]), applied["dropped_ref"])
        out["extra_refs"] = refs
        out["compiled_prompt"] = _remove_piece(out.get("compiled_prompt") or "", applied.get("sentence") or "")
        chain["applied"] = None
    return out


def _base(shot: Mapping[str, Any]) -> Dict[str, Any]:
    """``_strip_chain`` plus the recorded continuity sentence removed: the shot as the compiler produced it."""
    out = _strip_chain(shot)
    cont = out.get("continuity")
    if isinstance(cont, dict) and cont.get("sentence"):
        out["compiled_prompt"] = _remove_piece(out.get("compiled_prompt") or "", cont["sentence"])
    return out


def _apply_ref(shot: Dict[str, Any], ref: str, frame_s: Optional[float], clip_sha: str, frame_source: str = "raw_last") -> Tuple[Optional[Dict[str, Any]], str]:
    """Append (or displace a trailing plate for) the chain ref on a stripped ``shot``; (applied block, "") or (None, why)."""
    extras = list(shot.get("extra_refs") or [])
    has_first = bool(shot.get("first_frame_path"))
    dropped_ref, dropped_index = None, None
    if (1 if has_first else 0) + len(extras) >= VIDEO_MAX_IMAGES:
        if not (extras and _is_plate(extras[-1])):
            return None, "ref cap: no trailing plate to replace"
        dropped_ref, dropped_index = extras[-1], len(extras) - 1
        extras[-1] = ref
        index = dropped_index
    else:
        extras.append(ref)
        index = len(extras) - 1
    sentence = _chain_sentence(index + 1 + (1 if has_first else 0))
    shot["extra_refs"] = extras
    shot["compiled_prompt"] = f"{shot.get('compiled_prompt') or ''} {sentence}"
    return {"ref": ref, "frame_s": frame_s, "frame_source": frame_source, "clip_sha256": clip_sha, "dropped_ref": dropped_ref,
            "dropped_index": dropped_index, "sentence": sentence}, ""


# The compiler's opening-state sentences (screenplay_compiler.py timeline variants). The first match is replaced by the
# sentence written from the chain frame; a prompt with none (dialogue listening opener) gets the sentence inserted.
_OPENING_RX = re.compile(
    r"Hold the exact opening state of image 1: (?:(?! Continuity \(visible facts)[^\[])*?\.(?= \[| Continuity \(visible facts)"
    r"|Hold exact opening posture and gaze, lips completely closed\."
    r"|Hold the exact opening framing; nothing in frame moves except the action\."
    r"|Opening state: [^\[]*?\.(?= One continuous action:)")
NEUTRAL_OPENING = ("every person, pose, gaze, hand and held prop exactly as image 1 shows them, lips closed until "
                   "the first action")
OPENING_MAX = 400


def clean_opening(text: Any) -> Optional[str]:
    """A describer's opening state, validated: one plain line of 12..400 chars, no timeline brackets, no quoted speech,
    trailing period dropped. None = unusable (the neutral line is written instead)."""
    if not isinstance(text, str):
        return None
    line = " ".join(text.split()).strip().rstrip(".").strip()
    if line[:1] in "\"'“‘" and line[-1:] in "\"'”’":
        line = line[1:-1].strip().rstrip(".").strip()
    if not (12 <= len(line) <= OPENING_MAX) or any(ch in line for ch in "[]{}\"“”"):
        return None
    return line


def _apply_first_frame(shot: Dict[str, Any], ref: str, frame_s: Optional[float], clip_sha: str, frame_source: str,
                       frame_sha: str, opening: Optional[str], opening_source: str) -> Dict[str, Any]:
    """First-frame mode on a stripped ``shot``: the chain frame becomes image 1 and the opening-state sentence is the one
    written from it (``opening`` None = neutral line). Every change is recorded so ``_strip_chain`` restores the shot."""
    prompt = shot.get("compiled_prompt") or ""
    text = clean_opening(opening) if opening is not None else None
    source = opening_source if text else "neutral"
    text = text or NEUTRAL_OPENING
    match = _OPENING_RX.search(prompt)
    old, inserted = None, False
    if match:
        old = match.group(0)
        new = f"Opening state: {text}." if old.startswith("Opening state:") else             f"Hold the exact opening state of image 1: {text}."
        prompt = prompt[:match.start()] + new + prompt[match.end():]
    else:
        new = f"Hold the exact opening state of image 1: {text}."
        inserted = new not in prompt
        prompt = _insert_sentence(prompt, new)
    dropped = shot.get("first_frame_path")
    shot["first_frame_path"] = ref
    shot["compiled_prompt"] = prompt
    return {"mode": "first_frame", "ref": ref, "frame_s": frame_s, "frame_source": frame_source, "clip_sha256": clip_sha,
            "frame_sha256": frame_sha, "dropped_first_frame": dropped, "opening_old": old, "opening_new": new,
            "opening_inserted": inserted, "opening_text": text, "opening_source": source,
            "dropped_ref": None, "dropped_index": None, "sentence": None}


def _resolve_ref(project: Path, raw: Any) -> Path:
    return Path(raw) if Path(str(raw)).is_absolute() else project / str(raw)


def _ref_string(project: Path, frame: Path, shot: Mapping[str, Any]) -> str:
    first = shot.get("first_frame_path")
    if first and Path(str(first)).is_absolute():
        return str(frame)
    return frame.relative_to(project).as_posix()


# -------------------------------------------------------------------------------------------------------- project state
def _project(project_dir: Any) -> Path:
    return Path(os.path.abspath(str(project_dir)))


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_bible(project: Path) -> Dict[str, Any]:
    try:
        doc = _read_json(project / "story_bible.json")
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _load_beats(project: Path) -> List[Dict[str, Any]]:
    paths = [project / "beats.json"] + sorted(project.glob("*beats*.json"))
    for path in paths:
        try:
            doc = _read_json(path)
        except (OSError, ValueError):
            continue
        beats = doc if isinstance(doc, list) else (doc.get("beats") if isinstance(doc, dict) else None)
        if isinstance(beats, list) and beats:
            return [b for b in beats if isinstance(b, dict)]
    return []


def _load_manifest(project: Path) -> Optional[Dict[str, Any]]:
    try:
        doc = _read_json(project / MANIFEST_NAME)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("shots"), list) else None


def _accepted(project: Path, shots: List[Dict[str, Any]]) -> Dict[str, str]:
    """``{shot_id: clip path}`` of accepted takes (passed clip whose recorded fingerprint matches the current shot)."""
    try:
        from .autoprod_orchestrator import _load_render_checkpoint
    except ImportError:  # pragma: no cover - legacy flat import path
        from core.autoprod_orchestrator import _load_render_checkpoint
    resolved = {s["shot_id"]: resolve_paths(project, s) for s in shots if s.get("shot_id")}
    try:
        passed = _load_render_checkpoint(project / "qc_audit_report.json", resolved, False)[0]
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
    return {str(k): str(v) for k, v in passed.items()}


def _in_flight(project: Path) -> set:
    """Shots named by a prepared/running job (``jobs/*/batch_request.json`` without a ``lane_result.json`` yet)."""
    out: set = set()
    for request in sorted((project / "jobs").glob("*/batch_request.json")):
        if (request.parent / "lane_result.json").exists():
            continue
        try:
            slots = _read_json(request).get("slots")
        except (OSError, ValueError, AttributeError):
            continue
        for slot in slots if isinstance(slots, list) else []:
            if isinstance(slot, dict) and slot.get("shot_id"):
                out.add(str(slot["shot_id"]))
    return out


def _finished_without_clip(job_dir: Path) -> set:
    """Slot ids of a FINISHED job (``lane_result.json`` with a children list) that hold no take: the child is not
    RESULT and no ``<slot_id>.mp4`` exists anywhere under the job dir (ship1 D58: a batch Muse never received, e.g.
    ``missing_input`` or SUBMITTED_NO_RESULT, froze its shots' design forever). An unreadable result or one without a
    children list frees nothing. A late result that arrives after a re-design is refused by the intake (D29b)."""
    try:
        children = _read_json(job_dir / "lane_result.json").get("children")
    except (OSError, ValueError, AttributeError):
        return set()
    if not isinstance(children, list):
        return set()
    clips = {p.stem for p in job_dir.rglob("*.mp4")}
    out: set = set()
    for child in children:
        if not isinstance(child, dict) or not child.get("slot_id"):
            continue
        sid = str(child["slot_id"])
        if child.get("custody") != "RESULT" and sid not in clips:
            out.add(sid)
    return out


def _sent_designs(project: Path, shots: List[Dict[str, Any]]) -> set:
    """Shots with a job slot (any state, finished or not) whose ``input_digest`` equals the shot's current render
    fingerprint, or a QC-audited take (``per_shot_qc`` fingerprint / candidates) of that fingerprint: a take of this exact design exists or is coming, and QC may accept it at any time (the QC writer takes
    no film lock), so chaining must not change the design under it."""
    digests: Dict[str, set] = {}
    for request in sorted((project / "jobs").glob("*/batch_request.json")):
        try:
            slots = _read_json(request).get("slots")
        except (OSError, ValueError, AttributeError):
            continue
        dead = _finished_without_clip(request.parent)
        for slot in slots if isinstance(slots, list) else []:
            if isinstance(slot, dict) and slot.get("shot_id") and slot.get("input_digest"):
                if str(slot.get("slot_id") or slot["shot_id"]) in dead:
                    continue
                digests.setdefault(str(slot["shot_id"]), set()).add(str(slot["input_digest"]))
    # takes QC has already seen (legacy takes without a job dir included): their own recorded fingerprints
    for sid, entry in _qc_entries(project).items():
        entry = entry if isinstance(entry, dict) else {}
        cands = entry.get("candidates") if isinstance(entry.get("candidates"), list) else []
        for fp in [entry.get("fingerprint")] + [c.get("fingerprint") for c in cands if isinstance(c, dict)]:
            if fp:
                digests.setdefault(str(sid), set()).add(str(fp))
    out: set = set()
    for shot in shots:
        sid = str(shot.get("shot_id"))
        if sid in digests and render_fingerprint(resolve_paths(project, shot), False) in digests[sid]:
            out.add(sid)
    return out


def _num(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _frame_time(prev: Mapping[str, Any], qc_entry: Optional[Mapping[str, Any]], raw_dur: Optional[float]
                ) -> Tuple[Optional[float], str]:
    """(seconds, source) of the frame that ends the predecessor's USED window, with the master assembler's cut rule
    (master_assembler.py:746-751). ``(None, "raw_last")`` = the raw clip's last frame. ``raw_dur`` None = unknown."""
    tw = ((qc_entry or {}).get("metrics") or {}).get("trim_window") or {}
    trim_in = _num(tw.get("trim_in_s")) or 0.0
    trim_out = _num(tw.get("trim_out_s"))
    source = "qc_trim_window"
    if trim_out is None:
        target = _num(prev.get("target_trim_duration_s"))
        target = target if target and target > 0 else None
        known = [x for x in (raw_dur, target) if x]
        trim_out = min(known) if known else None
        source = "target_trim" if target is not None and trim_out == target else "raw_last"
    if trim_out is None or trim_out <= trim_in + 0.5:
        return None, "raw_last"
    return round(max(0.0, trim_out - 0.05), 3), source


def _qc_entries(project: Path) -> Dict[str, Any]:
    try:
        doc = _read_json(project / "qc_audit_report.json")
    except (OSError, ValueError):
        return {}
    entries = doc.get("per_shot_qc") if isinstance(doc, dict) else None
    return entries if isinstance(entries, dict) else {}


def _default_extractor(clip: Path, out: Path, t: Optional[float]) -> bool:
    """Frame at ``t`` seconds, or the last frame when ``t`` is None or reaches the clip's end."""
    try:
        from .video_processor import VideoProcessor
    except ImportError:  # pragma: no cover - legacy flat import path
        from core.video_processor import VideoProcessor
    if t is None:
        return VideoProcessor.extract_last_frame(clip, out)
    info = VideoProcessor.get_video_info(clip)
    if info.get("valid") and float(info.get("duration") or 0) > 0 and t >= float(info["duration"]):
        return VideoProcessor.extract_last_frame(clip, out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-ss", f"{t:.3f}", "-i", str(clip), "-frames:v", "1", str(out)]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return False
    return out.is_file() and out.stat().st_size > 0


def _frame_for(project: Path, prev_id: str, clip: Path, t: Optional[float], extractor: Callable[..., bool]
               ) -> Tuple[Optional[Path], str]:
    """Content-addressed chain frame ``assets/chain/<prev>__<clip sha12>__t<ms>.png`` (``tlast`` for the last frame)."""
    sha = _sha256(clip)
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", prev_id)
    stamp = "tlast" if t is None else f"t{int(round(t * 1000))}"
    out = project.joinpath(*CHAIN_DIR, f"{stem}__{sha[:12]}__{stamp}.png")
    if out.is_file() and out.stat().st_size > 0:
        return out, sha
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.stem}.part{out.suffix}")
    try:
        ok = bool(extractor(clip, tmp, t))
    except Exception:
        ok = False
    if ok and tmp.is_file() and tmp.stat().st_size > 0:
        os.replace(tmp, out)
        return out, sha
    tmp.unlink(missing_ok=True)
    return None, sha


# --------------------------------------------------------------------------------------------------------------- annotate
def annotate(project_dir: Any, bible: Mapping[str, Any], beats: List[Dict[str, Any]], manifest: Dict[str, Any]) -> None:
    """Compile hook (flag ON): continuity block + sentence + chain plan on ``manifest["shots"]`` (in place).

    Accepted-take and in-flight shots keep the previous manifest's prompt/refs (so turning the flag on never stales an
    accepted take); a recorded chain ref is replayed only when the plan still chains to the same predecessor."""
    project = _project(project_dir)
    shots = manifest["shots"]
    states = continuity_states(bible, beats, shots)
    max_depth, pairs = _rules(bible)
    ff_mode = first_frame_mode(bible)
    plan = chain_plan(shots, states, max_depth=max_depth, pairs=pairs, same_angle=ff_mode)

    old = _load_manifest(project)
    old_by_id = {str(s.get("shot_id")): s for s in old["shots"] if isinstance(s, dict)} if old else {}
    passed_old = _accepted(project, list(old_by_id.values())) if old_by_id else {}
    in_flight = _in_flight(project)
    sent_old = _sent_designs(project, list(old_by_id.values())) if old_by_id else set()
    # predecessors whose accepted take still holds for THIS compile (same base design, same continuity derivation);
    # taken before the loop below edits any shot. A first-frame replay needs one of these.
    still_accepted = {
        str(s.get("shot_id")) for s in shots
        if str(s.get("shot_id")) in passed_old and old_by_id.get(str(s.get("shot_id"))) is not None
        and render_fingerprint(resolve_paths(project, s), False) == render_fingerprint(
            resolve_paths(project, _base(old_by_id[str(s.get("shot_id"))])), False)
        and not _stale_derivation(old_by_id[str(s.get("shot_id"))], states[str(s.get("shot_id"))])
    } if ff_mode else set()
    new_by_id = {str(s.get("shot_id")): s for s in shots}
    qc_now = _qc_entries(project) if ff_mode else {}

    for shot in shots:
        sid = str(shot.get("shot_id"))
        previous = old_by_id.get(sid)
        frozen = None
        # Freeze only when the compiler's own design is unchanged (base fingerprints equal): then restoring the old
        # prompt/refs restores the exact old payload. A compiler-side design change stales the take/job exactly as with
        # the flag OFF; chaining adds nothing to that path.
        if previous is not None and (sid in passed_old or sid in in_flight or sid in sent_old) and render_fingerprint(
                resolve_paths(project, shot), False) == render_fingerprint(resolve_paths(project, _base(previous)), False):
            # in flight wins: a job already holds this payload, so nothing (not even a derivation change) may move it
            frozen = "in flight" if sid in in_flight else "accepted take" if sid in passed_old else "take sent"
            if frozen != "in flight" and _stale_derivation(previous, states[sid]):
                frozen = None
        if frozen:
            shot["compiled_prompt"] = previous.get("compiled_prompt")
            shot["extra_refs"] = copy.deepcopy(previous.get("extra_refs"))
            prev_applied = (previous.get("chain") or {}).get("applied") if isinstance(previous.get("chain"), dict) else None
            if isinstance(prev_applied, dict) and prev_applied.get("mode") == "first_frame":
                shot["first_frame_path"] = previous.get("first_frame_path")   # the chain frame was sent as image 1
            cont = copy.deepcopy(previous.get("continuity")) if isinstance(previous.get("continuity"), dict) else \
                dict(states[sid], sentence=None)
            chain = copy.deepcopy(previous.get("chain")) if isinstance(previous.get("chain"), dict) else plan[sid]
            chain["frozen"] = frozen
            shot["continuity"], shot["chain"] = cont, chain
            continue

        sentence = continuity_sentence(states[sid])
        prompt = shot.get("compiled_prompt") or ""
        new_prompt = _insert_sentence(prompt, sentence)
        shot["continuity"] = dict(states[sid], sentence=sentence if new_prompt != prompt else None)
        shot["compiled_prompt"] = new_prompt
        chain = copy.deepcopy(plan[sid])
        shot["chain"] = chain

        old_chain = previous.get("chain") if previous is not None else None
        applied = old_chain.get("applied") if isinstance(old_chain, dict) else None
        if (chain["decision"] == "CHAIN" and isinstance(applied, dict) and applied.get("ref")
                and old_chain.get("prev_shot_id") == chain["prev_shot_id"]
                and _resolve_ref(project, applied["ref"]).is_file()):
            if ff_mode:
                # first-frame replay needs the recorded opening text, the same frame bytes and the same accepted
                # predecessor take; anything else (or an extra-ref record) waits for refresh (keyframe start meanwhile)
                block, why = (_apply_first_frame(
                    shot, applied["ref"], applied.get("frame_s"), applied.get("clip_sha256") or "",
                    applied.get("frame_source") or "raw_last", applied.get("frame_sha256") or "",
                    applied.get("opening_text"), applied.get("opening_source") or "neutral"), "") \
                    if applied.get("mode") == "first_frame" and str(chain["prev_shot_id"]) in still_accepted                     and _replay_valid(project, applied, passed_old.get(str(chain["prev_shot_id"])),
                                      new_by_id.get(str(chain["prev_shot_id"])),
                                      qc_now.get(str(chain["prev_shot_id"]))) else (None, "")
            else:
                block, why = _apply_ref(shot, applied["ref"], applied.get("frame_s"), applied.get("clip_sha256") or "",
                                        applied.get("frame_source") or "raw_last")
            if block:
                chain["applied"] = block
            elif why:
                chain["decision"], chain["reason"], chain["depth"] = "NONE", why, 1
    _enforce_depth(shots, max_depth)


def _replay_valid(project: Path, applied: Mapping[str, Any], prev_clip: Optional[str],
                  prev_shot: Optional[Mapping[str, Any]] = None, qc_entry: Optional[Mapping[str, Any]] = None) -> bool:
    """A recorded first-frame chain still holds: the predecessor take is accepted, its clip is the one the frame came
    from, the frame is still taken at the same time (the predecessor's used window may have moved) and the frame file
    still has the bytes the opening text was written from."""
    if not prev_clip or not Path(prev_clip).is_file():
        return False
    if prev_shot is not None:
        # same clip (sha checked below) = same raw length; a raw_last record carries it as frame_s + 0.05
        rec_t = _num(applied.get("frame_s"))
        raw_hint = rec_t + 0.05 if applied.get("frame_source") == "raw_last" and rec_t is not None else None
        t, source = _frame_time(prev_shot, qc_entry, raw_hint)
        if source != (applied.get("frame_source") or "raw_last") or (
                (t is None) != (rec_t is None) or (t is not None and abs(t - rec_t) > 0.002)):
            return False
    if applied.get("clip_sha256") and _sha256(Path(prev_clip)) != applied["clip_sha256"]:
        return False
    return bool(applied.get("frame_sha256")) and _sha256(_resolve_ref(project, applied["ref"])) == applied["frame_sha256"]


def _stale_derivation(previous: Mapping[str, Any], state: Mapping[str, Any]) -> bool:
    """True when ``previous`` carries a continuity sentence an older derivation wrote and the current one differs."""
    cont = previous.get("continuity") if isinstance(previous.get("continuity"), dict) else None
    if not cont or not cont.get("sentence"):
        return False
    try:
        old_rev = int(cont.get("derivation") or 1)
    except (TypeError, ValueError):
        old_rev = 1
    return old_rev < state.get("derivation", DERIVATION) and _txt(cont.get("sentence")) != _txt(continuity_sentence(state))


def _demote(shot: Dict[str, Any], chain: Dict[str, Any]) -> None:
    if isinstance(chain.get("applied"), dict):
        stripped = _strip_chain(shot)
        shot["compiled_prompt"], shot["extra_refs"] = stripped["compiled_prompt"], stripped["extra_refs"]
        if chain["applied"].get("mode") == "first_frame":
            shot["first_frame_path"] = stripped.get("first_frame_path")
    chain.update(decision="NONE", reason="depth cap: re-anchor on keyframe/anchor refs", depth=1, applied=None,
                 waiting=None)


def _enforce_depth(shots: List[Dict[str, Any]], max_depth: int) -> None:
    """Frozen shots keep their old chain blocks, which may extend (or loop) a run the fresh plan capped. Depth follows
    the real ``prev_shot_id`` links: any shot deeper than ``max_depth`` (or on a cycle) demotes itself when unfrozen,
    else its nearest unfrozen CHAIN ancestor (never promote; frozen links never move)."""
    ordered = _order_sorted(shots)
    by_sid = {str(s.get("shot_id")): s for s in ordered}

    def block(sid: str) -> Dict[str, Any]:
        chain = by_sid[sid].get("chain")
        return chain if isinstance(chain, dict) else {}

    def path(sid: str) -> Tuple[List[str], bool]:
        """[sid, prev, prev of prev, ...] while CHAIN; True when the links loop."""
        out: List[str] = []
        while sid in by_sid and sid not in out:
            out.append(sid)
            chain = block(sid)
            if chain.get("decision") != "CHAIN":
                return out, False
            sid = str(chain.get("prev_shot_id"))
        return out, sid in out

    changed = True
    while changed:
        changed = False
        for sid in by_sid:
            links, loop = path(sid)
            chained = [x for x in links if block(x).get("decision") == "CHAIN"]
            depth = len(chained) + 1
            if not loop and depth <= max_depth:
                continue
            victim = next((x for x in chained if not block(x).get("frozen")), None)
            if victim is not None:
                _demote(by_sid[victim], block(victim))
                changed = True
    for sid in by_sid:
        chain = block(sid)
        if chain.get("decision") == "CHAIN" and not chain.get("frozen"):
            chain["depth"] = len([x for x in path(sid)[0] if block(x).get("decision") == "CHAIN"]) + 1


# ------------------------------------------------------------------------------------------------- opening-state describer
_DESCRIBE_PROMPT = (
    "Image 1 is the first frame of a film shot. Write ONE plain sentence (at most 60 words) that states, for every "
    "visible person, where they are in the frame (screen-left / centre / screen-right, foreground / background), their "
    "posture, which way they look, what their hands do and any prop they hold, and whether the mouth is closed. Use these "
    "names: {names}. Visible facts only: no camera words, no story, no feelings beyond the visible facial expression, no "
    "quotation marks, no brackets. Output the sentence only.")


def _names(bible: Mapping[str, Any], shot: Mapping[str, Any]) -> Dict[str, str]:
    """``{character id: "Name (age, gender)"}`` for the shot's characters (bible list or dict); unknown ids as they are."""
    chars = bible.get("characters") if isinstance(bible, dict) else None
    rows = list(chars.values()) if isinstance(chars, dict) else chars if isinstance(chars, list) else []
    info = {str(r.get("id")): r for r in rows if isinstance(r, dict) and r.get("id")}
    out: Dict[str, str] = {}
    for cid in _characters(shot):
        row = info.get(cid) or {}
        extra = ", ".join(_txt(str(row[k])) for k in ("age", "gender") if row.get(k) not in (None, ""))
        out[cid] = _txt(str(row.get("name") or cid)) + (f" ({extra})" if extra else "")
    return out


def _codex_exe() -> Optional[str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    found = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "Get-AppxPackage -Name 'OpenAI.Codex*' | Sort-Object Version -Descending | ForEach-Object { $c = Join-Path "
         "$_.InstallLocation 'app/resources/codex.exe'; if (Test-Path -LiteralPath $c -PathType Leaf) { $c } } | "
         "Select-Object -First 1"],
        capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=flags)
    exe = (found.stdout or "").strip()
    return exe if exe and Path(exe).is_file() else None


def codex_text(prompt: str, image: Optional[Path] = None, timeout: int = 600, *,
               require_rc0: bool = False) -> Optional[str]:
    """One read-only Codex exec (optional image input): its last message, or None on any failure. Never raises. The
    image goes by absolute path (Codex runs in a temp cwd: a relative path would reach it as no image at all).
    ``require_rc0``: a non-zero exit (quota, auth, model error) is None even when a last message was written."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        exe = _codex_exe()
        if not exe:
            return None
        with tempfile.TemporaryDirectory(prefix="codex_text_") as tmp_name:
            out = Path(tmp_name) / "out.txt"
            cmd = [exe, "exec", "--skip-git-repo-check", "-s", "read-only", "--color", "never"]
            cmd += ["-i", os.path.abspath(str(image))] if image is not None else []
            done = subprocess.run(cmd + ["-o", str(out), "-"], input=prompt, capture_output=True, text=True,
                                  encoding="utf-8", timeout=timeout, cwd=tmp_name, creationflags=flags)
            if require_rc0 and done.returncode != 0:
                return None
            return out.read_text(encoding="utf-8") if out.is_file() else None
    except Exception:
        return None


def codex_opening_describer(frame: Path, shot: Mapping[str, Any], names: Mapping[str, str],
                            prompt: Optional[str] = None) -> Optional[str]:
    """Default describer: one read-only Codex exec on the frame (the model writes, ``clean_opening`` validates).
    ``prompt`` (with ``{names}``) replaces the default question. Any failure returns None; never raises."""
    text = (prompt or _DESCRIBE_PROMPT).format(names=", ".join(names.values()) or "none")
    return codex_text(text, image=Path(frame), timeout=300)


def _describer_for(bible: Mapping[str, Any], describer: Optional[Callable[..., Optional[str]]]
                   ) -> Optional[Callable[..., Optional[str]]]:
    if describer is not None:
        return describer
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    if isinstance(rules, dict) and str(rules.get(DESCRIBER_KEY) or "").strip().lower() == "neutral":
        return None
    return codex_opening_describer


# --------------------------------------------------------------------------------------------------------------- refresh
def refresh(project_dir: Any, *, extractor: Optional[Callable[..., bool]] = None, now: Any = None,
            duration_probe: Optional[Callable[[Path], Optional[float]]] = None,
            describer: Optional[Callable[..., Optional[str]]] = None) -> Dict[str, Any]:
    """Apply/refresh the chain ref of every CHAIN shot whose predecessor has an accepted take (flag ON only).

    ``now`` is accepted for callers that pass a clock; nothing time-dependent is written so a second run is a no-op.
    ``duration_probe(clip) -> seconds|None`` supplies the raw clip duration for the frame time (default: unknown; the
    default extractor clamps to the clip itself).

    First-frame mode (``chain_first_frame_v1``): the chain frame becomes the shot's ``first_frame_path`` and
    ``describer(frame, shot, names) -> str|None`` writes the opening state from that file (default: one Codex exec;
    world_rules ``chain_first_frame_describer: "neutral"`` = no model call). A model-written text recorded for the same
    frame is reused, so a second run neither calls the describer nor writes."""
    project = _project(project_dir)
    summary: Dict[str, Any] = {"applied": [], "waiting": [], "skipped_outstanding": [], "skipped_in_flight": [],
                               "skipped_take_sent": [], "kept_passed": [], "none": [], "written": False}
    bible = _load_bible(project)
    if not enabled(bible):
        return {"error": "FLAG_OFF"}
    ff_mode = first_frame_mode(bible)
    describe = _describer_for(bible, describer) if ff_mode else None
    manifest_path = project / MANIFEST_NAME
    try:
        original_text = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(original_text)
        shots = manifest["shots"]
    except (OSError, ValueError, KeyError, TypeError):
        return {"error": "NO_MANIFEST"}
    extractor = extractor or _default_extractor

    by_id = {str(s.get("shot_id")): s for s in shots}
    passed = _accepted(project, shots)
    qc = _qc_entries(project)
    in_flight = _in_flight(project)
    sent = _sent_designs(project, shots)
    changed: Dict[str, Dict[str, Any]] = {}  # shot_id -> old dict

    for index, shot in enumerate(shots):
        sid = str(shot.get("shot_id"))
        chain = shot.get("chain")
        if not isinstance(chain, dict):
            continue
        if chain.get("decision") != "CHAIN":
            summary["none"].append(sid)
            continue
        if sid in passed:
            summary["kept_passed"].append(sid)
            continue
        if sid in in_flight:
            summary["skipped_in_flight"].append(sid)
            continue
        if sid in sent:
            summary["skipped_take_sent"].append(sid)
            continue
        new = _strip_chain(shot)
        new_chain = new["chain"]
        new_chain.pop("frozen", None)
        prev_id = str(new_chain.get("prev_shot_id"))
        prev = by_id.get(prev_id)
        if ff_mode and prev is not None and _angle_key(prev) != _angle_key(shot):
            new_chain.update(decision="NONE", reason=ANGLE_CHANGE, depth=1, applied=None, waiting=None)
            summary["none"].append(sid)
        elif prev is None or prev_id not in passed:
            new_chain["applied"], new_chain["waiting"] = None, "predecessor has no accepted take"
            summary["waiting"].append(sid)
        else:
            clip = Path(passed[prev_id])
            t, source = _frame_time(prev, qc.get(prev_id), duration_probe(clip) if duration_probe else None)
            frame, sha = _frame_for(project, prev_id, clip, t, extractor)
            if frame is None:
                new_chain["applied"], new_chain["waiting"] = None, "frame extraction failed"
                summary["waiting"].append(sid)
            elif ff_mode:
                ref = _ref_string(project, frame, shot)
                frame_sha = _sha256(frame)
                old = chain.get("applied") if isinstance(chain.get("applied"), dict) else {}
                if old.get("mode") == "first_frame" and old.get("ref") == ref and old.get("frame_sha256") == frame_sha:
                    # the recorded result for this exact frame is reused, neutral included (never asked twice)
                    text, text_source = old.get("opening_text"), old.get("opening_source") or "neutral"
                else:
                    text, text_source = None, "neutral"
                    if describe is not None:
                        try:
                            text, text_source = describe(frame, new, _names(bible, new)), "model"
                        except Exception:
                            text = None
                new_chain["applied"] = _apply_first_frame(new, ref, t, sha, source, frame_sha, text, text_source)
                new_chain["waiting"] = None
                summary["applied"].append(sid)
            else:
                block, why = _apply_ref(new, _ref_string(project, frame, shot), t, sha, source)
                if block is None:
                    new_chain.update(decision="NONE", reason=why, depth=1, applied=None, waiting=None)
                    summary["none"].append(sid)
                else:
                    new_chain["applied"], new_chain["waiting"] = block, None
                    summary["applied"].append(sid)
        if new != shot:
            changed[sid] = shot
            shots[index] = new

    if changed:
        with film_ledger_lock(project):
            try:
                if manifest_path.read_text(encoding="utf-8") != original_text:
                    return {"error": "MANIFEST_CHANGED"}
            except OSError:
                return {"error": "NO_MANIFEST"}
            late_flight = _in_flight(project)
            # a successor QC accepted while frames were extracted must stay as accepted (sticky), re-read under the lock
            old_shots = json.loads(original_text)["shots"]
            late_passed = set(_accepted(project, old_shots)) | _sent_designs(project, old_shots)
            conflicts = {c["shot_id"] for c in outstanding_wave_conflicts(
                project, {str(s.get("shot_id")): resolve_paths(project, s) for s in shots if str(s.get("shot_id")) in changed})}
            for index, shot in enumerate(shots):
                sid = str(shot.get("shot_id"))
                if sid not in changed or not (sid in conflicts or sid in late_flight or sid in late_passed):
                    continue
                shots[index] = changed.pop(sid)  # leave the shot exactly as it was
                for key in ("applied", "waiting", "none"):
                    if sid in summary[key]:
                        summary[key].remove(sid)
                summary["skipped_outstanding" if sid in conflicts else "skipped_in_flight" if sid in late_flight
                        else "kept_passed"].append(sid)
            if changed:
                text = json.dumps(manifest, indent=2, ensure_ascii=False)
                tmp = manifest_path.with_name(f".{manifest_path.name}.tmp.{os.getpid()}")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, manifest_path)
                summary["written"] = True
    return summary


# ----------------------------------------------------------------------------------------------------------------- check
def _thumb_stats(path: Path) -> Tuple[float, float, List[float]]:
    from PIL import Image
    with Image.open(path) as img:
        im = img.convert("RGB").resize((64, 36))
        raw = im.tobytes()
        r, g, b = raw[0::3], raw[1::3], raw[2::3]
        hist = im.histogram()
    n = len(r) or 1
    mr, mg, mb = sum(r) / n, sum(g) / n, sum(b) / n
    luma = (0.299 * mr + 0.587 * mg + 0.114 * mb) / 255.0
    bins = [float(sum(hist[c * 256 + i * 8: c * 256 + i * 8 + 8])) for c in range(3) for i in range(32)]
    return luma, mr / max(mb, 1e-6), bins


def _pearson(a: List[float], b: List[float]) -> float:
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    if va == 0 or vb == 0:
        return 1.0 if a == b else 0.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / ((va * vb) ** 0.5)


def check(project_dir: Any, *, extractor: Optional[Callable[..., bool]] = None, judge: Optional[Callable[..., Any]] = None,
          duration_probe: Optional[Callable[[Path], Optional[float]]] = None) -> Dict[str, Any]:
    """Advisory adjacency report for consecutive same-scene shots that both have an accepted take (flag ON only)."""
    project = _project(project_dir)
    if not enabled(_load_bible(project)):
        return {"error": "FLAG_OFF"}
    manifest = _load_manifest(project)
    if manifest is None:
        return {"error": "NO_MANIFEST"}
    extractor = extractor or _default_extractor
    shots = _order_sorted([s for s in manifest["shots"] if isinstance(s, dict)])
    passed = _accepted(project, shots)
    qc = _qc_entries(project)
    report: Dict[str, Any] = {"version": VERSION, "advisory": True, "option_b": OPTION_B, "pairs": []}
    with tempfile.TemporaryDirectory(prefix="chain_check_") as tmp_name:
        tmp = Path(tmp_name)
        for prev, nxt in zip(shots, shots[1:]):
            pid, nid = str(prev.get("shot_id")), str(nxt.get("shot_id"))
            if pid not in passed or nid not in passed or _scene_key(prev, None) != _scene_key(nxt, None):
                continue
            entry: Dict[str, Any] = {"prev": pid, "next": nid, "scene_key": _scene_key(nxt, None), "flags": [], "flag": False}
            try:
                a, b = tmp / f"{pid}_end.png", tmp / f"{nid}_start.png"
                end_s, _ = _frame_time(prev, qc.get(pid), duration_probe(Path(passed[pid])) if duration_probe else None)
                if not (extractor(Path(passed[pid]), a, end_s) and extractor(Path(passed[nid]), b, 0.0)):
                    raise RuntimeError("frame extraction failed")
                (l1, rb1, h1), (l2, rb2, h2) = _thumb_stats(a), _thumb_stats(b)
                corr = _pearson(h1, h2)
                entry.update(luma_prev=round(l1, 4), luma_next=round(l2, 4), luma_delta=round(abs(l2 - l1), 4),
                             rb_prev=round(rb1, 4), rb_next=round(rb2, 4), rb_delta=round(abs(rb2 - rb1), 4),
                             hist_corr=round(corr, 4))
                if abs(l2 - l1) > LUMA_DELTA_MAX:
                    entry["flags"].append("luma_jump")
                if abs(rb2 - rb1) > RB_DELTA_MAX:
                    entry["flags"].append("color_temperature_jump")
                if corr < HIST_CORR_MIN:
                    entry["flags"].append("histogram_mismatch")
                entry["flag"] = bool(entry["flags"])
            except Exception as exc:  # advisory report: one bad pair never stops the rest
                entry["error"] = f"{type(exc).__name__}: {exc}"[:160]
            if judge is not None:
                try:
                    verdict = judge(Path(passed[nid]), nxt, previous=Path(passed[pid]))
                    entry["continuity"] = verdict.get("CONTINUITY") if isinstance(verdict, dict) else None
                except Exception as exc:
                    entry["judge_error"] = f"{type(exc).__name__}: {exc}"[:160]
            report["pairs"].append(entry)
    (project / REPORT_NAME).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


# -------------------------------------------------------------------------------------------------------------- plan view
def plan_report(project_dir: Any) -> Dict[str, Any]:
    """Read-only dry run over the current manifest: per shot decision/reason/prev/depth, the ref a chain would drop and,
    for an accepted predecessor, the frame source/time it would use."""
    project = _project(project_dir)
    bible = _load_bible(project)
    manifest = _load_manifest(project)
    if manifest is None:
        return {"error": "NO_MANIFEST"}
    shots = [s for s in manifest["shots"] if isinstance(s, dict)]
    states = continuity_states(bible, _load_beats(project), shots)
    max_depth, pairs = _rules(bible)
    ff_mode = first_frame_mode(bible)
    plan = chain_plan(shots, states, max_depth=max_depth, pairs=pairs, same_angle=ff_mode)
    by_id = {str(s.get("shot_id")): s for s in shots}
    passed = _accepted(project, shots)
    qc = _qc_entries(project)
    rows: List[Dict[str, Any]] = []
    for shot in _order_sorted(shots):
        sid = str(shot.get("shot_id"))
        block = shot.get("chain") if isinstance(shot.get("chain"), dict) else plan[sid]
        row: Dict[str, Any] = {"shot_id": sid, "prev_shot_id": block.get("prev_shot_id"), "decision": block.get("decision"),
                               "reason": block.get("reason"), "depth": block.get("depth"),
                               "sentence": continuity_sentence(states[sid]), "would_drop": None,
                               "frame_source": None, "frame_s": None}
        if block.get("decision") == "CHAIN" and ff_mode:
            row["would_drop"] = _strip_chain(shot).get("first_frame_path")
            prev_id = str(block.get("prev_shot_id"))
            if prev_id in passed and prev_id in by_id:
                row["frame_s"], row["frame_source"] = _frame_time(by_id[prev_id], qc.get(prev_id), None)
        elif block.get("decision") == "CHAIN":
            probe, why = _apply_ref(_strip_chain(shot), "<chain frame>", None, "")
            if probe is None:
                row["decision"], row["reason"] = "NONE", why
            else:
                row["would_drop"] = probe["dropped_ref"]
                prev_id = str(block.get("prev_shot_id"))
                if prev_id in passed and prev_id in by_id:
                    row["frame_s"], row["frame_source"] = _frame_time(by_id[prev_id], qc.get(prev_id), None)
        rows.append(row)
    counts = {"CHAIN": sum(1 for r in rows if r["decision"] == "CHAIN"), "NONE": sum(1 for r in rows if r["decision"] != "CHAIN")}
    out = {"version": VERSION, "flag": enabled(bible), "max_depth": max_depth, "pairs": pairs, "counts": counts, "shots": rows}
    if ff_mode:   # key only in first-frame mode: flag OFF output stays main's
        out["first_frame_mode"] = True
    return out


# ------------------------------------------------------------------------------------------------------------------ CLI
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="take_chaining", description="Take chaining: plan (dry run) | refresh | check")
    parser.add_argument("command", choices=("plan", "refresh", "check"))
    parser.add_argument("project")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    project = Path(args.project)
    if not project.is_dir():
        print(f"error: {project} is not a directory", file=sys.stderr)
        return 2
    result = {"plan": plan_report, "refresh": refresh, "check": check}[args.command](project)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif "error" in result:
        print(f"error: {result['error']}")
    elif args.command == "plan":
        print(f"plan: {result['counts']['CHAIN']} chain, {result['counts']['NONE']} none (flag {'on' if result['flag'] else 'off'})")
    elif args.command == "refresh":
        print("refresh: " + ", ".join(f"{k}={len(v)}" for k, v in result.items() if isinstance(v, list)) + f", written={result['written']}")
    else:
        print(f"check: {len(result['pairs'])} pairs, {sum(1 for p in result['pairs'] if p.get('flag'))} flagged -> {REPORT_NAME}")
    return 2 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
