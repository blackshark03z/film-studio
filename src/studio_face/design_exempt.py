"""Faces that a shot's ``opening_state`` puts out of the identity gates BY DESIGN (neutral: no AFP / Muse imports).

A character that the staging text puts back-to-camera, face down/away or cropped by the frame edge has no face the
identity gates can measure. Today both gates fail or reject such a shot and need a manual override (farmer_gpt1min SA25
still, SA24 take). ``unverified_by_design`` names those characters with the phrase that did it, so the gates record
``UNVERIFIED_BY_DESIGN`` (never PASS, never REJECT) instead. It is evidence from the shot's own text, not a waiver: a
character the text does not put away stays fully gated, and the status stays visible in every record.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .characters import is_animal, is_extra, name_tokens

UNVERIFIED_BY_DESIGN = "UNVERIFIED_BY_DESIGN"
UNVERIFIED_PROFILE = "UNVERIFIED_PROFILE"
GAP_G4_FLAG = "gap_g4_v1"


def gap_g4_enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(GAP_G4_FLAG) is True

_PLACE = r"(?:road|street|path|hall|hallway|corridor|lane|row|aisle|track|valley|river|field|line|slope|tunnel)"
_FACE_AWAY_RE = re.compile(
    r"\b(?:(?:face|head|gaze|eyes?|chin)\s+(?:is\s+|are\s+)?(?:down(?:cast|ward)?|lowered|bowed|averted|turned away|"
    r"away|hidden|buried)|(?:looks?|looking|stares?|staring|gazes?|gazing|eyes?)\s+(?:down(?!\s+(?:the|a|an)\s+(?:\w+\s+){0,2}"
    + _PLACE + r"\b)|away)|heads?\s+(?:down|bowed|"
    r"lowered)|(?:back|rear) (?:is )?(?:to|toward|towards) (?:the )?camera|faces? away|turned away|"
    r"(?:seen|shown|shot|filmed|viewed|framed|photographed|glimpsed|view|angle)\s+from behind)\b", re.I)
# "does not look away", "never once looks away": the direction is denied, not directed
_NEGATED_RE = re.compile(r"(?:\bnot|n['’]t|\bnever|\bno longer|\bwithout|\bnor)\s+(?:\w+\s+){0,2}$", re.I)
# a person the frame edge cuts: "soft at the frame edge", "edge of the frame", "half out of frame", "cropped by the frame"
_EDGE_RE = re.compile(
    r"\b(?:(?:at|on|along|by|against)\s+(?:the\s+)?(?:\w+\s+)?(?:frame|screen|picture)[- ]edge"
    r"|(?:at|on|along|by)\s+the\s+edge\s+of\s+(?:the\s+)?(?:frame|screen|shot|picture)"
    r"|(?:edge|corner)\s+of\s+(?:the\s+)?(?:frame|screen|shot|picture)"
    r"|(?:cropped|clipped|cut\s+off)\s+(?:by|at)\s+(?:the\s+)?(?:\w+\s+)?(?:frame|edge)"
    r"|(?:half|partly|partially|mostly)\s+(?:out\s+of|outside)\s+(?:the\s+)?frame)\b", re.I)
# the clause says the face is seen: an edge position then does not hide it
_VISIBLE_RE = re.compile(r"\b(?:(?:fully|clearly|entirely)\s+visible|face\s+(?:is\s+)?(?:visible|clear|toward|towards|to)\b"
                         r"|facing\s+(?:the\s+)?(?:camera|lens))", re.I)
_CLAUSE_SPLIT_RE = re.compile(r"[;.\n]+")


def face_away_phrase(text: str) -> str:
    """The first phrase of ``text`` that puts a face down/away, or ``""``. A negated phrase ('does not look away'),
    'lit from behind' and 'looks down the road' are not a face turned away."""
    for m in _FACE_AWAY_RE.finditer(text or ""):
        if not _NEGATED_RE.search(text[max(0, m.start() - 32):m.start()]):
            return m.group(0)
    return ""


def edge_phrase(text: str) -> str:
    """The first phrase of ``text`` that has the frame edge cut a person, or ``""``. A negated phrase ('is not at the
    frame edge') or a clause that says the face is visible is not one."""
    text = text or ""
    if _VISIBLE_RE.search(text):
        return ""
    for m in _EDGE_RE.finditer(text):
        if not _NEGATED_RE.search(text[max(0, m.start() - 32):m.start()]):
            return m.group(0)
    return ""


# "Andre, unlike Bryce, is seen from behind": the compared person is not the one the phrase is about
_ASIDE_RE = re.compile(r",?\s*\b(?i:unlike|rather than|instead of|than|beside|next to|opposite)\s+"
                       r"[A-Z][\w']*(?:\s+[A-Z][\w']*)*,?")
# clauses of one sentence that each carry their own subject and their own state
_SEGMENT_SPLIT_RE = re.compile(r"\b(?:while|whereas|but|although|though)\b", re.I)
_JOIN_RE = re.compile(r"^\s*(?:,|&|and)?\s*(?:and\s+)?$", re.I)


def _names(segment: str, tokens: dict[str, set[str]]) -> list[tuple[int, int, str]]:
    """``[(start, end, character id)]`` for every bible human named in ``segment``."""
    found = []
    for m in re.finditer(r"[A-Za-z']+", segment):
        w = m.group(0).lower()
        w = w[:-2] if w.endswith("'s") else w
        cid = next((c for c, toks in tokens.items() if w in toks), None)
        if cid is not None:
            found.append((m.start(), m.end(), cid))
    return found


def _subjects(segment: str, tokens: dict[str, set[str]], at: int) -> list[str]:
    """The characters a phrase starting at ``at`` in ``segment`` is about: the name closest BEFORE it ('Andre watches
    Bryce, who is seen from behind' -> Bryce) plus the names joined to it by 'and' / ',' ('Andre and Bryce are seen from
    behind'); with no name before it, the first one named after it. ``tokens`` covers every human of the bible, so a
    clause about a character who is not in the shot is not charged to the one who is."""
    named = _names(segment, tokens)
    before = [n for n in named if n[0] < at]
    if not before:
        after = [n for n in named if n[0] >= at]
        return [after[0][2]] if after else []
    group = [before[-1]]
    for prev in reversed(before[:-1]):
        if _JOIN_RE.match(segment[prev[1]:group[0][0]]):
            group.insert(0, prev)
        else:
            break
    return list(dict.fromkeys(g[2] for g in group))


def _hits(segment: str) -> list[tuple[int, str]]:
    """Every (position, phrase) of the segment that puts a face out of reach: all non-negated face-away phrases, and
    all non-negated edge phrases unless the segment says the face is visible."""
    hits = [(m.start(), m.group(0)) for m in _FACE_AWAY_RE.finditer(segment)
            if not _NEGATED_RE.search(segment[max(0, m.start() - 32):m.start()])]
    if not _VISIBLE_RE.search(segment):
        hits += [(m.start(), m.group(0)) for m in _EDGE_RE.finditer(segment)
                 if not _NEGATED_RE.search(segment[max(0, m.start() - 32):m.start()])]
    return sorted(hits)


_OTS_FRAME_RE = re.compile(r"over[- ]the[- ]shoulder|\bots\b", re.I)


def ots_foreground_character(shot: Mapping[str, Any], chars: list[dict[str, Any]]) -> str:
    """Return the character id occupying the soft-focus foreground shoulder of an OTS shot, else ``""``.

    Honours explicit ``ots_shoulder_cid`` first, then structured OTS blocking (``tier == 'ots'`` + single ``z_depth == 'fore'``
    distinct from ``primary_character_id``) or explicit ``foreground_element`` / ``camera_angle`` shoulder attribution.
    """
    by_id = {str(c.get("id")): c for c in chars if isinstance(c, dict) and c.get("id")}
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    explicit = str(shot.get("ots_shoulder_cid") or blk.get("ots_shoulder_cid") or "").strip()
    if explicit and (not by_id or explicit in by_id):
        return explicit

    present = [str(c) for c in shot.get("characters_present") or [] if isinstance(c, str)]
    humans = [c for c in dict.fromkeys(present) if c in by_id and not is_animal(by_id[c]) and not is_extra(by_id[c])]
    if len(humans) < 2:
        return ""

    is_ots = bool(_OTS_FRAME_RE.search(str(shot.get("framing") or ""))) or str(blk.get("tier") or "").strip().lower() == "ots"
    if not is_ots:
        return ""

    prim = str(shot.get("primary_character_id") or "").strip()
    z_depth = blk.get("z_depth") if isinstance(blk.get("z_depth"), Mapping) else {}
    if z_depth:
        fore = [c for c in humans if str(z_depth.get(c) or "").strip().lower() == "fore"]
        non_fore = [c for c in humans if str(z_depth.get(c) or "").strip().lower() in ("mid", "bg", "back")]
        if len(fore) == 1 and non_fore and fore[0] != prim:
            return fore[0]

    fg_txt = f"{shot.get('foreground_element') or ''}; {shot.get('camera_angle') or ''}"
    if "shoulder" in fg_txt.lower():
        tokens = {cid: name_tokens(by_id[cid]) for cid in humans}
        matched = [
            cid
            for cid in humans
            if any(re.search(rf"\b{re.escape(tok)}\b", fg_txt, re.I) for tok in tokens[cid])
        ]
        if len(matched) == 1 and matched[0] != prim:
            return matched[0]
    return ""


def unverified_by_design(shot: dict[str, Any], chars: list[dict[str, Any]]) -> dict[str, str]:
    """``{character id: reason}`` of the human characters in ``characters_present`` whose face the shot's
    ``opening_state`` (or structured Dirty OTS foreground-shoulder blocking) puts out of reach (back to camera,
    face down/away, cropped by the frame edge, or OTS foreground shoulder). Extras are never gated."""
    by_id = {str(c.get("id")): c for c in chars if isinstance(c, dict) and c.get("id")}
    present = [str(c) for c in shot.get("characters_present") or [] if isinstance(c, str)]
    people = [c for c in dict.fromkeys(present) if c in by_id and not is_animal(by_id[c])]
    humans = [c for c in people if not is_extra(by_id[c])]
    if not humans:
        return {}
    out: dict[str, str] = {}
    ots_cid = ots_foreground_character(shot, chars)
    if ots_cid and ots_cid in humans and any(h != ots_cid for h in humans):
        out[ots_cid] = "Dirty OTS foreground shoulder puts the face out of reach of the identity gates"
    text = str(shot.get("opening_state") or "")
    if not text:
        return out
    tokens = {cid: name_tokens(c) for cid, c in by_id.items() if not is_animal(c)}
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause = _ASIDE_RE.sub(" ", clause)
        for segment in _SEGMENT_SPLIT_RE.split(clause):
            for at, phrase in _hits(segment):
                who = _subjects(segment, tokens, at)
                if not who and len(people) == 1:
                    who = [people[0]]
                for cid in who:
                    if cid in humans and cid not in out:
                        out[cid] = f"opening_state '{phrase}' puts the face out of reach of the identity gates"
    return out
