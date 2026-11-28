"""Location map (``location_graph_v1``): where the film's places are relative to each other, behind a story-bible flag.

Flag: ``story_bible.world_rules.location_graph_v1`` - default OFF, only JSON ``true`` turns it on. Flag off: nothing in
this module is called by the pipeline (every hook checks ``enabled`` / ``load`` first), so every output is unchanged.

Optional bible block (every key optional; missing data degrades to today's behaviour)::

    "location_graph": {
      "locations": {
        "LOC_FARMYARD": {"world_pos": [0, 0], "adjacent": ["LOC_SHED"], "visible_from": ["LOC_KITCHEN"],
                         "time_variants": {"night": "porch bulb only, yard in deep blue dark", "morning": "low cold sun"}},
        "LOC_ACADEMY":  {"compass": "E", "time_variants": ["dusk"]}
      },
      "edges": [{"from": "LOC_FARMYARD", "to": "LOC_ACADEMY", "mode": "vehicle", "vehicle": "pickup truck",
                 "typical_minutes": 25, "via": "LOC_ROAD"}]
    }

Rules (pure, deterministic):

- Position: ``world_pos`` [x, y] (x = east, y = north) wins over ``compass`` (N, NE, E, SE, S, SW, W, NW, C on a unit
  circle around the origin). A place without either has no position.
- Screen direction of a trip A -> B is derived from the map, film-wide: world east is screen right. ``x_B > x_A`` ->
  left-to-right, ``x_B < x_A`` -> right-to-left; a pure north/south trip: north = left-to-right. The same function for
  every leg, so a chain A -> B -> C never flips except where the map turns back, and B -> A always mirrors A -> B.
  Same position or a missing position -> no direction (the director pass keeps its per-pair memory).
- Edges are undirected. An ``adjacent`` pair without an explicit edge is a walk edge. ``mode`` is walk | vehicle.
- ``time_variants``: a list of names or {name: lighting text}. Names ``master`` / ``reverse`` / ``detail`` are reserved
  (plate file names); a variant plate is ``<LOC>__<variant>_plate.png`` drawn from the master plate.
- A shot's time of day: an authored beat ``time_of_day``; else a ``scene_id`` token that names a declared variant of the
  shot's location (``SC05_PORCH_NIGHT`` -> ``night``). Nothing is guessed from prose.

Provider-agnostic: stdlib only, no muse_studio imports, no file IO. Inputs are plain dicts (bible, beats, manifest);
outputs are directions, fill specs, variant names and candidate paths. File existence is checked only through the
caller's ``ok(path) -> bool`` callable, so the AFP/Flow route can reuse it as-is.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

FLAG = "location_graph_v1"
MODES = ("walk", "vehicle")
RESERVED_VARIANTS = frozenset({"master", "reverse", "detail"})
LTR, RTL = "left-to-right", "right-to-left"

# preprod_review WARN codes
GRAPH_MISSING = "LOCATION_GRAPH_MISSING"            # flag on, no usable location_graph block
GRAPH_INVALID = "LOCATION_GRAPH_INVALID"            # a malformed entry was ignored
TRAVEL_NO_EDGE = "LOCATION_TRAVEL_NO_EDGE"          # a character goes from A to B and the map has no edge A-B
TIME_VARIANT_MISSING = "LOCATION_TIME_VARIANT_MISSING"  # a shot's time_of_day is not a declared variant of its place

_COMPASS = {"C": (0.0, 0.0)}
for _i, _k in enumerate(("E", "NE", "N", "NW", "W", "SW", "S", "SE")):
    _a = math.radians(45 * _i)
    _COMPASS[_k] = (round(math.cos(_a), 6), round(math.sin(_a), 6))
_BEARING = ("east", "north-east", "north", "north-west", "west", "south-west", "south", "south-east")
_EPS = 1e-9


def _t(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _g1_on(bible: Optional[Mapping[str, Any]]) -> bool:
    """world_rules.gap_g1_v1 (default OFF): a time variant may be an object {light, source, practicals, weather}."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get("gap_g1_v1") is True


def _variant_parts(value: Any) -> Tuple[str, str, List[str], str]:
    """(light, source, practicals, weather) of an authored variant object; empty parts for anything else."""
    if not isinstance(value, Mapping):
        return "", "", [], ""
    pr = value.get("practicals")
    return (_t(value.get("light")), _t(value.get("source")),
            [_t(x) for x in pr if _t(x)] if isinstance(pr, (list, tuple)) else [], _t(value.get("weather")))


