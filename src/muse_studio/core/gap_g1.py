"""WP G1 "authoring fields" (``world_rules.gap_g1_v1``, default OFF; only JSON ``true`` counts).

One module owns every rule of six authoring gaps so the files it hooks into stay thin and flag-guarded:

- F04  motif plant/payoff: ``bible.motifs[]`` (copied from the treatment) is checked and mapped to beats (``motif`` op).
- Q12  ``character_state[window]`` may carry ``emotion_in`` / ``emotion_out``; the carried emotion becomes the persona cue
       of the following beats (``emotion_carry`` / ``carried_cue``).
- S22  vehicle / animal ``props_ledger`` entries carry ``kind`` / ``look`` / ``state`` (HARD findings, ``add_prop`` op).
- S21  one blow + reaction per shot (HARD finding ``BODY_ACTION_MULTI_BLOW``; the director splits the beat).
- S05  weather authored per scene (``scene_weather`` op) or per location variant; the take-chaining inference is the fallback.
- H24  light source / practicals per location variant (composed in ``location_graph``; its review row lives there).

Flag OFF: nothing here is called (every hook checks ``enabled``), so outputs are byte-identical.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from . import persona as _persona
except ImportError:  # pragma: no cover - legacy flat import path
    from core import persona as _persona

FLAG = "gap_g1_v1"
OPS = ("motif", "scene_weather", "add_prop")
EMOTION_ATTRS = ("emotion_in", "emotion_out")
KINDS = ("object", "vehicle", "animal")
ENTITY_KINDS = ("vehicle", "animal")

MOTIF_NO_PAYOFF = "MOTIF_NO_PAYOFF"
MOTIF_NO_PLANT = "MOTIF_NO_PLANT"
MOTIF_UNMAPPED = "MOTIF_UNMAPPED"
MOTIF_ORDER = "MOTIF_ORDER"
MULTI_BLOW = "BODY_ACTION_MULTI_BLOW"
ENTITY_FIELDS = "ENTITY_LEDGER_FIELDS"
ENTITY_NOT_IN_LEDGER = "ENTITY_NOT_IN_LEDGER"
WEATHER_UNAUTHORED = "WEATHER_UNAUTHORED"
LIGHT_SOURCE_MISSING = "LOCATION_LIGHT_SOURCE_MISSING"   # raised by location_graph.review
CODES = (MOTIF_NO_PAYOFF, MOTIF_NO_PLANT, MOTIF_UNMAPPED, MOTIF_ORDER, MULTI_BLOW, ENTITY_FIELDS,
         ENTITY_NOT_IN_LEDGER, WEATHER_UNAUTHORED, LIGHT_SOURCE_MISSING)
HARD_CODES = (MULTI_BLOW, ENTITY_FIELDS, ENTITY_NOT_IN_LEDGER)   # on-screen defects: the done-gate counts them

_PROP_ID = re.compile(r"^PROP_[A-Z0-9_]+$")

BIBLE_RULES = """\
- `gap_g1_v1`: every `treatment.motifs` entry is `{"motif", "plant", "payoff"}` (both plant and payoff are required, one
  plain sentence each). A prop that is a vehicle or an animal carries `kind` ("vehicle" | "animal"; "object" for any
  other prop), and a vehicle / animal also `look` (what it looks like: make, colour, size, marks: it is repeated in
  every shot) and `state` (its condition when first seen: parked, running, limping, asleep ...).
"""

DIRECTOR_RULES = """\
gap_g1_v1 (authoring fields). Extra ops, give only the keys you change:
- `{"op": "motif", "index": 0, "plant_beat": "B001", "payoff_beat": "B009"}` maps `story_bible.motifs[index]` to the
  beats that plant and pay it off (the plant beat is earlier in the film); `plant` / `payoff` may be rewritten (own words
  of the film). MOTIF_* findings.
- `{"op": "scene_weather", "scene_id": "SC02", "weather": "light rain, wet ground"}` authors the weather of an outdoor
  scene (WEATHER_UNAUTHORED). A location time variant may also carry `weather`.
- `{"op": "add_prop", "id": "PROP_TRUCK", "name": "farm truck", "kind": "vehicle", "look": "...", "state": "...",
  "keywords": ["truck"]}` adds a vehicle / animal that a beat names but the ledger lacks (ENTITY_NOT_IN_LEDGER); the
  `prop` op also takes `kind`, `look`, `state` (ENTITY_LEDGER_FIELDS). `look` includes its physical size.
- BODY_ACTION_MULTI_BLOW: a shot holds one blow and its reaction. `set` the beat's `action_summary` to the first blow +
  reaction and `insert_bridge` after it for each further blow + reaction.
