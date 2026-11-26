"""Addressee + gaze logic shared by the preprod merge, the director pass and the compiler (``addressee_v1``).

Ported from AFP ``film_pipeline/production/interaction.py`` (addressees per line, SELF = talking to oneself, ADDRESSEE_ABSENT,
the "X speaks to Y" placement sentence), rewritten stdlib-only on Muse beat dicts (character ids ``CHAR_*``).

Flag: ``story_bible.world_rules.addressee_v1`` - default OFF, only JSON ``true`` turns it on. Flag off: callers keep their
old behaviour (preprod defaults the addressee to the first other person), nothing here is called.

Rules (WP-C):
* an authored addressee always wins;
* a dialogue beat with exactly ONE other person present (or, with nobody else in frame, exactly one other person in the
  scene) addresses that person;
* two or more candidates and no authored addressee is AMBIGUOUS: no guess, the director pass warns ``ADDRESSEE_AMBIGUOUS``;
* ``SELF`` / ``VO`` / ``CROWD`` / ``OFFSCREEN:<who>`` / ``PHONE:<who>`` are kept as authored tokens.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "addressee_v1"
TOKENS = ("SELF", "VO", "CROWD")
TOKEN_PREFIXES = ("OFFSCREEN:", "PHONE:")

AUTHORED, ONE_OTHER, AMBIGUOUS, NONE = "authored", "one_other", "ambiguous", "none"


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def is_token(value: Any) -> bool:
    """A non-character addressee ("SELF", "CROWD", "PHONE:CHAR_X"): said to someone who is not a bible character in frame."""
    return isinstance(value, str) and (value in TOKENS or value.startswith(TOKEN_PREFIXES))


def valid_value(value: Any, char_ids: Sequence[str]) -> bool:
    return isinstance(value, str) and (value in char_ids or is_token(value))


def resolve(speaker: Optional[str], present: Sequence[str], scene_cast: Sequence[str] = (),
            authored: Optional[str] = None) -> Tuple[Optional[str], str]:
    """(addressee, source). `source` is one of AUTHORED / ONE_OTHER / AMBIGUOUS / NONE; an ambiguous or missing addressee is None.

    `present` = characters in frame, `scene_cast` = who else may be named off-frame (preprod: seen earlier in the scene)."""
    if isinstance(authored, str) and authored.strip():
        return authored.strip(), AUTHORED
    in_frame = [c for c in dict.fromkeys(present) if c != speaker]
    if len(in_frame) == 1:
        return in_frame[0], ONE_OTHER
    if len(in_frame) > 1:
        return None, AMBIGUOUS
    offstage = [c for c in dict.fromkeys(scene_cast) if c != speaker]
    if len(offstage) == 1:
        return offstage[0], ONE_OTHER
    return (None, AMBIGUOUS) if offstage else (None, NONE)


def _opposite(side: Optional[str]) -> Optional[str]:
    return {"screen-left": "screen-right", "screen-right": "screen-left"}.get(side or "")


_SIDE = re.compile(r"\b(?:screen|frame)[- ](left|right)\b", re.I)


def _sides(text: Any) -> List[str]:
    """The screen sides a text names, without repeats ("screen-left" / "screen-right")."""
    return list(dict.fromkeys(f"screen-{m.lower()}" for m in _SIDE.findall(text))) if isinstance(text, str) else []


def eyelines(speaker: str, addressee: Optional[str], authored_side: Optional[str] = None,
             marks: Optional[Mapping[str, Any]] = None, speaker_gaze: str = "",
             listener_gaze: str = "") -> Tuple[Optional[str], Optional[str]]:
    """(side the speaker looks to, side the listener looks back to), each "screen-left" / "screen-right" or None.

    A side is repeated or dropped, never invented against the axis rules: authored listener side, else the blocking marks
    (speaker and addressee on different sides), else the one side the speaker's gaze names. A side the speaker's gaze
    contradicts is dropped for both; a listener gaze that contradicts the pair drops the listener's half."""
    look = f"screen-{str(authored_side).lower()}" if str(authored_side).lower() in ("left", "right") else None
    if not look and isinstance(marks, Mapping):
        mine, theirs_mark = marks.get(speaker), marks.get(addressee or "")
        a = mine.get("side") if isinstance(mine, Mapping) else None
        b = theirs_mark.get("side") if isinstance(theirs_mark, Mapping) else None
        if a != b and a in ("left", "right") and b in ("left", "right"):
            look = f"screen-{b}"
    own = _sides(speaker_gaze)
    if not look and len(own) == 1:
        look = own[0]
    if not look or (own and look not in own):
        return None, None
    back = _opposite(look)
    theirs = _sides(listener_gaze)
    return look, (None if theirs and back not in theirs else back)


