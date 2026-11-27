"""Ambience wording of dialogue shots (``ambience_lint_v1``).

Muse voices words it is given in the sound line: "shouted counts" in a gym ambience came out as "One! Two!" inside the
dialogue takes (AP1 S522 / S523, DIALOGUE_MISMATCH). In a dialogue shot the line must be the only voice, so ambience
items that describe a human voice are left out of the prompt (the bible is not changed). The beat's ``PHONE:`` /
``OFFSCREEN:`` addressee, or a speaker who is not in frame, adds one sound perspective sentence.

Flag: ``story_bible.world_rules.ambience_lint_v1`` - default OFF, only JSON ``true`` turns it on. Flag off: nothing here
is called.
"""
from __future__ import annotations

import re
from typing import List, Mapping, Optional, Tuple

FLAG = "ambience_lint_v1"
NEUTRAL_AMBIENCE = "quiet natural ambient tone"

PHONE_SPOKEN = "The speaking voice is close and direct in the room; the other end of the phone call is never heard."
PHONE_HEARD = "The voice is heard through a phone speaker, thin and slightly filtered."
OFF_SCREEN = "The voice comes from outside the frame, slightly distant, with the natural reflections of the space."
TO_OFF_SCREEN = "The speaking voice is close and clear; the person outside the frame never speaks."

_VOCAL = re.compile(
    r"\b(?:voices?|vocals?|speech|speak(?:s|ing)?|spoken|talk(?:s|ing)?|chat(?:s|ting)?|"
    r"chatter(?:s|ing)?|conversations?|dialogue|murmur(?:s|ed|ing)?|mutter(?:s|ed|ing)?|whisper(?:s|ed|ing)?|"
    r"shout(?:s|ed|ing)?|yell(?:s|ed|ing)?|scream(?:s|ed|ing)?|cheer(?:s|ed|ing)?|chant(?:s|ed|ing)?|"
    r"laugh(?:s|ed|ing|ter)?|giggl(?:e|es|ed|ing)|sing(?:s|ing)?|singers?|choir|hymns?|prayers?|praying|sermon|"
    r"cry(?:ing)?|cries|sob(?:s|bed|bing)?|grunt(?:s|ed|ing)?|count(?:s|ing)|call(?:s|ing)?\s+out|crowds?|audience|"
    r"spectators?|congregation|children|kids|announc(?:er|ers|ement|ements|ing)|commentary|commentators?|"
    r"newscast|(?:radio|television|tv)(?![- ](?:static|hum|hiss|buzz)))\b",
    re.IGNORECASE,
)
# the same verbs said of nature ("birds singing", "whispering wind", "murmur of the stream") are not a human voice
_NATURE = r"(?:birds?|insects?|crickets?|cicadas?|frogs?|gulls?|wind|breeze|leaves|water|stream|river|brook|rain|trees?)"
_FIGURE = (r"(?:sing(?:s|ing)?|chatter(?:s|ing)?|whisper(?:s|ing)?|murmur(?:s|ing)?|cry(?:ing)?|cries|"
           r"scream(?:s|ing)?|laugh(?:s|ing|ter)?)")
_NATURE_PHRASE = re.compile(
    rf"\b{_NATURE}\s+{_FIGURE}\b|\b{_FIGURE}\s+(?:(?:of|from)\s+(?:(?:the|a)\s+)?)?{_NATURE}\b", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:no|without)\s+[\w-]+(?:\s+(?:or|nor|and no)\s+[\w-]+)*", re.IGNORECASE)
_SPLIT = re.compile(r"\s*(?:[;,]|\.(?=\s))\s*")


def enabled(bible: Optional[Mapping[str, object]]) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _is_vocal(item: str) -> bool:
    return bool(_VOCAL.search(_NATURE_PHRASE.sub(" ", _NEGATED.sub(" ", item))))


def lint(ambient: str) -> Tuple[str, List[str]]:
    """(ambience without the items that describe a voice, the dropped items). A clean ambience is returned unchanged;
    negations ("no voices") stay. When no sound is left, the neutral tone stands in."""
    items = [i for i in _SPLIT.split(str(ambient or "").strip().rstrip(".")) if i]
    dropped = [i for i in items if _is_vocal(i)]
    if not dropped:
        return ambient, []
    kept = [re.sub(r"^and\s+", "", i, flags=re.IGNORECASE) for i in items if i not in dropped]
    if all(_NEGATED.match(i) for i in kept):
        kept.insert(0, NEUTRAL_AMBIENCE)
    return ", ".join(kept), dropped


def perspective(addressee: Optional[str], speaker_off_screen: bool) -> str:
    """The sound perspective sentence of a dialogue shot, or "" for an ordinary line between people in the room."""
    tag = str(addressee or "").strip()
    if tag.startswith("PHONE:"):
        return PHONE_HEARD if speaker_off_screen else PHONE_SPOKEN
    if speaker_off_screen:
        return OFF_SCREEN
    return TO_OFF_SCREEN if tag.startswith("OFFSCREEN:") else ""
