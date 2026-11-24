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
                    out.append(_f(
                        "AXIS_TEXT_CONFLICT", "HARD", item,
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


def only_parts(item: Dict[str, Any]) -> Optional[str]:
    """The 'only X in frame' clause of opening_state/action_summary (parts text), else None."""
    for field in ("opening_state", "action_summary"):
        m = _ONLY_RE.search(str(item.get(field) or ""))
        if m:
            return m.group("parts").strip()
    return None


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
    parts = only_parts(item)
    kind = body_part_kind(parts) if parts else ""
    framing = item.get("framing")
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
_GONE_RE = re.compile(r"\b(thrown|throws?|flung|tossed|hurled|pulled off|pulls? off|ripped|torn off|taken|takes|"
                      r"removed|dropped|discarded|gone|off-?frame|out of frame|snatched)\b", re.I)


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
            if any(_GONE_RE.search(w[2]) for w in wins):
                self.props.append((str(p.get("id") or ""), str(p.get("name") or p.get("id") or ""), sorted(wins)))

    def at(self, beat_id: Optional[str], chapter_id: Optional[str]) -> List[tuple]:
        ns = _nums(beat_id or "")
        if not ns or not self.props:
            return []
        cur = ns[0]
        out = []
        for pid, name, wins in self.props:
            if any(first <= cur <= last for first, last, _ in wins):
                continue  # the beat has its own tracked state for this prop
            before = [w for w in wins if w[1] < cur]
            if not before:
                continue
            last = before[-1]
            if _GONE_RE.search(last[2]) and self.chapter_of.get(last[0], "") == str(chapter_id or ""):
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
    return out


def format_finding(f: Dict[str, Any]) -> str:
    where = f.get("shot_id") or f.get("beat_id") or "-"
    return f"{f['class']} [{where}] {f['finding']} | fix: {f.get('fix', '')}"
