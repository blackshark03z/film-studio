"""Character helpers shared by the AFP keyframe check and the take identity gate (neutral: no AFP / Muse imports)."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

REF_MIN_SCORE = 0.5      # reference portraits: 3/4 anchors score low, the best face of each image is kept
TITLE_WORDS = {"pastor", "judge", "mrs", "mr", "ms", "dr", "the", "farm"}
ANIMAL_WORDS = {"dog", "puppy", "cat", "kitten", "horse", "cow", "pig", "goat", "sheep", "bird", "chicken", "animal"}


KINDS = ("human", "animal", "extra")
KIND_ALIASES = {"crowd": "extra"}


def explicit_kind(char: dict[str, Any]) -> str | None:
    """The bible's own ``kind`` (human / animal / extra, case-insensitive; ``crowd`` reads as ``extra``), else None
    (absent or unknown value)."""
    raw = char.get("kind") if isinstance(char, dict) else None
    kind = raw.strip().lower() if isinstance(raw, str) else ""
    kind = KIND_ALIASES.get(kind, kind)
    return kind if kind in KINDS else None


def is_animal(char: dict[str, Any]) -> bool:
    """An explicit ``kind`` wins; without one the id / name words decide (the historical rule)."""
    kind = explicit_kind(char)
    if kind is not None:
        return kind == "animal"
    words = set(re.findall(r"[a-z]+", f"{char.get('id', '')} {char.get('name', '')}".lower()))
    return bool(words & ANIMAL_WORDS)


def character_kind(char: dict[str, Any]) -> str:
    """``human`` / ``animal`` / ``extra``: the bible ``kind`` when set, else ``animal`` from ``is_animal``, else ``human``."""
    return explicit_kind(char) or ("animal" if is_animal(char) else "human")


def is_extra(char: dict[str, Any]) -> bool:
    """An anonymous background person or a crowd (``kind: extra``). Only the bible says so, never the name."""
    return explicit_kind(char) == "extra"


def is_cast(char: dict[str, Any]) -> bool:
    """A named acting human, the only kind lead and identity selection pick from (not an animal, not an extra)."""
    return not is_animal(char) and not is_extra(char)


def extras_last(ids: Any, chars_by_id: Any) -> list[Any]:
    """``ids`` with the extras moved to the end (order otherwise kept): the first / second person is never the crowd
    while someone else is listed."""
    return sorted(ids or [], key=lambda cid: is_extra(chars_by_id.get(cid) or {}))


def identity_cast(ids: Any, chars_by_id: Any) -> list[Any]:
    """The ids that may take an identity reference: extras are left out whenever anyone else is listed (a shot of the
    crowd alone still draws from the crowd's own reference)."""
    listed = list(ids or [])
    return [cid for cid in listed if not is_extra(chars_by_id.get(cid) or {})] or listed


def lead_character(shots: list[dict[str, Any]], chars: list[dict[str, Any]], *, manifest: Any = None,
                   bible: Any = None) -> str | None:
    """The lead character id: an explicit ``lead`` (manifest, bible, or a character flagged ``is_lead`` / ``role`` lead or
    protagonist) that names a human character, else the human appearing in the most shots' ``characters_present`` (the
    first one seen on a tie). Extras never count. None when there is no human character."""
    humans = [str(c["id"]) for c in chars if isinstance(c, dict) and c.get("id") and is_cast(c)]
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


def name_tokens(char: dict[str, Any]) -> set[str]:
    """Lower-case words a text uses for a character: the id's name part and the capitalised words of ``name`` (not titles)."""
    cid = str(char.get("id", ""))
    out = {cid.split("_", 1)[1].lower()} if "_" in cid else {cid.lower()}
    for w in re.findall(r"[A-Za-z']+", str(char.get("name") or "")):
        if not w.endswith("'s") and w.lower() not in TITLE_WORDS and w[0].isupper():
            out.add(w.lower())
    return out - {""}


def shot_lead(shot: dict[str, Any], chars: list[dict[str, Any]], film_lead: str | None,
              counts: dict[str, int] | None = None) -> str | None:
    """The lead of ONE shot: the film lead when the shot lists it (unchanged), else the shot's ``primary_character_id``
    when it is a listed human, else the listed human appearing in the most shots (``counts``; the first listed on a
    tie). None when the shot lists no human character. A Jaylen-led shot of a film led by Andre is judged on Jaylen."""
    humans = {str(c["id"]) for c in chars if isinstance(c, dict) and c.get("id") and is_cast(c)}
    present = [str(c) for c in dict.fromkeys(shot.get("characters_present") or []) if isinstance(c, str) and c in humans]
    if film_lead and film_lead in present:
        return film_lead
    if not present:
        return None
    primary = shot.get("primary_character_id")
    if isinstance(primary, str) and primary in present:
        return primary
    return max(present, key=lambda c: (counts or {}).get(c, 0))     # max() keeps the first of equal counts


def human_counts(shots: list[dict[str, Any]], chars: list[dict[str, Any]]) -> dict[str, int]:
    """Number of shots listing each human character (the input of ``shot_lead``'s tie-break)."""
    humans = {str(c["id"]) for c in chars if isinstance(c, dict) and c.get("id") and is_cast(c)}
    out: dict[str, int] = {}
    for sh in shots:
        for cid in dict.fromkeys((sh.get("characters_present") or []) if isinstance(sh, dict) else []):
            if cid in humans:
                out[cid] = out.get(cid, 0) + 1
    return out


def anchor_reference_path(raw: Any, anchors_dir: Path) -> Path | None:
    """Map an authored anchor or view to its exact path, whether or not the file exists.

    A relative path is under the anchor directory. The reserved assets/anchors prefix
    spells the same root from the project directory. A native absolute path is explicit.
    """
    if not isinstance(raw, (str, Path)) or not raw:
        return None
    path = Path(raw)
    if path.is_absolute():
        return path
    if path.anchor or PureWindowsPath(raw).anchor:
        return None
    path = Path(str(raw).replace("\\", "/"))
    prefix = Path("assets", "anchors")
    if path.is_relative_to(prefix):
        path = path.relative_to(prefix)
    if not path.name or ".." in path.parts:
        return None
    return Path(anchors_dir) / path


def legacy_reference_paths(char: dict[str, Any], anchors_dir: Path) -> list[Path]:
    """Configured anchor and turnarounds, in flag-OFF identity order."""
    turns = char.get("turnaround_images")
    names = [char.get("anchor_image")] + (list(turns.values()) if isinstance(turns, dict) else [])
    return [path for name in names if (path := anchor_reference_path(name, anchors_dir)) is not None]


# --- reference pack v2 (world_rules.ref_pack_v2, default OFF): the face gates' reference files -----------------------
REF_PACK_FLAG = "ref_pack_v2"
REF_PACK_GATE_SUFFIX = "+refpack2"                                   # appended to the gate version when the flag is ON
GATE_VIEW_KEYS = ("front_neutral", "three_quarter_left", "three_quarter_right")   # identity evidence, in this order
GATE_LEGACY_KEYS = ("three_quarter", "full_body")                    # views of projects made before v2 (kept)
LANE_ID_MAX = 64                                                     # a lane design id is ``<stem>__<key>``, at most this long
MAX_VIEW_STEM = LANE_ID_MAX - 2 - len("three_quarter_right")        # longest anchor stem whose longest v2 key still fits
# NOT gate references: profile, back_ots, full_body_standing (a side, rear or tiny face widens cross-character matches)


def view_stem(anchor_stem: str, key: str) -> str:
    """The stem a pack file ``<stem>__<key>.png`` is named with. Stems up to ``MAX_VIEW_STEM`` and the legacy keys keep
    their name; a longer stem becomes ``<first 34 chars>-<sha1[:8]>`` (the same for every v2 key, so the ``__wd_*`` glob
    still finds them) because the lane design id derived from it is capped at ``LANE_ID_MAX`` characters."""
    if key in GATE_LEGACY_KEYS or len(anchor_stem) <= MAX_VIEW_STEM:
        return anchor_stem
    return anchor_stem[:MAX_VIEW_STEM - 9] + "-" + hashlib.sha1(anchor_stem.encode("utf-8")).hexdigest()[:8]


def ref_pack_enabled(bible: Any) -> bool:
    """True only for the JSON boolean ``true`` at ``world_rules.ref_pack_v2``; absent or a string such as "false" is OFF."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get(REF_PACK_FLAG) is True


def ref_pack_gate_files(char: dict[str, Any], anchors_dir: Path, ok: Callable[[Path], bool] = Path.is_file) -> list[Path]:
    """Flag-ON reference files of one character: front_neutral first, 3/4 views, wardrobe variants (``__wd_*`` glob), the
    anchor, then the legacy views. Names follow ``<anchor stem>__<key>.png``; a configured ``turnaround_images`` name wins."""
    anchors_dir = Path(anchors_dir)
    anchor = anchor_reference_path(char.get("anchor_image"), anchors_dir)
    cfg = char.get("turnaround_images") if isinstance(char.get("turnaround_images"), dict) else {}
    files: list[Path] = []

    def add(p: Path | None) -> None:
        if p is not None and ok(p) and p not in files:
            files.append(p)

    def view(key: str) -> Path | None:
        p = anchor_reference_path(cfg.get(key), anchors_dir)
        if p is not None and ok(p):
            return p
        return anchors_dir / f"{view_stem(anchor.stem, key)}__{key}.png" if anchor is not None else None

    for key in GATE_VIEW_KEYS:
        add(view(key))
    if anchor is not None:
        for p in sorted(anchors_dir.glob(f"{view_stem(anchor.stem, 'wd_')}__wd_*.png")):
            add(p)
    add(anchor)
    for key in GATE_LEGACY_KEYS:
        add(view(key))
    return files
