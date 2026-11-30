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

_LEAD = re.compile(r"^\s*(?:\([^()]*\)|\[[^\[\]]*\])\s*")
_TAIL = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\])\s*$")


def _tokens(text: Any) -> List[str]:
    return re.findall(r"\w+", str(text or "").lower())


def source_key(text: Any) -> str:
    """Key of a ``dialogue`` text. Case and spacing do not matter; brackets and quotes do, because they decide which
    words are spoken (``(Quiet) now.`` and ``Quiet now.`` must not share a key)."""
    return hashlib.sha1(" ".join(str(text or "").lower().split()).encode("utf-8")).hexdigest()[:12]


def clean_spoken_line(text: Any) -> str:
    """The spoken words of ``text``, or ``""`` when there is no direction to cut off or nothing is spoken.

    Only a ``(...)`` or ``[...]`` group at the start or the end of the line is a direction; a group inside a sentence
    (``I paid (with my own money) for that.``) is spoken. Wrapping quotes around what is left are dropped. Narration
    written around quoted speech is NOT cut here: that is preprod review's DIALOGUE_NARRATION_LEAK, to be fixed
    upstream, and the line keeps today's scoring.
    """
    raw = " ".join(str(text or "").split())
    out = raw
    while True:
        nxt = _TAIL.sub("", _LEAD.sub("", out, count=1), count=1)
        if nxt == out:
            break
        out = nxt
    out = out.strip()
    if not _tokens(out) or out == raw:
        return ""
    return out.strip(" \"“”")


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
