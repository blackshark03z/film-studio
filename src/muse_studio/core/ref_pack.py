"""Reference pack v2 (WP-S2): richer still references, behind ``world_rules.ref_pack_v2`` (default OFF).

Pure planning helpers. They read the bible/manifest dicts and check files with ``Path`` only, so this module has no heavy
imports (``job_dir`` -> orchestrator -> composer would make an import cycle, hence the local ``MAX_STILL_REFS``).
Flag OFF: nothing here is called and the composer keeps its old code path.

Files (all inside the existing design roots ``assets/anchors`` / ``assets/setups``):
- character views  ``<anchor stem>__<view>.png``      view in VIEW_KEYS (front_neutral comes first, the rest draw from it)
- wardrobe variants ``<anchor stem>__wd_<hash6>.png``  knee-up front image per distinct wardrobe (>= 2 per character)
- location angles  ``<LOC>__reverse_plate.png`` / ``<LOC>__detail_plate.png``  (draw from ``<LOC>__master_plate.png``)
- prop sheets      ``<PROP_ID>__sheet.png``
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple

from . import location_graph as _lgraph
from . import still_scope
from studio_face.characters import (  # neutral module shared with the face gates: one definition of flag + gate files
    GATE_LEGACY_KEYS, GATE_VIEW_KEYS, REF_PACK_FLAG, REF_PACK_GATE_SUFFIX, identity_cast, ref_pack_enabled,
    ref_pack_gate_files, view_stem,
)

FLAG = REF_PACK_FLAG
GATE_SUFFIX = REF_PACK_GATE_SUFFIX
# The Muse still ref limit (core/job_dir.py STILL_MAX_REFS; a test pins the two together).
MAX_STILL_REFS = 4

FRONT = "front_neutral"
VIEW_KEYS: Tuple[str, ...] = (
    FRONT, "three_quarter_left", "three_quarter_right", "profile", "back_ots", "full_body_standing",
)
LEGACY_KEYS: Tuple[str, ...] = GATE_LEGACY_KEYS

_BASE_LOOK = (
    "same subject as Image 1: exact face, hair, age, build, skin tone and wardrobe, neutral relaxed expression, "
    "mouth closed, plain mid-grey seamless backdrop, soft even light, no props, nothing in the hands, no other objects, "
    "single subject only."
)
_VIEW_TEXT: Dict[str, str] = {
    FRONT: "Front view, head to waist, face turned squarely to the camera, shoulders square.",
    "three_quarter_left": "Three-quarter view, head to waist, the face turned about 45 degrees toward screen-left.",
    "three_quarter_right": "Three-quarter view, head to waist, the face turned about 45 degrees toward screen-right.",
    "profile": "Exact side profile, head to waist, the face pointing toward screen-left.",
    "back_ots": "Seen from behind, head and shoulders to mid-torso, the face not visible, as the foreground figure of an "
                "over-the-shoulder shot.",
    "full_body_standing": "Full-body standing view, head to toe with the feet visible, relaxed upright stance, "
                          "facing the camera.",
}
_TAIL = " 16:9 frame. No text, subtitles, logos, or watermarks."

_HELD_RE = re.compile(r"\b(held|holds|holding|gripp\w*|carried|carries|carrying|in (?:his|her|their|the)? ?hands?|on (?:his|her|their|the)? ?shoulder)\b", re.I)
_GONE_RE = re.compile(r"\b(gone|destroyed|absent|missing|out of frame|no longer|not present|burned|burnt|lost)\b", re.I)
_PROFILE_RE = re.compile(r"\bprofile\b", re.I)
_OTS_RE = re.compile(r"\bots\b|over[- ]the[- ]shoulder|over[- ]shoulder", re.I)
_WIDE_RE = re.compile(r"\b(wide|full|establishing|long)\b", re.I)

Ok = Callable[[Path], bool]


def _is_file(p: Path) -> bool:
    return Path(p).is_file()


def enabled(bible: Optional[Dict[str, Any]]) -> bool:
    """True only for the JSON boolean ``true``; an absent key or a string such as "false" is OFF."""
    return ref_pack_enabled(bible)


# --------------------------------------------------------------------------------------------- small shared helpers
def anchor_file(char: Dict[str, Any], anchors_dir: Path) -> Optional[Path]:
    raw = char.get("anchor_image")
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_absolute() else Path(anchors_dir) / p.name


def _norm(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


def wardrobe_key(wardrobe: str) -> str:
    return "wd_" + hashlib.sha1(_norm(wardrobe).encode("utf-8")).hexdigest()[:6]


def _view_target(stem_dir: Path, anchor: Path, key: str) -> Path:
    return Path(stem_dir) / f"{view_stem(anchor.stem, key)}__{key}.png"


def shots_of(manifest: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The manifest's shots that are dicts (a malformed entry is skipped, never a crash)."""
    raw = manifest.get("shots") if isinstance(manifest, dict) else None
    return [s for s in raw if isinstance(s, dict)] if isinstance(raw, list) else []


def shot_chars(shot: Dict[str, Any]) -> List[str]:
    present = [c for c in (shot.get("characters_present") or []) if c]
    primary = shot.get("primary_character_id")
    if primary and primary not in present:
        present.insert(0, primary)
    return present


def gaze_dir(text: Any) -> Optional[str]:
    """'left' / 'right' (where the face points on screen), 'camera', or None when unknown."""
    low = str(text or "").lower()
    has_l, has_r = bool(re.search(r"\bleft\b", low)), bool(re.search(r"\bright\b", low))
    if has_l != has_r:
        return "left" if has_l else "right"
    if has_l and has_r:
        return None
    if re.search(r"\b(camera|lens|straight)\b", low):
        return "camera"
    return None


def shot_wardrobe(char: Dict[str, Any], shot: Dict[str, Any],
                  resolve: Optional[Callable[[Dict[str, Any], str, Optional[str]], Optional[str]]] = None) -> str:
    """Wardrobe text one character wears in one shot (same sources as the composer's prompt code)."""
    chapter = str(shot.get("chapter_id") or "CH01")
    if char.get("id") and char.get("id") == shot.get("primary_character_id"):
        w = str(shot.get("wardrobe_resolved") or shot.get("wardrobe_override") or "").strip()
        if w:
            return w
    if resolve is not None:
        return str(resolve(char, chapter, shot.get("beat_id")) or "").strip()
    by = char.get("wardrobe_by_chapter")
    return str(by.get(chapter) or "").strip() if isinstance(by, dict) else ""


