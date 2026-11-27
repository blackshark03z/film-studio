"""Character persona (``persona_v1``): three optional bible fields per character, all short observable text.

Flag: ``story_bible.world_rules.persona_v1`` - default OFF, only JSON ``true`` turns it on. Flag off: the fields are dropped when
the bible is built and nothing reads them (prompts byte-identical).

* ``traits``          4-6 short lines (temperament, physical habits); the compiler appends them to the character line.
* ``emotion_line``    "anger: goes still, jaw tight, never shouts" - one ``emotion: behaviour`` entry per line (or per ``|``).
* ``reaction_rules``  2-3 short lines; the listener fill and a ``reaction`` without ``visible_behavior`` use them.

Authored ``performance`` / ``visible_behavior`` always win over everything here.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

FLAG = "persona_v1"
FIELDS = ("traits", "emotion_line", "reaction_rules")
MAX_TRAITS, MAX_RULES = 6, 3


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _lines(value: Any) -> List[str]:
    if isinstance(value, str):
        value = re.split(r"[\n|]", value)
    return [v.strip() for v in value if isinstance(v, str) and v.strip()] if isinstance(value, (list, tuple)) else []


def clean(char: Mapping[str, Any]) -> Dict[str, Any]:
    """The persona fields of one answer character as stored in the bible (only non-empty ones)."""
    out: Dict[str, Any] = {}
    traits = _lines(char.get("traits"))[:MAX_TRAITS]
    if traits:
        out["traits"] = traits
    emo = "\n".join(_lines(char.get("emotion_line")))
    if emo:
        out["emotion_line"] = emo
    rules = _lines(char.get("reaction_rules"))[:MAX_RULES]
    if rules:
        out["reaction_rules"] = rules
    return out


def issues(char: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """(errors, warnings) of the persona fields of one bible-answer character (call only when `persona_v1` is on)."""
    errors: List[str] = []
    warnings: List[str] = []
    cid = char.get("id")
    for key in ("traits", "reaction_rules"):
        v = char.get(key)
        if v is not None and (not isinstance(v, list) or any(not isinstance(x, str) or not x.strip() for x in v)):
            errors.append(f"bible: {cid} {key} must be a list of non-empty strings")
    e = char.get("emotion_line")
    if e is not None and not (isinstance(e, str) and e.strip()):
        errors.append(f"bible: {cid} emotion_line must be a non-empty string")
    t = char.get("traits")
    if isinstance(t, list) and t and not 4 <= len(t) <= MAX_TRAITS:
        warnings.append(f"bible: {cid} traits has {len(t)} lines (4-{MAX_TRAITS} expected)")
    r = char.get("reaction_rules")
    if isinstance(r, list) and r and len(r) > MAX_RULES:
        warnings.append(f"bible: {cid} reaction_rules has {len(r)} lines ({MAX_RULES} max)")
    return errors, warnings


def traits_text(char: Optional[Mapping[str, Any]]) -> str:
    """The traits as one sentence-ish string for the character line; "" without traits."""
    traits = _lines((char or {}).get("traits"))
    return "; ".join(t.rstrip(".") for t in traits)


def _emotions(char: Optional[Mapping[str, Any]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in _lines((char or {}).get("emotion_line")):
        key, sep, behaviour = line.partition(":")
        if sep and key.strip() and behaviour.strip():
            out[key.strip().lower()] = behaviour.strip().rstrip(".")
    return out


def emotion_behaviour(char: Optional[Mapping[str, Any]], tone: str,
                      emotion: Optional[str] = None) -> Optional[str]:
    """The behaviour of the first emotion of the character's `emotion_line` whose word appears in `tone` (the beat's
    subtext / action / tone text); None when none matches."""
    if emotion is not None:
        return _emotions(char).get(emotion.strip().lower())
    text = (tone or "").lower()
    for emotion, behaviour in _emotions(char).items():
        if re.search(rf"(?<!\w){re.escape(emotion)}", text):
            return behaviour
    return None


def reaction_rule(char: Optional[Mapping[str, Any]], tone: str = "") -> Optional[str]:
    """One listener behaviour: the emotion entry matching `tone`, else the first `reaction_rules` line; None without both."""
    hit = emotion_behaviour(char, tone)
    if hit:
        return hit
    rules = _lines((char or {}).get("reaction_rules"))
    return rules[0].rstrip(".") if rules else None


def reaction_text(char: Optional[Mapping[str, Any]], name: str, tone: str = "") -> Optional[str]:
    """Replacement of the stock "X silently takes in the line with a restrained reaction." (None = keep the stock line)."""
    rule = reaction_rule(char, tone)
    return f"{name} listens without a word: {rule}." if rule else None
