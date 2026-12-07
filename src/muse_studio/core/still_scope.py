"""Opt-in shot scope for still prompts and prop sheets; never changes video state."""
from __future__ import annotations

import re
from typing import Any, Mapping

from . import causal_state as cs

START = "Starting state (first frame, before the action): "


def enabled(bible: Mapping[str, Any]) -> bool:
    return ((bible.get("world_rules") or {}).get("still_scope_v1")) is True


def exempt(shot: Mapping[str, Any]) -> bool:
    return (shot.get("cutaway_type") == "prop_insert"
            or (shot.get("staging") or {}).get("kind") in ("state_insert", "source_action"))


def name_words(names) -> set:
    return {w.lower() for name in names for w in re.findall(r"[^\W\d_]+", name) if len(w) >= 3}


def full_names(char: Mapping[str, Any]) -> list:
    """The character's name and aliases."""
    aliases = char.get("aliases") or []
    return [char.get("name") or "", *([aliases] if isinstance(aliases, str) else aliases)]


def person_matcher(bible: Mapping[str, Any]):
    """``clause -> the character-name words that name a person in it``; None when the bible names nobody."""
    blocked = name_words([n for char in bible.get("characters") or [] for n in full_names(char)])
    if not blocked:
        return None
    # A name word shared with a location ("Holden" in "Holden Combat Academy", "Quinn" in "Quinn barn") is the place
    # only when the clause also has one of that location's other words ("academy", "barn"); a bare "Holden" is a person.
    places = [name_words([str(loc.get("name") or "")]) for loc in bible.get("locations") or []]

    def named(clause: str) -> set:
        said = {w.lower() for w in re.findall(r"[^\W\d_]+", clause)}
        place_words = set().union(*[p & blocked for p in places if said & (p - blocked)])
        return (said & blocked) - place_words

    return named


def layout(text: str, bible: Mapping[str, Any]) -> str:
    """Remove named-person clauses from the final Layout line, preserving other clauses."""
    named = person_matcher(bible)
    if not text or named is None:
        return text
    clauses = text.removeprefix("Layout: ").removesuffix(".").split(";")
    kept = [clause for clause in clauses if not named(clause)]
    return "Layout: " + ";".join(kept).strip() + "." if any(c.strip() for c in kept) else ""


def _segments(context: str, bible: Mapping[str, Any]):
    """Find label boundaries, not semicolons inside a state's value."""
    before, marker, body = context.partition(START)
    if not marker:
        return before, [], ""
    body, sep, after = body.partition(". Scene context:")
    suffix = " Scene context:" + after if sep else ""
    body = body.removesuffix(".")
    labels: dict[str, str] = {}
    for p in bible.get("props_ledger") or []:
        if p.get("id"):
            pid_s = str(p["id"])
            for cand in (
                cs.entity_label(pid_s, bible),
                str(p.get("name") or "").strip(),
                str(p.get("description") or "").strip(),
            ):
                if cand:
                    labels[cand] = pid_s
                    labels[cand.rstrip(".")] = pid_s
    patterns = [re.escape(label) for label in labels]
    patterns += [re.escape(cs.entity_label(str(c["id"]), bible)) + r"(?: \([^;:]+\))?"
                 for c in bible.get("characters") or [] if c.get("id")]
    if not patterns:
        return before, [(None, body)], suffix
    matches = list(re.finditer(r"(?:^|; )(?P<label>" + "|".join(sorted(patterns, key=len, reverse=True))
                               + r"): ", body))
    parts = []
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        parts.append((labels.get(match["label"]), body[match.start("label"):end]))
    if not matches or matches[0].start() > 0:
        parts.insert(0, (None, body[:matches[0].start()] if matches else body))
    return before, parts, suffix


# A tracked state that puts the prop away from the set (a vehicle driving off, parked outside, left elsewhere).
_OFF_SET_RE = re.compile(
    r"\b(?:outside|driving|drives|leaving|leaves|left behind|arriving|arrives|parked|away|elsewhere|off[- ]?screen|"
    r"out of (?:frame|shot|sight)|at home)\b", re.I)
# Words that put the prop in the picture even when an off-set word is present.
_IN_FRAME_RE = re.compile(
    r"\b(?:visible|in (?:frame|shot|view)|on[- ]screen|screen[- ](?:left|right|centre|center)|"
    r"frame[- ](?:left|right|edge)|foreground|background)\b", re.I)
_WORN_GARMENT_RE = re.compile(
    r"\b(?:parka|jacket|coat|apron|vest|uniform|hoodie|sweater|cardigan|flannel|shirt|blouse|dress|"
    r"beanie|cap|hat|helmet|gloves|boots)\b", re.I)