def _label(value: Optional[str], names: Mapping[str, str]) -> str:
    if not value:
        return "no one"
    if value in names:
        return names[value]
    if value.startswith(TOKEN_PREFIXES):
        who = value.split(":", 1)[1]
        return names.get(who, who)
    return value


def gaze_line(speaker: str, addressee: Optional[str], speaker_side: Optional[str],
              names: Mapping[str, str]) -> Optional[str]:
    """The speaker's line for the prompt: "Andre speaks to Bryce, screen-left." (SELF: "speaks aloud to no one in
    particular", as AFP). None when there is no addressee, and for VO (nobody in the picture is spoken to)."""
    if not addressee or not speaker or addressee == "VO":
        return None
    who = names.get(speaker, speaker)
    if addressee == "SELF":
        return f"{who} speaks aloud to no one in particular."
    if addressee == "CROWD":
        return f"{who} speaks to the crowd."
    if addressee.startswith("PHONE:"):
        return f"{who} speaks to {_label(addressee, names)} on the phone."
    side = f", {speaker_side}" if speaker_side in ("screen-left", "screen-right") else ""
    return f"{who} speaks to {_label(addressee, names)}{side}."


def reverse_gaze_line(speaker: str, addressee: Optional[str], listener_side: Optional[str],
                      names: Mapping[str, str]) -> Optional[str]:
    """The listener's pair of `gaze_line`: "Bryce looks at Andre, screen-right." Only for a bible character (a token has no
    face to place). `listener_side` is where the listener looks (the second value of `eyelines`)."""
    if not addressee or addressee not in names or not speaker:
        return None
    tail = f", {listener_side}" if listener_side in ("screen-left", "screen-right") else ""
    return f"{names[addressee]} looks at {names.get(speaker, speaker)}{tail}."


def ambiguous_beats(beats: Sequence[Mapping[str, Any]]) -> List[str]:
    """Beat ids of dialogue beats with three or more people in frame and no resolvable addressee (director-pass WARN)."""
    out: List[str] = []
    for b in beats:
        if not b.get("dialogue"):
            continue
        present = [c for c in (b.get("characters_present") or [])]
        if len(present) >= 3 and not (isinstance(b.get("addressee"), str) and b["addressee"].strip()):
            out.append(str(b.get("beat_id") or b.get("shot_id") or ""))
    return out


def chunk_issues(beat: Mapping[str, Any], char_ids: Sequence[str]) -> Tuple[List[str], List[str]]:
    """(errors, warnings) for one chunk-answer beat's `addressee` / `gaze_target` (call only when `addressee_v1` is on)."""
    errors: List[str] = []
    warnings: List[str] = []
    speaker = beat.get("speaker")
    cast = beat.get("characters_present")
    present = [c for c in cast if isinstance(c, str)] if isinstance(cast, list) else []
    addr = beat.get("addressee")
    if addr is not None and not valid_value(addr, char_ids):
        errors.append(f"addressee {addr!r} is not a bible CHAR id, SELF, VO, CROWD, OFFSCREEN:<who> or PHONE:<who>")
    elif isinstance(addr, str) and addr == speaker and addr:
        errors.append(f"addressee {addr} is the speaker (use SELF)")
    gt = beat.get("gaze_target")
    if gt is not None and (not isinstance(gt, str) or not gt.strip()):
        errors.append("gaze_target must be a non-empty string (CHAR id, set object or LENS)")
    if beat.get("dialogue") and not (isinstance(addr, str) and addr.strip()):
        if len([c for c in present if c != speaker]) >= 2:
            warnings.append("ADDRESSEE_AMBIGUOUS: dialogue beat with 3+ people in frame and no addressee")
    return errors, warnings
