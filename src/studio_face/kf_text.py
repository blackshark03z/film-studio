"""Blank-sign rule for keyframe stills (``world_rules.blank_sign_v1``, JSON ``true`` only, default OFF).

farmer25_ap1 S501: the academy facade was drawn with a row of chrome pseudo-letters that read as a word and stayed on
screen for 6 s. An image model cannot spell, and a still carrying no story text has nothing the sign may legitimately
say, so every surface that could carry lettering (sign, screen, paper, poster, label) must be blank or an abstract
pattern. Two halves:

* prompt side (``keyframe_composer``): ``needs_clause(shot, *context)`` is True when the shot or its location mentions a text
  surface and the shot names no story text (``insert_text`` / ``super_text`` / ``title_card`` / ``on_screen_text``; the
  ``scene_card_overlay`` is burned in post and never drawn in the still); ``CLAUSE`` is the sentence added to the prompt.
* check side (``kf_check``): ``apply(shot, image, result, applies)`` adds a ``blank_sign`` item. There is no OCR in the
  stack and none may be downloaded unasked, so the item cannot read text: it counts the longest chain of letter-sized,
  evenly spaced, similar-height components (a model-free proxy for a lettering row). Calibrated on 468 farmer25 stills: the
  S501 gibberish facade 8, 13 other stills 8-14 (the ones viewed are framed-photo walls and trophy shelves), the rest 0-7.
  The proxy cannot separate a sign from a photo wall, so the item is advisory: status ``REVIEW`` (never FAIL, never changes the verdict, a
  pass never lifts a NOT_RUN) and ``summary`` lists the shots for the agent's own look at the still.

Neutral module (no ``film_pipeline`` / ``muse_studio`` imports); cv2 / numpy are imported lazily; an unreadable image is
simply not judged.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

FLAG = "blank_sign_v1"
CODE = "TEXT_LIKE_ROW"
ROW_REVIEW = 8          # letter-like components in one row: the S501 gibberish facade 8 (see the module doc)
STORY_TEXT_FIELDS = ("insert_text", "super_text", "title_card", "on_screen_text")
CLAUSE = ("Every sign, shop lettering, screen, paper, poster, label or book spine in frame is blank or an abstract "
          "unreadable pattern: never render letters, words or digits on any surface.")
DRESSING_CLAUSE = (
    "Labels, binder spines and papers show realistic color tabs and faint ruled layout lines without large readable "
    "words; screens and monitors display dark clinical waveform graphs and soft interface panels without legible "
    "letters or digits."
)

_SURFACE_RE = re.compile(
    r"\b(?:signs?|signage|banners?|posters?|lettering|letters?|lettered|screens?|monitors?|billboards?|papers?|notes?|"
    r"pages?|labels?|newspapers?|documents?|text|writing|written|inscriptions?|placards?|notice)\b", re.I)
_THUMB = (640, 360)


def enabled(bible: Any) -> bool:
    """``world_rules.blank_sign_v1`` is JSON ``true`` (anything else, including a truthy string, is OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def params() -> Dict[str, Any]:
    return {"blank_sign_v1": True, "text_row_review": ROW_REVIEW}


def has_story_text(shot: Mapping[str, Any]) -> bool:
    return any(str(shot.get(k) or "").strip() for k in STORY_TEXT_FIELDS)


def needs_clause(shot: Mapping[str, Any], *context: Any) -> bool:
    """True when ``shot`` (or the free ``context`` strings: location look, set facts) mentions a text surface and the shot
    carries no story text of its own."""
    if has_story_text(shot):
        return False
    text = " ".join(str(c) for c in (*context, shot.get("opening_state"), shot.get("action_summary")) if c)
    return bool(_SURFACE_RE.search(text))


def letter_row(image: Path) -> Optional[int]:
    """Longest chain of letter-like components in a row (see the module doc); None when the image cannot be read."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    g = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
    if g is None:
        return None
    w_img, h_img = _THUMB
    g = cv2.resize(g, _THUMB, interpolation=cv2.INTER_AREA)
    comps = []
    for inv in (0, 1):
        src = 255 - g if inv else g
        th = cv2.adaptiveThreshold(src, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, -18)
        th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
        n, _lab, st, _cen = cv2.connectedComponentsWithStats(th, 8)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if not (0.025 * h_img <= h <= 0.2 * h_img and 0.02 * w_img <= w <= 0.2 * w_img):
                continue
            if not (0.25 <= w / h <= 2.2 and 0.2 <= a / (w * h) <= 0.8):
                continue
            comps.append((x, y, w, h, inv))
    comps.sort()
    best = 0
    for i, c in enumerate(comps):
        last, run = c, 1
        for d in comps[i + 1:]:
            if d[4] != c[4]:
                continue
            gap = d[0] - (last[0] + last[2])
            if gap > 2.2 * max(c[3], last[3]):
                break
            if gap < -0.2 * last[2] or d[0] <= last[0] + 0.5 * last[2]:
                continue
            if abs((d[1] + d[3] / 2) - (last[1] + last[3] / 2)) <= 0.45 * last[3] and 0.7 <= d[3] / last[3] <= 1.4:
                run += 1
                last = d
        best = max(best, run)
    return best


def row_item(count: Optional[int]) -> Optional[Dict[str, Any]]:
    """The ``blank_sign`` item of a measured still: ``REVIEW`` at ``ROW_REVIEW`` letter-like components in a row, else
    ``PASS``; None when not measured. Never FAIL: the proxy cannot tell a sign from a framed-photo wall."""
    if count is None:
        return None
    if count >= ROW_REVIEW:
        return {"status": "REVIEW", "reasons": [CODE], "row": count, "limit": ROW_REVIEW,
                "detail": f"a row of {count} letter-like shapes: check the still for readable or gibberish lettering"}
    return {"status": "PASS", "reasons": [], "row": count, "limit": ROW_REVIEW}


def apply(shot: Mapping[str, Any], image: Path, result: Dict[str, Any], applies: bool) -> Dict[str, Any]:
    """``result`` plus the ``blank_sign`` item for a shot whose prompt carried the clause. The verdict and ``reasons`` of
    ``result`` are never touched (a REVIEW item is advisory)."""
    if not applies or has_story_text(shot):
        return result
    item = row_item(letter_row(image))
    if item is None:
        return result
    return {**result, "items": {**(result.get("items") or {}), "blank_sign": item}}


def summary(results: List[Mapping[str, Any]]) -> Dict[str, Any]:
    """Shot ids whose still carries a ``REVIEW`` ``blank_sign`` item (for the agent's own look)."""
    review = sorted({str(r.get("shot_id")) for r in results
                     if ((r.get("items") or {}).get("blank_sign") or {}).get("status") == "REVIEW"})
    return {"review": review, "row_review": ROW_REVIEW}