_GARMENT_LOOSE_ON_SET_RE = re.compile(
    r"\b(?:folded|hanging|on (?:the )?(?:hook|peg|rack|table|counter|chair|seat|bench|floor)|"
    r"draped over|laid on|resting on)\b", re.I)
_GARMENT_STOPWORDS = frozenset({
    "with", "from", "over", "under", "worn", "dark", "light", "heavy", "thick", "faded", "stained",
    "salt", "snow", "dusted", "winter", "work", "sleeves", "collar", "pocket", "pockets", "striped",
    "stripes", "patch", "stitched", "zipped", "unzipped", "buttoned",
})


def garment_belongs_only_to_absent_cast(
    bible: Mapping[str, Any],
    shot: Mapping[str, Any],
    prop: Mapping[str, Any],
    state: str = "",
) -> bool:
    """True when ``prop`` is a worn garment matching absent character wardrobe(s) and NONE of the visible characters."""
    if exempt(shot):
        return False
    if any(_named(str(shot.get(key) or ""), prop, bible) for key in ("opening_state", "action_summary")):
        return False
    p_blob = f"{prop.get('name') or ''} {prop.get('description') or ''} {prop.get('look_verbatim') or ''}".strip()
    if not _WORN_GARMENT_RE.search(p_blob):
        return False
    if state and _GARMENT_LOOSE_ON_SET_RE.search(state):
        return False

    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    in_frame = list(blk.get("in_frame") or shot.get("characters_present") or [])
    if not in_frame:
        return False

    owner_cid = str(prop.get("owner_character_id") or prop.get("owner") or "").strip()
    if owner_cid:
        return owner_cid not in in_frame

    prop_tokens = {
        w.lower()
        for w in re.findall(r"[A-Za-z0-9]+", p_blob)
        if len(w) >= 4 and w.lower() not in _GARMENT_STOPWORDS
    }
    garment_nouns = {m.group(0).lower() for m in _WORN_GARMENT_RE.finditer(p_blob)}
    if not prop_tokens or not garment_nouns:
        return False

    matched_owners: set[str] = set()
    for ch in bible.get("characters") or []:
        if not isinstance(ch, Mapping) or not ch.get("id"):
            continue
        cid = str(ch["id"]).strip()
        c_blob = " ".join(
            str(ch.get(k) or "") for k in ("look_verbatim", "wardrobe", "default_wardrobe", "description")
        )
        if cid in in_frame and shot.get("wardrobe_resolved"):
            c_blob += " " + str(shot.get("wardrobe_resolved"))
        c_tokens = {w.lower() for w in re.findall(r"[A-Za-z0-9]+", c_blob) if len(w) >= 4}
        if (garment_nouns & c_tokens) and len(prop_tokens & c_tokens) >= 2:
            matched_owners.add(cid)

    return bool(matched_owners) and matched_owners.isdisjoint(in_frame)


def state_names_absent_cast(
    bible: Mapping[str, Any],
    in_frame_cast: list[str] | tuple[str, ...] | set[str],
    state: str,
) -> bool:
    """True when ``state`` names a character from ``bible`` who is NOT in ``in_frame_cast``."""
    if not state or not in_frame_cast:
        return False
    in_set = {str(c).strip() for c in in_frame_cast if str(c).strip()}
    if not in_set:
        return False
    vis_words = name_words(
        [n for ch in bible.get("characters") or [] if str(ch.get("id") or "").strip() in in_set for n in full_names(ch)]
    )
    abs_words = (
        name_words(
            [
                n
                for ch in bible.get("characters") or []
                if str(ch.get("id") or "").strip() not in in_set
                for n in full_names(ch)
            ]
        )
        - vis_words
    )
    if not abs_words:
        return False
    said = {w.lower() for w in re.findall(r"[^\W\d_]+", state)}
    if not (said & abs_words):
        return False
    places = [name_words([str(loc.get("name") or "")]) for loc in bible.get("locations") or []]
    place_words = set().union(*[p & abs_words for p in places if said & (p - abs_words)])
    return bool((said & abs_words) - place_words)


def _char_names(char: Mapping[str, Any]) -> list:
    aliases = char.get("aliases") or []
    names = [char.get("name") or "", *([aliases] if isinstance(aliases, str) else aliases)]
    return [n for n in names + [w for n in names for w in re.findall(r"[^\W\d_]+", n) if len(w) >= 3] if n]


def _beside(text: str, char: Mapping[str, Any]) -> bool:
    """"parked beside Andre": placed next to a character (only counts when that character is present)."""
    return any(re.search(rf"\b(?:beside|next to|in front of|behind) {re.escape(n)}\b", text, re.I)
               for n in _char_names(char))


