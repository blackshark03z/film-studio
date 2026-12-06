"""Keyframe staging checks (WS-B): catch the staging defects that cost a KF rework round, before any still is made.

Pure functions over beats or compiled shots (same field names) plus the story bible. No I/O, no network, depends
only on `preprod_axis`. Findings use the review-finding shape plus a `fix` hint:

    {"source": "kf_staging", "class": CODE, "severity": "HARD"|"WARN", "beat_id", "shot_id", "finding", "fix"}

Codes
- AXIS_TEXT_CONFLICT (HARD, D1): a bare frame-placement phrase ("foreground left", "right of frame") whose owner is a
  character, contradicting where the bible axis puts that character when facing a partner. `preprod_axis` only reads
  the explicit "screen-left/right" token, so "foreground left" slipped through to a still.
- FRAMING_OPENING_CONFLICT (HARD, D3): the framing cannot show what opening_state says is the only thing in frame
  ("Medium Shot" + "only shins and feet in frame"). WARN for the reverse (close framing, body parts it cannot hold).
- REVERSE_OTS_SWAP_RISK (WARN, D4): one scene mixes over-the-shoulder shots over different shoulders. The reverse
  OTS shot is where a keyframe model swaps the two identities.
- KEY_PROP_STATE_COLLISION (HARD, D2): two shots share one keyframe_key but carry different tracked prop state.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional

try:
    from . import preprod_axis as AX
except ImportError:  # pragma: no cover - legacy flat import path
    from core import preprod_axis as AX

SOURCE = "kf_staging"

# ---------------------------------------------------------------------------------------------------------- D1
_BODY_AFTER = r"(?!\s+(?:hand|arm|shoulder|foot|feet|leg|eye|ear|cheek|side of (?:his|her|their)))"
_PLACE_RE = re.compile(
    r"\b(?:(?:foreground|background|midground|mid-ground|frame)[- ](?P<a>left|right)" + _BODY_AFTER + r"|"
    r"(?P<b>left|right)[- ](?:foreground|background|midground|"
    r"(?:side|edge|third|half|corner)(?: of (?:the )?(?:frame|shot|screen|image))?|of (?:the )?(?:frame|shot|screen|image)|"
    r"frame))\b", re.I)
_OWNER_MAX = 90
# Words between the character's name and the placement phrase that break "the character's own position": a negation,
# or a preposition/verb that brings in ANOTHER thing ("beside a lamp", "holding a flag", "with the dog").
_GAP_BREAKS = re.compile(
    r"\b(?:not|never|no|nor|without|instead|rather|than|unless|if|while|as|beside|next|near|behind|by|with|from|"
    r"toward|towards|away|opposite|facing|past|between|around|holding|carrying|carries|holds|over|under|above|"
    r"below|through|against|but|except)\b|n['’]t", re.I)
_BODYISH = r"(?:shoulders?|backs?|heads?|silhouettes?|profiles?|faces?|figures?|bod(?:y|ies)|hair|hats?|torsos?|arms?|hands?)"


_OWN_WORDS = frozenset(
    "is are was were be been stands stand standing stood sits sit sitting waits wait waiting stays stay staying remains "
    "remain positioned located appears fill fills filling occupy occupies occupying dominate dominates dominating "
    "in at on to of the his her their and s side edge".split())
_OWN_BODY = re.compile(rf"^{_BODYISH}$", re.I)


def _own_position(gap: str) -> bool:
    """True when ``gap`` (the text between a character's name and a placement phrase) keeps the phrase the character's
    own: no negation, no other entity, no indefinite article, and a possessive only on the character's body."""
    g = gap.strip(" ,:-")
    if len(g.split()) > 12 or _GAP_BREAKS.search(g) or re.search(r"\b(?:a|an)\b", g, re.I):
        return False
    # whitelist: any other word between the name and the phrase may be another object ("places the towel in the ...")
    if any(w not in _OWN_WORDS and not _OWN_BODY.match(w) for w in re.findall(r"[a-z]+", g.lower())):
        return False
    if re.search(r"['’]s", g):
        if not all(re.match(rf"(?:\w+\s+)?{_BODYISH}\b", x, re.I) for x in re.split(r"['’]s\s+", g)[1:2]):
            return False
    elif re.search(r"\band\b", g, re.I):
        return False
    return True


def _place_side(m: "re.Match[str]") -> str:
    return "screen-" + (m.group("a") or m.group("b")).lower()


def axis_text_conflicts(item: Dict[str, Any], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """D1. Only a two-character, opposite-axis frame is judged (the bible fixes who stands where); anything else is
    left alone, so a crowd 'on the left' or a lone subject never trips it."""
    rows = AX.axis_table(bible)
    present = [str(p) for p in item.get("characters_present") or []]
    by_id = {r["id"]: r for r in rows}
    if len(present) != 2 or not all(p in by_id for p in present):
        return []
    if by_id[present[0]]["axis"] == by_id[present[1]]["axis"]:
        return []
    pats = AX._name_patterns([by_id[p] for p in present])
    out: List[Dict[str, Any]] = []
    for field in ("action_summary", "opening_state", "foreground_element", "subtext"):
        text = str(item.get(field) or "")
        for sent in re.split(r"[.;!?\n]+", text):
            mentions = sorted((m.end(), cid) for rx, cid in pats for m in rx.finditer(sent))
            for pm in _PLACE_RE.finditer(sent):
                before = [(e, cid) for e, cid in mentions if e <= pm.start()]
                if not before:
                    continue
                end, cid = before[-1]
                if pm.start() - end > _OWNER_MAX:
                    continue
                side = _place_side(pm)
                row = by_id[cid]
                if side != row["stands"]:
                    # HARD only when the phrase is grammatically the character's own; a free-text regex that cannot
                    # tell ("stands beside a lamp in the foreground left", "does not stand ...") only warns.
                    own = _own_position(sent[end:pm.start()])
                    out.append(_f(
                        "AXIS_TEXT_CONFLICT", "HARD" if own else "WARN", item,
                        f"{field}: '{pm.group(0)}' puts {row['name']} ({cid}) {side}, but the bible axis "
                        f"(looks {row['axis']}) stands them {row['stands']} when facing their partner: "
                        f"'{sent.strip()[:120]}'",
                        f"write '{row['stands'].replace('screen-', '')}' instead of "
                        f"'{pm.group('a') or pm.group('b')}' for {row['name']}, or drop the side word"))
    return out


# ---------------------------------------------------------------------------------------------------------- D3
_LOWER = r"(?:shins?|feet|foot|legs?|knees?|ankles?|toes?|boots?|shoes?|calves|calf)"
_HANDS = r"(?:hands?|fingers?|knuckles?|palms?|wrists?)"
_FACE = r"(?:faces?|eyes?|mouth|lips|heads?)"
_ONLY_RE = re.compile(
    r"\bonly\s+(?:(?:the|his|her|their|a|an)\s+)?(?P<parts>[a-z ,'\-]{2,60}?)\s*"
    r"(?:\bin\s+(?:the\s+)?(?:frame|shot|view)|\bvisible|\bis\s+seen|\bare\s+seen|\bshown|\bshowing)", re.I)


def framing_tier(framing: Any) -> str:
    """wide | medium | mcu | close | '' from a free-text framing label."""
    f = str(framing or "").lower()
    if not f:
        return ""
    if re.search(r"extreme close|\becu\b|insert|macro|close[- ]?up", f) and "medium" not in f:
        return "close"
    if "medium close" in f or "mcu" in f or "chest-up" in f or "bust" in f:
        return "mcu"
    if re.search(r"wide|establishing|long shot|\bels\b|master", f) and "medium wide" not in f:
        return "wide"
    if re.search(r"medium|two-shot|cowboy|\bmws?\b|\bms\b|over-the-shoulder|\bots\b", f):
        return "medium"
    if "close" in f:
        return "close"
    return ""


# The only tail that keeps an "only X visible" clause STRONG; any other tail (through/behind/sticking out of ...) is weak.
_STRONG_TAIL = re.compile(r"(?:(?:in|within)\s+(?:the\s+)?(?:frame|shot|view))?", re.I)


def only_clause(item: Dict[str, Any]) -> Optional[tuple]:
    """``(parts, strong)`` of the first 'only X in frame / visible' clause of opening_state/action_summary, else None.
    ``strong`` = the clause says the FRAME holds only that part ('only X in the frame/shot/view', or 'only X visible'
    with nothing after it); 'only her hands are visible through the window' is weak (the part is seen THROUGH or
    BEHIND something, so the frame holds more)."""
    for field in ("opening_state", "action_summary"):
        text = str(item.get(field) or "")
        m = _ONLY_RE.search(text)
        if m:
            tail = re.split(r"[.;,:\n]| and | while | as | but ", text[m.end():], maxsplit=1)[0].strip()
            strong = bool(_STRONG_TAIL.fullmatch(tail))  # anything else after it ("through", "sticking out of" ...) is weak
            return m.group("parts").strip(), strong
    return None


def only_parts(item: Dict[str, Any]) -> Optional[str]:
    """The STRONG 'only X in frame' clause of opening_state/action_summary (parts text), else None."""
    c = only_clause(item)
    return c[0] if c and c[1] else None


def body_part_kind(parts: str) -> str:
    """lower | hands | face | '' for the body parts an 'only ... in frame' clause names."""
    p = (parts or "").lower()
    if re.search(rf"\b{_LOWER}\b", p):
        return "lower"
    if re.search(rf"\b{_HANDS}\b", p):
        return "hands"
    if re.search(rf"\b{_FACE}\b", p):
        return "face"
    return ""


_LOWER_FOCUS_RE = re.compile(
    rf"\b(?:low[- ]angle|close(?:[- ]?up)?|tight|insert|macro|ecu|cu)\b[^.;]{{0,25}}?\b(?:on|of)\s+"
    rf"(?:[\w'’]+\s+){{0,3}}?{_LOWER}\b", re.I)


def body_part_only(item: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """D17. A frame that is ONLY a body part: a keyframe crop of it makes the video model restore the hidden body
    (full figure, other clothes). Lower limbs (shins, feet, legs ...) rate RED; hands or eyes only rate AMBER.
    Returns {level, kind, evidence} or None."""
    text = " ".join(str(item.get(k) or "") for k in ("opening_state", "action_summary"))
    parts = only_parts(item)
    if parts:
        kind = body_part_kind(parts)
        if kind == "lower":
            return {"level": "RED", "kind": "lower", "evidence": f"only {parts} in frame"}
        if kind == "hands" or re.fullmatch(r"(?:the |his |her )?eyes?", parts.strip(), re.I):
            return {"level": "AMBER", "kind": "hands" if kind == "hands" else "eyes",
                    "evidence": f"only {parts} in frame"}
    m = _LOWER_FOCUS_RE.search(str(item.get("action_summary") or "")) or _LOWER_FOCUS_RE.search(
        str(item.get("opening_state") or ""))
    if m:
        return {"level": "RED", "kind": "lower", "evidence": m.group(0)[:80]}
    return None


_BODY_WIDE_WORDS = re.compile(r"\b(full[- ]body|head to toe|whole figure|full figure|from head to foot)\b", re.I)


def framing_opening_conflicts(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """D3."""
    tier = framing_tier(item.get("framing"))
    if not tier:
        return []
    out: List[Dict[str, Any]] = []
    clause = only_clause(item)
    parts = clause[0] if clause else ""
    kind = body_part_kind(parts) if parts else ""
    framing = item.get("framing")
    if clause and not clause[1]:  # a part seen THROUGH/BEHIND something does not say the frame holds only that part
        if (kind == "lower" and tier in ("wide", "medium", "mcu")) or (kind == "hands" and tier in ("wide", "medium"))                 or (kind == "face" and tier == "wide"):
            out.append(_f("FRAMING_OPENING_CONFLICT", "WARN", item,
                          f"opening_state 'only {parts} ...' with framing '{framing}': check the frame holds more than that part",
                          "say what else the frame holds, or use a close framing if the part really is all of it"))
        return out
    if kind == "lower" and tier in ("wide", "medium", "mcu"):
        out.append(_f("FRAMING_OPENING_CONFLICT", "HARD", item,
                      f"framing '{framing}' cannot hold opening_state 'only {parts} in frame' (a {tier} frame shows "
                      f"the torso or more)",
                      "restage as a low-angle close shot of the feet, or drop 'only ...' and stage the whole figure "
                      "(see D17: a body-part-only frame is RED, so the whole figure is the safe fix)"))
    elif kind == "hands" and tier in ("wide", "medium"):
        out.append(_f("FRAMING_OPENING_CONFLICT", "HARD", item,
                      f"framing '{framing}' cannot hold opening_state 'only {parts} in frame'",
                      "use a close-up framing for the hands, or stage the whole figure"))
    elif kind == "face" and tier == "wide":
        out.append(_f("FRAMING_OPENING_CONFLICT", "HARD", item,
                      f"framing '{framing}' cannot hold opening_state 'only {parts} in frame'",
                      "use a close-up framing, or drop 'only ...'"))
    elif tier in ("mcu", "close") and _BODY_WIDE_WORDS.search(str(item.get("opening_state") or "")):
        out.append(_f("FRAMING_OPENING_CONFLICT", "WARN", item,
                      f"framing '{framing}' is too tight for a full-body opening_state",
                      "widen the framing to a medium or wide shot, or trim the opening_state to what the frame holds"))
    return out


# ---------------------------------------------------------------------------------------------------------- D4
_OTS_FRAMING = re.compile(r"over[- ]the[- ]shoulder|\bots\b", re.I)
_OTS_OWNER = re.compile(r"\b(?:over|off-?axis from|behind|past)\s+(?P<name>[A-Z][\w'’\- ]{1,30}?)(?:['’]s)\s+(?:\w+\s+)?shoulder")
_OTS_FOREGROUND = re.compile(r"(?P<name>[A-Z][a-z]{2,})['’]s\s+(?:\w+\s+)?shoulder\b.{0,40}\bforeground", re.I)


def ots_owner(item: Dict[str, Any], bible: Dict[str, Any]) -> Optional[str]:
    """Character id whose shoulder / back is the foreground of an over-the-shoulder shot, else None."""
    blk = item.get("blocking") if isinstance(item.get("blocking"), dict) else {}
    explicit_shd = str(item.get("ots_shoulder_cid") or blk.get("ots_shoulder_cid") or "").strip()
    if explicit_shd:
        known_ids = {str(c.get("id")) for c in (bible or {}).get("characters") or [] if isinstance(c, dict) and c.get("id")}
        if not known_ids or explicit_shd in known_ids:
            return explicit_shd
    cam = str(item.get("camera_angle") or "")
    text = " ".join(str(item.get(k) or "") for k in ("action_summary", "opening_state"))
    is_ots = bool(_OTS_FRAMING.search(str(item.get("framing") or ""))) or bool(_OTS_OWNER.search(cam))
    if not is_ots:
        return None
    rows = AX.axis_table(bible)
    chars = [{"id": c["id"], "name": str(c.get("name") or c["id"]), "aliases": c.get("aliases") or [],
              "axis": "", "stands": ""} for c in bible.get("characters") or [] if c.get("id")]
    pats = AX._name_patterns(chars if chars else rows)
    for src, rx in ((cam, _OTS_OWNER), (text, _OTS_FOREGROUND)):
        m = rx.search(src)
        if not m:
            continue
        nm = m.group("name")
        for pat, cid in pats:
            if pat.search(nm):
                return cid
    return None


def reverse_ots_findings(items: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """D4. Per (location, chapter): the most common OTS foreground character is 'forward'; an OTS shot over another
    character's shoulder is the reverse angle, the identity-swap risk."""
    groups: Dict[tuple, List[tuple]] = {}
    for it in items:
        owner = ots_owner(it, bible)
        if owner:
            groups.setdefault((it.get("location"), it.get("chapter_id") or it.get("scene_id")), []).append((it, owner))
    names = {c["id"]: str(c.get("name") or c["id"]) for c in bible.get("characters") or [] if c.get("id")}
    out: List[Dict[str, Any]] = []
    for grp in groups.values():
        owners = [o for _, o in grp]
        if len(set(owners)) < 2:
            continue
        counts = Counter(owners)
        top = max(counts.values())
        forward = next(o for o in owners if counts[o] == top)
        for it, o in grp:
            if o != forward:
                out.append(_f(
                    "REVERSE_OTS_SWAP_RISK", "WARN", it,
                    f"reverse over-the-shoulder: foreground is {names.get(o, o)} while this scene's other OTS shots "
                    f"are over {names.get(forward, forward)}; a keyframe model often swaps the two faces here",
                    f"restage as a single of the facing character with the listener off-screen, or bind a layout_ref "
                    f"plus a kf_check identity on {names.get(forward, forward)}'s face before sending"))
    return out


# ---------------------------------------------------------------------------------------------------------- D2 carry
# Only EXPLICIT leave-the-scene states count. "taken in his hand", "held", "carried", "dropped" and a bare "removed"
# leave the prop in the scene, so they never carry (a wrong carry re-keys an approved still for nothing).
_GONE_RE = re.compile(
    r"\b(?:gone|destroyed|no longer (?:in (?:the )?(?:scene|room|frame|shot|view)|on[- ]?screen)|"
    r"leaves? (?:the )?(?:scene|room|frame|shot)|left the (?:scene|room|frame|shot)|"
    r"removed from the (?:scene|room|frame|shot)|off-?screen|off-?frame|out of (?:the )?(?:frame|shot|scene|view)|"
    r"taken out of (?:the )?(?:scene|room|frame|shot))\b", re.I)
_NEG_RE = re.compile(r"\b(?:not|never|nor|without|hasn['’]t|isn['’]t|doesn['’]t|won['’]t)\b|n['’]t\b", re.I)
_HELD_RE = re.compile(r"\b(?:held|holds?|holding|in (?:his|her|their|one|the) hands?|in hand|clutch\w*|gripp\w*)\b", re.I)


def is_gone(state: Any) -> bool:
    """True when a tracked prop state says the prop LEFT the scene: an explicit leave-the-scene phrase in a clause that
    is neither negated nor about the prop being held."""
    for clause in re.split(r"[.;]", str(state or "")):
        if _GONE_RE.search(clause) and not _NEG_RE.search(clause) and not _HELD_RE.search(clause):
            return True
    return False


_POST_ANCHOR_FILL_RE = re.compile(r"__dp_travel\d*$", re.I)


def _nums(key: str) -> List[int]:
    return [int(x) for x in re.findall(r"\d+", str(key))]


class CarriedProps:
    """Props whose tracked state says they LEFT the scene (thrown, pulled off, taken ...). Every later beat of the same
    chapter that has no state entry of its own for that prop still has to show it gone: `at(beat_id)` returns
    [(prop_id, prop_name, state)]. Beat-keyed windows only (chapter windows already apply to their whole chapter)."""

    def __init__(self, props_ledger: List[Dict[str, Any]], beats: List[Dict[str, Any]]):
        self.chapter_of: Dict[int, str] = {}
        for b in beats:
            ns = _nums(b.get("prop_source_beat_id") or b.get("beat_id") or "")
            if ns:
                self.chapter_of.setdefault(ns[0], str(b.get("chapter_id") or ""))
        self.props: List[tuple] = []
        for p in props_ledger or []:
            wins = []
            for key, val in (p.get("state_tracking") or {}).items():
                if not re.match(r"^(?:beat|b)[_\-\s]*\d+", str(key).strip(), re.I):
                    continue
                ns = _nums(key)
                if ns:
                    wins.append((ns[0], ns[-1], str(val)))
            if any(is_gone(w[2]) for w in wins):
                self.props.append((str(p.get("id") or ""), str(p.get("name") or p.get("id") or ""), sorted(wins)))

    def at(self, beat_id: Optional[str], chapter_id: Optional[str], *, is_pre_anchor_fill: bool = False) -> List[tuple]:
        ns = _nums(beat_id or "")
        if not ns or not self.props:
            return []
        cur = ns[0]
        out = []
        for pid, name, wins in self.props:
            if is_pre_anchor_fill:
                if _POST_ANCHOR_FILL_RE.search(str(beat_id or "")):
                    # Departure / road travel fills (`location_graph.plan_trip` at="from") run AFTER beat `cur`,
                    # so any window starting at or before `cur` (including a restoration at `cur`) is already in effect.
                    before = [w for w in wins if w[0] <= cur]
                else:
                    # Pre-anchor fill runs immediately before beat `cur`: any window starting before `cur`
                    # (including a range like B609-B611 already active across `cur`) has already taken effect;
                    # only a window starting at `cur` itself has not happened yet.
                    before = [w for w in wins if w[0] < cur]
            else:
                if any(first <= cur <= last for first, last, _ in wins):
                    continue  # the beat has its own tracked state for this prop
                before = [w for w in wins if w[1] < cur]
            if not before:
                continue
            last = before[-1]
            if is_gone(last[2]) and self.chapter_of.get(last[0], "") == str(chapter_id or ""):
                out.append((pid, name, last[2]))
        return out


def carried_state_text(carried: List[tuple]) -> str:
    """The one line that goes into the keyframe key and the KF prompt ('' when nothing is carried)."""
    return "; ".join(f"{name} is no longer in the scene ({state.rstrip('.')})" for _, name, state in carried)


# ---------------------------------------------------------------------------------------------------------- D2 guard
def key_prop_collisions(shots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Two shots sharing one keyframe_key but carrying different `prop_state` (set by the compiler) would reuse a
    stale keyframe. The compiler folds the carried state into the key, so this only fires if that regresses."""
    seen: Dict[str, tuple] = {}
    out: List[Dict[str, Any]] = []
    for s in shots:
        key = s.get("keyframe_key")
        if not key:
            continue
        state = s.get("prop_state_carried") or ""
        if key in seen and seen[key][0] != state:
            out.append(_f("KEY_PROP_STATE_COLLISION", "HARD", s,
                          f"shot shares keyframe_key '{key}' with {seen[key][1]} but carries prop state "
                          f"'{state or 'none'}' vs '{seen[key][0] or 'none'}'",
                          "recompile so the carried prop state is part of the keyframe_key"))
        else:
            seen.setdefault(key, (state, s.get("shot_id")))
    return out


def rekey_findings(shots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """D2: shots the compiler could not bind to an approved still because the carried prop state changed their key
    (`key_prop_state_rekey` = {old_key, new_key, old_still}). WARN: the old still drew the prop, so it must not be reused
    silently, and it must not vanish silently either."""
    out: List[Dict[str, Any]] = []
    for s in shots:
        r = s.get("key_prop_state_rekey")
        if isinstance(r, dict):
            out.append(_f("KEY_PROP_STATE_REKEY", "WARN", s,
                          f"approved still {r.get('old_still')} was drawn under key '{r.get('old_key')}' but the prop "
                          f"state now gives key '{r.get('new_key')}': the shot has no keyframe until it is redrawn",
                          "redraw this keyframe without the prop (the KF prompt carries the continuity note), or keep "
                          "the old still only after a human confirms it shows the prop gone"))
    return out


# ---------------------------------------------------------------------------------------------------------- L69a
# A lead beat shot wide/full, or with the face down/away, puts the face under ~10 % of the frame height: the face gate
# cannot verify identity and the video model cannot hold it (L69: 7 farmer25 shots failed 4-7 sends each). No beat or
# shot field marks "identity-critical" in the code, so this is WARN only.
_FULL_RE = re.compile(r"\bfull[- ](?:body|shot|figure|length)\b|\bfigure in full\b", re.I)


def face_away_phrase(text: str) -> str:
    """The first phrase of ``text`` that puts the lead's face down/away, or ``""``. A negated phrase ('does not look
    away'), 'lit from behind' and 'looks down the road' are not a face turned away. (The rule lives in the neutral
    ``studio_face.design_exempt``: the keyframe check and the take gate use the same one.)"""
    from studio_face.design_exempt import face_away_phrase as _rule  # neutral package (import boundary)
    return _rule(text)


def is_insert_item(it: Dict[str, Any]) -> bool:
    """A prop/state insert (no person to verify): by shot_role/framing, ``cutaway_type`` or ``staging.kind``."""
    return (str(it.get("shot_role") or "").lower() == "insert" or "insert" in str(it.get("framing") or "").lower()
            or it.get("cutaway_type") == "prop_insert" or (it.get("staging") or {}).get("kind") == "state_insert")


def lead_face_findings(items: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """L69a. WARN ``LEAD_FACE_UNVERIFIABLE`` for a beat/shot that features the lead character and is framed wide or full,
    or whose opening_state puts the face down/away. Skips insert/prop shots (no person to verify)."""
    from studio_face.characters import lead_character  # neutral package (import boundary)
    chars = [c for c in (bible or {}).get("characters") or [] if isinstance(c, dict)]
    lead = lead_character([i for i in items if isinstance(i, dict)], chars, bible=bible)
    out: List[Dict[str, Any]] = []
    if not lead:
        return out
    for it in items:
        if lead not in [str(c) for c in it.get("characters_present") or []]:
            continue
        if is_insert_item(it) or it.get("lead_face_required") is False:   # T2: off-face by design / not needed
            continue
        framing = str(it.get("framing") or "")
        why = ""
        if framing_tier(framing) == "wide" or _FULL_RE.search(framing):
            why = f"framing '{framing}' puts the lead's face under ~10% of the frame height"
        else:
            phrase = face_away_phrase(str(it.get("opening_state") or ""))
            if phrase:
                why = f"opening_state '{phrase}' has the lead's face down/away"
        if why:
            out.append(_f("LEAD_FACE_UNVERIFIABLE", "WARN", it,
                          f"{why}: the face gate cannot verify identity and the video model cannot hold it",
                          "run `framing-gate <project> --apply` (T2): it marks the shot lead_face_required: false "
                          "when the face is not needed, or restages a face-needed shot to a medium frontal camera; "
                          "do not resend an identical wide design after the 2nd gate failure"))
    return out


# ---------------------------------------------------------------------------------------------------- WP1 item 4
# A wide/full-body frame carrying a long line: the mouth is a few pixels, so lip-sync cannot read and the line runs
# past one clip (agy 3-min run: the long wide dialogue shots were the ones redone or cut). WARN only.
WIDE_DIALOGUE_MAX_WORDS = 12


_OFF_LIP_MODES = frozenset({"off_lip", "elevated_spatial_geography", "ots_listener_reaction"})
_OFF_LIP_VIS = frozenset({"distant_wide", "back_of_speaker", "offscreen_speaker"})


def wide_dialogue_findings(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """WARN ``WIDE_LONG_DIALOGUE`` for a beat/shot framed wide or full body whose ``dialogue`` has more than
    ``WIDE_DIALOGUE_MAX_WORDS`` words. Inserts and intentional non-lip dialogue coverage shots are skipped."""
    out: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict) or is_insert_item(it):
            continue
        lip_mode = str(it.get("dialogue_lip_mode") or "").strip().lower()
        lip_vis = str(it.get("lip_visibility") or "").strip().lower()
        if lip_mode in _OFF_LIP_MODES or lip_vis in _OFF_LIP_VIS:
            continue
        words = len(str(it.get("dialogue") or "").split())
        framing = str(it.get("framing") or "")
        if words <= WIDE_DIALOGUE_MAX_WORDS:
            continue
        if framing_tier(framing) == "wide" or _FULL_RE.search(framing):
            out.append(_f("WIDE_LONG_DIALOGUE", "WARN", it,
                          f"framing '{framing}' carries a {words}-word line (> {WIDE_DIALOGUE_MAX_WORDS}): the mouth "
                          "is too small to read lip-sync and the line outruns one clip",
                          "frame the speaker medium/MCU for the line, or split it: keep the wide for the action and "
                          "move the line to a closer shot or off-screen voice"))
    return out


# ---------------------------------------------------------------------------------------------------------- entry
def _f(code: str, severity: str, item: Dict[str, Any], text: str, fix: str) -> Dict[str, Any]:
    return {"source": SOURCE, "class": code, "severity": severity, "beat_id": item.get("beat_id"),
            "shot_id": item.get("shot_id"), "finding": text, "fix": fix}


def check(items: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """All staging findings for beats or compiled shots (read-only)."""
    out: List[Dict[str, Any]] = []
    for it in items:
        out.extend(axis_text_conflicts(it, bible))
        out.extend(framing_opening_conflicts(it))
    out.extend(reverse_ots_findings(items, bible))
    out.extend(key_prop_collisions(items))
    out.extend(rekey_findings(items))
    out.extend(lead_face_findings(items, bible))
    out.extend(wide_dialogue_findings(items))
    return out


def format_finding(f: Dict[str, Any]) -> str:
    where = f.get("shot_id") or f.get("beat_id") or "-"
    return f"{f['class']} [{where}] {f['finding']} | fix: {f.get('fix', '')}"
