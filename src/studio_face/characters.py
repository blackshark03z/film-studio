"""Character helpers shared by the AFP keyframe check and the take identity gate (neutral: no AFP / Muse imports)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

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


# --- reference pack v2 (world_rules.ref_pack_v2, default OFF): the face gates' reference files -----------------------
REF_PACK_FLAG = "ref_pack_v2"
REF_PACK_GATE_SUFFIX = "+refpack2"                                   # appended to the gate version when the flag is ON
GATE_VIEW_KEYS = ("front_neutral", "three_quarter_left", "three_quarter_right")   # identity evidence, in this order
GATE_LEGACY_KEYS = ("three_quarter", "full_body")                    # views of projects made before v2 (kept)
# NOT gate references: profile, back_ots, full_body_standing (a side, rear or tiny face widens cross-character matches)


def ref_pack_enabled(bible: Any) -> bool:
    """True only for the JSON boolean ``true`` at ``world_rules.ref_pack_v2``; absent or a string such as "false" is OFF."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get(REF_PACK_FLAG) is True


def ref_pack_gate_files(char: dict[str, Any], anchors_dir: Path, ok: Callable[[Path], bool] = Path.is_file) -> list[Path]:
    """Flag-ON reference files of one character: front_neutral first, 3/4 views, wardrobe variants (``__wd_*`` glob), the
    anchor, then the legacy views. Names follow ``<anchor stem>__<key>.png``; a configured ``turnaround_images`` name wins."""
    anchors_dir = Path(anchors_dir)
    raw = char.get("anchor_image")
    anchor = None
    if isinstance(raw, str) and raw:
        anchor = Path(raw) if Path(raw).is_absolute() else anchors_dir / Path(raw)   # a sub-folder name stays, as with the flag OFF
    cfg = char.get("turnaround_images") if isinstance(char.get("turnaround_images"), dict) else {}
    files: list[Path] = []

    def add(p: Path | None) -> None:
        if p is not None and ok(p) and p not in files:
            files.append(p)

    def view(key: str) -> Path | None:
        named = cfg.get(key)
        if isinstance(named, str) and named:
            p = Path(named) if Path(named).is_absolute() else anchors_dir / Path(named)
            if ok(p):
                return p
        return anchors_dir / f"{anchor.stem}__{key}.png" if anchor is not None else None

    for key in GATE_VIEW_KEYS:
        add(view(key))
    if anchor is not None:
        for p in sorted(anchors_dir.glob(f"{anchor.stem}__wd_*.png")):
            add(p)
    add(anchor)
    for key in GATE_LEGACY_KEYS:
        add(view(key))
    return files
