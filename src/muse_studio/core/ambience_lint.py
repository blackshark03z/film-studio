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
from typing import List, Mapping, Optional, Sequence, Tuple

FLAG = "ambience_lint_v1"
NEUTRAL_AMBIENCE = "quiet natural ambient tone"

PHONE_SPOKEN = "The speaking voice is close and direct in the room; the other end of the phone call is never heard."
PHONE_HEARD = "The voice from outside the frame comes through a phone speaker, thin and slightly filtered."
OFF_SCREEN = "The voice comes from outside the frame, slightly distant, with the natural reflections of the space."
TO_OFF_SCREEN = "The speaking voice is close and clear; the person outside the frame never speaks."

# a people noun said of its feet or its furniture ("audience chairs creaking") is not a voice
_NOT_VOICE = (r"(?!(?:['\u2019]s?)?\s+(?:foot(?:steps|falls)|steps|feet|shoes|chairs?|seats?|benches|pews?|toys?|bikes?|"
              r"swings?|applause|clapping|coats|umbrellas)\b)")
_VOCAL = re.compile(
    r"\b(?:voices?|vocals?|speech|speak(?:s|ing)?|spoken|talk(?:s|ing)?|chat(?:s|ting)?|"
    r"chatter(?:s|ing)?|conversations?|dialogue|murmur(?:s|ed|ing)?|mutter(?:s|ed|ing)?|whisper(?:s|ed|ing)?|"
    r"shout(?:s|ed|ing)?|yell(?:s|ed|ing)?|scream(?:s|ed|ing)?|cheer(?:s|ed|ing)?|chant(?:s|ed|ing)?|"
    r"laugh(?:s|ed|ing|ter)?|giggl(?:e|es|ed|ing)|sing(?:s|ing)?(?!\s+(?:bowls?|saw\b))|singers?|choir|hymns?|"
    r"prayers?|praying|sermon|cry(?:ing)?|cries|sob(?:s|bed|bing)?|grunt(?:s|ed|ing)?|count(?:s|ing)|"
    r"call(?:s|ing)?\s+out|(?:crowds?|audience|spectators?|congregation|children|kids)" + _NOT_VOICE + r"|"
    r"announc(?:er|ers|ement|ements|ing)|commentary|commentators?|narrat(?:or|ors|ion|ing)|newscast|podcasts?|"
    r"interviews?|babbl(?:e|es|ed|ing)|hubbub|banter|mumbl(?:e|es|ed|ing)|jeer(?:s|ed|ing)?|boo(?:ed|ing)|"
    r"argu(?:e|es|ed|ing|ments?)|bicker(?:s|ed|ing)?|gossip(?:s|ed|ing)?|haggl(?:e|es|ed|ing)|"
    r"bark(?:s|ed|ing)?\s+(?:orders?|commands?|instructions?)|(?:orders?|commands?|instructions?)\s+(?:being\s+)?barked|"
    r"(?:playground|schoolyard)\s+(?:noise|din)|(?:man|woman|someone|girl|boy)\s+humming|"
    r"(?:hawkers?|vendors?|people|parents|fans)\s+call(?:s|ing)|"
    r"(?:radio|television|tv)(?![- ](?:static|hum|hiss|buzz|crackl)))\b",
    re.IGNORECASE,
)
# the same verbs said of nature ("birds singing", "whispering wind", "murmur of the stream") are not a human voice
_NATURE = (r"(?:birds?|insects?|crickets?|cicadas?|frogs?|gulls?|wind|breeze|leaves|water|stream|river|brook|rain|"
           r"trees?|pigs?|hogs?|boars?|cattle|cows?|horses?|animals?)")
_FIGURE = (r"(?:sing(?:s|ing)?|chatter(?:s|ing)?|whisper(?:s|ing)?|murmur(?:s|ing)?|cry(?:ing)?|cries|"
           r"scream(?:s|ing)?|laugh(?:s|ing|ter)?|babbl(?:e|es|ing)|grunt(?:s|ing)?)")
_NATURE_PHRASE = re.compile(
    rf"\b{_NATURE}\s+{_FIGURE}\b|\b{_FIGURE}\s+(?:(?:of|from)\s+(?:(?:the|a)\s+)?)?{_NATURE}\b", re.IGNORECASE)
# an item that names a person keeps its voice whatever else it names ("a man whispering from the trees")
_PERSON = re.compile(
    r"\b(?:man|men|woman|women|boys?|girls?|people|person|someone|somebody|child|children|kids?|crowds?|workers?)\b",
    re.IGNORECASE)
_MODIFIER = (r"(?:(?:any|human|background|audible|distant|spoken|crowd|other|loud|nearby|off-screen|intelligible|"
             r"additional|discernible|discernable|clear|recognizable|identifiable|understandable|distinct|foreground|"
             r"close|near|extra|more)\s+)*")
_NEGATED = re.compile(
    rf"\b(?:no|without)\s+{_MODIFIER}[\w-]+(?:\s+(?:or|nor|and no)\s+{_MODIFIER}[\w-]+)*", re.IGNORECASE)
_SPLIT = re.compile(r"\s*(?:[;,]|\.(?=\s))\s*")


def enabled(bible: Optional[Mapping[str, object]]) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _is_vocal(item: str) -> bool:
    text = _NEGATED.sub(" ", item)
    if not _PERSON.search(text):
        text = _NATURE_PHRASE.sub(" ", text)
    return bool(_VOCAL.search(text))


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


def perspective(addressee: Optional[str], speaker_off_screen: bool, in_frame: Sequence[str] = ()) -> str:
    """The sound perspective sentence of a dialogue shot, or "" for an ordinary line between people in the room. An
    off-screen voice comes through a phone only when the person it is phoning (``PHONE:<id>``) is in the picture."""
    tag = str(addressee or "").strip()
    phone = tag.startswith("PHONE:")
    if speaker_off_screen:
        return PHONE_HEARD if phone and tag[len("PHONE:"):].strip() in list(in_frame or ()) else OFF_SCREEN
    if phone:
        return PHONE_SPOKEN
    return TO_OFF_SCREEN if tag.startswith("OFFSCREEN:") else ""
