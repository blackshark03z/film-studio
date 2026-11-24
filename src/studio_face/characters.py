"""Character helpers shared by the AFP keyframe check and the take identity gate (neutral: no AFP / Muse imports)."""
from __future__ import annotations

import re
from typing import Any

REF_MIN_SCORE = 0.5      # reference portraits: 3/4 anchors score low, the best face of each image is kept
ANIMAL_WORDS = {"dog", "puppy", "cat", "kitten", "horse", "cow", "pig", "goat", "sheep", "bird", "chicken", "animal"}


def is_animal(char: dict[str, Any]) -> bool:
    words = set(re.findall(r"[a-z]+", f"{char.get('id', '')} {char.get('name', '')}".lower()))
    return bool(words & ANIMAL_WORDS)


def lead_character(shots: list[dict[str, Any]], chars: list[dict[str, Any]], *, manifest: Any = None,
                   bible: Any = None) -> str | None:
    """The lead character id: an explicit ``lead`` (manifest, bible, or a character flagged ``is_lead`` / ``role`` lead or
    protagonist) that names a human character, else the human appearing in the most shots' ``characters_present`` (the
    first one seen on a tie). None when there is no human character."""
    humans = [str(c["id"]) for c in chars if isinstance(c, dict) and c.get("id") and not is_animal(c)]
    flagged = [c.get("id") for c in chars if isinstance(c, dict)
               and (c.get("is_lead") is True or str(c.get("role") or "").lower() in ("lead", "protagonist"))]
    for cand in (manifest.get("lead") if isinstance(manifest, dict) else None,
                 bible.get("lead") if isinstance(bible, dict) else None, *flagged):
        if isinstance(cand, str) and cand in humans:
            return cand
    counts: dict[str, int] = {}
    for sh in shots:
        for cid in (sh.get("characters_present") or []) if isinstance(sh, dict) else []:
            if cid in humans:
                counts[cid] = counts.get(cid, 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None   # max() keeps the first of equal counts