def _compose_variant(value: Any) -> str:
    """One lighting text: ``<light>; motivated by <source>; practicals: a, b`` (what every consumer already carries)."""
    light, source, practicals, _ = _variant_parts(value)
    parts = [light.rstrip(".")] if light else []
    if source:
        parts.append(f"motivated by {source.rstrip('.')}")
    if practicals:
        parts.append("practicals: " + ", ".join(x.rstrip(".") for x in practicals))
    return "; ".join(parts)


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def norm_variant(value: Any) -> str:
    """``"Late Night"`` -> ``late_night``; anything without a letter or digit -> ``""``."""
    return re.sub(r"[^a-z0-9]+", "_", _t(value).lower()).strip("_")


@dataclass
class Graph:
    positions: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    edges: Dict[frozenset, Dict[str, Any]] = field(default_factory=dict)
    variants: Dict[str, Dict[str, str]] = field(default_factory=dict)     # loc -> {variant: lighting text}
    adjacent: Dict[str, List[str]] = field(default_factory=dict)
    visible_from: Dict[str, List[str]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    declared: bool = False

    # ---------------------------------------------------------------------------------------------- direction
    def direction(self, a: str, b: str) -> Optional[str]:
        """Film-wide screen direction of a trip a -> b, or None when the map cannot say."""
        pa, pb = self.positions.get(a), self.positions.get(b)
        if pa is None or pb is None or a == b:
            return None
        dx, dy = pb[0] - pa[0], pb[1] - pa[1]
        if abs(dx) > _EPS:
            return LTR if dx > 0 else RTL
        if abs(dy) > _EPS:
            return LTR if dy > 0 else RTL
        return None

    def edge(self, a: str, b: str) -> Optional[Dict[str, Any]]:
        if not a or not b or a == b:
            return None
        return self.edges.get(frozenset((a, b)))

    def bearing(self, a: str, b: str) -> Optional[str]:
        """Compass word of b seen from a (8 ways), or None."""
        pa, pb = self.positions.get(a), self.positions.get(b)
        if pa is None or pb is None:
            return None
        dx, dy = pb[0] - pa[0], pb[1] - pa[1]
        if abs(dx) <= _EPS and abs(dy) <= _EPS:
            return None
        return _BEARING[int(round(math.degrees(math.atan2(dy, dx)) / 45.0)) % 8]


def _finite_pair(wp: Any) -> Optional[Tuple[float, float]]:
    if not (isinstance(wp, (list, tuple)) and len(wp) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in wp)):
        return None
    try:
        x, y = float(wp[0]), float(wp[1])
    except (OverflowError, ValueError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None


def _pos(raw: Mapping[str, Any], loc_id: str, warnings: List[str]) -> Optional[Tuple[float, float]]:
    wp = raw.get("world_pos")
    if wp is not None:
        xy = _finite_pair(wp)
        if xy is not None:
            return xy
        warnings.append(f"{loc_id}: world_pos must be [x, y] numbers")
    comp = raw.get("compass")
    if comp is not None:
        key = _t(comp).upper()
        if key in _COMPASS:
            return _COMPASS[key]
        warnings.append(f"{loc_id}: compass {comp!r} is not one of {sorted(_COMPASS)}")
    return None


def _ids(raw: Any) -> List[str]:
    if isinstance(raw, str):
        raw = [raw]
    return [x for x in (_t(v) for v in raw or [] if isinstance(v, str)) if x] if isinstance(raw, (list, tuple)) else []


def parse(bible: Optional[Mapping[str, Any]]) -> Graph:
    """The graph of ``bible['location_graph']``; malformed entries are skipped with a warning (never raises)."""
    g = Graph()
    block = (bible or {}).get("location_graph") if isinstance(bible, Mapping) else None
    if not isinstance(block, Mapping):
        if block is not None:
            g.warnings.append("location_graph must be an object")
        return g
    g.declared = True
    known = {_t(l.get("id")) for l in (bible or {}).get("locations") or [] if isinstance(l, Mapping) and _t(l.get("id"))}
    locs = block.get("locations") or {}
    if not isinstance(locs, Mapping):
        g.warnings.append("location_graph.locations must be an object keyed by location id")
        locs = {}
    for loc_id, raw in locs.items():
        loc_id = _t(loc_id)
        if not loc_id or not isinstance(raw, Mapping):
            g.warnings.append(f"{loc_id or '?'}: entry must be an object")
            continue
        if known and loc_id not in known:
            g.warnings.append(f"{loc_id}: not a bible location")
        p = _pos(raw, loc_id, g.warnings)
        if p is not None:
            g.positions[loc_id] = p
        g.adjacent[loc_id] = _ids(raw.get("adjacent"))
        g.visible_from[loc_id] = _ids(raw.get("visible_from"))
        tv = raw.get("time_variants")
        items: List[Tuple[Any, Any]] = (list(tv.items()) if isinstance(tv, Mapping)
                                        else [(v, "") for v in tv] if isinstance(tv, (list, tuple)) else [])
        if tv is not None and not items and not isinstance(tv, (Mapping, list, tuple)):
            g.warnings.append(f"{loc_id}: time_variants must be a list or an object")
        out: Dict[str, str] = {}
        for name, light in items:
            key = norm_variant(name)
            if not key or key in RESERVED_VARIANTS:
                g.warnings.append(f"{loc_id}: time variant {name!r} is empty or reserved")
                continue
            out[key] = _compose_variant(light) if isinstance(light, Mapping) and _g1_on(bible) else _t(light)
        if out:
            g.variants[loc_id] = out
    for loc_id, adj in g.adjacent.items():
        for other in adj:
            if other != loc_id:
                g.edges.setdefault(frozenset((loc_id, other)), {"mode": "walk", "typical_minutes": None, "via": None,
                                                               "vehicle": None, "implicit": True})
    edges = block.get("edges") or []
    if not isinstance(edges, (list, tuple)):
        g.warnings.append("location_graph.edges must be a list")
        edges = []
    for n, raw in enumerate(edges):
        if not isinstance(raw, Mapping):
            g.warnings.append(f"edge {n}: must be an object")
            continue
        a, b = _t(raw.get("from")), _t(raw.get("to"))
        if not a or not b or a == b:
            g.warnings.append(f"edge {n}: needs two different locations in from/to")
            continue
        mode = _t(raw.get("mode")).lower() or "walk"
        if mode not in MODES:
            g.warnings.append(f"edge {a}-{b}: mode {raw.get('mode')!r} is not one of {MODES}; walk used")
            mode = "walk"
        mins = raw.get("typical_minutes")
        if mins is not None:
            try:
                ok_mins = (isinstance(mins, (int, float)) and not isinstance(mins, bool)
                           and 0 <= float(mins) <= 24 * 60 * 365)
            except OverflowError:
                ok_mins = False
            if not ok_mins:
                g.warnings.append(f"edge {a}-{b}: typical_minutes must be a number of minutes >= 0")
                mins = None
        via = _t(raw.get("via")) or None
        if via in (a, b):
            via = None
        if via and via not in known:   # a road shot is only drawn at a place the bible describes
            g.warnings.append(f"edge {a}-{b}: via {via} is not a bible location; no road shot")
            via = None
        g.edges[frozenset((a, b))] = {"mode": mode, "typical_minutes": mins, "via": via,
                                      "vehicle": _t(raw.get("vehicle")) or None, "implicit": False}
    return g


def load(bible: Optional[Mapping[str, Any]]) -> Optional[Graph]:
    """The graph when the flag is on, else None (the only entry point the director pass uses)."""
    return parse(bible) if enabled(bible) else None


# ------------------------------------------------------------------------------------------------- director pass
def _loc_name(bible: Mapping[str, Any], loc_id: str) -> str:
    for l in bible.get("locations") or []:
        if isinstance(l, Mapping) and l.get("id") == loc_id:
            return _t(l.get("name")) or loc_id
    return loc_id


def plan_trip(graph: Graph, bible: Mapping[str, Any], name_of: Callable[[str], str], last_prev: Mapping[str, Any],
              first: Mapping[str, Any], *, time_cue: bool, shown_exit: bool, shown_arrive: bool,
              fallback_direction: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The silent leave / road / arrive chain between two runs, or None when the map does not cover this cut.

    A trip is planned when the two places differ, the map has an edge between them, a character of the last beat at
    the old place opens the new place (any chapter), and no time jump opens the new place (an ellipsis, no road).
    Fill specs carry no line and no story event; ``at`` is the anchor ('from' = the last beat at the old place,
    'to' = the first beat at the new place). ``establishes`` = an arrive wide opens the new place.
    ``fallback_direction`` (the caller's per-pair memory) is used when the map has no positions for this pair.
    """
    a, b = _t(last_prev.get("location")), _t(first.get("location"))
    edge = graph.edge(a, b)
    if edge is None or time_cue:
        return None
    before = list(last_prev.get("characters_present") or [])
    shared = [c for c in first.get("characters_present") or [] if c in before]
    if not shared:
        return None
    mover = shared[0]
    who = name_of(mover)
    direction = graph.direction(a, b) or (fallback_direction if fallback_direction in (LTR, RTL) else None)
    a_name, b_name = _loc_name(bible, a), _loc_name(bible, b)
    vehicle = edge["mode"] == "vehicle"
    ride = edge.get("vehicle") or "vehicle"
    move = f", moving {direction.replace('-', ' ')}" if direction else ""
    exit_side = ("right" if direction == LTR else "left") if direction else None
    enter_side = ("left" if direction == LTR else "right") if direction else None
    mins = edge.get("typical_minutes")
    gen = ("AMBER", "vehicle in a wide, no prop handling") if vehicle else ("GREEN", "walk in a wide, no prop handling")
    note = (f"map edge {a}-{b}: {edge['mode']}" + (f", ~{mins:g} min" if isinstance(mins, (int, float)) else "")
            + (f", via {edge['via']}" if edge.get("via") else "") + (f", travel kept {direction}" if direction else ""))
    fills: List[Dict[str, Any]] = []
    base = {"framing": "Wide Shot", "characters": [mover], "lead_face": False, "generability": gen}
    if not shown_exit:
        verb = f"drives away from {a_name} in a {ride}" if vehicle else f"walks out of {a_name}"
        side = f" toward screen-{exit_side}" if exit_side else ""
        fills.append(dict(base, cls="travel", at="from", location=None,
                          reason=f"{who} leaves {a_name} for {b_name} and is never seen leaving; {note}",
                          action=f"{who} {verb}{side}{move}, seen full figure from a distance."))
    via = edge.get("via")
    if via:
        v_name = _loc_name(bible, via)
        verb = f"rides in a {ride} along {v_name}" if vehicle else f"walks along {v_name}"
        fills.append(dict(base, cls="travel", at="from", location=via,
                          reason=f"{who} on the way from {a_name} to {b_name}; {note}",
                          action=f"{who} {verb}{move} across the frame, seen full figure from a distance."))
    establishes = False
    if not shown_arrive:
        verb = f"arrives at {b_name} in a {ride}" if vehicle else f"walks into {b_name}"
        side = f" from screen-{enter_side}" if enter_side else ""
        fills.append(dict(base, cls="movement", at="to", location=None,
                          reason=(f"{who} is at {a_name} in one shot and at {b_name} in the next with no movement "
                                  f"between; {note}"),
                          action=f"{who} {verb}{side}{move}, seen full figure from a distance."))
        establishes = True
    return {"mover": mover, "direction": direction, "fills": fills, "establishes": establishes}


# --------------------------------------------------------------------------------------------------- time of day
def beat_time_of_day(bible: Mapping[str, Any], beat: Mapping[str, Any], graph: Optional[Graph] = None) -> Optional[str]:
    """Authored ``time_of_day`` (normalised), else a ``scene_id`` token naming a declared variant of the location."""
    own = norm_variant(beat.get("time_of_day"))
    if own:
        return own
    g = graph if graph is not None else parse(bible)
    declared = g.variants.get(_t(beat.get("location"))) or {}
    if not declared:
        return None
    tokens = norm_variant(beat.get("scene_id")).split("_")
    joined = "_" + "_".join(tokens) + "_"
    # longest declared name first, so "late_night" beats "night"
    for name in sorted(declared, key=lambda n: (-len(n), n)):
        if f"_{name}_" in joined:
            return name
    return None


def plate_variant(bible: Mapping[str, Any], shot: Mapping[str, Any], graph: Optional[Graph] = None) -> Optional[str]:
    """The declared variant of the shot's place for its ``time_of_day`` (flag on), else None (master plate)."""
    if not enabled(bible):
        return None
    tod = norm_variant(shot.get("time_of_day"))
    g = graph if graph is not None else parse(bible)
    return tod if tod and tod in (g.variants.get(_t(shot.get("location"))) or {}) else None


def lighting_for(bible: Mapping[str, Any], beat: Mapping[str, Any], graph: Optional[Graph] = None) -> Optional[str]:
    """Lighting for the beat's time of day (flag on): the declared variant's light text, else '<time> light'."""
    if not enabled(bible):
        return None
    g = graph if graph is not None else parse(bible)
    tod = beat_time_of_day(bible, beat, g)
    if not tod:
        return None
    text = _t((g.variants.get(_t(beat.get("location"))) or {}).get(tod))
    return text or f"{tod.replace('_', ' ')} light"


def variant_plate_path(setups_dir: Path, loc_id: str, variant: str) -> Path:
    return Path(setups_dir) / f"{loc_id}__{variant}_plate.png"


def plate_for(bible: Mapping[str, Any], shot: Mapping[str, Any], setups_dir: Path,
              ok: Callable[[Path], bool]) -> Optional[Path]:
    """The drawn variant plate for the shot (flag on, declared, file ok), else None: the caller keeps the master."""
    v = plate_variant(bible, shot)
    if not v or not _t(shot.get("location")):
        return None
    p = variant_plate_path(setups_dir, _t(shot.get("location")), v)
    return p if ok(p) else None


def spatial_facts(bible: Mapping[str, Any], loc_id: str, graph: Optional[Graph] = None) -> List[str]:
    """Plate prompt sentences: what this set opens onto, and its neighbours with their compass side."""
    g = graph if graph is not None else parse(bible)
    out: List[str] = []
    seen = sorted(other for other, frm in g.visible_from.items() if loc_id in frm and other != loc_id)
    if seen:
        out.append("Through the windows and openings of this set: "
                   + "; ".join(_loc_name(bible, o) for o in seen))
    adj = []
    for other in g.adjacent.get(loc_id) or []:
        side = g.bearing(loc_id, other)
        adj.append(_loc_name(bible, other) + (f" (to the {side})" if side else ""))
    if adj:
        out.append("Next to this set: " + "; ".join(adj))
    return out


def used_variants(bible: Mapping[str, Any], manifest: Optional[Mapping[str, Any]],
                  graph: Optional[Graph] = None) -> List[Tuple[str, str]]:
    """Sorted (location, variant) pairs that manifest shots actually use and the map declares."""
    g = graph if graph is not None else parse(bible)
    pairs = set()
    for s in (manifest or {}).get("shots") or []:
        if not isinstance(s, Mapping):
            continue
        loc, tod = _t(s.get("location")), norm_variant(s.get("time_of_day"))
        if loc and tod and tod in (g.variants.get(loc) or {}):
            pairs.add((loc, tod))
    return sorted(pairs)


def variant_plate_slots(bible: Mapping[str, Any], setups_dir: Path, manifest: Optional[Mapping[str, Any]], *,
                        ok: Callable[[Path], bool]) -> Iterator[Tuple[str, Path, List[Path], str]]:
    """(kf_id, target, refs, prompt) of each used variant plate still missing; drawn from the master (needs it)."""
    if not enabled(bible):
        return
    g = parse(bible)
    setups_dir = Path(setups_dir)
    locs = {_t(l.get("id")): l for l in bible.get("locations") or [] if isinstance(l, Mapping)}
    for loc_id, v in used_variants(bible, manifest, g):
        target = variant_plate_path(setups_dir, loc_id, v)
        master = setups_dir / f"{loc_id}__master_plate.png"
        if ok(target) or not ok(master):
            continue
        loc = locs.get(loc_id) or {}
        light = g.variants[loc_id].get(v) or ""
        weather = _plate_weather(bible, manifest, loc_id, v) if _g1_on(bible) else ""
        facts = "; ".join(str(f).rstrip(".") for f in loc.get("set_facts") or [] if f)
        prompt = (f"16:9 widescreen location plate: the same empty set as Image 1 ({_loc_name(bible, loc_id)}), the "
                  f"same camera position, framing and architecture, at {v.replace('_', ' ')}."
                  + (f" Light: {light.rstrip('.')}." if light else "")
                  + (f" Weather: {weather.rstrip('.')}." if weather else "")
                  + (f" Set layout lock: {facts}." if facts else "")
                  + " Only the light and the sky change. Do NOT mirror or flip Image 1."
                  + " Strictly NO people, NO silhouettes, NO text, NO labels, NO watermarks, NO logos.")
        yield target.stem, target, [master], re.sub(r"\s+", " ", prompt).strip()


def _plate_weather(bible: Mapping[str, Any], manifest: Optional[Mapping[str, Any]], loc_id: str, variant: str) -> str:
    """gap_g1_v1: the weather the plate's shots are filmed in (``authored_weather``, stamped by the compiler); "" when
    they differ, so the plate never contradicts a video prompt. An unstamped manifest reads the variant's own."""
    seen = {_t(s.get("authored_weather")) for s in (manifest or {}).get("shots") or []
            if isinstance(s, Mapping) and "authored_weather" in s and _t(s.get("location")) == loc_id
            and norm_variant(s.get("time_of_day")) == variant}
    if not seen:
        return _variant_parts(_raw_variant(bible, loc_id, variant))[3]
    return seen.pop() if len(seen) == 1 else ""


def _raw_variant(bible: Mapping[str, Any], loc_id: str, variant: str) -> Any:
    block = bible.get("location_graph") if isinstance(bible.get("location_graph"), Mapping) else {}
    locs = block.get("locations") if isinstance(block.get("locations"), Mapping) else {}
    raw = locs.get(loc_id) if isinstance(locs.get(loc_id), Mapping) else {}
    tv = raw.get("time_variants")
    if isinstance(tv, Mapping):
        for name, value in tv.items():
            if norm_variant(name) == variant:
                return value
    return None


# --------------------------------------------------------------------------------------------------- preprod review
def review(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any],
           manifest: Optional[Mapping[str, Any]] = None) -> List[Tuple[str, Optional[str], str, Optional[str]]]:
    """(code, beat_id, text, shot_id) WARN rows; empty with the flag off."""
    if not enabled(bible):
        return []
    g = parse(bible)
    out: List[Tuple[str, Optional[str], str, Optional[str]]] = []
    if not g.declared:
        out.append((GRAPH_MISSING, None, "location_graph_v1 is on but the bible has no location_graph block", None))
    for w in g.warnings:
        out.append((GRAPH_INVALID, None, w, None))
    rows = [s for s in ((manifest or {}).get("shots") or []) if isinstance(s, Mapping)] or \
        [b for b in beats if isinstance(b, Mapping)]
    seen_pairs = set()
    lit: set = set()
    prev: Optional[Mapping[str, Any]] = None
    for s in rows:
        loc = _t(s.get("location"))
        if prev is not None:
            a = _t(prev.get("location"))
            shared = set(prev.get("characters_present") or []) & set(s.get("characters_present") or [])
            pair = frozenset((a, loc))
            if a and loc and a != loc and shared and g.edge(a, loc) is None and pair not in seen_pairs:
                seen_pairs.add(pair)
                out.append((TRAVEL_NO_EDGE, s.get("beat_id"),
                            f"{sorted(shared)[0]} goes from {a} to {loc} and the location map has no edge {a}-{loc}: "
                            f"no road shot and no map direction for this trip", s.get("shot_id")))
        tod = norm_variant(s.get("time_of_day"))
        if tod and loc and tod not in (g.variants.get(loc) or {}):
            out.append((TIME_VARIANT_MISSING, s.get("beat_id"),
                        f"time_of_day '{tod}' has no plate variant for {loc}: the master plate is used",
                        s.get("shot_id")))
        elif tod and loc and _g1_on(bible) and (loc, tod) not in lit:
            lit.add((loc, tod))
            _, source, practicals, _ = _variant_parts(_raw_variant(bible, loc, tod))
            if not (source or practicals):
                out.append(("LOCATION_LIGHT_SOURCE_MISSING", s.get("beat_id"),
                            f"{loc} '{tod}' has no authored light source or practicals: the '{tod} light' fallback is "
                            "used; author {light, source, practicals} for the variant (op location_graph)",
                            s.get("shot_id")))
        prev = s
    return out