def usage(manifest: Optional[Dict[str, Any]]) -> Tuple[Dict[str, int], Dict[str, int]]:
    chars: Dict[str, int] = {}
    locs: Dict[str, int] = {}
    for shot in shots_of(manifest):
        for cid in set(shot_chars(shot)):
            chars[cid] = chars.get(cid, 0) + 1
        if shot.get("location"):
            locs[shot["location"]] = locs.get(shot["location"], 0) + 1
    return chars, locs


# ------------------------------------------------------------------------------------------------------------- tiers
DEFAULT_TIERS: Dict[str, int] = {"full_min_shots": 6, "side_min_shots": 3}
TIER_KEY = "ref_pack_tiers"          # world_rules.ref_pack_tiers = {"full_min_shots": 6, "side_min_shots": 3}
SIDE_VIEWS: Tuple[str, ...] = ("three_quarter_left", "three_quarter_right")
MANIFEST_NAME = "ref_pack_manifest.json"


def tier_config(bible: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """The shot-count thresholds (world_rules.ref_pack_tiers); an invalid value falls back to its default."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    raw = rules.get(TIER_KEY) if isinstance(rules, dict) else None
    cfg = dict(DEFAULT_TIERS)
    if isinstance(raw, dict):
        for k in cfg:
            v = raw.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                cfg[k] = v
    if cfg["side_min_shots"] > cfg["full_min_shots"]:
        cfg["side_min_shots"] = cfg["full_min_shots"]
    return cfg


def _shot_ids(shot: Dict[str, Any], chars_by_id: Dict[Any, Any], char_ids: Optional[Sequence[str]] = None) -> List[str]:
    """The characters that get a reference in one shot: up to two, the primary first."""
    ids = list(char_ids) if char_ids is not None else identity_cast(shot_chars(shot), chars_by_id)[:2]
    ids = identity_cast([c for c in ids if c in chars_by_id], chars_by_id)   # never a crowd beside a person
    primary = shot.get("primary_character_id")
    if primary in ids:
        ids.remove(primary)
        ids.insert(0, primary)
    return ids


def _face_of(shot: Dict[str, Any], ids: Sequence[str], cid: str, chars_by_id: Dict[Any, Any]) -> Optional[str]:
    solo_primary = len(ids) == 1 and cid == shot.get("primary_character_id")
    return gaze_dir(shot.get("gaze") if solo_primary else chars_by_id[cid].get("axis_gaze"))


def shot_views(shot: Dict[str, Any], chars_by_id: Dict[Any, Any], char_ids: Optional[Sequence[str]] = None) -> Dict[str, str]:
    """{char id: view key} the still of this shot wants (framing + axis gaze); one rule for selection and for tiers."""
    ids = _shot_ids(shot, chars_by_id, char_ids)
    framing = shot.get("framing") or ""
    two_ots = len(ids) >= 2 and bool(_OTS_RE.search(framing))
    return {cid: choose_view(framing, _face_of(shot, ids, cid, chars_by_id), two_person_ots_back=two_ots and i > 0)
            for i, cid in enumerate(ids)}


def character_tiers(bible: Dict[str, Any], manifest: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """{char id: {"shots", "tier", "views", "why"}}. full (>= full_min_shots): all six views; sides (>= side_min_shots):
    front_neutral + the 3/4 side(s) the shots' framing and axis gaze ask for; anchor: the anchor only (today's behaviour).
    No manifest = unknown usage = the full superset."""
    cfg = tier_config(bible)
    chars = [c for c in bible.get("characters", []) or [] if isinstance(c, dict) and c.get("id")]
    by_id = {c["id"]: c for c in chars}
    counts, _ = usage(manifest)
    needed: Dict[str, set] = {}
    for shot in shots_of(manifest):
        for cid, view in shot_views(shot, by_id).items():
            if view in SIDE_VIEWS:
                needed.setdefault(cid, set()).add(view)
    out: Dict[str, Dict[str, Any]] = {}
    for cid in by_id:
        n = counts.get(cid, 0)
        if manifest is None:
            tier, views, why = "full", list(VIEW_KEYS), "no manifest: usage unknown, every view"
        elif n >= cfg["full_min_shots"]:
            tier, views = "full", list(VIEW_KEYS)
            why = f"{n} shots >= {cfg['full_min_shots']}: all six views"
        elif n >= cfg["side_min_shots"]:
            sides = [v for v in SIDE_VIEWS if v in needed.get(cid, ())]
            tier, views = "sides", [FRONT] + sides
            why = (f"{n} shots in {cfg['side_min_shots']}..{cfg['full_min_shots'] - 1}: front_neutral + "
                   f"{', '.join(sides) if sides else 'no 3/4 side needed by framing/gaze'}")
        else:
            tier, views = "anchor", []
            why = f"{n} shots < {cfg['side_min_shots']}: anchor only"
        out[cid] = {"shots": n, "tier": tier, "views": views, "why": why}
    return out


def _find_char_file(char: Dict[str, Any], anchors_dir: Path, key: str, ok: Ok) -> Optional[Path]:
    """A view file: the bible's configured name first, else the naming convention."""
    cfg = char.get("turnaround_images")
    if isinstance(cfg, dict) and cfg.get(key):
        p = Path(cfg[key])
        p = p if p.is_absolute() else Path(anchors_dir) / p.name
        if ok(p):
            return p
    anchor = anchor_file(char, anchors_dir)
    if anchor is not None:
        p = _view_target(anchors_dir, anchor, key)
        if ok(p):
            return p
    return None