- `character_state` attrs may also be `emotion_in` (the character's emotion entering the window) and `emotion_out`
  (carried into every later beat until another window sets one); use the character's `emotion_line` words.
- `location_graph` time variants may be objects `{"light", "source", "practicals": [], "weather"}` (the lamp / window /
  practicals that motivate the light; LOCATION_LIGHT_SOURCE_MISSING).
"""


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _text(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _row(code: str, severity: str, beat_id: Optional[str], text: str, ref: str) -> Dict[str, Any]:
    return {"class": code, "severity": severity, "beat_id": beat_id, "text": text, "ref": ref}


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_") if isinstance(value, str) else ""


def _unquoted(text: Any) -> str:
    return re.sub(r"[\"“][^\"”]*[\"”]", " ", str(text or ""))


def _beat_ids(beats: Sequence[Mapping[str, Any]]) -> List[str]:
    return [str(b.get("beat_id")) for b in beats]


# ------------------------------------------------------------------------------------------------------ F04 motifs
def motif_rows(ans: Any) -> List[Dict[str, Any]]:
    """``story_bible.motifs`` from the bible answer's ``treatment.motifs`` (text verbatim; beat ids are the director's)."""
    t = ans.get("treatment") if isinstance(ans, Mapping) and isinstance(ans.get("treatment"), Mapping) else {}
    out: List[Dict[str, Any]] = []
    for m in t.get("motifs") or []:
        if _text(m):
            m = {"motif": m}
        if not isinstance(m, Mapping):
            continue
        row = {k: m[k].strip() for k in ("motif", "plant", "payoff", "plant_beat", "payoff_beat") if _text(m.get(k))}
        if row:   # a motif with neither plant nor payoff stays, so that review reports it
            out.append(row)
    return out


def treatment_answer(ans: Dict[str, Any], bible: Mapping[str, Any]) -> Dict[str, Any]:
    """The bible answer as ``treatment.md`` is written from it: its motifs are the checked ``bible.motifs`` rows."""
    t, rows = ans.get("treatment"), bible.get("motifs")
    if not isinstance(t, Mapping) or not isinstance(rows, list) or not rows:
        return ans
    return {**ans, "treatment": {**t, "motifs": rows}}


def motif_findings(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    rows = bible.get("motifs") if isinstance(bible.get("motifs"), list) else []
    order = {bid: n for n, bid in enumerate(_beat_ids(beats))}
    out: List[Dict[str, Any]] = []
    for i, m in enumerate(rows):
        if not isinstance(m, Mapping):
            continue
        name = str(m.get("motif") or f"#{i}").strip()
        ref = f"motif{i}"
        plant, payoff = _text(m.get("plant")), _text(m.get("payoff"))
        if not payoff:
            out.append(_row(MOTIF_NO_PAYOFF, "WARN", None, f"motif [{i}] '{name}' has no payoff: author the payoff"
                            f"{'' if plant else ' and the plant'} (op motif)", ref))
            continue
        if not plant:
            out.append(_row(MOTIF_NO_PLANT, "WARN", None, f"motif [{i}] '{name}' pays off but was never planted: author "
                            "the plant (op motif)", ref))
            continue
        pb, yb = m.get("plant_beat"), m.get("payoff_beat")
        if not (_text(pb) and _text(yb)):
            out.append(_row(MOTIF_UNMAPPED, "WARN", None, f"motif [{i}] '{name}' is not mapped to beats: set plant_beat "
                            "and payoff_beat (op motif)", ref))
        elif pb not in order or yb not in order:
            out.append(_row(MOTIF_ORDER, "WARN", None, f"motif [{i}] '{name}' maps to a beat that is not in beats.json "
                            f"({pb} / {yb}): remap it (op motif)", ref))
        elif order[pb] >= order[yb]:
            out.append(_row(MOTIF_ORDER, "WARN", str(yb), f"motif [{i}] '{name}' pays off ({yb}) before or at its plant "
                            f"({pb}): the plant comes first (op motif)", ref))
    return out


def _op_motif(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any]) -> Optional[str]:
    rows = bible.get("motifs") if isinstance(bible.get("motifs"), list) else []
    idx = op.get("index")
    if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(rows):
        return f"motif index {idx!r} is out of range (0..{len(rows) - 1})"
    keys = ("plant", "payoff", "plant_beat", "payoff_beat")
    if not any(k in op for k in keys):
        return f"motif needs at least one of {keys}"
    ids = _beat_ids(beats)
    row = dict(rows[idx]) if isinstance(rows[idx], Mapping) else {}
    for k in ("plant", "payoff"):
        if k in op:
            if not _text(op[k]):
                return f"motif {k} must be non-empty text"
            row[k] = op[k].strip()
    for k in ("plant_beat", "payoff_beat"):
        if k in op:
            if op[k] not in ids:
                return f"motif {k} {op[k]!r} is not a beat id"
            row[k] = op[k]
    if row.get("plant_beat") in ids and row.get("payoff_beat") in ids and \
            ids.index(row["plant_beat"]) >= ids.index(row["payoff_beat"]):
        return "motif plant_beat must come before payoff_beat in film order"
    rows[idx] = row
    bible["motifs"] = rows
    return None


# ------------------------------------------------------------------------------------------------------ S21 combat
_BLOW_SURE = re.compile(
    r"\b(?:punch(?:es|ed|ing)?|slap(?:s|ped|ping)?|kick(?:s|ed|ing)?|shov(?:e|es|ed|ing)|tackl(?:e|es|ed|ing)|"
    r"stab(?:s|bed|bing)?|head-?butt(?:s|ed|ing)?|backhand(?:s|ed|ing)?|uppercut(?:s|ted)?|jab(?:s|bed|bing)?|"
    r"smack(?:s|ed|ing)?|whack(?:s|ed|ing)?)\b", re.I)
# verbs that also describe objects ("hits the table", "swings the door"): a blow only with a person / body target close by
_BLOW_AMBIG = re.compile(
    r"\b(?:hit(?:s|ting)?|strik(?:e|es|ing)|struck|swing(?:s|ing)?|swung|lung(?:e|es|ed|ing)|slam(?:s|med|ming)?|"
    r"bash(?:es|ed|ing)?)\b", re.I)
_TARGET = re.compile(r"\b(?:him|her|them|me|you|his|their|face|jaw|head|chest|stomach|gut|ribs|body|arm|shoulder|leg|"
                     r"man|woman|opponent|attacker|guard|fist|fists|nose|cheek|temple|throat)\b", re.I)
_OBJECT = re.compile(r"\b(?:table|desk|door|gate|wall|ball|ground|dirt|bag|sack|box|crate|post|fence|bucket|chair|rope|"
                     r"engine|button|pillow|mat|tire|stone|can)\b", re.I)
# the receiver's motion, not an attack: flung back, arms flailing (unless "at" someone), thrown into a thing, balance
_RECOIL = re.compile(r"\W+(?:(?:back(?:ward)?s?|away)\b|(?:(?:both|his|her|their)\W+)+arms\b"
                     r"(?!(?:\W+\w+){0,2}\W+at\b))", re.I)
_COLLIDE = re.compile(r"\W+(?:(?:back(?:ward)?s?|hard)\W+)?(?:(?:into|against|onto)\W+(?:the|a|an)\W+(?:\w+\W+)??"
                      r"(?:table|desk|door|gate|wall|ground|floor|dirt|post|fence|chair|rope|mat|tire|stone|crate)"
                      r"|(?:onto|to)\W+the\W+(?:ground|floor|dirt|mat))\b", re.I)
# the receiver's own body part meeting a thing ("hits his shoulder against the wall"): a collision, not a blow
_SELF_HIT = re.compile(r"\W+(?:his|her|their)\W+(?:\w+\W+)?(?:head|shoulder|back|arm|elbow|knee|hip|face|body|leg|side|"
                       r"skull|ribs|temple)\W+(?:against|into|on|onto)\W+(?:the|a|an)\W+(?:\w+\W+)??"
                       r"(?:table|desk|door|gate|wall|ground|floor|dirt|post|fence|chair|rope|mat|tire|stone|crate|"
                       r"frame|railing|bench)\b", re.I)
_BALANCE = re.compile(r"\bfor balance\b|\b(?:keep|catch|regain|find|recover)(?:s|es|ed|ing)?\s+(?:his|her|their)\s+"
                      r"(?:balance|footing)\b|\bto\s+(?:stay|remain)\s+(?:upright|standing|on\s+(?:his|her|their)\s+feet)"
                      r"\b|\bto\s+(?:steady|catch)\s+(?:himself|herself|themsel(?:f|ves))\b", re.I)
# a swing / lunge followed by its contact ("swings his fist and punches him") is one blow, unless another try or
# another actor comes between them; "swings at him" is an attempt of its own
_WINDUP = re.compile(r"(?:swing|swung)\w*\b(?!\W+at\b)|lung", re.I)
_NEW_TRY = re.compile(r"[.;!?]|\b(?:miss(?:es|ed|ing)?|again|another|second)\b", re.I)
_JOIN = re.compile(r",|\b(?:and|then|as|while|before)\b", re.I)
_NEW_ACTOR = re.compile(r"\b(?:(?i:he|she|they)|[A-Z][\w'’]*|(?i:the|a|an|other)\s+(?:\w+\s+)?"
                        r"(?i:man|woman|boy|girl|guard|farmer|stranger|attacker|opponent|other))\b")


def _same_blow(gap: str) -> bool:
    if _NEW_TRY.search(gap):
        return False
    parts = _JOIN.split(gap)
    return len(parts) == 1 or not _NEW_ACTOR.search(parts[-1])


def blow_count(text: Any) -> int:
    t = _unquoted(text)
    hits: Dict[int, Tuple[int, bool]] = {}   # start of the blow verb -> (its end, it is a wind-up)
    for m in _BLOW_SURE.finditer(t):
        tail = " ".join(re.findall(r"\w+", t[m.end():])[:4])
        if _TARGET.search(tail) or not _OBJECT.search(tail):   # "kicks the door" is no blow at a person
            hits[m.start()] = (m.end(), False)
    for m in _BLOW_AMBIG.finditer(t):
        tail = " ".join(re.findall(r"\w+", t[m.end():])[:4])
        clause = re.split(r"[.;!?]|\b(?:and|then)\b", t[m.end():], maxsplit=1)[0]
        if _TARGET.search(tail) and not (_RECOIL.match(t, m.end()) or _COLLIDE.match(t, m.end())
                                         or _SELF_HIT.match(t, m.end()) or _BALANCE.search(clause)):
            hits[m.start()] = (m.end(), bool(_WINDUP.match(t, m.start())))
    rows = sorted(hits.items())
    merged = sum(1 for (_, (end, windup)), (nxt, _) in zip(rows, rows[1:]) if windup and _same_blow(t[end:nxt]))
    return len(rows) - merged


def combat_findings(beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for b in beats:
        n = blow_count(b.get("action_summary"))
        if n >= 2:
            out.append(_row(MULTI_BLOW, "HARD", b.get("beat_id"),
                            f"the action holds {n} blows in one shot: a shot is one blow + its reaction; `set` this beat "
                            "to the first blow + reaction and `insert_bridge` after it for each further blow",
                            str(b.get("beat_id"))))
    return out


# ------------------------------------------------------------------------------------------------------ S22 entities
_VEHICLES = ("car", "truck", "van", "bus", "taxi", "motorcycle", "motorbike", "scooter", "bicycle", "bike", "tractor",
             "pickup", "jeep", "boat", "canoe", "wagon", "ambulance", "cart", "trailer")
_ANIMALS = ("dog", "puppy", "cat", "kitten", "horse", "cow", "ox", "buffalo", "pig", "goat", "sheep", "chicken",
            "rooster", "monkey", "mule", "donkey")
_KIND_OF = {**{w: "vehicle" for w in _VEHICLES}, **{w: "animal" for w in _ANIMALS}}
# a hyphenated compound ("cat-like"), "hot dog" and a noun phrase such as "dog tags" are no animal / vehicle on screen
_COMPOUND_TAILS = ("tag", "tags", "food", "bowl", "collar", "leash", "whistle", "treat", "treats", "license", "kennel",
                   "house", "toy", "toys")
_ENTITY_RX = re.compile(r"(?<![\w-])(?<!hot )(" + "|".join(sorted(_KIND_OF, key=len, reverse=True))
                        + r")(?:es|s)?(?![\w-])(?!\s+(?:" + "|".join(_COMPOUND_TAILS) + r")(?![\w-]))", re.I)


# the same nouns name food: "eats chicken", "a plate of fried chicken", "pig roast" put no animal on screen
_FOOD_ANIMALS = ("chicken", "pig", "goat", "sheep", "cow", "ox", "buffalo")
_COOKED = r"(?:fried|roast|roasted|grilled|boiled|steamed|smoked|barbecued|cooked|braised|stewed)"
_FOOD_BEFORE = re.compile(
    r"\b(?:" + _COOKED + r"|(?:eat(?:s|ing|en)?|ate|cook(?:s|ing)?|fr(?:y|ies|ying)|roast(?:s|ing)|grill(?:s|ed|ing)?|"
    r"serv(?:es?|ed|ing)|order(?:s|ed|ing)?|chew(?:s|ed|ing)?|(?:plate|bowl|piece|slice|bite|serving|pot)s?\s+of)"
    r"(?:\s+(?:a|an|the|some|more|his|her|their|my|our|cold|hot|warm|of|" + _COOKED + r"))*)\s+$", re.I)
_FOOD_AFTER = re.compile(
    r"\s+(?:soup|stew|rice|wings?|thighs?|drumsticks?|breasts?|meat|curry|sandwich(?:es)?|noodles?|broth|porridge|"
    r"dinner|lunch|salad|roast|(?:(?:is|are|was|were|gets|being)\s+)?(?:eaten|served|cooked)|"
    r"on\s+(?:the|a|his|her|their)\s+plates?)\b", re.I)


def _words(text: Any) -> List[str]:
    t, out = str(text or ""), []
    for m in _ENTITY_RX.finditer(t):
        noun = m.group(1).lower()
        if noun in _FOOD_ANIMALS and (_FOOD_BEFORE.search(t[:m.start()]) or _FOOD_AFTER.match(t, m.end())):
            continue
        out.append(noun)
    return out


def _phrase_tokens(phrase: str) -> set:
    """Tokens of one name / id / keyword; an entity noun that heads a compound ("dog" in "dog tags") is no entity."""
    words = re.findall(r"[a-z0-9]+", phrase.lower())
    return {w for i, w in enumerate(words)
            if not (i + 1 < len(words) and words[i + 1] in _COMPOUND_TAILS and (w in _KIND_OF or w[:-1] in _KIND_OF))}


def _prop_tokens(p: Mapping[str, Any]) -> set:
    toks: set = set()
    for phrase in [str(p.get("name") or ""), str(p.get("id") or "")] + [str(k) for k in p.get("keywords") or []]:
        toks |= _phrase_tokens(phrase)
    return {t[:-2] if t.endswith("es") and t[:-2] in _KIND_OF else t[:-1] if t.endswith("s") and t[:-1] in _KIND_OF
            else t for t in toks}


def prop_updates(op: Mapping[str, Any]) -> Dict[str, str]:
    """The ``kind`` / ``look`` / ``state`` an op carries; ValueError names the bad one."""
    out: Dict[str, str] = {}
    if "kind" in op:
        if op["kind"] not in KINDS:
            raise ValueError(f"prop kind must be one of {KINDS}")
        out["kind"] = op["kind"]
    for k in ("look", "state"):
        if k in op:
            if not _text(op[k]):
                raise ValueError(f"prop {k} must be non-empty text")
            out[k] = op[k].strip()
    return out


def apply_prop_updates(prop: Dict[str, Any], updates: Mapping[str, str]) -> None:
    prop.update(updates)
    if prop.get("kind") in ENTITY_KINDS and _text(prop.get("look")):
        prop["description"] = prop["look"].strip()   # the compiler's "Prop detail" then repeats the look in every shot


def prop_extra(authored: Mapping[str, Any]) -> Dict[str, Any]:
    """``build_story_bible``: the kind / look / state of one bible-answer prop (description = look for vehicle/animal)."""
    out: Dict[str, Any] = {}
    for k in ("kind", "look", "state"):
        if _text(authored.get(k)):
            out[k] = authored[k].strip()
    if out.get("kind") in ENTITY_KINDS and out.get("look"):
        out["description"] = out["look"]
    return out


def bible_issues(ans: Mapping[str, Any]) -> List[str]:
    """Answer-time errors of the props' kind / look / state (the answer is rejected and rewritten)."""
    errors: List[str] = []
    for p in ans.get("props") or []:
        if not isinstance(p, Mapping):
            continue
        pid = p.get("id")
        kind = p.get("kind")
        if kind is not None and kind not in KINDS:
            errors.append(f"bible: {pid} kind must be one of {KINDS}")
        elif kind in ENTITY_KINDS:
            errors.extend(f"bible: {pid} ({kind}) needs {k}" for k in ("look", "state") if not _text(p.get(k)))
        elif kind is None and _words(" ".join([str(p.get("name") or "")] + [str(k) for k in p.get("keywords") or []])):
            errors.append(f"bible: {pid} is a vehicle or an animal: set kind and give it look + state "
                          "(kind \"object\" if it is neither)")
    return errors


