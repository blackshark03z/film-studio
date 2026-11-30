"""The words an actor says, apart from the stage direction written in the same ``dialogue`` text (WP R2).

An SRT segment can read ``(Soft, almost to himself) "We are not done yet."``. Preprod copies it into ``dialogue``;
QC then scored the ASR transcript against the whole text, so a correct take failed on WER (slice S053: 57 %).

Contract (provider-neutral, shared by Muse and AFP shots):
- preprod writes ``spoken_line`` (the clean words) and ``spoken_line_src`` (a key of the ``dialogue`` text it was cut
  from) on a beat only when the ``dialogue`` text carries a direction; the compiler copies both to the shot;
- QC reads ``expected_spoken_text(shot)``: the clean line when its key still matches the shot's ``dialogue``, else the
  ``dialogue`` text exactly as before. A shot with no ``spoken_line`` (every old manifest) is scored as it always was,
  and a ``dialogue`` rewritten after preprod (director split/merge) falls back the same way.
- ``dialogue`` is never rewritten, so ``compiled_prompt`` and ``render_fingerprint`` do not change.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, List, Mapping

_DIRECTION = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")


def _tokens(text: Any) -> List[str]:
    return re.findall(r"\w+", str(text or "").lower())


def source_key(text: Any) -> str:
    """Key of a ``dialogue`` text; ignores case, punctuation and spacing."""
    return hashlib.sha1(" ".join(_tokens(text)).encode("utf-8")).hexdigest()[:12]


def clean_spoken_line(text: Any) -> str:
    """The spoken words of ``text``, or ``""`` when ``text`` carries no direction (nothing to clean) or nothing is spoken.

    Removes ``(...)`` and ``[...]`` groups. When quoted speech sits among narration or attribution
    (``'He turns. "Stay here," he says.'``) only the quoted words are kept, by the same rule preprod review uses to
    flag DIALOGUE_NARRATION_LEAK.
    """
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    out = raw
    while _DIRECTION.search(out):
        out = _DIRECTION.sub(" ", out)
    out = " ".join(out.split())
    try:   # lazy: preprod_review imports preprod
        from .preprod_review import _G7_QUOTE, _dialogue_narration_leak
    except ImportError:  # pragma: no cover - legacy flat import path
        from core.preprod_review import _G7_QUOTE, _dialogue_narration_leak
    if _dialogue_narration_leak(out):
        out = " ".join(p for p in (m.group()[1:-1].strip() for m in _G7_QUOTE.finditer(out)) if p)
    if not _tokens(out) or _tokens(out) == _tokens(raw):
        return ""
    return out.strip(" \"“”")   # a line that was only wrapped in quotes around a direction


def expected_spoken_text(shot: Mapping[str, Any], fallback: Any = None) -> str:
    """The reference text QC scores the ASR transcript against.

    ``fallback`` is what the caller already scored before R2; it is returned as is whenever the clean line does not
    apply, so the old path is identical by construction.
    """
    dialogue = (str(shot.get("dialogue") or shot.get("dialogue_text") or "").strip()
                if fallback is None else fallback)
    clean = shot.get("spoken_line")
    if (isinstance(clean, str) and _tokens(clean) and shot.get("dialogue")
            and shot.get("spoken_line_src") == source_key(shot["dialogue"])):
        return clean.strip()
    return dialogue