# ------------------------------------------------------------------------------------------------------- 1+2 characters
def _char_prompt(key: str, wardrobe: str = "") -> str:
    if key.startswith("wd_"):
        return (
            "16:9 wardrobe reference frame, front view, knee-up, face toward the camera. Keep the "
            f"{_BASE_LOOK.replace(' and wardrobe', '')} The clothing for this image: {wardrobe.strip().rstrip('.')}. "
            "Replace any clothing seen in Image 1." + _TAIL
        )
    return f"16:9 character reference frame. {_VIEW_TEXT[key]} Keep the {_BASE_LOOK}" + _TAIL


def _char_slot_plan(bible: Dict[str, Any], anchors_dir: Path, manifest: Optional[Dict[str, Any]],
                    resolve: Optional[Callable] = None) -> Iterator[Tuple[Dict[str, Any], str, str, Path, str]]:
    """(char, key, source_key, target, prompt) for every wanted file, whether or not its source exists yet.

    source_key is "anchor" or a view key. Which views a character gets follows ``character_tiers`` (shot count). Wardrobe
    variants (>= 2 distinct wardrobes in the shots) draw from front_neutral when the tier has it, else from the anchor."""
    tiers = character_tiers(bible, manifest)
    for char in bible.get("characters", []) or []:
        anchor = anchor_file(char, anchors_dir)
        info = tiers.get(char.get("id"))
        if anchor is None or info is None:
            continue
        cid = char.get("id")
        views = info["views"]
        if FRONT in views:
            yield char, FRONT, "anchor", _view_target(anchors_dir, anchor, FRONT), _char_prompt(FRONT)
        for key in views:
            if key != FRONT:
                yield char, key, FRONT, _view_target(anchors_dir, anchor, key), _char_prompt(key)
        if manifest is not None:
            worn: Dict[str, str] = {}
            for shot in shots_of(manifest):
                if cid in shot_chars(shot):
                    w = shot_wardrobe(char, shot, resolve)
                    if w:
                        worn.setdefault(wardrobe_key(w), w)
            if len(worn) >= 2:
                for wkey in sorted(worn):
                    yield (char, wkey, FRONT if FRONT in views else "anchor", _view_target(anchors_dir, anchor, wkey),
                           _char_prompt(wkey, worn[wkey]))


def character_slots(bible: Dict[str, Any], anchors_dir: Path, manifest: Optional[Dict[str, Any]] = None, *,
                    ok: Ok = _is_file, resolve: Optional[Callable] = None
                    ) -> Iterator[Tuple[Dict[str, Any], str, List[Path], Path, str]]:
    """Slots that can be drawn now: (char, key, ref_files, target, prompt). Same shape idea as ``_turnaround_slots``."""
    anchors_dir = Path(anchors_dir)
    for char, key, src, target, prompt in _char_slot_plan(bible, anchors_dir, manifest, resolve):
        anchor = anchor_file(char, anchors_dir)
        source = anchor if src == "anchor" else _view_target(anchors_dir, anchor, src)
        if ok(source):
            yield char, key, [source], target, prompt


def character_sync_keys(char: Dict[str, Any], anchors_dir: Path, ok: Ok = _is_file) -> Dict[str, str]:
    """Every pack file that exists for a character -> ``turnaround_images`` (view keys, legacy keys, ``wd_*`` by glob)."""
    anchor = anchor_file(char, anchors_dir)
    if anchor is None:
        return {}
    out: Dict[str, str] = {}
    for key in VIEW_KEYS + LEGACY_KEYS:
        p = _view_target(anchors_dir, anchor, key)
        if ok(p):
            out[key] = p.name
    stem = view_stem(anchor.stem, "wd_")
    for p in sorted(Path(anchors_dir).glob(f"{stem}__wd_*.png")):
        if ok(p):
            out[p.stem[len(stem) + 2:]] = p.name
    return out


def face_gate_files(char: Dict[str, Any], anchors_dir: Path, ok: Ok = _is_file) -> List[Path]:
    """Reference files for the face gates, flag ON (profile / back_ots / full_body_standing excluded on purpose)."""
    return ref_pack_gate_files(char, Path(anchors_dir), ok)


# ------------------------------------------------------------------------------------------------- 3 location angles
def _loc_prompt(kind: str, loc: Dict[str, Any]) -> str:
    facts = [str(f) for f in (loc.get("set_facts") or []) if f]
    lighting = (loc.get("lighting_mood") or "").strip().rstrip(".")
    light = f" Lighting as Image 1{': ' + lighting if lighting else ''}."
    if kind == "reverse" and loc.get("_blocking_v1"):
        behind = "; ".join(str(f).rstrip(".") for f in loc.get("reverse_facts") or [] if f) or (
            "the approach to the set, where the master camera of Image 1 stood")
        hidden = "; ".join(f.rstrip(".") for f in facts)
        body = ("16:9 widescreen location plate: the reverse angle of the set in Image 1. The camera stands where the "
                f"back of the set in Image 1 is and looks back toward where Image 1's camera stood. In view: {behind}."
                + (f" Behind the camera now, NOT in view: {hidden}." if hidden else "")
                + " Same architecture, materials and light. Do NOT mirror or flip Image 1.")
    elif kind == "reverse":
        body = ("16:9 widescreen location plate: the same empty set as Image 1 seen from the opposite side, the camera "
                "turned 180 degrees to the reverse angle. Same architecture, materials, set dressing and light.")
    else:
        focus = facts[0] if facts else "the most characteristic feature of the set"
        body = ("16:9 widescreen location detail plate: a closer insert angle on the same set as Image 1, framing "
                f"{focus.rstrip('.')}. Same materials and light, shallow depth of field.")
    return re.sub(r"\s+", " ", f"{body}{light} Strictly NO people, NO silhouettes, NO text, NO labels, NO watermarks, NO logos.").strip()


def _staged_here(prop: Dict[str, Any], shots: Sequence[Dict[str, Any]], match: Callable) -> bool:
    """The prop is held in a shot at this location, or changes state between the shots there."""
    states = {_norm(st) for st in (prop_state_in_shot(prop, s, match) for s in shots) if st and not _GONE_RE.search(st)}
    return len(states) >= 2 or any(_HELD_RE.search(st) for st in states)