def entity_findings(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    ledger = [p for p in bible.get("props_ledger") or [] if isinstance(p, Mapping)]
    for p in ledger:
        pid, kind = str(p.get("id")), p.get("kind")
        if kind in ENTITY_KINDS:
            missing = [k for k in ("look", "state") if not _text(p.get(k))]
            if missing:
                out.append(_row(ENTITY_FIELDS, "HARD", None, f"{pid} is a {kind}: author its {' and '.join(missing)} "
                                "(op prop) so every shot shows the same one", pid))
        elif kind is not None and kind not in KINDS:
            out.append(_row(ENTITY_FIELDS, "HARD", None, f"{pid}: kind {kind!r} must be one of {KINDS} (op prop)", pid))
        elif kind is None and _words(" ".join([str(p.get("name") or "")] + [str(k) for k in p.get("keywords") or []])):
            out.append(_row(ENTITY_FIELDS, "HARD", None, f"{pid} is a vehicle or an animal: set kind, look and state "
                            "(op prop; kind \"object\" if it is neither)", pid))
    elsewhere = _compiler()._prop_elsewhere   # the compiler drops a prop outside its `locations`: it covers nothing there
    default_loc = _default_location(bible)
    seen: set = set()
    for b in beats:
        loc = str(b.get("location") or default_loc)
        covered = {t for p in ledger if not elsewhere(p, loc) for t in _prop_tokens(p)}
        for noun in _words(_unquoted(f"{b.get('action_summary') or ''} {b.get('opening_state') or ''}")):
            if noun in seen or noun in covered:
                continue
            seen.add(noun)
            away = [str(p.get("id")) for p in ledger if noun in _prop_tokens(p)]
            fix = (f"{', '.join(away)} lists other `locations`: add {loc} to them (op prop)" if away
                   else "add it with kind, look, state (op add_prop)")
            out.append(_row(ENTITY_NOT_IN_LEDGER, "HARD", b.get("beat_id"),
                            f"a {noun} ({_KIND_OF[noun]}) appears in the shot but no props_ledger entry covers it "
                            f"in {loc}: {fix} so its look stays the same across scenes", noun))
    return out


def _op_add_prop(bible: Dict[str, Any], op: Mapping[str, Any]) -> Optional[str]:
    pid = op.get("id")
    ledger = bible.get("props_ledger") if isinstance(bible.get("props_ledger"), list) else []
    if not isinstance(pid, str) or not _PROP_ID.match(pid):
        return f"add_prop id {pid!r} must look like PROP_X"
    if any(p.get("id") == pid for p in ledger if isinstance(p, Mapping)):
        return f"add_prop: {pid} already exists (use op prop)"
    if not _text(op.get("name")):
        return "add_prop needs a name"
    if op.get("kind") not in ENTITY_KINDS:
        return f"add_prop kind must be one of {ENTITY_KINDS}"
    if not (_text(op.get("look")) and _text(op.get("state"))):
        return "add_prop needs look and state"
    kws = [k.strip().lower() for k in op.get("keywords") or [] if _text(k)] if isinstance(op.get("keywords"), list) else []
    if not kws:
        return "add_prop needs keywords (the words a beat uses for it)"
    ledger.append({"id": pid, "name": op["name"].strip(), "description": op["look"].strip(), "keywords": kws,
                   "state_tracking": {}, "kind": op["kind"], "look": op["look"].strip(), "state": op["state"].strip()})
    bible["props_ledger"] = ledger
    return None


def seed_entity_states(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]]) -> None:
    """A vehicle / animal with an authored ``state`` gets ``state_tracking[<first beat naming it in its locations>]``
    unless a tracked window already applies at or before that beat, so its first shot shows the state through the
    existing prop-state path (later states are authored as today)."""
    try:
        from . import causal_state as _causal
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import causal_state as _causal
    sc = _compiler()
    match = _causal.window_matcher(bible, sc._match_window_key)
    default_loc = _default_location(bible)
    for p in bible.get("props_ledger") or []:
        if not isinstance(p, dict) or p.get("kind") not in ENTITY_KINDS or not _text(p.get("state")):
            continue
        track = p.get("state_tracking") if isinstance(p.get("state_tracking"), dict) else {}
        kws = [k.lower() for k in (p.get("keywords") or [p.get("name", "")]) if k]
        for i, b in enumerate(beats):
            if sc._prop_elsewhere(p, str(b.get("location") or default_loc)):
                continue
            text = f"{b.get('action_summary') or ''} {b.get('opening_state') or ''}".lower()
            if any(re.search(rf"\b{re.escape(k)}(?:es|s)?\b", text) for k in kws):
                if not any(any(match(str(k), e.get("chapter_id"), e.get("beat_id"))) for k in track for e in beats[:i + 1]):
                    p["state_tracking"] = {str(b.get("beat_id")): p["state"].strip(), **track}
                break