def _holders(state: str, char: Mapping[str, Any]) -> bool:
    """True when ``state`` says ``char`` holds, carries or wears the prop (not negated)."""
    aliases = char.get("aliases") or []
    names = [char.get("name") or "", *([aliases] if isinstance(aliases, str) else aliases)]
    names += [word for name in names for word in re.findall(r"[^\W\d_]+", name) if len(word) >= 3]
    for name in (n for n in names if n):
        who = re.escape(name)
        possession = (rf"\b(?:in|on) {who}['’]s (?:hands?|grip|shoulders?|wrists?|neck|head)\b"
                      rf"|\b(?:held|carried|worn) by {who}\b"
                      rf"|\b{who} (?:holds|holding|held|carries|carrying|carried|wears|wearing)\b"
                      rf"|^\s*{who}['’]s (?:hands?|grip)\b")
        for match in re.finditer(possession, state, re.I):
            if not re.search(r"\b(?:not|never|no longer|without)\s+(?:\w+\s+){0,2}$",
                             state[:match.start()], re.I):
                return True
    return False


def _named(text: str, prop: Mapping[str, Any], bible: Mapping[str, Any]) -> bool:
    """causal_state.mentions minus the owner's name: "Andre's truck" is not named by a line that only names Andre."""
    people = {w.lower() for c in bible.get("characters") or [] if isinstance(c, Mapping)
              for n in [c.get("name") or "", *(c.get("aliases") or [])] for w in re.findall(r"[^\W\d_]+", str(n))}
    terms = [t for t in cs._entity_terms(prop) if t.strip("'’s") not in people and t not in people]
    # the description's head noun phrase ("Old faded pickup truck ..."): a false hit only keeps the old behaviour
    head = re.findall(r"[^\W\d_]+", str(prop.get("description") or ""))[:5]
    terms += [w.lower() for w in head if len(w) >= 6 and w.lower() not in people]
    return cs.mentions(text, {"keywords": terms})


def prop_in_scope(bible: Mapping[str, Any], shot: Mapping[str, Any], prop: Mapping[str, Any], state: str = "") -> bool:
    """Conservative: a prop leaves the still only when it is not named by the shot's opening state / action AND its
    state puts it off the set (parked outside, driving away) or in the hands of a character who is not present."""
    if any(_named(str(shot.get(key) or ""), prop, bible) for key in ("opening_state", "action_summary")):
        return True
    if garment_belongs_only_to_absent_cast(bible, shot, prop, state):
        return False
    pid = str(prop.get("id") or "")
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    present = list(blk.get("in_frame") or shot.get("characters_present") or [])
    if cs.prop_holder_enabled(bible):
        holder = cs.holder_value((shot.get("state_in") or {}).get(cs.holder_state_key(pid)))
        if holder and holder != cs.NOBODY:  # "none" = nobody holds it; its place is decided by the state below
            return holder in present
    for eid, segment in _segments(str(shot.get("kf_context") or ""), bible)[1]:
        if eid == pid:
            state = segment.partition(": ")[2]
            break
    state = str((shot.get("state_in") or {}).get(pid, state))
    chars = [c for c in bible.get("characters") or [] if isinstance(c, Mapping)]
    if any(_holders(state, c) for c in chars if c.get("id") in present):
        return True
    if any(_holders(state, c) for c in chars if c.get("id") not in present):
        return False
    if not _OFF_SET_RE.search(state):
        return True
    # "parked beside Andre at screen-left, fully visible": an off-set word next to an in-frame cue stays in.
    return bool(_IN_FRAME_RE.search(state)) or any(_beside(state, c) for c in chars if c.get("id") in present)


def context(text: str, bible: Mapping[str, Any], shot: Mapping[str, Any]) -> str:
    before, parts, suffix = _segments(text, bible)
    props = {str(p["id"]): p for p in bible.get("props_ledger") or [] if p.get("id")}
    kept = [segment for pid, segment in parts
            if pid is None or prop_in_scope(bible, shot, props[pid], segment.partition(": ")[2])]
    sentence = START + "; ".join(kept) + "." if kept else ""
    return before + sentence + (suffix if sentence else suffix.lstrip())


def strip_absent_cast_garments(text: str, bible: Mapping[str, Any], shot: Mapping[str, Any]) -> str:
    """Always strip worn garments belonging exclusively to absent cast from ``Starting state`` in character stills."""
    if not text or START not in text or exempt(shot):
        return text
    before, parts, suffix = _segments(text, bible)
    if not parts:
        return text
    props = {str(p["id"]): p for p in bible.get("props_ledger") or [] if p.get("id")}
    kept = [
        segment
        for pid, segment in parts
        if pid is None or not garment_belongs_only_to_absent_cast(bible, shot, props[pid], segment.partition(": ")[2])
    ]
    if len(kept) == len(parts):
        return text
    sentence = START + "; ".join(kept) + "." if kept else ""
    return before + sentence + (suffix if sentence else suffix.lstrip())