def _blocking_on(bible: Dict[str, Any]) -> bool:
    """blocking_v1 is read from the CURRENT bible: a manifest compiled with the flag on keeps its ``blocking`` keys
    until the next compile, and must not steer plates once the flag is off."""
    return ((bible.get("world_rules") or {}).get("blocking_v1")) is True


# Characters with an identity ref in one still. 2 is the legacy cap (keyframe_composer.MAX_STILL_CHARACTERS); blocking
# v2 raises it to 3 for a group (wide tier) shot with 3+ people in frame, when the route takes 3 character refs plus the
# location plate (Muse still route: MAX_STILL_REFS = 4).
LEGACY_STILL_CHARACTERS = 2
GROUP_STILL_CHARACTERS = 3


def still_character_cap(bible: Dict[str, Any], shot: Dict[str, Any], *, route_limit: int = MAX_STILL_REFS) -> int:
    """How many characters of ``shot`` get identity refs in its still. 3 only with blocking_v1 on, a wide-tier
    blocking block with 3+ in frame, and a route that fits 3 character refs + 1 plate; else 2."""
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
    if (_blocking_on(bible) and blk is not None and blk.get("tier") == "wide"
            and len(blk.get("in_frame") or []) >= GROUP_STILL_CHARACTERS
            and int(route_limit) >= GROUP_STILL_CHARACTERS + 1):
        return GROUP_STILL_CHARACTERS
    return LEGACY_STILL_CHARACTERS


def still_ref_ids(bible: Dict[str, Any], shot: Dict[str, Any], chars_present: Sequence[str], *,
                  route_limit: int = MAX_STILL_REFS) -> Tuple[List[str], List[str], int]:
    """(kept, dropped, cap): the character ids a still draws from refs. Flag off / no blocking block: the beat cast
    cut at 2 (``keyframe_composer.dropped_still_characters``, unchanged). blocking_v1 wide tier: the people in frame
    in ``in_frame`` order (beat cast first) cut at the cap, so the refs are the ones the group prompt says "match their
    identity reference". ``dropped`` lists only beat-cast ids left out (the REF_CHARACTER_DROPPED contract)."""
    chars_by_id = {c.get("id"): c for c in bible.get("characters", []) or [] if isinstance(c, dict)}
    cast = identity_cast([str(c) for c in chars_present or []], chars_by_id)
    cap = still_character_cap(bible, shot, route_limit=route_limit)
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
    if not (_blocking_on(bible) and blk is not None and blk.get("tier") == "wide"):
        return cast[:LEGACY_STILL_CHARACTERS], cast[LEGACY_STILL_CHARACTERS:], LEGACY_STILL_CHARACTERS
    cand = identity_cast(cast + [str(c) for c in blk.get("in_frame") or [] if str(c) not in cast], chars_by_id)
    kept = cand[:cap]
    return kept, [c for c in cast if c in cand and c not in kept], cap


def location_tiers(bible: Dict[str, Any], manifest: Optional[Dict[str, Any]],
                   match: Optional[Callable] = None) -> Dict[str, Dict[str, Any]]:
    """{loc id: {"shots", "angles", "why"}} for the angles drawn beyond the master plate.
    reverse: the shots at the location face both ways (shot / reverse shot, OTS both ways). detail: a prop insert is cut
    there or a held / state-changing prop is tracked in a shot there. No manifest = both (superset)."""
    chars_by_id = {c["id"]: c for c in bible.get("characters", []) or [] if isinstance(c, dict) and c.get("id")}
    key_props = [p for p in bible.get("props_ledger", []) or [] if isinstance(p, dict) and prop_file_id(p) and is_key_prop(p)]
    out: Dict[str, Dict[str, Any]] = {}
    for loc in bible.get("locations", []) or []:
        loc_id = loc.get("id") if isinstance(loc, dict) else None
        if not loc_id:
            continue
        if manifest is None:
            out[loc_id] = {"shots": 0, "angles": ["reverse", "detail"], "why": "no manifest: usage unknown, both angles"}
            continue
        here = [s for s in shots_of(manifest) if s.get("location") == loc_id]
        faces = set()
        blocked = [s for s in here if isinstance(s.get("blocking"), dict)] if _blocking_on(bible) else []
        for shot in ([] if blocked else here):  # blocking_v1: plates come from marks; a reverse only on request
            ids = _shot_ids(shot, chars_by_id)
            if ids and shot.get("cutaway_type") != "prop_insert":
                faces.add(_face_of(shot, ids, ids[0], chars_by_id))
        angles: List[str] = []
        why: List[str] = []
        if blocked and any(s["blocking"].get("plate") == "reverse" for s in blocked):
            angles.append("reverse")
            why.append("blocking: a shot asks for the reverse plate")
        elif {"left", "right"} <= faces:
            angles.append("reverse")
            why.append("shots face both ways: reverse")
        staged = sorted(prop_file_id(p) for p in key_props if match is not None and _staged_here(p, here, match))
        inserts = [s for s in here if s.get("cutaway_type") == "prop_insert"]
        if staged or inserts:
            angles.append("detail")
            why.append("detail: " + ("prop insert shot(s)" if inserts else "") + (" + " if inserts and staged else "")
                       + (", ".join(staged) if staged else ""))
        out[loc_id] = {"shots": len(here), "angles": angles,
                       "why": "; ".join(why) if why else "no two-way exchange and no staged key prop: master only"}
    return out


def location_slots(bible: Dict[str, Any], setups_dir: Path, manifest: Optional[Dict[str, Any]] = None, *,
                   ok: Ok = _is_file, need_source: bool = True, match: Optional[Callable] = None
                   ) -> Iterator[Tuple[str, Path, List[Path], str]]:
    """(kf_id, target, ref_files, prompt) for the reverse/detail plates ``location_tiers`` asks for."""
    setups_dir = Path(setups_dir)
    tiers = location_tiers(bible, manifest, match)
    for loc in bible.get("locations", []) or []:
        loc_id = loc.get("id")
        info = tiers.get(loc_id)
        if not loc_id or info is None:
            continue
        master = setups_dir / f"{loc_id}__master_plate.png"
        if need_source and not ok(master):
            continue
        for kind in ("reverse", "detail"):
            if kind not in info["angles"]:
                continue
            target = setups_dir / f"{loc_id}__{kind}_plate.png"
            blocked = (_blocking_on(bible) and manifest is not None
                       and any(isinstance(s.get("blocking"), dict) for s in shots_of(manifest)))
            yield target.stem, target, [master], _loc_prompt(kind, dict(loc, _blocking_v1=True) if blocked else loc)