def _compiler() -> Any:
    try:   # lazy: screenplay_compiler imports this module
        from .screenplay_compiler import ScreenplayCompiler
    except ImportError:  # pragma: no cover - legacy flat import path
        from core.screenplay_compiler import ScreenplayCompiler
    return ScreenplayCompiler


def _default_location(bible: Mapping[str, Any]) -> str:
    """The compiler's location of a beat that names none: the first bible location."""
    return next((str(x.get("id")) for x in bible.get("locations") or [] if isinstance(x, Mapping)), "")


# ------------------------------------------------------------------------------------------------------ S05 weather
_OUTDOOR = re.compile(r"\b(?:\w*yard|field|fields|road|roadside|street|farm|garden|porch|forest|river|riverbank|"
                      r"village|outdoor|outdoors|exterior|sky|paddy|mountain|beach|dock|alley|park|lane|path|hill|orchard|"
                      r"pasture|market)\b", re.I)
_INDOOR = re.compile(r"\b(?:barn|room|hall|interior|kitchen|house|office|bedroom|cabin|inside|indoor)\b", re.I)


def _scene_keys(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[str]:
    try:
        from . import blocking as _blocking
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import blocking as _blocking
    return _blocking.scene_keys(list(beats), bible)


def scene_weather_map(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    """{beat_id: authored scene weather} (empty when none is authored)."""
    sw = bible.get("scene_weather") if isinstance(bible.get("scene_weather"), Mapping) else {}
    if not sw:
        return {}
    keys = _scene_keys(beats, bible)
    return {str(b.get("beat_id")): sw[k].strip() for b, k in zip(beats, keys) if _text(sw.get(k))}


def _variant_value(bible: Mapping[str, Any], loc_id: Any, tod: Any) -> Any:
    block = bible.get("location_graph") if isinstance(bible.get("location_graph"), Mapping) else {}
    locs = block.get("locations") if isinstance(block.get("locations"), Mapping) else {}
    raw = locs.get(loc_id) if isinstance(locs.get(loc_id), Mapping) else {}
    tv = raw.get("time_variants")
    if isinstance(tv, Mapping):
        want = _norm(tod)
        for name, value in tv.items():
            if want and _norm(name) == want:
                return value
    return None


def variant_weather(bible: Mapping[str, Any], loc_id: Any, tod: Any) -> Optional[str]:
    v = _variant_value(bible, loc_id, tod)
    return v["weather"].strip() if isinstance(v, Mapping) and _text(v.get("weather")) else None


def authored_weather(bible: Mapping[str, Any], shot: Mapping[str, Any], beat: Mapping[str, Any],
                     scene_map: Mapping[str, str]) -> Optional[str]:
    """Authored weather of one shot: its scene's, else its location variant's; None = the caller's inference."""
    bid = str(shot.get("beat_id") or beat.get("beat_id") or "")
    if scene_map.get(bid):
        return scene_map[bid]
    return variant_weather(bible, shot.get("location") or beat.get("location"),
                           shot.get("time_of_day") or beat.get("time_of_day"))


def stamp_weather(shot: Dict[str, Any], bible: Mapping[str, Any], beat: Mapping[str, Any],
                  scene_map: Mapping[str, str]) -> None:
    """``shot["authored_weather"]``: the authored weather this shot's video uses (``continuity.weather`` > scene >
    variant; "" = none), read by the variant plate prompt."""
    cont = beat.get("continuity") if isinstance(beat.get("continuity"), Mapping) else {}
    value = cont.get("weather")
    if value is None:
        value = authored_weather(bible, shot, beat, scene_map)
    shot["authored_weather"] = value.strip() if isinstance(value, str) else ""


def weather_findings(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    locs = {str(l.get("id")): l for l in bible.get("locations") or [] if isinstance(l, Mapping)}
    keys = _scene_keys(beats, bible)
    sw = bible.get("scene_weather") if isinstance(bible.get("scene_weather"), Mapping) else {}
    scenes: Dict[str, List[Mapping[str, Any]]] = {}
    for b, k in zip(beats, keys):
        scenes.setdefault(k, []).append(b)
    out: List[Dict[str, Any]] = []
    for key, group in scenes.items():
        look = str((locs.get(str(group[0].get("location"))) or {}).get("look_verbatim") or "")
        if not _OUTDOOR.search(look) or _INDOOR.search(look) or _text(sw.get(key)):
            continue
        if any(variant_weather(bible, b.get("location"), b.get("time_of_day")) for b in group):
            continue
        out.append(_row(WEATHER_UNAUTHORED, "WARN", group[0].get("beat_id"),
                        f"outdoor scene {key} has no authored weather: set it (op scene_weather) so the plate and the "
                        "video prompt agree instead of guessing it from the text", key))
    return out


def _op_scene_weather(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any]) -> Optional[str]:
    key = op.get("scene_id")
    if key not in set(_scene_keys(beats, bible)):
        return f"scene_weather scene_id {key!r} is not a scene of beats.json"
    if not _text(op.get("weather")):
        return "scene_weather needs weather text (e.g. light rain, wet ground)"
    sw = dict(bible["scene_weather"]) if isinstance(bible.get("scene_weather"), Mapping) else {}
    sw[key] = op["weather"].strip()
    bible["scene_weather"] = sw
    return None


# ------------------------------------------------------------------------------------------------------ Q12 emotion
def emotion_carry(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]]) -> Dict[Tuple[str, str], str]:
    """{(beat_id, character_id): emotion} the beat is acted in. A beat window's ``emotion_in`` applies to that beat; its
    ``emotion_out`` is carried into every later beat until another window sets one; a chapter window applies at the
    chapter's first beat."""
    out: Dict[Tuple[str, str], str] = {}
    for c in bible.get("characters") or []:
        cs = c.get("character_state") if isinstance(c, Mapping) and isinstance(c.get("character_state"), Mapping) else {}
        if not any(isinstance(w, Mapping) and any(_text(w.get(k)) for k in EMOTION_ATTRS) for w in cs.values()):
            continue
        cid, carried, chapter = str(c.get("id")), "", None
        for b in beats:
            first = b.get("chapter_id") != chapter
            chapter = b.get("chapter_id")
            wins = [w for w in ((cs.get(chapter) if first else None), cs.get(b.get("beat_id"))) if isinstance(w, Mapping)]
            own = ""
            for w in wins:                       # the beat window comes last and overrides the chapter's
                if _text(w.get("emotion_in")):
                    own = w["emotion_in"].strip()
            now = own or carried
            if now:
                out[(str(b.get("beat_id")), cid)] = now
            for w in wins:
                if _text(w.get("emotion_out")):
                    carried = w["emotion_out"].strip()
    return out