# ----------------------------------------------------------------------------------------------------- 4 prop sheets
def prop_file_id(prop: Dict[str, Any]) -> Optional[str]:
    raw = str(prop.get("id") or "").strip()
    return re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_") or None


def prop_states(prop: Dict[str, Any]) -> Dict[str, str]:
    st = prop.get("state_tracking")
    return {str(k): str(v) for k, v in st.items()} if isinstance(st, dict) else {}


def is_key_prop(prop: Dict[str, Any]) -> bool:
    """A prop that changes state (>= 2 distinct states) or is held/carried at some point."""
    states = [_norm(v) for v in prop_states(prop).values() if _norm(v)]
    return len(set(states)) >= 2 or any(_HELD_RE.search(s) for s in states)


def prop_state_in_shot(prop: Dict[str, Any], shot: Dict[str, Any], match: Callable[[str, Any, Any], Tuple[bool, bool]]) -> Optional[str]:
    """The prop's tracked state in this shot (beat key, beat range or chapter window), or None."""
    beat_state = chapter_state = None
    for win_key, val in prop_states(prop).items():
        bm, cm = match(win_key, shot.get("chapter_id"), shot.get("beat_id"))
        if bm and beat_state is None:
            beat_state = val
        if cm and chapter_state is None:
            chapter_state = val
    return beat_state if beat_state is not None else chapter_state


def gap_g3_enabled(bible: Optional[Dict[str, Any]]) -> bool:
    """gap_g3_v1 (default OFF): prop sheets are object-only on a neutral ground (N13)."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get("gap_g3_v1") is True


# "<preposition> <determiner?> <noun phrase>": where the object lies, unless the phrase's head names the object's own part,
# material, finish or shape ("in a faded blue glaze", "a crack on the handle").
_NP_STOP = (r"(?:of|with|and|or|that|which|where|while|but|on|in|inside|beside|next|near|against|behind|atop|under|"
            r"underneath|beneath|at|by|from|to)")
_PLACED_RX = re.compile(
    r"(?:^|\s+)(?:(?:resting|sitting|lying|standing|placed|set|left|kept|stored|hanging|hung|propped|leaning|mounted|"
    r"parked)\s+)?"
    r"\b(?P<prep>hanging from|hung from|in front of|on top of|next to|beside|near|against|behind|atop|underneath|"
    r"beneath|under|inside|on|in|at)\s+"
    r"(?:(?P<det>the|a|an|his|her|their|its|this|that|one|some|another|my|your|our)\s+)?"
    rf"(?P<np>(?!{_NP_STOP}\b)[\w'-]+(?:\s+(?!{_NP_STOP}\b)[\w'-]+)*)", re.I)
_OWN_PART_RX = re.compile(
    r"(?:handle|grip|rim|lip|lid|cap|base|bottom|top|spout|neck|body|side|front|back|face|dial|bezel|crown|strap|band|"
    r"chain|ring|link|clasp|buckle|hinge|latch|lock|blade|hilt|tip|edge|corner|cover|spine|page|label|tag|sleeve|collar|"
    r"cuff|pocket|button|zip|zipper|seam|sole|toe|heel|lace|shade|stem|foot|feet|leg|arm|wheel|screen|display|key|knob|"
    r"switch|cord|cable|plug|lens|frame|glass|surface|finish|paint|enamel|glaze|varnish|coating|plating|inlay|engraving|"
    r"lettering|pattern|motif|crest|emblem|number|numeral|shape|form|style|colou?r|tone|hue|condition|state|centre|center|"
    r"middle|metal|brass|silver|gold|steel|iron|copper|bronze|wood|leather|plastic|ceramic|porcelain|rubber|fabric|cloth|"
    r"velvet|ink|script|font|stripe|dot|text|barrel|trigger|stock|case|casing|shell|panel|"
    # a colour, finish or tie / fold shape is the object's own look ("in a distinctive cobalt blue", "tied in a loose knot")
    r"red|orange|yellow|green|blue|purple|violet|pink|brown|black|white|grey|gray|beige|cream|ivory|navy|teal|cyan|"
    r"magenta|crimson|scarlet|cobalt|turquoise|amber|tan|maroon|burgundy|olive|khaki|lavender|mustard|rust|charcoal|"
    r"knot|loop|bow|braid|plait|twist|fold|pleat|ruffle|coil|curl|spiral|zigzag|check|plaid|tartan|piece|half|halve|part|"
    r"pair|tatter|stitch|patch|crack|chip|dent|scratch|wear)(?:e?s)?", re.I)
_POSITION_WORDS = ("back", "front", "side", "corner", "middle", "centre", "center", "bottom", "top", "edge")
# without a determiner ("on kitchen counter") only these heads read as a place
_SETTING_RX = re.compile(
    r"(?:kitchen|counter|countertop|table|desk|shelf|shelves|room|floor|wall|bed|sofa|couch|cabinet|drawer|garage|"
    r"workshop|window|windowsill|mantel|interior|outdoors?|street|yard|garden|background|scene|setting)s?", re.I)
_SCENERY_RX = re.compile(r"\b(?:background|backdrop|scenery|setting|surroundings)$", re.I)


def _placement_start(clause: str) -> Optional["re.Match[str]"]:
    pos = 0
    while True:
        m = _PLACED_RX.search(clause, pos)
        if not m:
            return None
        head = m.group("np").split()[-1]
        if m.group("det"):
            of = re.match(r"\s+of\s+(?:(?:the|a|an|his|her|their|its)\s+)?([\w'-]+(?:\s+[\w'-]+)?)", clause[m.end():], re.I)
            if head.lower() in _POSITION_WORDS and of:   # "in the back of a drawer" vs "on the side of the handle"
                target = of.group(1).split()
                placed = target[0].lower() != "it" and not any(_OWN_PART_RX.fullmatch(t) for t in target)
            else:
                placed = not _OWN_PART_RX.fullmatch(head)
        else:
            placed = bool(_SETTING_RX.fullmatch(head))
        if placed:
            return m
        pos = m.start("prep") + 1


def object_only_desc(desc: str) -> str:
    """`desc` without the phrases that place the object in a setting ("on the kitchen counter", "beside the
    refrigerator"): the object's own look (material, colour, wear, parts, "brass desk lamp") stays."""
    kept: List[str] = []
    for clause in re.split(r"[,;]", desc or ""):
        clause = clause.strip()
        out: List[str] = []
        while clause:
            m = _placement_start(clause)
            if not m:
                out.append(clause)
                break
            out.append(clause[:m.start()].strip())
            own = re.search(r"\bwith\b.*$", clause[m.end():], re.I)   # "... in a hall with a gold rim": the rim stays
            clause = own.group(0).strip() if own else ""
        text = " ".join(p for p in out if p)
        if text and not (_SCENERY_RX.search(text) and not re.search(r"\bwith\b", text, re.I)):
            kept.append(text)
    return ", ".join(kept)


GROUND_CHROMA_MAX = 18      # max - min of R, G, B: above this the "grey" is a colour
GROUND_LUMA_TOL = 30        # interior ground may differ this much from the ring (light fall-off, soft shadow)
GROUND_COLOURS_MAX = 6      # colour bins (4 levels per channel, >= 4 % of the non-ground pixels) a prop sheet may hold


def prop_ground_check(path: Path) -> Tuple[bool, Dict[str, Any]]:
    """gap_g3_v1 reference-content check: the outer ring of a prop sheet must be a plain, near-neutral mid-grey ground
    (a room, a table, a window or a coloured backdrop at the edge fails) and enough of the interior must be that same
    ground (a scene framed by a grey border fails). Returns (ok, metrics)."""
    from PIL import Image, ImageChops, ImageStat
    with Image.open(path) as im:
        rgb = im.convert("RGB")
    g = rgb.convert("L")
    r, gr, b = rgb.split()
    chroma = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, gr), b),
                                 ImageChops.darker(ImageChops.darker(r, gr), b))
    w, h = g.size
    bx, by = max(1, int(w * 0.06)), max(1, int(h * 0.06))
    boxes = [(0, 0, w, by), (0, h - by, w, h), (0, by, bx, h - by), (w - bx, by, w, h - by)]
    ring = [g.crop(box) for box in boxes]
    stats = [ImageStat.Stat(s) for s in ring]
    area = sum(s.size[0] * s.size[1] for s in ring)
    mean = sum(s.mean[0] * c.size[0] * c.size[1] for s, c in zip(stats, ring)) / area
    worst = max(s.stddev[0] for s in stats)
    tint = max(ImageStat.Stat(chroma.crop(box)).mean[0] for box in boxes)
    inner = (bx, by, max(bx + 1, w - bx), max(by + 1, h - by))
    # the interior may be mostly object (big views are fine); a scene shows as many distinct colour regions instead
    ground = ImageChops.multiply(
        g.crop(inner).point(lambda v: 255 if abs(v - mean) <= GROUND_LUMA_TOL else 0),
        chroma.crop(inner).point(lambda v: 255 if v <= GROUND_CHROMA_MAX else 0)).resize((96, 54))
    small = rgb.crop(inner).resize((96, 54))
    bins: Dict[Tuple[int, int, int], int] = {}
    px, gm = small.tobytes(), ground.tobytes()
    for i, isground in enumerate(gm):
        if not isground:
            key = (px[3 * i] // 64, px[3 * i + 1] // 64, px[3 * i + 2] // 64)
            bins[key] = bins.get(key, 0) + 1
    total = sum(bins.values())
    colours = sum(1 for n in bins.values() if total and n / total >= 0.04)
    metrics = {"ring_mean": round(mean, 1), "ring_std": round(worst, 1), "ring_chroma": round(tint, 1),
               "interior_colours": colours}
    ok = 80 <= mean <= 180 and worst <= 14.0 and tint <= GROUND_CHROMA_MAX and colours <= GROUND_COLOURS_MAX
    return bool(ok), metrics


def _prop_prompt(prop: Dict[str, Any], strict: bool = False) -> str:
    name = str(prop.get("name") or prop.get("id") or "prop").strip()
    desc = str(prop.get("description") or "").strip().rstrip(".")
    if strict:   # gap_g3_v1 (N13): object only, no placement clause, explicit "no setting"
        desc = object_only_desc(desc).rstrip(".")
    return re.sub(r"\s+", " ", (
        f"16:9 prop reference sheet on a plain mid-grey seamless backdrop, soft even light. The object: {name}"
        f"{' - ' + desc if desc else ''}. Show the same single object three times, side by side: front view, side view "
        "and a close detail of its surface and material. No hands, no people, no other objects. "
        + ("Nothing but the object: no room, interior, table, shelf, surface, scenery or setting, only a soft contact "
           "shadow. " if strict else "")
        + "No text, no labels, no watermarks, no logos.")).strip()


def prop_slots(bible: Dict[str, Any], setups_dir: Path, manifest: Optional[Dict[str, Any]] = None,
               match: Optional[Callable] = None) -> Iterator[Tuple[str, Path, List[Path], str]]:
    """(kf_id, target, ref_files, prompt) per key prop. With a manifest only props that appear in some shot are drawn."""
    setups_dir = Path(setups_dir)
    for prop in bible.get("props_ledger", []) or []:
        pid = prop_file_id(prop)
        if not pid or not isinstance(prop, dict) or not is_key_prop(prop):
            continue
        if manifest is not None and match is not None and not any(
            prop_state_in_shot(prop, s, match) is not None for s in shots_of(manifest)
        ):
            continue
        target = setups_dir / f"{pid}__sheet.png"
        yield target.stem, target, [], _prop_prompt(prop, strict=gap_g3_enabled(bible))


# ------------------------------------------------------------------------------------------ 5 per-still ref selection
class Ref(NamedTuple):
    path: Path
    kind: str    # character | wardrobe | location | prop
    label: str   # role text for the prompt, no names


def choose_view(framing: str, face: Optional[str], *, two_person_ots_back: bool = False) -> str:
    """View key for one character in one shot. ``face`` = left/right/camera/None (where the face points on screen)."""
    f = framing or ""
    if two_person_ots_back:
        return "back_ots"
    if _PROFILE_RE.search(f):
        return "profile"
    if _WIDE_RE.search(f) and not _OTS_RE.search(f):
        return "full_body_standing"
    if face == "left":
        return "three_quarter_left"
    if face == "right":
        return "three_quarter_right"
    return FRONT


def choose_location_angle(shot: Dict[str, Any], *, insert: bool, empty_scene: bool, n_chars: int, face: Optional[str]) -> str:
    if insert:
        return "detail"
    if empty_scene or n_chars >= 2 or _WIDE_RE.search(shot.get("framing") or ""):
        return "master"
    return "reverse" if face == "left" else "master"


_VIEW_LABEL = {
    FRONT: "front view", "three_quarter_left": "three-quarter view facing screen-left",
    "three_quarter_right": "three-quarter view facing screen-right", "profile": "profile view",
    "back_ots": "view from behind", "full_body_standing": "full-body view",
}


def _view_fallbacks(key: str) -> List[str]:
    legacy = "full_body" if key == "full_body_standing" else "three_quarter"
    out = [key]
    if key != FRONT:
        out.append(FRONT)
    out.append(legacy)
    return out


def _resolve_view(char: Dict[str, Any], key: str, anchors_dir: Path, ok: Ok) -> Optional[Tuple[Path, str]]:
    for k in _view_fallbacks(key):
        p = _find_char_file(char, anchors_dir, k, ok)
        if p is not None:
            return p, k
    a = anchor_file(char, anchors_dir)
    return (a, "anchor") if a is not None and ok(a) else None


def select_refs(
    bible: Dict[str, Any], shot: Dict[str, Any], anchors_dir: Path, setups_dir: Path, *,
    ok: Ok = _is_file,
    resolve: Optional[Callable] = None,
    match: Optional[Callable] = None,
    placement: Optional[Dict[str, str]] = None,
    limit: int = MAX_STILL_REFS,
    char_ids: Optional[Sequence[str]] = None,
    prop_insert: bool = False,
    state_insert: bool = False,
    empty_scene: bool = False,
    location_plate: Optional[Path] = None,
    edge: Optional[Dict[str, str]] = None,
) -> List[Ref]:
    """The refs for one still, <= ``limit``, deterministic.

    Priority: (1) per character the wardrobe variant if one exists for the shot's wardrobe, else the angle view;
    (2) the location angle; (3) the angle view of characters that used a variant; (4) held / tracked prop sheets.
    Prop insert: hand ref (variant, else front_neutral, else anchor), prop sheet, detail plate. State insert: detail plate,
    prop sheets. ``placement`` = {char id: 'screen-left'|'screen-right'} for two-person shots (role labels only).
    ``edge`` (presence_edge_v1) = {char id: 'left'|'right'}: a person kept partly in frame at that screen edge gets one
    identity ref right after the subject refs (never first, so never the lead face); they are not in ``char_ids``."""
    anchors_dir, setups_dir = Path(anchors_dir), Path(setups_dir)
    chars_by_id = {c.get("id"): c for c in bible.get("characters", []) or []}
    framing = shot.get("framing") or ""
    ids = _shot_ids(shot, chars_by_id, char_ids)
    insert = prop_insert or state_insert

    def variant_for(char: Dict[str, Any]) -> Optional[Path]:
        w = shot_wardrobe(char, shot, resolve)
        anchor = anchor_file(char, anchors_dir)
        if not w or anchor is None:
            return None
        p = _view_target(anchors_dir, anchor, wardrobe_key(w))
        return p if ok(p) else None

    def face_of(cid: str) -> Optional[str]:
        return _face_of(shot, ids, cid, chars_by_id)

    picked: List[Ref] = []
    tod = _lgraph.plate_variant(bible, shot)  # location_graph_v1 (default OFF): the time-variant plate, else master

    def add(ref: Optional[Ref]) -> None:
        if ref is not None and all(r.path != ref.path for r in picked):
            picked.append(ref)

    def who(cid: str) -> str:
        pos = (placement or {}).get(cid)
        return f"{pos} character" if pos and len(ids) >= 2 else "character"

    def angle_ref(cid: str, key: str) -> Optional[Ref]:
        got = _resolve_view(chars_by_id[cid], key, anchors_dir, ok)
        if got is None:
            return None
        path, used = got
        return Ref(path, "character", f"{who(cid)} identity ({_VIEW_LABEL.get(used, 'reference view')})")

    def variant_ref(cid: str) -> Optional[Ref]:
        v = variant_for(chars_by_id[cid])
        return Ref(v, "wardrobe", f"{who(cid)} identity and wardrobe (knee-up front view)") if v else None

    if insert:
        if prop_insert and not state_insert and ids[:1]:
            hand = ids[0]
            add(variant_ref(hand) or angle_ref(hand, FRONT))
    else:
        two_ots = len(ids) >= 2 and bool(_OTS_RE.search(framing))
        extras: List[Ref] = []
        for i, cid in enumerate(ids):
            back = two_ots and i > 0
            key = choose_view(framing, face_of(cid), two_person_ots_back=back)
            angle = angle_ref(cid, key)
            var = variant_ref(cid)
            add(var or angle)
            if var and angle is not None:
                extras.append(angle)
        for cid, eside in (edge or {}).items():   # presence_edge_v1: a secondary ref, after the subject
            if cid in chars_by_id and cid not in ids and picked:   # never the lead ref: the subject's ref comes first
                ev = variant_for(chars_by_id[cid])
                got = None if ev is not None else _resolve_view(chars_by_id[cid], FRONT, anchors_dir, ok)
                path = ev if ev is not None else (got[0] if got is not None else None)
                if path is not None:
                    add(Ref(path, "character", f"partner standing at the screen-{eside} edge (identity only, partly in "
                                               "frame, soft focus)"))
        loc_id = shot.get("location")
        if loc_id and location_plate is not None:  # blocking_v1: the plate chosen from the subject's mark
            add(Ref(Path(location_plate), "location", "set as this camera sees it (background only)"))
        elif loc_id:
            f_loc = face_of(ids[0]) if ids else None
            add(_location_ref(setups_dir, loc_id, choose_location_angle(
                shot, insert=False, empty_scene=empty_scene, n_chars=len(ids), face=f_loc), ok, tod))
        for e in extras:
            add(e)

    if insert:
        loc_id = shot.get("location")
        props = _prop_refs(bible, shot, setups_dir, ok, match, insert=True)
        if prop_insert:
            for p in props:
                add(p)
            if loc_id:
                add(_location_ref(setups_dir, loc_id, "detail", ok, tod))
        else:
            if loc_id:
                add(_location_ref(setups_dir, loc_id, "detail", ok, tod))
            for p in props:
                add(p)
    else:
        for p in _prop_refs(bible, shot, setups_dir, ok, match):
            add(p)
    return picked[: max(0, int(limit))]


def _location_ref(setups_dir: Path, loc_id: str, angle: str, ok: Ok, variant: Optional[str] = None) -> Optional[Ref]:
    # variant (location_graph_v1): the time-of-day plate wins over a day angle plate; the master is the last fallback
    for a in ([variant] if variant else []) + ([angle] if angle != "master" else []) + ["master"]:
        p = setups_dir / f"{loc_id}__{a}_plate.png"
        if ok(p):
            return Ref(p, "location", f"the set ({a.replace('_', ' ')} light)" if a == variant else f"the set ({a} angle)")
    return None


def _prop_refs(bible: Dict[str, Any], shot: Dict[str, Any], setups_dir: Path, ok: Ok, match: Optional[Callable], *,
               insert: bool = False) -> List[Ref]:
    if match is None:
        return []
    out: List[Ref] = []
    for prop in bible.get("props_ledger", []) or []:
        pid = prop_file_id(prop) if isinstance(prop, dict) else None
        if not pid:
            continue
        state = prop_state_in_shot(prop, shot, match)
        if ((bible.get("world_rules") or {}).get("mf_pipeline_v2") is True
                and "__mf_bridge" in str(shot.get("beat_id") or "")
                and isinstance(shot.get("state_in"), dict)):
            # The bridge's still shows the carried start, not its ledger's end state.
            state = shot["state_in"].get(prop.get("id"), state)
        if state is None or _GONE_RE.search(state):
            continue
        if (still_scope.enabled(bible) and not (insert or still_scope.exempt(shot))
                and not still_scope.prop_in_scope(bible, shot, prop, state)):
            continue
        p = setups_dir / f"{pid}__sheet.png"
        if ok(p):
            out.append(Ref(p, "prop", "a prop sheet (match its look)"))
    return out


def label_sentence(refs: Sequence[Ref]) -> str:
    """One sentence telling the generator what each reference image is for (role labels, no names)."""
    if not refs:
        return ""
    parts = [f"Image {i} is the {r.label}" if r.kind != "prop" else f"Image {i} is {r.label}" for i, r in enumerate(refs, 1)]
    return "Reference images: " + "; ".join(parts) + ". Use each only for what its label says."


# ------------------------------------------------------------------------------------------------------------ report
def missing_pack(bible: Dict[str, Any], manifest: Optional[Dict[str, Any]], anchors_dir: Path, setups_dir: Path, *,
                 ok: Ok = _is_file, resolve: Optional[Callable] = None, match: Optional[Callable] = None) -> List[str]:
    """Names of wanted pack files that are not on disk yet (for the REF_PACK_INCOMPLETE warning; it never blocks)."""
    missing: List[str] = []
    for _c, _k, _s, target, _p in _char_slot_plan(bible, Path(anchors_dir), manifest, resolve):
        if not ok(target):
            missing.append(target.name)
    for _id, target, _r, _p in location_slots(bible, Path(setups_dir), manifest, ok=ok, need_source=False, match=match):
        if not ok(target):
            missing.append(target.name)
    for _id, target, _r, _p in prop_slots(bible, Path(setups_dir), manifest, match):
        if not ok(target):
            missing.append(target.name)
    return missing


# ------------------------------------------------------------------------------------------------------- ref manifest
def tier_report(bible: Dict[str, Any], manifest: Optional[Dict[str, Any]], anchors_dir: Path, *,
                resolve: Optional[Callable] = None, match: Optional[Callable] = None) -> Dict[str, Any]:
    """Which tier each character / location is in and why, the files planned for it, the thresholds used."""
    anchors_dir = Path(anchors_dir)
    planned: Dict[str, List[str]] = {}
    for char, key, _src, _target, _p in _char_slot_plan(bible, anchors_dir, manifest, resolve):
        planned.setdefault(char.get("id"), []).append(key)
    chars = {cid: {**info, "planned": planned.get(cid, [])} for cid, info in sorted(character_tiers(bible, manifest).items())}
    props = {}
    for prop in bible.get("props_ledger", []) or []:
        pid = prop_file_id(prop) if isinstance(prop, dict) else None
        if pid:
            props[pid] = {"sheet": is_key_prop(prop),
                          "why": "held or changes state" if is_key_prop(prop) else "static prop: no sheet"}
    return {"version": 1, "thresholds": tier_config(bible), "characters": chars,
            "locations": dict(sorted(location_tiers(bible, manifest, match).items())), "props": dict(sorted(props.items()))}


def write_manifest(project: Path, bible: Dict[str, Any], manifest: Optional[Dict[str, Any]], *,
                   resolve: Optional[Callable] = None, match: Optional[Callable] = None) -> Optional[Path]:
    """Write ``ref_pack_manifest.json`` (flag ON only; otherwise nothing is written)."""
    if not enabled(bible):
        return None
    import json
    project = Path(project)
    doc = tier_report(bible, manifest, project / "assets" / "anchors", resolve=resolve, match=match)
    path = project / MANIFEST_NAME
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return path