def derived_cue(carry: Mapping[Tuple[str, str], str], beat_id: Any, char_id: Any,
                char: Optional[Mapping[str, Any]], tone: str, emotion: Optional[str]) -> Optional[str]:
    """The cue of a beat with no authored behaviour: the beat's own ``emotion`` (``emotion`` is not None: craft_s2_v1),
    else the carried emotion, else a tone-text match. Without a carry this is ``persona.emotion_behaviour``."""
    if emotion is not None:
        return _persona.emotion_behaviour(char, tone, emotion) or carried_cue(carry, beat_id, char_id, char) or None
    return carried_cue(carry, beat_id, char_id, char) or _persona.emotion_behaviour(char, tone)


def carried_cue(carry: Mapping[Tuple[str, str], str], beat_id: Any, char_id: Any,
                char: Optional[Mapping[str, Any]]) -> str:
    """The persona cue of a carried emotion: the character's own ``emotion_line`` behaviour, else 'carrying <emotion>'."""
    emotion = carry.get((str(beat_id), str(char_id)))
    if not emotion:
        return ""
    return _persona.emotion_behaviour(char, "", emotion) or f"carrying {emotion}"


# ------------------------------------------------------------------------------------------------------ hooks
def review_rows(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """All G1 review rows (empty with the flag off): ``{class, severity, beat_id, text, ref}``."""
    if not enabled(bible):
        return []
    return (motif_findings(beats, bible) + combat_findings(beats) + entity_findings(beats, bible)
            + weather_findings(beats, bible))


def apply_op(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any],
             answering: bool) -> Optional[str]:
    """One G1 op. Returns why it cannot be applied, else None. A replayed patch does nothing once the flag is off."""
    if not answering and not enabled(bible):
        return None
    kind = op.get("op")
    if kind == "motif":
        return _op_motif(bible, beats, op)
    if kind == "scene_weather":
        return _op_scene_weather(bible, beats, op)
    if kind == "add_prop":
        return _op_add_prop(bible, op)
    return f"unknown op {kind!r}"


def add_bible_schema(schema: Dict[str, Any]) -> None:
    text = {"type": "string", "minLength": 1}
    props = schema["properties"]["props"]["items"]["properties"]
    props.update({"kind": {"enum": list(KINDS)}, "look": text, "state": text})


def task_lines(bible: Mapping[str, Any]) -> List[str]:
    """The director task's G1 section: the authored G1 data of the bible, then the extra ops."""
    lines = ["## gap_g1_v1", ""]
    motifs = bible.get("motifs") if isinstance(bible.get("motifs"), list) else []
    lines += [f"motifs[{i}]: {json.dumps(m, ensure_ascii=False)}" for i, m in enumerate(motifs)]
    for p in bible.get("props_ledger") or []:
        if isinstance(p, Mapping) and (p.get("kind") or p.get("look") or p.get("state")):
            lines.append(f"{p.get('id')}: kind={p.get('kind')} look={p.get('look')!r} state={p.get('state')!r}")
    if isinstance(bible.get("scene_weather"), Mapping) and bible["scene_weather"]:
        lines.append("scene_weather: " + json.dumps(bible["scene_weather"], ensure_ascii=False))
    return lines + ["", DIRECTOR_RULES.rstrip()]
