"""Model-first pre-production (WP-MF, ``world_rules.model_first_preprod_v1``; default OFF, only JSON ``true``).

Owner 2026-11-27: pre-production ends with ZERO open findings and no hand edits. Code only measures; every finding (code
checks and all three review lenses, every severity) goes back to a model. This module is the whole-film "preprod
director": one task per round that sees beats.json, the story bible, the source segments and ALL open findings, and
answers ONE patch file that fixes them together with cross-chunk continuity (presence in/out, prop custody, time of day,
travel between locations, unplanted elements, duplicate beats, must_show coverage, the addressee of every line).

Answers are the only state. A director patch is an answer file ``preprod/answers/director_patch_rNN.json``; the lens
patches a review applied are harvested into ``preprod/answers/lens_patch_rNN.json``. ``finish`` rebuilds beats from the
chunk answers, so ``finish_hook`` replays every accepted patch (lens r00, director r01, lens r01, director r02, ...)
after the merge and before the coverage check; the replay re-runs the same validation, so a patch that no longer fits
the answers stops ``finish`` (exit 5) instead of being dropped.

Patch ops (beat ids are the ids of beats.json as the task showed them):
- ``set`` {beat_id, fields}: only the whitelisted beat fields (``BEAT_FIELDS``).
- ``merge`` {beat_ids, fields?}: adjacent beats of one chapter with at most one speaker -> one beat ``<first>__mf_merge``;
  segment ids kept (union, order kept), texts joined verbatim.
- ``split`` {beat_id, parts: [{segment_ids, fields?}]}: one beat -> ``<beat>__mf_split<n>``; the parts partition the
  beat's segment ids in source order and each part's text is rebuilt verbatim from its segments.
- ``insert_bridge`` {after, fields}: a silent picture-only beat ``<after>__mf_bridge<n>`` for an entry, exit or travel.
- ``location_graph`` {location_graph}: the bible's location graph (locations, time_variants, edges), validated.
- ``character_state`` {character_id, window, attrs}: one window of ``characters[].character_state``.
- ``must_show`` {index, plant_beat?, payoff_beat?, carrier_shot?}: plant/payoff of one must_show row.
- ``prop`` {prop_id, locations?, holder_tracking?}: the bible locations a props_ledger entry belongs to (the compiler
  keeps its state and description out of shots elsewhere; S1 group 5) and who holds it from which beat / chapter on.
- ``scene_blocking`` {scene_id, present, marks?}: who is in a scene when it opens and where they stand (blocking_v1).
- ``owner_question`` {question, beat_id?}: a fix that would change source words or story meaning is asked, not made.
- ``waive`` {finding, reason}: a finding the director judges a false positive; never an S1, and a waived film reports
  WARN, never PASS.

Invariants (every patch, at answer time and at replay): source text verbatim (dialogue / narration / sound words, the
per-speaker dialogue order and the segment order are unchanged); every segment used (``coverage_check``); a beat field
outside the whitelist never changes; unchanged beats keep their beat and shot ids.

``auto_step`` / ``auto_run`` drive ``preprod auto``: prepare -> chunk waves -> finish -> review -> director rounds
(<= ``MAX_ROUNDS``) -> verdict PASS (0 open) / WARN (only S2/S3 open or waived, after the rounds or no progress) /
BLOCKED (S1 open). Every stop prints one summary line; nothing is silent.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from . import preprod as P
    from . import preprod_review as R
    from . import location_graph as _lgraph
    from . import director_wiring as _dw
    from . import blocking as _blocking
    from . import story_fact_audit as _sfa
    from . import set_facts_guard as _sfguard
    from . import a1_fields as _a1
    from . import gap_g1 as _g1
    from . import muse_io_budget as _mio
    from . import coverage_variety as _cv
except ImportError:  # pragma: no cover - legacy flat import path
    from core import preprod as P
    from core import preprod_review as R
    from core import location_graph as _lgraph
    from core import director_wiring as _dw
    from core import blocking as _blocking
    from core import story_fact_audit as _sfa
    from core import set_facts_guard as _sfguard
    from core import a1_fields as _a1
    from core import gap_g1 as _g1
    from core import muse_io_budget as _mio
    from core import coverage_variety as _cv

from studio_face import readable_insert as _ri

FLAG = "model_first_preprod_v1"
# Directing flags `finish` writes into world_rules when FLAG is on (the set farmer25_s3 ran with, minus the provider
# choice muse_request_10s). Only an absent key is written: an explicit false stays false.
DIRECTING_FLAGS = (
    "director_pass", "take_chaining_v1", "ref_pack_v2", "blocking_v1", "presence_edge_v1", "causal_state_v1",
    "character_state_v1", "treatment_v1", "location_graph_v1", "scene_turn_v1", "chain_fill_v1", "prop_holder_v1",
    "payoff_v1", "scene_axis_v1", "cut_review_v1", "addressee_v1", "persona_v1", "shot_grammar_v1",
    "take_drift_gate_v1", "review_s1_v1")
# WP P: farmer25_s4 ran 3 rounds (52 wall min, 13 S1 still open, new findings each round), so the cap was 1. R5
# (2026-12-01, coordinator decision): two director rounds, each followed by a re-review; the no-progress stop still
# ends a run early. `preprod auto --max-rounds N` sets another cap for a project that needs it.
MAX_ROUNDS = 2
MAX_REJECTS = 3
SCHEMA = "preprod-director/1"

EXIT_PASS, EXIT_WAIT, EXIT_REJECTED, EXIT_ERROR, EXIT_WARN, EXIT_BLOCKED = 0, 2, 3, 5, 7, 8

# beat fields a patch may set (everything else - dialogue, narration, sound_cues, speaker, segment_ids, source_*, ids,
# chapter - is never written by a patch)
BEAT_FIELDS = ("opening_state", "action_summary", "framing", "gaze", "gaze_target", "listener_anchor", "listener_side",
               "addressee", "characters_present", "prop_states", "camera_angle", "subtext", "foreground_element",
               "location", "blocking", "time_of_day", "scene_card_overlay")
CRAFT_FIELDS = ("scene_turn", "performance", "emotion")  # craft_s2_v1 only: the fix for SCENE_TURN_COUNT and friends
CAPTION_MAX = 64  # scene_card_overlay: one line the master burns in for <= 2.6 s; 64 chars read in it at 25 cps
TEXT_FIELDS = ("dialogue", "narration", "sound_cues")
CHAR_ATTRS = ("injury", "wet", "dirty", "wardrobe")
OPS = ("set", "merge", "split", "insert_bridge", "location_graph", "character_state", "must_show", "prop",
       "scene_blocking", "owner_question", "waive")
# derived on the fly / dropped when a beat changes shape; never compared by the whitelist check
_DERIVED = ("contract", "staging", "restage_from", "lead_face_required", "framing_gate", "generability")
_SEVERITY = {"HARD": "S1", "WARN": "S2", "OK": "S3"}
_ID_RE = re.compile(r"^(?P<base>.+?)(?:__mf_(?:merge|split\d+|bridge\d+))*$")


class PatchError(ValueError):
    """A patch op that cannot be applied (answer time: rejected; replay: finish stops)."""


# ------------------------------------------------------------------------------------------------------ flags
def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def write_directing_flags(bible: Dict[str, Any]) -> List[str]:
    """S1 group 4: the gates that read authored data are on for a model-first film. Returns the keys written."""
    rules = bible.setdefault("world_rules", {})
    added = [k for k in DIRECTING_FLAGS if k not in rules]
    for k in added:
        rules[k] = True
    return added


def carry_flag(project_dir: Path, bible: Dict[str, Any]) -> None:
    """A re-finish keeps `model_first_preprod_v1: true` of the written story_bible.json (as beat_merge.carry_flag): the
    film's accepted patches stay applied. A missing key stays missing (flag-off films are untouched)."""
    try:
        old = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(old, dict) and (old.get("world_rules") or {}).get(FLAG) is True:
        bible.setdefault("world_rules", {})[FLAG] = True
    if isinstance(old, dict) and (old.get("world_rules") or {}).get(P.MF2_KEY) is True:  # WP-MF2, same rule
        bible.setdefault("world_rules", {})[P.MF2_KEY] = True


# ------------------------------------------------------------------------------------------------------ paths
def director_dir(project_dir: Path) -> Path:
    return P.preprod_dir(Path(project_dir)) / "director"


def answers_dir(project_dir: Path) -> Path:
    return P.preprod_dir(Path(project_dir)) / "answers"


def director_answer(project_dir: Path, rnd: int) -> Path:
    return answers_dir(project_dir) / f"director_patch_r{rnd:02d}.json"


def lens_patch_path(project_dir: Path, rnd: int) -> Path:
    return answers_dir(project_dir) / f"lens_patch_r{rnd:02d}.json"


def director_task(project_dir: Path, rnd: int) -> Path:
    return director_dir(project_dir) / f"director_task_r{rnd:02d}.md"


_PATCH_RE = re.compile(r"^(director|lens)_patch_r(\d\d)\.json$")


def patch_files(project_dir: Path) -> List[Path]:
    """Accepted patch files in replay order: lens rNN after director rNN, before director rNN+1. A director answer of a
    round `preprod auto` has not accepted yet (auto_state round) is not a patch: it is validated first."""
    adir = answers_dir(project_dir)
    if not adir.is_dir():
        return []
    accepted = None
    sp = director_dir(project_dir) / "auto_state.json"
    if sp.is_file():
        try:
            accepted = int(P._read_json(sp).get("round") or 0)
        except (ValueError, TypeError, AttributeError):
            accepted = 0
    out: List[Tuple[int, Path]] = []
    for p in adir.iterdir():
        m = _PATCH_RE.match(p.name)
        if m:
            n = int(m.group(2))
            if m.group(1) == "director" and accepted is not None and n > accepted:
                continue
            out.append((2 * n + (1 if m.group(1) == "lens" else 0), p))
    return [p for _, p in sorted(out)]


# ------------------------------------------------------------------------------------------------------ helpers
def _segments(project_dir: Path) -> List[Dict[str, Any]]:
    return P._read_json(P.preprod_dir(Path(project_dir)) / "segments.json")


def _fact_source(project_dir: Path) -> List[Dict[str, Any]]:
    """Every source segment, the ones condense dropped too (``segments_full.json``): a caption may restore a fact a
    dropped line states (CONDENSE_DROPPED_FACT); the source guard on dialogue / narration still uses the kept ones."""
    full = P.preprod_dir(Path(project_dir)) / "segments_full.json"
    return P._read_json(full) if full.is_file() else _segments(project_dir)


def _text_tokens(b: Mapping[str, Any]) -> List[str]:
    return P._norm_tokens(" ".join([str(b.get("dialogue") or ""), str(b.get("narration") or ""),
                                    " ".join(str(x) for x in b.get("sound_cues") or [])]))


def _seg_order(beats: Sequence[Mapping[str, Any]]) -> List[str]:
    seen: List[str] = []
    for b in beats:
        for sid in b.get("segment_ids") or []:
            if sid not in seen:
                seen.append(sid)
    return seen


def source_guard(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
                 segments: Sequence[Mapping[str, Any]]) -> List[str]:
    """Source words never change: same word multiset, same per-speaker dialogue sequence, same segment order, coverage
    passes. Returns the problems (empty = the patch kept the source verbatim)."""
    errs: List[str] = []

    def bag(beats: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for b in beats:
            for t in _text_tokens(b):
                out[t] = out.get(t, 0) + 1
        return out

    def spoken(beats: Sequence[Mapping[str, Any]]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for b in beats:
            if b.get("dialogue"):
                out.setdefault(str(b.get("speaker") or ""), []).extend(P._norm_tokens(str(b["dialogue"])))
        return out

    b0, b1 = bag(before), bag(after)
    if b0 != b1:
        added = sorted(k for k in b1 if b1[k] > b0.get(k, 0))[:6]
        lost = sorted(k for k in b0 if b0[k] > b1.get(k, 0))[:6]
        errs.append(f"source text changed (words added {added}, lost {lost})")
    if spoken(before) != spoken(after):
        errs.append("dialogue order or speaker of a line changed")
    if _seg_order(before) != _seg_order(after):
        errs.append("segment order changed")
    # coverage blocks only what the patch introduced: a segment the pre-patch state already failed is not the patch's
    # doing (the bag / dialogue / order checks above still hold every word)
    cov0 = P.coverage_check(list(segments), list(before))
    cov = P.coverage_check(list(segments), list(after))
    new_missing = [i for i in cov["missing_ids"] if i not in cov0["missing_ids"]]
    new_text = [i for i in cov["text_missing_ids"] if i not in cov0["text_missing_ids"]]
    if new_missing or new_text:
        errs.append(f"coverage check failed: missing {new_missing[:5]} text {new_text[:5]}")
    return errs


def _sigs(found: Sequence[Mapping[str, Any]]) -> List[str]:
    return sorted(f"{f.get('key')}" + chr(9) + str(f.get("finding") or "") for f in found)


def _caption_guard(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
                   segments: Sequence[Mapping[str, Any]], inserts_on: bool = False) -> List[str]:
    """A caption (scene_card_overlay) only restates the source: every money / deadline / number / stake / name fact in
    a new or changed caption must be stated by some source segment of the film."""
    old = {b.get("beat_id"): str(b.get("scene_card_overlay") or "") for b in before}
    source = [str(s.get("text") or "") for s in segments]
    # a shot's narration joins its text segments around sound tags ("$24 [sighs] thousand"): accept a fact the
    # joined text states, per chapter in source order
    by_ch: Dict[str, List[str]] = {}
    for sg in segments:
        if str(sg.get("kind") or "text") == "text" and sg.get("text"):
            by_ch.setdefault(str(sg.get("chapter_id") or ""), []).append(str(sg["text"]))
    source += [" ".join(v) for v in by_ch.values()]
    errs: List[str] = []
    old_ins = {b.get("beat_id"): (b.get(_ri.FIELD) or {}).get("text") if isinstance(b.get(_ri.FIELD), Mapping) else None
               for b in before}
    for b in after:
        cap = str(b.get("scene_card_overlay") or "")
        if cap and old.get(b.get("beat_id")) != cap:
            for f in _sfa.extract_facts(cap):
                if not any(_sfa._carries(f, t) for t in source):
                    errs.append(f"{b.get('beat_id')}: caption fact {f['kind']} '{f['text']}' is not in the source text")
        # readable_insert_v1: the text of a planned insert restates the source too (same rule as a caption)
        ins = b.get(_ri.FIELD) if inserts_on else None
        ins_txt = str(ins.get("text") or "") if isinstance(ins, Mapping) else ""
        if ins_txt and old_ins.get(b.get("beat_id")) != ins_txt:
            for f in _sfa.extract_facts(ins_txt):
                if not any(_sfa._carries(f, t) for t in source):
                    errs.append(f"{b.get('beat_id')}: insert fact {f['kind']} '{f['text']}' is not in the source text")
    return errs


def _craft_on(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get("craft_s2_v1") is True


def patch_fields(bible: Optional[Mapping[str, Any]]) -> Tuple[str, ...]:
    """The beat fields a patch may set for this film (``CRAFT_FIELDS`` join only with craft_s2_v1 on)."""
    fields = BEAT_FIELDS + CRAFT_FIELDS if _craft_on(bible) else BEAT_FIELDS
    return fields + (_ri.FIELD,) if _ri.enabled(bible) else fields   # readable_insert_v1: one more settable field


def _whitelist_guard(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
                     bible: Optional[Mapping[str, Any]] = None, extra: Sequence[str] = ()) -> List[str]:
    """A beat id present before and after keeps every field outside the whitelist (``extra``: fields another op owns)."""
    old = {b["beat_id"]: b for b in before}
    errs: List[str] = []
    for b in after:
        o = old.get(b["beat_id"])
        if o is None:
            continue
        keys = (set(o) | set(b)) - set(patch_fields(bible)) - set(_DERIVED) - set(extra)
        bad = sorted(k for k in keys if o.get(k) != b.get(k))
        if bad:
            errs.append(f"{b['beat_id']}: fields outside the whitelist changed: {bad}")
    return errs


# ------------------------------------------------------------------------------- answer-time gates (WP P round 2)
# A director answer is judged on the beats it leaves, inside the reject loop of the same round: a beat it leaves RED,
# a HARD finding it adds, or a story fact it leaves (or makes) uncarried come back as reject lines, so the model fixes
# them in ~2 min instead of a full round (or never, with --max-rounds 1).
_RED_HINT = ("rewrite that field without it - the hands and the prop out of view, no readable text, no pouring, no "
             "released or moving small object")


def _restage_changed(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]) -> set:
    """Beat ids of `after` that are new or whose restage fields (``P.RESTAGE_FIELDS``) differ from `before`."""
    old = {b.get("beat_id"): b for b in before}
    return {b.get("beat_id") for b in after
            if b.get("beat_id") not in old or any(old[b.get("beat_id")].get(k) != b.get(k) for k in P.RESTAGE_FIELDS)}


def red_reasons(b: Mapping[str, Any], bible: Mapping[str, Any]) -> List[str]:
    """The RED families of a beat rated as its own shot (``P.rate_shot``; a beat and its own shot rate the same),
    as "family (phase: "evidence")" lines; empty = not RED."""
    r = P.rate_shot(dict(b), dict(bible))
    if r.get("level") != "RED":
        return []
    return [f"{x['family']} ({x['phase']}: \"{x['evidence']}\")" for x in r["reasons"] if x["level"] == "RED"]


def red_gate(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]], bible: Mapping[str, Any],
             red_open: Sequence[str] = ()) -> List[str]:
    """A beat the patch wrote (restage fields) or created, or a beat with an open RED_SHOT_OPEN, that the patch leaves
    RED. Code never restages a model-written beat (WP P), so a RED the patch leaves stays RED: reject it now."""
    check = _restage_changed(before, after) | set(red_open)
    hints = _must_show_hints(before, bible) if P.patch_per_beat_enabled(bible) else {}
    old_ids = {str(b.get("beat_id")) for b in before}
    errs: List[str] = []
    for b in after:
        if b.get("beat_id") not in check:
            continue
        why = red_reasons(b, bible)
        if why:
            # WP R5: a beat that carries a must_show item keeps the item in view (b5: "out of view" lost the notice)
            hint = next((hints[o] for o in sorted(_origins(b, old_ids)) if o in hints), _RED_HINT)
            errs.append(f"{b.get('beat_id')}: still RED after this patch: {'; '.join(why)}; {hint} (set op)")
    return errs


def _ms_hint(plain: str) -> str:
    return (f"keep {plain} in view, at rest, untouched; take the hands off it (out of frame or at the side); any print "
            "on it too small to read")


def _must_show_hints(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> Dict[str, str]:
    """WP R5: {beat id: RED hint} for the beats that carry a must_show item (>= 50 % of its words, `_must_show_cover`):
    the item stays in view, the hands come off it. The best-covered item wins when a beat carries two."""
    try:
        cover = R._must_show_cover(copy.deepcopy(list(beats)), copy.deepcopy(dict(bible)))
    except Exception:  # pragma: no cover - a malformed must_show list is the bible check's finding, not this gate's
        return {}
    best: Dict[str, Tuple[float, str]] = {}
    for item in cover:
        plain = P.must_show_plain(item.get("what") or "")
        if not plain:
            continue
        for c in item.get("covers") or []:
            bid, share = str(c[0]), float(c[3])
            if bid not in best or share > best[bid][0]:
                best[bid] = (share, _ms_hint(plain))
    return {k: v[1] for k, v in best.items()}


def must_show_red_lines(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any],
                        findings: Sequence[Mapping[str, Any]]) -> List[str]:
    """WP R5 (flag on): task lines for the S1 RED_SHOT_OPEN beats that carry a must_show item. Empty with the flag off."""
    if not P.patch_per_beat_enabled(bible):
        return []
    hints = _must_show_hints(beats, bible)
    out: List[str] = []
    for f in findings:
        bid = str(f.get("beat_id"))
        if f.get("class") == "RED_SHOT_OPEN" and f.get("s") == "S1" and bid in hints:
            out.append(f"- {bid} (`{f.get('key')}`): {hints[bid]}")
    return out


def _origins(b: Mapping[str, Any], old_ids: set) -> set:
    """Beat ids of `before` a beat of `after` came from: itself when it already existed, the merged / split beats for
    a ``__mf_`` beat (a chained op resolves through the id prefix), none for a bridge."""
    bid = str(b.get("beat_id"))
    if bid in old_ids:
        return {bid}
    src = b.get("mf_merged_from") or ([b["mf_split_from"]] if b.get("mf_split_from") else [])
    out = {str(x) if str(x) in old_ids else str(x).split("__mf_")[0] for x in src}
    return {x for x in out if x in old_ids}


def _children(after: Sequence[Mapping[str, Any]], bid: str, old_ids: set) -> List[Mapping[str, Any]]:
    """The beats of `after` holding beat `bid` of `before`: the beat itself, or what a merge / split made of it."""
    return [b for b in after if bid in _origins(b, old_ids)]


def _film_key(f: Mapping[str, Any]) -> Tuple[str, str]:
    """A film-level finding (no beat) is compared by class and text with its numbers (overlap %, counts) blanked."""
    return str(f["class"]), re.sub(r"\d+(?:\.\d+)?%?", "#", str(f.get("finding") or ""))


def hard_gate(bible0: Mapping[str, Any], before: Sequence[Mapping[str, Any]], bible1: Mapping[str, Any],
              after: Sequence[Mapping[str, Any]], audio_mode: str = "native_drama",
              cinematic_cutaways: bool = False) -> List[str]:
    """The lens-patch rule (D31) for director patches: the answer adds no HARD code finding of a class the beat did not
    have - on a beat it changed, on a neighbour (LOCATION_JUMP lands on the next beat) or film-wide (MUST_SHOW_UNSHOWN
    has no beat). A merged / split beat is judged against the beats it came from only, a bridge against none.
    WP P round 4: the shot-level findings (PRESENCE_CUT_HIDDEN on the compiled shots) count too, on any beat."""
    old_ids = {str(b.get("beat_id")) for b in before}
    h0: Dict[str, set] = {}
    film0: set = set()
    shots0, err0 = R.shot_code_findings(bible0, before, audio_mode, cinematic_cutaways)
    shots1, err1 = R.shot_code_findings(bible1, after, audio_mode, cinematic_cutaways)
    known_shots = R.shot_keys(shots0)
    for f in R.code_checks(copy.deepcopy(list(before)), copy.deepcopy(dict(bible0)), None):
        if f["severity"] == "HARD":
            if f.get("beat_id") is None:
                film0.add(_film_key(f))
            else:
                h0.setdefault(str(f["beat_id"]), set()).add(f["class"])
    by_id = {str(b.get("beat_id")): b for b in after}
    errs: List[str] = []
    seen: set = set()
    if err1 and not err0:
        errs.append(f"the beats of this patch no longer compile ({err1}); fix the op that broke them")
    for f in shots1:   # by beat, class and person: a beat that already hid Bryce must not start hiding Rosa
        if f["severity"] != "HARD" or f.get("beat_id") is None:
            continue
        bid = str(f["beat_id"])
        origins = _origins(by_id.get(bid, {"beat_id": bid}), old_ids)
        if (bid, f["class"]) not in seen and any(
                not any((o, f["class"], w) in known_shots for o in origins) for w in R._whos(f)):
            seen.add((bid, f["class"]))
            errs.append(f"{bid}: this patch adds HARD {f['class']} ({f.get('finding') or ''}); change the op so the "
                        "beat keeps the bible (characters_present, axis_gaze, location) and the partner in frame")
    for f in R.code_checks(copy.deepcopy(list(after)), copy.deepcopy(dict(bible1)), None):
        if f["severity"] != "HARD":
            continue
        if f.get("beat_id") is None:
            if _film_key(f) not in film0 and _film_key(f) not in seen:
                seen.add(_film_key(f))
                errs.append(f"this patch adds film-wide HARD {f['class']} ({str(f.get('finding') or '')[:160]}); "
                            "keep a picture field that shows it")
            continue
        bid = str(f["beat_id"])
        if (bid, f["class"]) in seen:
            continue
        known = set().union(set(), *(h0.get(i, set()) for i in _origins(by_id.get(bid, {"beat_id": bid}), old_ids)))
        if f["class"] not in known:
            seen.add((bid, f["class"]))
            errs.append(f"{bid}: this patch adds HARD {f['class']} ({f.get('finding') or ''}); change the "
                        "op so the beat keeps the bible (characters_present, axis_gaze, location)")
    return errs


def _carried(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> Tuple[Dict[Any, List[Dict[str, Any]]],
                                                                                    List[str]]:
    """({beat_id: story facts of its narration, waived ones left out}, carrier texts: every caption and line)."""
    chars = list(bible.get("characters") or [])
    facts: Dict[Any, List[Dict[str, Any]]] = {}
    for b in beats:
        if not b.get("narration"):
            continue
        waivers = b.get("story_fact_waivers") if isinstance(b.get("story_fact_waivers"), dict) else {}
        on = _sfa._char_words(chars, b.get("characters_present") or [])
        facts[b.get("beat_id")] = [f for f in _sfa.extract_facts(str(b["narration"]), on_screen_words=on)
                                   if not any(_sfa._waiver_matches(f, k) for k in waivers)]
    texts = [str(b.get(k)) for b in beats for k in ("scene_card_overlay", "dialogue") if b.get(k)]
    if _ri.enabled(bible):      # readable_insert_v1: a planned page carries its facts like a caption
        texts += [t for t in (_page_text(b) for b in beats) if t]
    return facts, texts


def _page_text(b: Mapping[str, Any]) -> Optional[str]:
    """The beat's planned page when it can be read inside its host: the beat's own trim / duration when it sets one,
    else the longest take. The compiled plan is judged again on the real duration by the ``plan_only`` audit."""
    for key in ("target_trim_duration_s", "duration_s"):
        v = b.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return _ri.planned_text(b, v)
    return _ri.planned_text(b, _ri.HOST_MAX_S)


def carrier_gate(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]], bible: Mapping[str, Any],
                 missing_beats: Sequence[str] = ()) -> List[str]:
    """Story facts on screen (MISSING_CARRIER): a fact some caption or line carried before the patch stays carried
    (a caption is never dropped or cut to pass another check), and every HIGH fact (money, deadline, stake) of a beat
    with an open MISSING_CARRIER is carried after it - by a caption on this beat or a neighbouring / inserted one, or a
    spoken line: each fact counts wherever it is carried, so a list too long for one caption is split across two."""
    f0, t0 = _carried(before, bible)
    f1, t1 = _carried(after, bible)
    errs: List[str] = []
    for bid, facts in f1.items():
        lost = [f for f in facts if any(_sfa._carries(f, t) for t in t0) and not any(_sfa._carries(f, t) for t in t1)]
        if lost:
            errs.append(f"{bid}: this patch drops a story fact a caption or line carried before: "
                        + ", ".join(f"{f['kind']} '{f['text']}'" for f in lost)
                        + "; keep it readable on screen (scene_card_overlay)")
    # a caption may carry a HIGH fact no narration holds (a condensed source line put back on screen): it stays too
    told = {e.split(":")[0] for e in errs}
    for b in before:
        cap = str(b.get("scene_card_overlay") or "")
        page = (_page_text(b) or "") if _ri.enabled(bible) else ""   # a page holds its facts like a caption does
        if not (cap or page) or str(b.get("beat_id")) in told:
            continue
        lost = [f for held in (cap, page) if held for f in _sfa.extract_facts(held) if f["kind"] in _sfa.HIGH_KINDS
                and not any(_sfa._carries(f, t) for t in t1)]
        if lost:
            errs.append(f"{b.get('beat_id')}: this patch drops a story fact its caption carried before: "
                        + ", ".join(f"{f['kind']} '{f['text']}'" for f in lost)
                        + "; keep it readable on screen (scene_card_overlay)")
    for bid in missing_beats:
        # a beat merged or split away keeps its facts: judge the narration it had before the patch
        facts = f1[bid] if bid in f1 else f0.get(bid, [])
        left = [f for f in facts if f["kind"] in _sfa.HIGH_KINDS and not any(_sfa._carries(f, t) for t in t1)]
        if left:
            errs.append(f"{bid}: MISSING_CARRIER stays open: " + ", ".join(f"{f['kind']} '{f['text']}'" for f in left)
                        + f" carried by no caption or line; put each in scene_card_overlay in the source's words (at "
                        f"most {CAPTION_MAX} characters a caption: split the facts across this beat's caption and a "
                        "neighbouring beat's or an insert_bridge's caption when one line is too short)")
    return errs


def answer_gates(bible0: Mapping[str, Any], before: Sequence[Mapping[str, Any]], bible1: Mapping[str, Any],
                 after: Sequence[Mapping[str, Any]], findings: Sequence[Mapping[str, Any]],
                 audio_mode: str = "native_drama", cinematic_cutaways: bool = False) -> List[str]:
    """RED, new-HARD and story-fact gates of an answer, from the round's open findings."""
    red_open = [str(f.get("beat_id")) for f in findings if f.get("class") == "RED_SHOT_OPEN" and f.get("beat_id")]
    missing = [str(f.get("beat_id")) for f in findings
               if f.get("class") == "MISSING_CARRIER" and f.get("s") == "S1" and f.get("beat_id")]
    return (red_gate(before, after, bible1, red_open) + hard_gate(bible0, before, bible1, after, audio_mode, cinematic_cutaways)
            + carrier_gate(before, after, bible1, missing) + presence_gate(after, findings, before)
            + must_show_gate(before, after, bible0, findings))


_PARTNER = re.compile(r"^\s*([A-Z0-9_]+(?:\s*,\s*[A-Z0-9_]+)*) is off-frame here")


def presence_gate(after: Sequence[Mapping[str, Any]], findings: Sequence[Mapping[str, Any]],
                  before: Optional[Sequence[Mapping[str, Any]]] = None) -> List[str]:
    """WP P round 3 (B032): an open PRESENCE_CUT_HIDDEN beat the answer leaves a medium / tight single without the
    partner the finding names. Code checks presence on the compiled shots only (finish), so a framing-only answer
    ("Medium Shot") passed every gate and the finding came back in the next review: judge it on the beat now."""
    old_ids = {str(b.get("beat_id")) for b in (after if before is None else before)}
    errs: List[str] = []
    for f in findings:
        m = _PARTNER.match(str(f.get("finding") or ""))
        if f.get("class") != "PRESENCE_CUT_HIDDEN" or f.get("s") != "S1" or not m:
            continue
        for b in _children(after, str(f.get("beat_id")), old_ids):   # a merge / split keeps the single: judge each
            missing = [c.strip() for c in m.group(1).split(",")
                       if c.strip() not in (b.get("characters_present") or [])]
            if not missing or _blocking.tier(b.get("framing")) not in ("medium", "tight"):
                continue
            errs.append(f"{b.get('beat_id')}: PRESENCE_CUT_HIDDEN stays open: {', '.join(missing)} stands in frame with "
                        f"this subject within 2 cuts but is not in characters_present, and framing "
                        f"'{b.get('framing')}' is still a single. Restage it as a two-shot (add {missing[0]} to "
                        "characters_present, framing Medium Two-Shot or over-the-shoulder) or a Wide Shot (set op)")
    return errs


def _lens_owned(findings: Sequence[Mapping[str, Any]], before: Sequence[Mapping[str, Any]],
                bible: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """S1 lens findings the lens left to the director: no lens patch, on a beat that carries a must_show item (the
    lens may not restage the item away, and its RED rule forbids the hand on the prop the item needs)."""
    try:
        cover = R._must_show_cover(copy.deepcopy(list(before)), copy.deepcopy(dict(bible)))
    except Exception:  # pragma: no cover - a malformed must_show list is the bible check's finding, not this gate's
        return []
    ms = {c[0] for item in cover for c in item.get("covers") or []}
    return [f for f in findings if f.get("source") in R.LENSES and f.get("s") == "S1" and not f.get("patch")
            and str(f.get("beat_id")) in ms]


def must_show_gate(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]], bible: Mapping[str, Any],
                   findings: Sequence[Mapping[str, Any]]) -> List[str]:
    """WP P round 3 (B010 / B046): a lens S1 on a must_show beat with no lens patch is the director's to fix in this
    round. An answer that leaves the beat's action_summary as it was is rejected (b2 changed only the camera of B010
    and the lens raised the same hand motion again)."""
    old = {str(b.get("beat_id")): b for b in before}
    errs: List[str] = []
    for f in _lens_owned(findings, before, bible):
        bid = str(f.get("beat_id"))
        if bid not in old:
            continue
        # a merge / split carries the old action under a new id: every beat holding it must have it rewritten
        for b in _children(after, bid, set(old)):
            if b.get("action_summary") != old[bid].get("action_summary"):
                continue
            errs.append(f"{b.get('beat_id')}: the lens left `{f['key']}` to you (must_show beat, no lens patch) and its "
                        "action_summary is unchanged: rewrite it so the must_show item still reads but the model can "
                        "render it - the end state held still in opening_state, one slow large motion, the hands "
                        "not the subject (set op)")
    return errs


def _char_map(bible: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {str(c["id"]): c for c in bible.get("characters") or [] if isinstance(c, Mapping) and c.get("id")}


def _loc_ids(bible: Mapping[str, Any]) -> set:
    return {str(l["id"]) for l in bible.get("locations") or [] if isinstance(l, Mapping) and l.get("id")}


def _prop_ids(bible: Mapping[str, Any]) -> set:
    return {str(p["id"]) for p in bible.get("props_ledger") or [] if isinstance(p, Mapping) and p.get("id")}


def _nonempty(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _field_value(key: str, value: Any, bible: Mapping[str, Any]) -> Any:
    """Validate and normalise one whitelisted beat field; raises PatchError."""
    chars = _char_map(bible)
    if key == "framing":
        k = str(value).strip().lower()
        if k not in P._FRAMING_BY_KEY:
            raise PatchError(f"framing {value!r} is not one of the listed framings")
        return P._FRAMING_BY_KEY[k]
    if key == "characters_present":
        if not isinstance(value, list) or not all(isinstance(x, str) and x in chars for x in value):
            raise PatchError("characters_present must be a list of bible character ids")
        return list(dict.fromkeys(value))
    if key == "addressee":
        if value is None:
            return None
        if not (isinstance(value, str) and value in chars):
            raise PatchError("addressee must be a bible character id or null")
        return value
    if key == "listener_anchor":
        if value not in P.LISTENER_ANCHORS:
            raise PatchError(f"listener_anchor must be one of {P.LISTENER_ANCHORS}")
        return value
    if key == "listener_side":
        if value not in P.SIDES:
            raise PatchError(f"listener_side must be one of {P.SIDES}")
        return value
    if key == "location":
        if value not in _loc_ids(bible):
            raise PatchError(f"location {value!r} is not a bible location id")
        return value
    if key == "prop_states":
        props = _prop_ids(bible)
        if not isinstance(value, dict) or not all(k in props and _nonempty(v) for k, v in value.items()):
            raise PatchError("prop_states must map props_ledger ids to non-empty state text")
        return {k: v.strip() for k, v in value.items()}
    if key == "blocking":
        if not isinstance(value, dict) or set(value) - {"enters", "exits", "moves"}:
            raise PatchError("blocking must be an object with only enters / exits / moves")
        out: Dict[str, Any] = {}
        for k in ("enters", "exits"):
            if k in value:
                ids = value[k]
                if not isinstance(ids, list) or not all(isinstance(x, str) and x in chars for x in ids):
                    raise PatchError(f"blocking.{k} must be a list of bible character ids")
                out[k] = list(dict.fromkeys(ids))
        if "moves" in value:
            mv = value["moves"]
            if not isinstance(mv, dict) or not all(c in chars and isinstance(m, (dict, str)) for c, m in mv.items()):
                raise PatchError("blocking.moves must map character ids to a mark")
            out["moves"] = copy.deepcopy(mv)
        return out
    if key == "scene_card_overlay":
        text = " ".join(value.split()) if isinstance(value, str) else ""   # whitespace and line breaks -> one line
        if not text or len(text) > CAPTION_MAX:
            raise PatchError(f"scene_card_overlay must be one line of at most {CAPTION_MAX} characters")
        return text
    if key == _ri.FIELD and _ri.enabled(bible):
        try:
            return _ri.normalise(value)
        except ValueError as exc:
            raise PatchError(str(exc))
    if key == "scene_turn" and _craft_on(bible):
        if not isinstance(value, bool):
            raise PatchError("scene_turn must be true or false")
        return value
    if key in BEAT_FIELDS or (key in CRAFT_FIELDS and _craft_on(bible)):
        if not _nonempty(value):
            raise PatchError(f"{key} must be a non-empty string")
        return value.strip()
    raise PatchError(f"field {key} is not allowed in a patch (allowed: {', '.join(patch_fields(bible))})")


def _contract(b: Dict[str, Any], bible: Mapping[str, Any]) -> None:
    """Rebuild the derived interaction contract of a dialogue beat (the format merge_answers writes)."""
    if not b.get("dialogue") or "contract" not in b:
        return
    chars = _char_map(bible)
    addressee = b.get("addressee")
    addr_name = chars[addressee].get("name") if addressee in chars else (addressee or "no one")
    who = str(b.get("speaker") or "")
    if addressee or "addressee" in b:
        who += f" -> {addr_name}"
    side = b.get("listener_side")
    props = "; ".join(f"{k}: {v}" for k, v in (b.get("prop_states") or {}).items())
    b["contract"] = (f"{who}; listener {b.get('listener_anchor', 'NONE')}{' ' + side if side else ''}; "
                     f"gaze {b.get('gaze') or 'axis'}" + (f"; props {props}" if props else ""))


def _set_fields(b: Dict[str, Any], fields: Any, bible: Mapping[str, Any]) -> None:
    if fields is None:
        return
    if not isinstance(fields, dict):
        raise PatchError("fields must be an object")
    for k, v in fields.items():
        nv = _field_value(k, v, bible)
        if k == "addressee" and nv is None:
            b.pop("addressee", None)
        else:
            b[k] = nv
    # a token addressee (CROWD, SELF, PHONE:<who>, ...) is no bible character: the chunk check accepts it with
    # VISIBLE, so the patch replay must too (ship2 S2-D3: B035 CROWD + VISIBLE failed every set op at finish)
    if b.get("addressee") and not P.addr_mod.is_token(b["addressee"]) \
            and b["addressee"] not in (b.get("characters_present") or []) \
            and b.get("listener_anchor") == "VISIBLE":
        raise PatchError(f"{b['beat_id']}: listener_anchor VISIBLE but the addressee is not in characters_present")
    if b.get("dialogue") and b.get("speaker"):
        sid = next((cid for cid, c in _char_map(bible).items() if c.get("name") == b["speaker"]), None)
        if sid and sid not in (b.get("characters_present") or []) and b.get("speaker_on_screen", True):
            # an off-screen speaker must be authored as such by the chunk; a patch never hides a speaker
            if sid in (b.get("_before_present") or []):
                raise PatchError(f"{b['beat_id']}: the speaker cannot be removed from characters_present")
    _contract(b, bible)


def _new_id(base: str, tag: str, taken: set) -> str:
    if tag in ("bridge", "split"):
        n = 1
        while f"{base}__mf_{tag}{n}" in taken:
            n += 1
        return f"{base}__mf_{tag}{n}"
    cand = f"{base}__mf_{tag}"
    n = 2
    while cand in taken:
        cand = f"{base}__mf_{tag}{n}"
        n += 1
    return cand


def _index(beats: List[Dict[str, Any]], beat_id: Any) -> int:
    for i, b in enumerate(beats):
        if b["beat_id"] == beat_id:
            return i
    raise PatchError(f"beat {beat_id} does not exist")


def _role_of(seg: Mapping[str, Any], b: Mapping[str, Any]) -> str:
    toks = " ".join(P._norm_tokens(str(seg["text"]).strip("[]")))
    roles = [r for r, text in (("dialogue", b.get("dialogue")), ("narration", b.get("narration")),
                               ("sound", " ".join(b.get("sound_cues") or [])))
             if text and toks and toks in " ".join(P._norm_tokens(str(text)))]
    if len(roles) != 1:
        raise PatchError(f"{b['beat_id']}: segment {seg['id']} cannot be placed in one text role ({roles or 'none'})")
    return roles[0]


def _strip_shape(b: Dict[str, Any]) -> None:
    for k in ("staging", "restage_from", "lead_face_required", "framing_gate", "director_pass"):
        b.pop(k, None)


def _op_merge(beats: List[Dict[str, Any]], op: Mapping[str, Any], bible: Mapping[str, Any]) -> None:
    ids = op.get("beat_ids")
    if not isinstance(ids, list) or len(ids) < 2:
        raise PatchError("merge needs beat_ids: a list of two or more adjacent beats")
    idx = [_index(beats, i) for i in ids]
    if idx != list(range(idx[0], idx[0] + len(idx))):
        raise PatchError(f"merge beats {ids} are not adjacent in film order")
    group = [beats[i] for i in idx]
    if len({b.get("chapter_id") for b in group}) != 1:
        raise PatchError(f"merge beats {ids} span chapters")
    speakers = {b.get("speaker") for b in group if b.get("dialogue")}
    if len(speakers) > 1:
        raise PatchError(f"merge beats {ids} have more than one speaker")
    if _a1.enabled(bible):
        clash = _a1.merge_conflict(group)
        if clash:
            raise PatchError(f"merge beats {ids} {clash}")
    first = group[0]
    m = copy.deepcopy(next((b for b in group if b.get("dialogue")), first))
    for k in ("beat_id", "shot_id", "chapter_id", "chapter_title", "scene_id", "location", "framing",
              "action_summary", "opening_state"):
        if k in first:
            m[k] = copy.deepcopy(first[k])
    _strip_shape(m)
    if _ri.enabled(bible):      # the page stays on the head; a later member's at_s no longer fits
        m.pop(_ri.FIELD, None)
        if first.get(_ri.FIELD) is not None:
            m[_ri.FIELD] = copy.deepcopy(first[_ri.FIELD])
    segs: List[str] = []
    for b in group:
        segs.extend(s for s in b.get("segment_ids") or [] if s not in segs)
    m["segment_ids"] = segs
    for k, joiner in (("dialogue", " "), ("narration", " ")):
        parts = [str(b[k]) for b in group if b.get(k)]
        if parts:
            m[k] = joiner.join(parts)
        else:
            m.pop(k, None)
    cues = [c for b in group for c in b.get("sound_cues") or []]
    if cues:
        m["sound_cues"] = cues
    else:
        m.pop("sound_cues", None)
    m["characters_present"] = list(dict.fromkeys(c for b in group for c in b.get("characters_present") or []))
    props: Dict[str, Any] = {}
    for b in group:
        props.update(b.get("prop_states") or {})
    if props:
        m["prop_states"] = props
    m["source_start_s"] = min(b.get("source_start_s", 0.0) for b in group)
    m["source_end_s"] = max(b.get("source_end_s", 0.0) for b in group)
    m["mf_merged_from"] = [b["beat_id"] for b in group]
    if _a1.enabled(bible):
        _a1.copy_scene(m, first)
        _a1.union_knowledge(m, group)
    taken = {b["beat_id"] for b in beats}
    m["beat_id"] = _new_id(first["beat_id"], "merge", taken)
    m["shot_id"] = _new_id(str(first.get("shot_id") or first["beat_id"]), "merge", {b.get("shot_id") for b in beats})
    _set_fields(m, op.get("fields"), bible)
    beats[idx[0]:idx[-1] + 1] = [m]


def _op_split(beats: List[Dict[str, Any]], op: Mapping[str, Any], bible: Mapping[str, Any],
              segments: Sequence[Mapping[str, Any]]) -> None:
    i = _index(beats, op.get("beat_id"))
    b = beats[i]
    parts = op.get("parts")
    if not isinstance(parts, list) or len(parts) < 2:
        raise PatchError("split needs parts: two or more {segment_ids, fields}")
    own = list(b.get("segment_ids") or [])
    shared = [x["beat_id"] for x in beats if x is not b and set(x.get("segment_ids") or []) & set(own)]
    if shared:
        raise PatchError(f"{b['beat_id']} shares segments with {shared}: merge them first, then split")
    flat = [s for p in parts if isinstance(p, dict) for s in (p.get("segment_ids") or [])]
    if any(not isinstance(p, dict) or not p.get("segment_ids") for p in parts) or flat != own:
        raise PatchError(f"split parts must partition {b['beat_id']}'s segment ids {own} in order, none empty")
    seg_by_id = {s["id"]: s for s in segments}
    taken = {x["beat_id"] for x in beats}
    taken_shots = {x.get("shot_id") for x in beats}
    out: List[Dict[str, Any]] = []
    for n, p in enumerate(parts, start=1):
        nb = copy.deepcopy(b)
        _strip_shape(nb)
        for k in TEXT_FIELDS:
            nb.pop(k, None)
        if n > 1 and _ri.enabled(bible):
            nb.pop(_ri.FIELD, None)     # one page, one host: the later parts do not repeat it
        dlg: List[str] = []
        nar: List[str] = []
        snd: List[str] = []
        for sid in p["segment_ids"]:
            seg = seg_by_id.get(sid)
            if seg is None:
                raise PatchError(f"segment {sid} is not in segments.json")
            role = _role_of(seg, b)
            (dlg if role == "dialogue" else nar if role == "narration" else snd).append(
                str(seg["text"]).strip("[]") if role == "sound" else str(seg["text"]))
        if dlg:
            nb["dialogue"] = " ".join(dlg)
        else:
            for k in ("speaker", "addressee", "contract", "listener_anchor", "listener_side", "gaze_target",
                      "foreground_element"):
                nb.pop(k, None)
        if nar:
            nb["narration"] = " ".join(nar)
        if snd:
            nb["sound_cues"] = snd
        nb["segment_ids"] = list(p["segment_ids"])
        segs = [seg_by_id[s] for s in p["segment_ids"]]
        nb["source_start_s"] = round(min(s["start_s"] for s in segs), 2)
        nb["source_end_s"] = round(max(s["end_s"] for s in segs), 2)
        nb["mf_split_from"] = b["beat_id"]
        if _a1.enabled(bible) and n > 1:
            _a1.strip_knowledge(nb)
        nb["beat_id"] = _new_id(b["beat_id"], "split", taken)
        nb["shot_id"] = _new_id(str(b.get("shot_id") or b["beat_id"]), "split", taken_shots)
        taken.add(nb["beat_id"])
        taken_shots.add(nb["shot_id"])
        _set_fields(nb, p.get("fields"), bible)
        out.append(nb)
    beats[i:i + 1] = out


def _op_bridge(beats: List[Dict[str, Any]], op: Mapping[str, Any], bible: Mapping[str, Any]) -> None:
    i = _index(beats, op.get("after"))
    a = beats[i]
    fields = op.get("fields")
    if not isinstance(fields, dict) or not all(_nonempty(fields.get(k)) for k in ("action_summary", "opening_state")):
        raise PatchError("insert_bridge needs fields with action_summary and opening_state")
    if "characters_present" not in fields:
        raise PatchError("insert_bridge needs fields.characters_present (who is in the bridge shot)")
    nxt = beats[i + 1] if i + 1 < len(beats) else None
    nb: Dict[str, Any] = {k: copy.deepcopy(a[k]) for k in ("chapter_id", "chapter_title", "location", "scene_id",
                                                           "framing") if k in a}
    nb["characters_present"] = []
    nb["segment_ids"] = []
    end = a.get("source_end_s", 0.0)
    nb["source_start_s"] = end
    nb["source_end_s"] = max(end, (nxt or {}).get("source_start_s", end))
    nb["source_reference"] = "model-first bridge (silent beat, picture only)"
    nb["mf_bridge"] = str(op.get("why") or "entry / exit / travel bridge").strip()
    taken = {b["beat_id"] for b in beats}
    nb["beat_id"] = _new_id(a["beat_id"], "bridge", taken)
    nb["shot_id"] = _new_id(str(a.get("shot_id") or a["beat_id"]), "bridge", {b.get("shot_id") for b in beats})
    scene = fields.get("scene_id")
    rest = {k: v for k, v in fields.items() if k != "scene_id"}
    if scene is not None:
        if scene not in {b.get("scene_id") for b in beats}:
            raise PatchError(f"bridge scene_id {scene!r} is not an existing scene")
        nb["scene_id"] = scene
    if _g1.enabled(bible):   # gap_g1_v1: the bridge is lit as its scene (a split night beat stays night)
        like = a if scene is None else next(b for b in beats if b.get("scene_id") == scene)
        if "time_of_day" in like:
            nb["time_of_day"] = like["time_of_day"]
    if _a1.enabled(bible):
        _a1.copy_scene(nb, next((b for b in beats if nb.get("scene_id") and b.get("scene_id") == nb["scene_id"]), a))
    _set_fields(nb, rest, bible)
    nb = {"beat_id": nb.pop("beat_id"), "shot_id": nb.pop("shot_id"), **nb}
    beats.insert(i + 1, nb)


def _op_location_graph(bible: Dict[str, Any], op: Mapping[str, Any]) -> None:
    block = op.get("location_graph")
    if not isinstance(block, dict):
        raise PatchError("location_graph op needs a location_graph object {locations, edges}")
    probe = {**bible, "location_graph": block}
    g = _lgraph.parse(probe)
    if g.warnings:
        raise PatchError("location_graph invalid: " + "; ".join(g.warnings[:4]))
    bible["location_graph"] = copy.deepcopy(block)


def _op_character_state(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any]) -> None:
    cid, win, attrs = op.get("character_id"), op.get("window"), op.get("attrs")
    char = _char_map(bible).get(str(cid))
    if char is None:
        raise PatchError(f"character_state: {cid!r} is not a bible character id")
    windows = {b["beat_id"] for b in beats} | {b.get("chapter_id") for b in beats}
    if win not in windows:
        raise PatchError(f"character_state window {win!r} is not a beat id or chapter id")
    valid = CHAR_ATTRS + (_g1.EMOTION_ATTRS if _g1.enabled(bible) else ())   # gap_g1_v1: emotion_in / emotion_out
    if not isinstance(attrs, dict) or not attrs or not all(k in valid and _nonempty(v) for k, v in attrs.items()):
        raise PatchError(f"character_state attrs must map {valid} to non-empty text")
    for c in bible["characters"]:
        if c.get("id") == cid:
            cs = c.setdefault("character_state", {})
            cs.setdefault(win, {}).update({k: v.strip() for k, v in attrs.items()})


def _op_must_show(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any]) -> None:
    rows = bible.get("must_show") or []
    idx = op.get("index")
    if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(rows):
        raise PatchError(f"must_show index {idx!r} is out of range (0..{len(rows) - 1})")
    ids = {b["beat_id"] for b in beats}
    row = rows[idx] if isinstance(rows[idx], dict) else {"what": str(rows[idx])}
    for k in ("plant_beat", "payoff_beat"):
        if k in op:
            if op[k] not in ids:
                raise PatchError(f"must_show {k} {op[k]!r} is not a beat id")
            row[k] = op[k]
    if "carrier_shot" in op:
        if op["carrier_shot"] not in {b.get("shot_id") for b in beats}:
            raise PatchError(f"must_show carrier_shot {op['carrier_shot']!r} is not a shot id of beats.json")
        row["carrier_shot"] = op["carrier_shot"]
    rows[idx] = row
    bible["must_show"] = rows


def _op_prop(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any]) -> None:
    """``locations`` (bible location ids) and/or ``holder_tracking`` ({beat or chapter id: character id | "none"})
    of one props_ledger entry; prop_holder_v1 carries the holder into every shot."""
    pid, locs, holders = op.get("prop_id"), op.get("locations"), op.get("holder_tracking")
    craft_s2 = (bible.get("world_rules") or {}).get("craft_s2_v1") is True
    desc = op.get("description") if craft_s2 else None
    if pid not in _prop_ids(bible):
        raise PatchError(f"prop {pid!r} is not a props_ledger id")
    try:
        g1 = _g1.prop_updates(op) if _g1.enabled(bible) else {}   # gap_g1_v1: kind / look / state
    except ValueError as exc:
        raise PatchError(str(exc))
    if locs is None and holders is None and desc is None and not g1:
        raise PatchError("prop needs locations and/or holder_tracking")
    if craft_s2 and "description" in op and (not _nonempty(desc) or not R._SIZE_WORDS.search(desc)):
        raise PatchError("prop description must be non-empty text with physical size (e.g. palm-sized or 20 cm)")
    if locs is not None and (not isinstance(locs, list) or not locs
                             or not all(isinstance(x, str) and x in _loc_ids(bible) for x in locs)):
        raise PatchError("prop locations must be a non-empty list of bible location ids")
    if holders is not None:
        windows = {b["beat_id"] for b in beats} | {b.get("chapter_id") for b in beats}
        chars = _char_map(bible)
        if not isinstance(holders, dict) or not holders or not all(
                w in windows and isinstance(h, str) and (h in chars or h.strip().lower() in ("none", "nobody"))
                for w, h in holders.items()):
            raise PatchError("prop holder_tracking must map beat / chapter ids to a character id or \"none\"")
    for p in bible["props_ledger"]:
        if p.get("id") == pid:
            if desc is not None:
                p["description"] = desc.strip()
            if g1:
                _g1.apply_prop_updates(p, g1)
            if locs is not None:
                p["locations"] = list(dict.fromkeys(locs))
            if holders is not None:
                ht = dict(p["holder_tracking"]) if isinstance(p.get("holder_tracking"), dict) else {}
                ht.update({str(w): ("none" if h.strip().lower() in ("none", "nobody") else h)
                           for w, h in holders.items()})
                p["holder_tracking"] = ht


def _op_scene_blocking(bible: Dict[str, Any], beats: Sequence[Mapping[str, Any]], op: Mapping[str, Any]) -> None:
    key, present, marks = op.get("scene_id"), op.get("present"), op.get("marks") or {}
    keys = set(_blocking.scene_keys(beats, bible))
    if _blocking.gap_g2_enabled(bible):   # gap_g2_v1: a non-main strand of an intercut (SC@strand) has its own state
        keys |= set(_blocking.strand_keys(beats, bible))
    if key not in keys:
        raise PatchError(f"scene_blocking scene_id {key!r} is not a scene of beats.json")
    chars = _char_map(bible)
    if not isinstance(present, list) or not all(isinstance(c, str) and c in chars for c in present):
        raise PatchError("scene_blocking present must be a list of bible character ids")
    if not isinstance(marks, dict) or not all(c in chars and _blocking._norm_mark(m) for c, m in marks.items()):
        raise PatchError("scene_blocking marks must map character ids to {side: left|right, depth?, at?}")
    sb = bible.get("scene_blocking") if isinstance(bible.get("scene_blocking"), dict) else {}
    norm = {c: _blocking._norm_mark(m) for c, m in marks.items()}
    sb[key] = {"present": list(dict.fromkeys(present)), **({"marks": norm} if norm else {})}
    bible["scene_blocking"] = sb


def _op_location_facts(bible: Dict[str, Any], op: Mapping[str, Any], answering: bool) -> None:
    """Replace one location's ``set_facts`` / ``reverse_facts`` (set_facts_guard_v1). The no-character rule is checked
    at answer time; a replayed patch is judged by the review gate."""
    lid, field, facts = op.get("location_id"), op.get("field"), op.get("facts")
    if not isinstance(lid, str) or lid not in _loc_ids(bible):
        raise PatchError(f"location {lid!r} is not a bible location id")
    if field not in _sfguard.FIELDS:
        raise PatchError(f"location_facts field must be one of {_sfguard.FIELDS}")
    if not isinstance(facts, list) or not all(_nonempty(f) for f in facts) or (field == "set_facts" and not facts):
        raise PatchError("location_facts needs facts: a list of non-empty strings (set_facts: at least one)")
    if answering:
        for fact in facts:
            who = _sfguard.named_in(fact, bible)
            if who:
                raise PatchError(f"location_facts still names {', '.join(who)}: {fact!r}")
    for loc in bible["locations"]:
        if loc.get("id") == lid:
            loc[field] = [f.strip() for f in facts]


def _resync_ledger(bible: Dict[str, Any], before: Sequence[Mapping[str, Any]],
                   after: Sequence[Mapping[str, Any]]) -> None:
    """props_ledger.state_tracking beat windows follow the patched beats (chapter windows are left alone)."""
    old_ids = {b["beat_id"] for b in before}
    for p in bible.get("props_ledger") or []:
        st = p.get("state_tracking")
        if not isinstance(st, dict):
            continue
        for k in [k for k in st if k in old_ids]:
            del st[k]
    ledger = {p.get("id"): p for p in bible.get("props_ledger") or [] if isinstance(p, dict)}
    for b in after:
        for pid, state in (b.get("prop_states") or {}).items():
            if pid in ledger:
                ledger[pid].setdefault("state_tracking", {})[b["beat_id"]] = state


def apply_ops(bible: Dict[str, Any], beats: List[Dict[str, Any]], ops: Sequence[Any],
              segments: Sequence[Mapping[str, Any]], open_keys: Optional[Mapping[str, str]] = None,
              fact_source: Optional[Sequence[Mapping[str, Any]]] = None, partial: Optional[Dict[str, Any]] = None
              ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any], List[str]]:
    """Apply one patch's ops to copies. Returns (bible, beats, record, errors); errors empty = accepted.
    `open_keys` ({key: severity}) is given at answer time to check waivers; replay passes None (recorded waivers).
    The source / whitelist / caption guards run on every answer, also when ops failed (on the ops that applied), so one
    rejection lists every problem. `partial` (answer time) receives {"bible", "beats"} as the ops left them."""
    nb, nbeats = copy.deepcopy(bible), copy.deepcopy(beats)
    for b in nbeats:
        b["_before_present"] = list(b.get("characters_present") or [])
    rec: Dict[str, Any] = {"applied": 0, "questions": [], "waived": []}
    errs: List[str] = []
    if not isinstance(ops, list):
        return bible, beats, rec, ["ops must be a list"]
    # location_facts / story_fields: offered with their flag on; a replayed (accepted) patch is never refused here
    allowed = OPS + tuple(m.OP for m in (_sfguard, _a1) if open_keys is None or m.enabled(bible)) + (
        _g1.OPS if open_keys is None or _g1.enabled(bible) else ())
    for n, op in enumerate(ops):
        tag = f"ops[{n}]"
        if not isinstance(op, dict) or op.get("op") not in allowed:
            errs.append(f"{tag}: op must be one of {OPS if open_keys is None else allowed}")
            continue
        kind = op["op"]
        snap = copy.deepcopy((nb, nbeats))   # a failed op leaves nothing behind (a half-applied set hid errors)
        try:
            if kind == "set":
                b = nbeats[_index(nbeats, op.get("beat_id"))]
                if not isinstance(op.get("fields"), dict) or not op["fields"]:
                    raise PatchError("set needs a non-empty fields object")
                if any(k in TEXT_FIELDS for k in op["fields"]):
                    raise PatchError("dialogue / narration / sound text is source text and is never patched; "
                                     "use owner_question")
                _set_fields(b, op["fields"], nb)
            elif kind == "merge":
                _op_merge(nbeats, op, nb)
            elif kind == "split":
                _op_split(nbeats, op, nb, segments)
            elif kind == "insert_bridge":
                _op_bridge(nbeats, op, nb)
            elif kind == "location_graph":
                _op_location_graph(nb, op)
            elif kind == "character_state":
                _op_character_state(nb, nbeats, op)
            elif kind == "must_show":
                _op_must_show(nb, nbeats, op)
            elif kind == "prop":
                _op_prop(nb, nbeats, op)
            elif kind == "scene_blocking":
                _op_scene_blocking(nb, nbeats, op)
            elif kind == _sfguard.OP:
                _op_location_facts(nb, op, open_keys is not None)
            elif kind == _a1.OP:
                problem = _a1.apply_op(nb, nbeats, op, open_keys is not None)
                if problem:
                    raise PatchError(problem)
            elif kind in _g1.OPS:
                problem = _g1.apply_op(nb, nbeats, op, open_keys is not None)
                if problem:
                    raise PatchError(problem)
            elif kind == "owner_question":
                if not _nonempty(op.get("question")):
                    raise PatchError("owner_question needs a question")
                rec["questions"].append({"beat_id": op.get("beat_id"), "question": op["question"].strip()})
                rec["applied"] -= 1
            elif kind == "waive":
                key, why = op.get("finding"), op.get("reason")
                if not _nonempty(key) or not _nonempty(why):
                    raise PatchError("waive needs finding (the key from the task) and reason")
                if open_keys is not None:
                    if key not in open_keys:
                        raise PatchError(f"waive: {key!r} is not an open finding key of this round")
                    if open_keys[key] == "S1":
                        raise PatchError(f"waive: {key} is S1 and must be fixed, not waived")
                rec["waived"].append({"finding": key, "reason": why.strip()})
                rec["applied"] -= 1
            rec["applied"] += 1
        except PatchError as exc:
            nb, nbeats = snap
            errs.append(f"{tag} ({kind}): {exc}")
    for b in nbeats:
        b.pop("_before_present", None)
    op_failed = bool(errs)
    guards = (source_guard(beats, nbeats, segments)
              + _whitelist_guard(beats, nbeats, bible, _a1.BEAT_KEYS if _a1.enabled(nb) else ())
              + _caption_guard(beats, nbeats, fact_source if fact_source is not None else segments, _ri.enabled(nb)))
    errs.extend(f"{g} (judged on the ops that applied)" if op_failed else g for g in guards)
    if partial is not None:
        partial.update({"bible": nb, "beats": nbeats, "op_failed": op_failed})
    if errs:
        return bible, beats, rec, errs
    _resync_ledger(nb, beats, nbeats)
    return nb, nbeats, rec, []


def load_patch(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    data, err = P._load_answer(path)
    if err:
        return None, err
    if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
        return None, "patch must be an object with an ops list"
    return data, None


# ------------------------------------------------------------------------------------------------------ finish hook
def finish_hook(project_dir: Path, bible: Dict[str, Any], beats: List[Dict[str, Any]],
                segments: Sequence[Mapping[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    """Called by `finish` after merge (and beat_merge), before the coverage check, only when FLAG is on: write the
    directing flags, then replay every accepted patch. A patch that no longer applies sets info["error"]."""
    info: Dict[str, Any] = {"flags_written": write_directing_flags(bible), "patches": [], "questions": [],
                            "waived": []}
    patched: set = set()   # WP P: beats a replayed patch wrote; the frame-out restage never rewrites them
    for path in patch_files(project_dir):
        data, err = load_patch(path)
        if err:
            info["error"] = f"{path.name}: {err}"
            return bible, beats, info
        before = beats
        bible, beats, rec, errs = apply_ops(bible, beats, data["ops"], segments,
                                            fact_source=_fact_source(project_dir))
        if errs:
            info["error"] = (f"{path.name} no longer applies to the answers ({errs[0]}); re-run `preprod auto` "
                             "after moving the patch files aside")
            return bible, beats, info
        patched.update(changed_beat_ids(before, beats))
        info["patches"].append({"file": path.name, "ops": rec["applied"]})
        info["questions"].extend(rec["questions"])
        info["waived"].extend(rec["waived"])
    info["patched_beat_ids"] = sorted(patched & {str(b.get("beat_id")) for b in beats})
    if _g1.enabled(bible):   # gap_g1_v1: a vehicle / animal's authored state reaches its first shot
        _g1.seed_entity_states(bible, beats)
    return bible, beats, info


# ------------------------------------------------------------------------------------------------------ findings
def severity_of(f: Mapping[str, Any]) -> str:
    s = str(f.get("s_level") or f.get("s_severity") or "").upper()
    return s if s in ("S1", "S2", "S3") else _SEVERITY.get(str(f.get("severity") or "").upper(), "S2")


def finding_key(f: Mapping[str, Any]) -> str:
    key = "|".join(str(f.get(k) or "-") for k in ("source", "class", "beat_id", "shot_id"))
    return f"{key}|{f['fact_ref']}" if f.get("fact_ref") else key  # several bible facts share the other four


def open_findings(project_dir: Path) -> List[Dict[str, Any]]:
    """Open findings of the last review (status open or noted: every severity counts)."""
    rep = P._read_json(Path(project_dir) / R.REPORT_FILE) if (Path(project_dir) / R.REPORT_FILE).is_file() else {}
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for f in rep.get("findings") or []:
        if f.get("status", "open") in ("open", "noted"):
            g = {**f, "key": finding_key(f), "s": severity_of(f)}
            if g["key"] not in seen:
                seen.add(g["key"])
                out.append(g)
    return out


def recorded_waivers(project_dir: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for path in patch_files(project_dir):
        data, err = load_patch(path)
        for op in (data or {}).get("ops") or []:
            if isinstance(op, dict) and op.get("op") == "waive" and _nonempty(op.get("finding")):
                out[op["finding"]] = str(op.get("reason") or "")
    return out


def recorded_questions(project_dir: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for path in patch_files(project_dir):
        data, _ = load_patch(path)
        out.extend({"file": path.name, "beat_id": op.get("beat_id"), "question": op.get("question")}
                   for op in (data or {}).get("ops") or []
                   if isinstance(op, dict) and op.get("op") == "owner_question")
    return out


def changed_beat_ids(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]) -> set:
    """WP P: ids of the beats present in both lists whose restage fields (`preprod.RESTAGE_FIELDS`: what the rule
    restage would rewrite) differ, i.e. the visual design one patch application really wrote. A scene-wide metadata op
    (blocking, character state, story day) does not protect a beat: the restage never rewrites what it wrote. A brand-new
    beat (a split / bridge output) is not in it: the restage may still reframe it as itself (MF2)."""
    old = {str(b.get("beat_id")): b for b in before if isinstance(b, Mapping)}
    return {str(b.get("beat_id")) for b in after
            if isinstance(b, Mapping) and str(b.get("beat_id")) in old
            and any(b.get(k) != old[str(b.get("beat_id"))].get(k) for k in P.RESTAGE_FIELDS)}


# ------------------------------------------------------------------------------- WP R5: per-beat accept (flag on)
# One failing beat no longer throws away a whole director answer (b5: 102 ops lost three times over B002). The ops are
# grouped by the beats they name; the gates run unchanged; each error drops the group that caused it; what is left is
# judged again until only the status quo of open findings the answer did not touch remains. An error no group can be
# blamed for rejects the whole answer, as today.
_STRUCT_OPS = ("merge", "split", "insert_bridge")
_BEAT_ID = re.compile(r"^B\d")
_RESIDUAL = (": still RED after this patch", ": MISSING_CARRIER stays open", ": PRESENCE_CUT_HIDDEN stays open",
             "action_summary is unchanged")
_APPLIED_TAIL = " (judged on the ops that applied)"
REDUCE_PASSES = 8


def _base(bid: Any) -> str:
    m = _ID_RE.match(str(bid))
    return m.group("base") if m else str(bid)


def _op_raw_ids(op: Any) -> List[str]:
    """The beat ids an op names, as written (a derived id stays derived)."""
    if not isinstance(op, dict):
        return []
    out: List[str] = []
    for k in ("beat_id", "after", "before", "plant_beat", "payoff_beat"):
        if isinstance(op.get(k), str):
            out.append(op[k])
    if isinstance(op.get("beat_ids"), list):
        out += [str(x) for x in op["beat_ids"]]
    if op.get("op") == "character_state" and isinstance(op.get("window"), str) and _BEAT_ID.match(op["window"]):
        out.append(op["window"])
    if isinstance(op.get("holder_tracking"), dict):
        out += [str(k) for k in op["holder_tracking"] if _BEAT_ID.match(str(k))]
    return out


def op_beats(op: Any) -> set:
    """Base beat ids (`_ID_RE`: B010__mf_split1 -> B010) an op names; empty for a bible-only op."""
    return {_base(x) for x in _op_raw_ids(op)}


def _op_keys(op: Any) -> set:
    """What a retried op replaces in the kept list: the exact beat ids it names, else its bible identity."""
    ids = _op_raw_ids(op)
    if ids:
        return {("beat", x) for x in ids}
    if not isinstance(op, dict):
        return set()
    ident = tuple(str(op.get(k)) for k in ("prop_id", "character_id", "window", "scene_id", "location_id", "index",
                                           "field", "finding") if k in op)
    return {("bible", str(op.get("op")), ident)}


def error_target(err: str, ids: Any) -> Tuple[str, Optional[str]]:
    """Who an answer error blames: ("op", "N") an op, ("beat", id) a beat of the film, ("film", class) a film-wide
    MUST_SHOW_UNSHOWN, ("whole", None) the whole answer (source guard, compile failure, other film-wide HARD, an id no
    beat has, a message no rule knows)."""
    e = err[:-len(_APPLIED_TAIL)] if err.endswith(_APPLIED_TAIL) else err
    m = re.match(r"^ops\[(\d+)\]", e)
    if m:
        return "op", m.group(1)
    m = re.match(r"^this patch adds film-wide HARD (\w+)", e)
    if m:
        return ("film", m.group(1)) if m.group(1) == "MUST_SHOW_UNSHOWN" else ("whole", None)
    m = re.match(r"^([^\s:]+): ", e)
    if m and (m.group(1) in ids or _base(m.group(1)) in ids):
        return "beat", m.group(1)
    return "whole", None


def _replay_view(beats: List[Dict[str, Any]], ops: Sequence[Any]) -> Tuple[List[Dict[str, Any]], set]:
    """Codex r1 #1: `finish_hook` replays the patch BEFORE the rule restage, and a beat the patch writes is never
    restaged. So a beat the restage rewrote is judged from its pre-restage fields (`restage_from[0]`), the way the next
    finish will build it. Returns (view, restaged ids)."""
    view = copy.deepcopy(beats)
    restaged: set = set()
    for b in view:
        rf = b.get("restage_from")
        if isinstance(rf, list) and rf and isinstance(rf[0], dict):
            restaged.add(str(b.get("beat_id")))
            for k in P.RESTAGE_FIELDS:
                if rf[0].get(k) is None:
                    b.pop(k, None)
                else:
                    b[k] = copy.deepcopy(rf[0][k])
    return view, restaged


def _judge(bible: Dict[str, Any], beats: List[Dict[str, Any]], ops: List[Any], segments: Sequence[Mapping[str, Any]],
           findings: Sequence[Mapping[str, Any]], fact_source: Any, audio_mode: str, cinematic_cutaways: bool
           ) -> Tuple[List[str], Dict[str, Any], List[Dict[str, Any]]]:
    """The answer's errors as `validate_director_answer` gives them, on the replay view (Codex r1 #1), plus one error
    per must_show item covered before and not after (Codex r1 #2: a film-level key can hide a newly uncovered item).
    Returns (errors, bible after, beats after)."""
    view, restaged = _replay_view(beats, ops)
    part: Dict[str, Any] = {}
    _, _, _, errs = apply_ops(bible, view, ops, segments, open_keys={f["key"]: f["s"] for f in findings},
                              fact_source=fact_source, partial=part)
    nb, after = part["bible"], copy.deepcopy(part["beats"])
    written = changed_beat_ids(view, after)
    fin = {str(b.get("beat_id")): b for b in beats}
    for b in after:   # a restaged beat the patch did not write is restaged again by the next finish
        bid = str(b.get("beat_id"))
        if bid in restaged and bid not in written:
            for k in P.RESTAGE_FIELDS:
                if fin[bid].get(k) is None:
                    b.pop(k, None)
                else:
                    b[k] = copy.deepcopy(fin[bid][k])
    tail = _APPLIED_TAIL if part.get("op_failed") else ""
    errs += [e + tail for e in answer_gates(bible, beats, nb, after, findings, audio_mode, cinematic_cutaways)]
    try:
        c0 = R._must_show_cover(copy.deepcopy(beats), copy.deepcopy(bible))
        c1 = R._must_show_cover(copy.deepcopy(after), copy.deepcopy(nb))
    except Exception:  # pragma: no cover - a malformed must_show list is the bible check's finding
        c0 = c1 = []
    for i, (a, b) in enumerate(zip(c0, c1)):
        if a["covers"] and not b["covers"]:
            errs.append(f"this patch adds film-wide HARD MUST_SHOW_UNSHOWN (must_show [{i}] {a['what'][:120]!r} "
                        f"was covered by {', '.join(c[0] for c in a['covers'])}); keep a picture field that shows it")
    return errs, nb, after


def _carrier_culprits(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
                      bible: Mapping[str, Any], bid: str) -> set:
    """Codex r1 #7: the beats whose caption / line / page carried a fact beat `bid` lost and changed (or went)."""
    def texts(b: Mapping[str, Any]) -> List[str]:
        out = [str(b.get(k)) for k in ("scene_card_overlay", "dialogue") if b.get(k)]
        if _ri.enabled(bible):
            out += [t for t in [_page_text(b)] if t]
        return out
    f0, t0 = _carried(before, bible)
    f1, t1 = _carried(after, bible)
    old = {str(b.get("beat_id")): b for b in before}
    facts = list(f1.get(bid) or f0.get(bid) or [])
    if bid in old and old[bid].get("scene_card_overlay"):
        facts += _sfa.extract_facts(str(old[bid]["scene_card_overlay"]))
    lost = [f for f in facts if any(_sfa._carries(f, t) for t in t0) and not any(_sfa._carries(f, t) for t in t1)]
    new = {str(b.get("beat_id")): b for b in after}
    out: set = set()
    for b in before:
        i = str(b.get("beat_id"))
        if any(_sfa._carries(f, t) for f in lost for t in texts(b)) and (i not in new or texts(new[i]) != texts(b)):
            out.add(i)
    return out


def reduce_answer(bible: Dict[str, Any], beats: List[Dict[str, Any]], ops: Sequence[Any],
                  segments: Sequence[Mapping[str, Any]], findings: Sequence[Mapping[str, Any]],
                  fact_source: Optional[Sequence[Mapping[str, Any]]] = None, audio_mode: str = "native_drama",
                  cinematic_cutaways: bool = False) -> Dict[str, Any]:
    """WP R5: the largest set of op groups (ops joined by a shared base beat id) that passes every gate, judged as the
    next finish will replay it. Returns {"kept": ops in answer order, "dropped": [{"ops": [index], "errors": [...]}],
    "unfixed": beat ids whose open finding the kept ops leave as it was, "residual": those errors, "whole": errors no
    group can be blamed for (non-empty = reject the whole answer, as today)}."""
    ops = list(ops) if isinstance(ops, list) else []
    parent = list(range(len(ops)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    owner: Dict[str, int] = {}
    for i, op in enumerate(ops):
        for bid in op_beats(op):
            if bid in owner:
                parent[find(i)] = find(owner[bid])
            else:
                owner[bid] = i
    comps: Dict[int, List[int]] = {}
    for i in range(len(ops)):
        comps.setdefault(find(i), []).append(i)
    alive = set(range(len(ops)))
    dropped: List[Dict[str, Any]] = []
    old_ids = {str(b.get("beat_id")) for b in beats}
    pos = {str(b.get("beat_id")): n for n, b in enumerate(beats)}
    first: Optional[List[str]] = None   # the full answer's errors: what a whole reject shows, as today
    for _ in range(REDUCE_PASSES):
        idx = sorted(alive)
        cand = [ops[i] for i in idx]
        errs, nb, after = _judge(bible, beats, cand, segments, findings, fact_source, audio_mode, cinematic_cutaways)
        first = list(errs) if first is None else first
        ids = old_ids | {str(b.get("beat_id")) for b in after}
        by_id = {str(b.get("beat_id")): b for b in after}
        live_comps = {find(i) for i in idx}

        def touching(bases: set) -> set:
            return {c for c in live_comps if any(op_beats(ops[i]) & bases for i in comps[c])}
        blame: Dict[int, List[str]] = {}
        residual: List[str] = []
        unfixed: List[str] = []
        whole: List[str] = []
        for e in errs:
            kind, ref = error_target(e, ids)
            hit: set = set()
            if kind == "op":
                n = int(str(ref))
                hit = {find(idx[n])} if n < len(idx) else set()
            elif kind == "beat":
                ref = str(ref)
                bases = {_base(ref)} | _origins(by_id.get(ref, {"beat_id": ref}), old_ids)
                hit = touching(bases)
                if not hit and any(s in e for s in _RESIDUAL):
                    residual.append(e)
                    unfixed.append(ref)
                    continue
                if not hit and ": this patch drops a story fact" in e:
                    hit = touching({_base(x) for x in _carrier_culprits(beats, after, nb, ref)})
                elif not hit and ": this patch adds HARD" in e:
                    # a neighbour effect (LOCATION_JUMP lands on the next beat, PRESENCE within 2 cuts), or a bible op
                    # (no beat of its own - Codex r1 #8). The suspects: the groups within 2 beats, else (PRESENCE's
                    # "within 2 cuts" counts compiled shots - cutaways, fills - not beats: on b5pb a set on B032 hid
                    # Bryce on B038, 6 beats away) the groups of the beat's scene; plus the bible ops. The suspects
                    # whose removal alone clears the error go (the near ones first, then the scene's); if none does
                    # alone, all of them go (fail closed).
                    p = pos.get(_base(ref))
                    scene = (by_id.get(ref) or {}).get("scene_id") or next(
                        (b.get("scene_id") for b in beats if str(b.get("beat_id")) == _base(ref)), None)
                    key = e.split(" (", 1)[0]
                    pool: set = {c for c in live_comps if not any(op_beats(ops[i]) for i in comps[c])}
                    for ring in ({b for b, k in pos.items() if p is not None and abs(k - p) <= 2},
                                 {_base(str(b.get("beat_id"))) for b in list(beats) + list(after)
                                  if scene is not None and b.get("scene_id") == scene}):
                        pool |= touching(ring)
                        hit = {c for c in pool if not any(x.startswith(key) for x in _judge(
                            bible, beats, [ops[i] for i in idx if i not in comps[c]], segments, findings,
                            fact_source, audio_mode, cinematic_cutaways)[0])}
                        if hit:
                            break
                    hit = hit or pool
            elif kind == "film":
                m = re.search(r"was covered by ([^)]+)\)", e)
                hit = touching({_base(x.strip()) for x in m.group(1).split(",")}) if m else set()
                if not m and any("must_show [" in x for x in errs):
                    continue   # the per-item error names the carriers; hard_gate's film-level twin adds nothing
            if not hit:
                whole.append(e)
                continue
            for c in hit:
                blame.setdefault(c, []).append(e)
        if whole:
            return {"kept": [], "dropped": dropped, "unfixed": [], "residual": [], "whole": whole,
                    "all": first + [x for x in whole if x not in first]}
        if not blame:
            return {"kept": cand, "dropped": dropped, "unfixed": sorted(set(unfixed)), "residual": residual,
                    "whole": []}
        for c, why in blame.items():
            alive -= set(comps[c])
            dropped.append({"ops": sorted(comps[c]), "errors": why})
    return {"kept": [], "dropped": dropped, "unfixed": [], "residual": [],
            "whole": [f"the answer did not settle in {REDUCE_PASSES} reduction passes"],
            "all": (first or []) + [f"the answer did not settle in {REDUCE_PASSES} reduction passes"]}


def merge_kept(kept: Sequence[Any], new: Sequence[Any]) -> List[Any]:
    """The ops a retry is judged on: the kept ops of earlier attempts, then the new answer's. A new op replaces a kept
    op on the same exact beat id (or the same bible entry); a kept merge / split / bridge stays, because a new op on
    its output id needs it (Codex r1 #9); a new op equal to a kept one is dropped. A new merge / split / bridge of the
    same kind on the same ids replaces the kept one, and the kept ops on that one's derived ids go with it (Codex r2 #7:
    two bridges after one beat would renumber, and a retry's op on `__mf_bridge1` would land on the old bridge)."""
    def anchor(op: Any) -> Optional[Tuple[str, Tuple[str, ...]]]:
        if isinstance(op, dict) and op.get("op") in _STRUCT_OPS:
            return str(op["op"]), tuple(sorted(_op_raw_ids(op)))
        return None
    new = [op for op in new if op not in kept]
    taken = set().union(set(), *(_op_keys(op) for op in new))
    redone = {a for a in map(anchor, new) if a}
    gone = [op for op in kept if anchor(op) in redone]
    tag = {"merge": "__mf_merge", "split": "__mf_split", "insert_bridge": "__mf_bridge"}
    gone_out = {(_base(x), tag[str(op["op"])]) for op in gone for x in _op_raw_ids(op)}

    def derived_of_gone(op: Any) -> bool:
        return any((_base(x), t) in gone_out for x in _op_raw_ids(op) for t in set(tag.values()) if t in x)
    out = [op for op in kept if op not in gone and not derived_of_gone(op)
           and ((isinstance(op, dict) and op.get("op") in _STRUCT_OPS) or not (_op_keys(op) & taken))]
    return out + new


def kept_path(project_dir: Path, rnd: int) -> Path:
    """The passing ops of the rejected attempts of round `rnd` (not a patch file: `_PATCH_RE` does not match it)."""
    return answers_dir(project_dir) / f"director_patch_r{rnd:02d}.kept.json"


def harvest_lens_patches(project_dir: Path, rnd: int) -> int:
    """Lens patches the review applied (status fixed, a real change) -> lens_patch_rNN.json, so finish replays them."""
    rep = P._read_json(Path(project_dir) / R.REPORT_FILE)
    ops = [{"op": "set", "beat_id": f["beat_id"], "fields": f["patch"],
            "why": f"{f.get('source')} {f.get('class')}"}
           for f in rep.get("findings") or []
           if f.get("source") in R.LENSES and f.get("status") == "fixed" and not f.get("no_change")
           and isinstance(f.get("patch"), dict) and f["patch"]]
    path = lens_patch_path(project_dir, rnd)
    if ops:
        P._write_json(path, {"round": rnd, "source": "lens", "ops": ops})
    elif path.is_file():
        path.unlink()
    return len(ops)


# ------------------------------------------------------------------------------------------------------ director task
_RULES = """\
## What you do
You are the film's pre-production director (use the strongest model available: opus). Fix EVERY open finding above
in one patch, and fix cross-chunk continuity the chunk agents could not see:
- presence: nobody appears or vanishes without an entry/exit - author `blocking.enters` / `blocking.exits`, or add a
  silent `insert_bridge` beat showing the entry, exit or travel;
- prop custody and state: who holds what, in what state (`prop_states`, `action_summary`, `opening_state`), and
  where each prop lives: op `prop` with its `locations` (a prop with locations never leaks into shots elsewhere)
  and who holds it: `holder_tracking` {{beat or chapter id: character id or "none"}} at every hand-over;
- who is in each scene when it opens and where they stand: op `scene_blocking` (scene_id = the beat's `scene_id`,
  else the first beat_id of its run of beats in one chapter and location; present; marks side/depth);
- time of day and location travel: `time_of_day` per beat, a `location_graph` edge for EVERY pair of consecutive
  locations a character moves between (mode, typical_minutes), and `time_variants` for every time of day a location
  is shown in; every entry and exit of a character is `blocking.enters` / `blocking.exits` on the beat it happens in;
- character state: injuries, wet / dirty clothes, wardrobe changes as `character_state` windows;
- unplanted elements (an animal, a vehicle, a prop that appears from nowhere): plant it earlier or frame it out;
- duplicate beats: `merge` them; one beat that carries two actions: `split` it by its segments;
- must_show: every row is shown on screen, with `plant_beat` before `payoff_beat` (op `must_show`);
- the addressee of every line: `addressee`, `listener_anchor`, `listener_side`, `gaze`, `gaze_target`;
- story facts (MISSING_CARRIER: money, deadline, stake, names) said only in the narration of a silent shot must be
  readable on screen: set `scene_card_overlay` on that beat (one line, at most {caption_max} characters, the facts in
  the source's own words, e.g. "$24,800 IN 30 DAYS - OR PUBLIC AUCTION"); add a silent `insert_bridge` close-up of
  the document or object that states it when the beat has no picture of it. Each fact counts wherever it is
  carried: when the facts do not fit one caption, split them across this beat's caption and a neighbouring beat's
  (or the insert's) caption - never drop one. A caption may only restate facts the source states. `scene_card_overlay` is the only on-picture text the master burns in and the audit counts
  (`insert_text`, `super_text`, `title_card`, `on_screen_text` are never rendered; a voice-over exists only in a
  hybrid_narrated film); a card that differs from the previous shot's card also starts a new continuity scene. The
  master shows a card for at most 2.6 s and it must be readable at 25 characters a second (CAPTION_UNREADABLE):
  keep it short and on a shot of 3 s or more. CONDENSE_DROPPED_FACT: condense dropped the only source line that states
  a HIGH fact; restore it with `scene_card_overlay` on the named beat (or a nearby one) in that line's own words.
  A waiver cannot clear it: dropping a story fact changes the story.

## Hard rules
- Never change source words: dialogue, narration and sound text, the speaker and the segment ids are not patch fields.
  A fix that needs different words or a different story meaning is an `owner_question` op, not a rewrite.
- Beat fields you may set: {fields}. framing must be one of: {framings}.
  characters_present / addressee / blocking ids are character ids; location is a location id; prop_states keys are
  props_ledger ids.
- `merge` only adjacent beats of one chapter with at most one speaker; `split` parts must partition the beat's
  segment ids in order. New beats get new ids automatically; unchanged beats keep theirs.
- `waive` only a finding you are sure is a false positive, with the reason; S1 findings cannot be waived. A waived film
  is reported WARN, never PASS.
- Beat ids in your ops are the ids listed above, applied in order (after a merge, use the new id `<first>__mf_merge`).
- Your answer is checked on the beats it leaves and REJECTED when: a beat you write (action_summary, opening_state,
  framing) or create, or a beat with RED_SHOT_OPEN, is still RED (hands on a small object, pouring, readable text, a
  dropped or released object, a hand on a pinned prop); a beat you change or create gets a HARD finding it did not have
  (a merged / bridge beat lists in opening_state only characters in its characters_present); a story fact a caption or
  line carried is no longer carried, or a MISSING_CARRIER fact stays uncarried; an S1 PRESENCE_CUT_HIDDEN beat is still
  a medium / tight single without the partner it names; a lens finding listed under "Lens left these to you" keeps its
  beat's action_summary. Code never rewrites a beat you wrote.

## Answer
Answer from this task alone. Do not run, copy or dry-run the pipeline (finish, review, validate, compile) and do not
open project files: code checks your answer in seconds and sends back every error to fix.
Write ONLY this JSON file: {answer}
{{"round": {rnd}, "ops": [
  {{"op": "set", "beat_id": "B012", "fields": {{"opening_state": "...", "blocking": {{"exits": ["CHAR_A"]}}}},
   "fixes": ["code|PRESENCE_POP_IN|B012|-"]}},
  {{"op": "merge", "beat_ids": ["B020", "B021"], "fields": {{"action_summary": "..."}}}},
  {{"op": "split", "beat_id": "B030", "parts": [{{"segment_ids": ["L0040"], "fields": {{}}}},
                                             {{"segment_ids": ["L0041"], "fields": {{"framing": "Close-up"}}}}]}},
  {{"op": "insert_bridge", "after": "B045", "fields": {{"action_summary": "...", "opening_state": "...",
     "characters_present": ["CHAR_A"], "location": "LOC_X", "framing": "Wide Shot"}}, "why": "CHAR_A walks to LOC_X"}},
  {{"op": "location_graph", "location_graph": {{"locations": {{"LOC_X": {{"adjacent": ["LOC_Y"],
     "time_variants": {{"night": "moonlight, porch bulb"}}}}}}, "edges": [{{"from": "LOC_X", "to": "LOC_Y",
     "mode": "walk", "typical_minutes": 5}}]}}}},
  {{"op": "character_state", "character_id": "CHAR_A", "window": "B033", "attrs": {{"dirty": "mud on both knees"}}}},
  {{"op": "must_show", "index": 0, "plant_beat": "B010", "payoff_beat": "B050"}},
  {{"op": "prop", "prop_id": "PROP_MUG", "locations": ["LOC_KITCHEN"], "holder_tracking": {{"B012": "CHAR_A",
     "B020": "none"}}}},
  {{"op": "scene_blocking", "scene_id": "B010", "present": ["CHAR_A"],
   "marks": {{"CHAR_A": {{"side": "left", "depth": "front"}}}}}},
  {{"op": "owner_question", "beat_id": "B044", "question": "..."}},
  {{"op": "waive", "finding": "lens|TONE|B002|-", "reason": "..."}}]}}
"""


TASK_S2_DETAIL = True    # WP P round 2: False = the task lists S1 findings only (S2 as a per-class count); off by default:
#   S2 holds director continuity work (weather, travel edges, custody, day/night), see WP_P_PREPROD_CONVERGE.md


def _beat_line(b: Mapping[str, Any], shots: Mapping[str, List[str]]) -> str:
    spoken = b.get("dialogue") or b.get("narration") or ""
    who = (f"{b.get('speaker')} -> {b.get('addressee')} (listener {b.get('listener_anchor', '-')} "
           f"{b.get('listener_side', '')})" if b.get("dialogue") else ("VO" if spoken else "silent"))
    extra = [f"{k}={json.dumps(b[k], ensure_ascii=False)}" for k in ("time_of_day", "blocking", "prop_states",
                                                                       "gaze_target", "camera_angle") if b.get(k)]
    return (f"- {b['beat_id']} ({b.get('shot_id')}) [{b.get('chapter_id')} {b.get('scene_id', '')}] {b.get('location')} "
            f"present={b.get('characters_present')} framing={b.get('framing')} gaze={b.get('gaze', '-')} "
            f"segments={b.get('segment_ids')}\n"
            f"    action_summary: {b.get('action_summary')}\n    opening_state: {b.get('opening_state')}\n"
            f"    {who}: {spoken}"
            + (f"\n    sound: {b.get('sound_cues')}" if b.get("sound_cues") else "")
            + (f"\n    {' '.join(extra)}" if extra else "")
            + f"\n    shots: {', '.join(shots.get(b['beat_id'], [])) or '-'}")


def enum_lines(bible: Mapping[str, Any]) -> List[str]:
    """WP P round 4: the value sets the op validators accept, read from their own constants so the task and the check
    never drift. Round 3 lost two of three director attempts to marks with no left/right side and a prop description
    with no size."""
    attrs = CHAR_ATTRS + (_g1.EMOTION_ATTRS if _g1.enabled(bible) else ())
    out = ["## Field values (anything else is rejected)", "",
           f"- framing: one of {', '.join(P.FRAMINGS)}.",
           "- scene_blocking marks: {character id: {\"side\": " + " | ".join(f'"{x}"' for x in ("left", "right"))
           + ", \"depth\": " + " | ".join(f'"{x}"' for x in _blocking.DEPTHS) + " (optional, default \"front\"), "
           "\"at\": short text (optional)}}. There is no centre side: a character in the middle takes the side of "
           "their axis_gaze (eyes screen-left = stands right).",
           "- location_graph edges: \"mode\": " + " | ".join(f'"{x}"' for x in _lgraph.MODES) + "; a vehicle edge names "
           "\"vehicle\" (e.g. \"pickup truck\"); typical_minutes is a number.",
           f"- character_state attrs: keys {', '.join(attrs)}; each value non-empty text.",
           "- prop holder_tracking values: a character id or \"none\" / \"nobody\"; keys are beat or chapter ids.",
           "- ids: characters_present / addressee / blocking / marks use character ids; location uses location ids; "
           "prop_states keys and prop_id use props_ledger ids."]
    if (bible.get("world_rules") or {}).get("craft_s2_v1") is True:
        out.append("- prop description (craft_s2_v1): non-empty text with a physical size word or dimension, e.g. "
                   "palm-sized, paper-sheet, pocket, 20 cm, 3-foot.")
    return out


PATCH_ONLY = ("## Patch only", "",
              "Write ops only for the open findings above and the continuity they need. A `set` op lists only the "
              "fields it changes (every other field is kept as it is); never restate a beat, a prop or a scene you "
              "do not change. No prose outside the JSON. When the file is written, reply with one line.")


# R5 (r5u2, 2026-12-01): PRESENCE_CUT_HIDDEN was in all 5 rejected director attempts (11 of 15 error lines), most on a
# NEIGHBOUR of the beat the answer fixed: widening B037 to a two-shot made the single at B036 fail, an insert restaged
# as a Close-up made the photo a live single. The lens task got its gate rules up front and went from 6/6 to 0/6
# first-attempt rejects. With world_rules.preprod_patch_per_beat_v1 on, the director task states the same rules before
# the story, plus the compiled cuts within 2 of every beat with an open finding (what the presence gate counts). Off:
# the task is byte-identical; the gates themselves are unchanged.
GATE_UP_FRONT_HEAD = "## Gate rules (binding: read before you write any op)"
NEIGHBOUR_HEAD = "## Neighbour cuts"
_BEAT_REF = re.compile(r"\b(B\d+[A-Za-z0-9_]*)")


def gate_up_front_lines(bible: Mapping[str, Any]) -> List[str]:
    """The director's binding gate rules, the lens task's rule text first (one wording for both tasks)."""
    lens = R._PATCH_GATE_RULES.rstrip("\n").split("\n")
    start = next(i for i, x in enumerate(lens) if x.startswith("  - "))
    shared = [x[2:] for x in lens[start:]]
    return [GATE_UP_FRONT_HEAD, "",
            "Code applies your ops, recompiles the shots and REJECTS the answer when a rule below breaks on any beat it "
            "leaves, the beats next to the ones you change included. In earlier runs most rejected answers broke "
            "partner presence on a NEIGHBOUR of the beat they fixed.",
            *shared,
            "- Cascade: a two-shot or over-the-shoulder beat shows the pair in frame together. Every medium or tight "
            "single of either of them within 2 cuts of it in the same scene must then show the partner too, or be a Wide "
            "Shot. Before you widen a beat, read its rows in \"Neighbour cuts\" below and restage, in the same answer, "
            "every single there that would fail; before you narrow a beat to a single, check that no cut within 2 shows "
            "that subject with a partner.",
            "- The fix for a single that drops a partner: add the partner to characters_present and set framing Medium "
            "Two-Shot or an over-the-shoulder framing, or set a Wide Shot. A framing change that keeps one person in "
            "frame does not fix it.",
            "- An object insert (a phone screen, a photo, a document, a prop at rest) keeps framing `Insert`: an insert "
            "has no single to check. Any other framing stages the people in characters_present live in the frame (a "
            "Close-up of a photo of Andre becomes a tight single of Andre). A person seen only in that photo or on that "
            "screen stays in characters_present when opening_state names them.",
            f"- listener_anchor is one of {', '.join(P.LISTENER_ANCHORS)}; listener_side is one of "
            f"{', '.join(P.SIDES)} (no other value, no null).",
            "", R.axis_block(dict(bible)).rstrip("\n")]


def neighbour_cut_lines(manifest: Mapping[str, Any], beats: Sequence[Mapping[str, Any]], focus: set,
                        width: int = 2) -> List[str]:
    """The compiled cuts within `width` of every shot of a focus beat, in the same blocking scene: the window
    `R._presence_hidden_findings` counts (fills `__dp_` / `__st_` included). One table per run of cuts."""
    shots = [s for s in manifest.get("shots") or [] if isinstance(s.get("blocking"), dict)]
    keep: set = set()
    for i, s in enumerate(shots):
        if R._source_id(str(s.get("beat_id"))) not in focus:
            continue
        scene = s["blocking"].get("scene")
        keep.update(k for k in range(i - width, i + width + 1)
                    if 0 <= k < len(shots) and shots[k]["blocking"].get("scene") == scene)
    if not keep:
        return []
    cast = {str(b.get("beat_id")): b.get("characters_present") or [] for b in beats}
    out = [f"{NEIGHBOUR_HEAD} ({width} each side, same scene) of the beats with open findings", "",
           "The partner-presence gate counts these compiled cuts. A fill shot (`__dp_`, `__st_`) follows its beat and "
           "changes with it. `*` = a beat with an open finding or a rejected op; single = a medium or tight shot with "
           "one person in frame.", ""]
    run: List[int] = []
    for k in sorted(keep) + [None]:
        if run and (k is None or k != run[-1] + 1 or shots[k]["blocking"].get("scene")
                    != shots[run[-1]]["blocking"].get("scene")):
            out += [f"Scene {shots[run[0]]['blocking'].get('scene')}:", "",
                    "| cut | shot | beat | framing | tier | in frame | off frame | characters_present |",
                    "|---|---|---|---|---|---|---|---|"]
            for j in run:
                s, blk = shots[j], shots[j]["blocking"]
                bid = str(s.get("beat_id"))
                src = R._source_id(bid)
                inf = list(blk.get("in_frame") or [])
                tier = str(blk.get("tier") or "-")
                if tier in ("medium", "tight") and len(inf) == 1:
                    tier += " single"
                present = cast.get(bid, s.get("characters_present") or [])
                out.append(f"| {j + 1} | {s.get('shot_id')} | {src}{'*' if src in focus else ''}"
                           f"{' (fill)' if bid != src else ''} | {s.get('framing') or '-'} | {tier} | "
                           f"{', '.join(inf) or '-'} | {', '.join(blk.get('off_frame') or []) or '-'} | "
                           f"{', '.join(present) or '-'} |")
            out.append("")
            run = []
        if k is not None:
            run.append(k)
    return out[:-1]


def write_director_task(project_dir: Path, rnd: int, findings: Sequence[Mapping[str, Any]],
                        rejected: Sequence[str] = (), max_rounds: int = MAX_ROUNDS,
                        prev_answer: Optional[Path] = None, kept_note: Optional[str] = None,
                        earlier: Sequence[str] = ()) -> Path:
    project_dir = Path(project_dir)
    beats = P._read_json(project_dir / "beats.json")
    bible = P._read_json(project_dir / "story_bible.json")
    manifest = P._read_json(project_dir / "shots_manifest.json") if (project_dir / "shots_manifest.json").is_file() else {}
    shots: Dict[str, List[str]] = {}
    for s in manifest.get("shots") or []:
        shots.setdefault(P._source_beat_id(s), []).append(f"{s['shot_id']}:{P.rating_level(s.get('generability')) or '?'}")
    segs = _segments(project_dir)
    chars = _char_map(bible)
    lines = [f"# Pre-production director, round {rnd} of {max_rounds}", "",
             f"Project: {project_dir}", "",
             "## Story bible (ids)", "",
             "Characters: " + "; ".join(f"{cid} = {c.get('name')}"
                                        + (f" character_state={json.dumps(c['character_state'], ensure_ascii=False)}"
                                           if c.get("character_state") else "") for cid, c in chars.items()),
             "Locations: " + "; ".join(f"{l.get('id')} = {l.get('name')}" for l in bible.get("locations") or []),
             "Props: " + "; ".join(f"{p.get('id')} ({p.get('name')}) locations={p.get('locations') or '-'} "
                                   f"state_tracking={json.dumps(p.get('state_tracking') or {}, ensure_ascii=False)}"
                                   for p in bible.get("props_ledger") or []),
             "must_show: " + " | ".join(f"[{i}] {json.dumps(m, ensure_ascii=False)}"
                                        for i, m in enumerate(bible.get("must_show") or [])),
             "location_graph: " + json.dumps(bible.get("location_graph") or None, ensure_ascii=False),
             "scene_blocking: " + json.dumps(bible.get("scene_blocking") or None, ensure_ascii=False),
             "", "## Source segments (verbatim; never change)", ""]
    per_beat = P.patch_per_beat_enabled(bible)
    if per_beat:   # R5: the gate rules before the story (flag off: nothing here)
        lines[4:4] = [*gate_up_front_lines(bible), ""]
    lines += [f"- {s['id']} [{s.get('chapter_id', '')}] {s['text']}" for s in segs]
    lines += ["", "## Beats (film order)", ""]
    lines += [_beat_line(b, shots) for b in beats]
    # WP P round 2 (speed): only S1 findings block the gate; S2 advisories cost task size and director ops without
    # moving the verdict, so the task lists them as a count per class (TASK_S2_DETAIL = True lists them again)
    listed = [f for f in findings if TASK_S2_DETAIL or f.get("s") == "S1"]
    rest: Dict[str, int] = {}
    for f in findings:
        if f not in listed:
            rest[str(f.get("class") or "?")] = rest.get(str(f.get("class") or "?"), 0) + 1
    lines += ["", f"## Open findings ({len(listed)}) - key | severity | finding", ""]
    lines += [f"- `{f['key']}` | {f['s']} ({f.get('severity')}) | {f.get('finding')}"
              + (f" | lens patch proposal: {json.dumps(f['patch'], ensure_ascii=False)}" if f.get("patch") else "")
              for f in listed] or ["- none"]
    if rest:
        lines += ["", f"Advisory S2 findings not listed ({sum(rest.values())}; they do not block): "
                  + ", ".join(f"{k} x{v}" for k, v in sorted(rest.items()))]
    if per_beat:   # R5: the cuts the partner-presence gate counts around every beat the answer has to touch
        ids = {str(b.get("beat_id")) for b in beats}
        focus = {str(f.get("beat_id")) for f in findings if f.get("beat_id")}
        focus |= {m for r in (*rejected, *earlier) for m in _BEAT_REF.findall(str(r)) if m in ids}
        table = neighbour_cut_lines(manifest, beats, {R._source_id(x) for x in focus})
        if table:
            lines += ["", *table]
    owned = _lens_owned(findings, beats, bible)
    if owned:   # WP P round 3: the lens may not restage a must_show beat; the director fixes it in this round
        lines += ["", f"## Lens left these to you ({len(owned)}): S1 on a must_show beat, no lens patch", "",
                  "Rewrite each beat's action_summary (and opening_state) so the must_show item still reads but the "
                  "model can render it: the end state held still in opening_state (the grip already tight, the glove "
                  "already on), one slow large motion, the hands not the subject. The RED gate still applies.", ""]
        lines += [f"- `{f['key']}` | {f.get('finding')}" for f in owned]
    ms_red = must_show_red_lines(beats, bible, findings)
    if ms_red:   # WP R5: the RED fix of a must_show carrier keeps the item in view (b5 lost the county notice)
        lines += ["", f"## RED beats that carry a must_show item ({len(ms_red)})", "",
                  "Take the hands off the item but keep the item itself in the picture text (action_summary and "
                  "opening_state), or the film loses it (MUST_SHOW_UNSHOWN). A static insert of the item at rest is fine.",
                  ""]
        lines += ms_red
    if _sfguard.enabled(bible) and any(f.get("class") == _sfguard.CODE for f in findings):
        lines += ["", *_sfguard.task_lines(bible)]
    if _a1.enabled(bible) and any(f.get("class") in _a1.CODES for f in findings):
        lines += ["", *_a1.task_lines(bible, beats)]
    if _g1.enabled(bible):
        lines += ["", *_g1.task_lines(bible)]
    if _mio.enabled(bible):
        lines += ["", *_mio.task_lines(bible)]
    if _cv.enabled(bible) and any(f.get("class") in _cv.CODES for f in findings):
        lines += ["", *_cv.task_lines(bible)]
    if rejected:
        lines += ["", f"## Your previous answer was REJECTED ({len(rejected)} errors, all listed) - fix every one "
                  "and answer again", ""]
        if kept_note:
            lines += [kept_note, ""]
        elif prev_answer:
            lines += [f"Your previous answer is kept at {prev_answer}: start from it, keep its ops that are not "
                      "named below and fix only the ops named below.", ""]
        lines += [f"- {r}" for r in rejected]
    if earlier:   # WP R5 (flag on): the task is rewritten per attempt; an earlier attempt's errors stay binding
        lines += ["", f"## Earlier answers REJECTED ({len(earlier)} errors, still binding: do not bring any of these "
                  "back while fixing the errors above)", ""]
        lines += [f"- {r}" for r in earlier]
    lines += ["", *enum_lines(bible), "", *PATCH_ONLY]
    lines += ["", _RULES.format(fields=", ".join(patch_fields(bible)), caption_max=CAPTION_MAX, framings=", ".join(P.FRAMINGS),
                                answer=director_answer(project_dir, rnd), rnd=rnd)]
    if (bible.get("world_rules") or {}).get("craft_s2_v1") is True:
        lines += ["", "craft_s2_v1: prop ops may set `description`; include a physical size word or dimension "
                  "(palm-sized, A4-sheet, 20 cm). Correct scale in the description, preserving the prop's identity."]
    if _ri.enabled(bible):
        lines += ["", "readable_insert_v1: a letter, sign or document the audience must READ is never asked of the video "
                  "model (it invents the text). Set `readable_insert` on the beat that shows it: an object "
                  "{\"text\": the page's words as the source states them (at most " + str(_ri.TEXT_MAX) + " characters), "
                  "\"hold_s\": seconds on screen (optional), \"at_s\": seconds into the shot (optional)}. The master cuts "
                  "a drawn full-frame still in over this beat; the shot itself is staged without any readable page. The "
                  "text may only restate facts the source states, and it is never a subtitle."]
    path = director_task(project_dir, rnd)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def validate_director_answer(project_dir: Path, rnd: int, findings: Sequence[Mapping[str, Any]],
                             audio_mode: str = "native_drama", cinematic_cutaways: bool = False) -> List[str]:
    """Errors of the round's director answer against the current beats.json / story_bible.json (empty = accepted)."""
    project_dir = Path(project_dir)
    data, err = load_patch(director_answer(project_dir, rnd))
    if err:
        return [err]
    if data.get("round") != rnd:
        return [f"round must be {rnd}"]
    beats = P._read_json(project_dir / "beats.json")
    bible = P._read_json(project_dir / "story_bible.json")
    part: Dict[str, Any] = {}
    _, _, _, errs = apply_ops(bible, beats, data["ops"], _segments(project_dir),
                              open_keys={f["key"]: f["s"] for f in findings}, fact_source=_fact_source(project_dir),
                              partial=part)
    # WP P round 2: what the answer leaves RED, the HARD it adds, the story facts it leaves uncarried - in the same
    # rejection as the op errors (judged on the ops that applied when some failed)
    tail = " (judged on the ops that applied)" if part.get("op_failed") else ""
    errs += [e + tail for e in answer_gates(bible, beats, part["bible"], part["beats"], findings,
                                                      audio_mode, cinematic_cutaways)]
    return errs


# ------------------------------------------------------------------------------------------------------ auto loop


def _bump_reject(st: Dict[str, Any], key: str) -> int:
    """Count one lens reject. Over the cap the answer is not renamed, so a resume judges the same file again: the
    count stops at MAX_REJECTS + 1 instead of growing on every resume (Codex r3 M6)."""
    n = min(st["rejects"].get(key, 0) + 1, MAX_REJECTS + 1)
    st["rejects"][key] = n
    return n


def _rejected_path(ans: Path, n: int) -> Path:
    """Where a rejected answer is kept: `.rejected{n}.json`, or the next free number - the lens count restarts every
    review round, and an earlier round's rejected copy is never overwritten (Codex r3 M6)."""
    while ans.with_suffix(f".rejected{n}.json").exists():
        n += 1
    return ans.with_suffix(f".rejected{n}.json")


def _mtimes(task: Path, ans: Path) -> Optional[Tuple[float, float]]:
    try:
        return Path(task).stat().st_mtime, Path(ans).stat().st_mtime
    except OSError:
        return None


def _log_answer(st: Dict[str, Any], kind: str, task: Path, ans: Path, errs: Sequence[str],
                times: Optional[Tuple[float, float]] = None) -> None:
    """WP P round 2: one row per judged answer in auto_state["answers"] - attempt, verdict, error count and the wall
    seconds from the task being written (or rewritten after a rejection) to the answer file. `times` = (task, answer)
    mtimes taken before the gate rewrote the task (lens answers)."""
    times = times or _mtimes(task, ans)
    t0, t1 = times if times else (None, None)
    rows = st.setdefault("answers", [])
    rnd = st.get("round", 0) + (1 if kind == "director" else 0)
    mt = round(t1, 3) if t1 is not None else None
    same = [r for r in rows if mt is not None and r.get("answer") == Path(ans).name and r.get("round") == rnd
            and r.get("mtime") == mt]
    if same:   # the same answer file judged again (a lens answer kept while its siblings were re-asked)
        # a kept answer can turn rejected when a sibling's patch changed the beats it is judged on: log the new verdict
        same[-1].update({"verdict": "rejected" if errs else "accepted", "errors": len(errs)})
        return
    attempt = 1 + sum(1 for r in rows if r.get("answer") == Path(ans).name and r.get("round") == rnd)
    rows.append({"kind": kind, "round": rnd, "answer": Path(ans).name, "attempt": attempt,
                 "verdict": "rejected" if errs else "accepted", "errors": len(errs),
                 "wall_s": round(t1 - t0, 1) if t0 is not None else None, "mtime": mt})


def _lens_reject_key(st: Mapping[str, Any], name: str) -> str:
    return f"r{int(st.get('round', 0)):02d}/{name}"


def _state_path(project_dir: Path) -> Path:
    return director_dir(project_dir) / "auto_state.json"


def _load_state(project_dir: Path) -> Dict[str, Any]:
    p = _state_path(project_dir)
    if p.is_file():
        try:
            return P._read_json(p)
        except ValueError:
            pass
    return {"schema": SCHEMA, "round": 0, "reviews": [], "rejects": {}, "finish_fp": None, "review_for": None,
            "reviewed_for": None}


def leftover_run_files(project_dir: Path) -> List[Path]:
    """What a previous `preprod auto` run left: its director folder (auto_state, tasks, rounds), the director / lens
    patches and lens answers in answers/, the review folder and report. Without auto_state.json `patch_files` would
    replay every patch on disk, so a new run starts only once these are archived (`--fresh`)."""
    project_dir = Path(project_dir)
    out: List[Path] = []
    if director_dir(project_dir).is_dir():
        out.append(director_dir(project_dir))
    adir = answers_dir(project_dir)
    if adir.is_dir():
        out += sorted(p for p in adir.iterdir() if p.is_file() and (
            p.name.startswith(("director_patch_r", "lens_patch_r", "review_", "verify_r")) and p.suffix == ".json"))
    if R.review_dir(project_dir).is_dir():
        out.append(R.review_dir(project_dir))
    if (project_dir / R.REPORT_FILE).is_file():
        out.append(project_dir / R.REPORT_FILE)
    return out


def archive_run(project_dir: Path, stamp: Optional[str] = None) -> Optional[Path]:
    """Move (never delete) a previous run's files to preprod/director_runs/run_<UTC>/, keeping their relative paths,
    so the next `preprod auto` starts at round 0 with no patch replayed. Returns the archive folder (None: nothing)."""
    import datetime as _dt
    project_dir = Path(project_dir).resolve()
    files = leftover_run_files(project_dir)
    if not files:
        return None
    def real(p: Path) -> bool:   # no symlink / junction anywhere below the project: a move stays inside it
        return os.path.normcase(str(p.resolve())) == os.path.normcase(str(p))
    linked = [f for f in files if not real(f)]
    if linked:
        raise ValueError(f"{linked[0]} is reached through a link (symlink / junction): not moved, archive it by hand")
    stamp = stamp or _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    runs = P.preprod_dir(project_dir) / "director_runs"
    for d in (P.preprod_dir(project_dir), runs):   # checked before any mkdir: nothing is created through a link
        if d.exists() and not real(d):
            raise ValueError(f"{d} is a link (symlink / junction): the archive would leave the project")
    runs.mkdir(parents=True, exist_ok=True)
    if not real(runs):
        raise ValueError(f"{runs} is a link (symlink / junction): the archive would leave the project")
    n = 1
    dest = runs / f"run_{stamp}"
    while True:   # exclusive: two runs never share an archive folder
        try:
            dest.mkdir()
            break
        except FileExistsError:
            n += 1
            dest = runs / f"run_{stamp}_{n}"
    for f in files:
        to = dest / f.relative_to(project_dir)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(to))
    return dest


def _save_state(project_dir: Path, st: Dict[str, Any]) -> None:
    director_dir(project_dir).mkdir(parents=True, exist_ok=True)
    P._write_json(_state_path(project_dir), st)


_CODE_VERSION: Optional[str] = None


def code_version() -> str:
    """WP-MF2: sha256 over the source of the pre-production runtime (muse_studio/core and studio_face, *.py sorted by
    relative path). A code change makes `preprod auto` finish and review again: a PASS of the old code is not kept."""
    global _CODE_VERSION
    if _CODE_VERSION is None:
        core = Path(__file__).resolve().parent
        h = hashlib.sha256()
        for root in (core, core.parent.parent / "studio_face"):
            for f in sorted(root.rglob("*.py")) if root.is_dir() else []:
                if "__pycache__" in f.parts:
                    continue
                h.update(f"{root.name}/{f.relative_to(root).as_posix()}".encode())
                h.update(f.read_bytes())
        _CODE_VERSION = h.hexdigest()
    return _CODE_VERSION


def _mf2_project(project_dir: Path) -> bool:
    """MF2 is on for the project: the written story bible has it, or (before the first finish) the manifest seed."""
    bible = Path(project_dir) / "story_bible.json"
    if bible.is_file():
        try:
            return P.mf2_enabled(json.loads(bible.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return False
    try:
        seed = P._read_json(P._manifest_path(project_dir)).get("seed_world_rules") or {}
    except (OSError, ValueError):
        return False
    return seed.get(P.MF2_KEY) is True


def _fingerprint(project_dir: Path, extra: Mapping[str, Any]) -> str:
    man = P._read_json(P._manifest_path(project_dir))
    if _mf2_project(project_dir):
        extra = {**extra, "code": code_version()}
    h = hashlib.sha256(json.dumps(extra, sort_keys=True).encode())
    files = [P.resolve_preprod_path(project_dir, man["bible"]["answer"])] + [
        P.resolve_preprod_path(project_dir, c["answer"]) for c in man["chunks"]] + patch_files(project_dir)
    for f in files:
        h.update(f.name.encode())
        h.update(f.read_bytes() if f.is_file() else b"-")
    if _mf2_project(project_dir):
        # These are inputs to MF2's deterministic source check, even when beats/answers did not change.
        for f in (P.preprod_dir(project_dir) / "segments.json", P.preprod_dir(project_dir) / "segments_full.json",
                  Path(str(man.get("source_path") or ""))):
            h.update(str(f).encode())
            try:
                h.update(f.read_bytes())
            except OSError:
                h.update(b"-")  # review emits the blocking unreadable-source finding
    return h.hexdigest()


def _archive_review(project_dir: Path, rnd: int) -> None:
    """Move the previous round's lens answers aside (the beats changed, so the lenses look again)."""
    dest = director_dir(project_dir) / "rounds" / f"r{rnd:02d}"
    moved = False
    for p in sorted(answers_dir(project_dir).glob("review_*.json")):
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(dest / p.name))
        moved = True
    rep = Path(project_dir) / R.REPORT_FILE
    if rep.is_file():
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rep, dest / R.REPORT_FILE)
    st = R.review_dir(project_dir) / "review_state.json"
    if moved or st.is_file():
        st.unlink(missing_ok=True)
    ms = R.review_dir(project_dir) / R.MERGE_STATE
    if ms.is_file() and P.patch_per_beat_enabled(P._read_json(Path(project_dir) / "story_bible.json")):
        ms.unlink()   # R5: merge decisions hold for one round (flag off: the file is left as it was)


def _counts(findings: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    by: Dict[str, int] = {"S1": 0, "S2": 0, "S3": 0}
    src: Dict[str, int] = {}
    for f in findings:
        by[f["s"]] = by.get(f["s"], 0) + 1
        k = "code" if f.get("source") == "code" else "lens"
        src[k] = src.get(k, 0) + 1
    return {**by, **{f"from_{k}": v for k, v in src.items()}, "total": len(findings)}


def _wait(project_dir: Path, info: Dict[str, Any], stage: str, tasks: Sequence[Mapping[str, Any]], note: str = "") -> Tuple[int, Dict]:
    info.update(code=EXIT_WAIT, stage=stage, tasks=list(tasks), note=note)
    P.record_provenance_event(
        project_dir,
        stage=f"auto_wait:{stage}",
        mode="auto",
        author="auto:preprod_director",
        pending_tasks=[Path(str(t.get("answer") or t.get("task") or "")).name for t in tasks if isinstance(t, Mapping)],
        decisions=([{"kind": "auto_wait", "target": stage, "source": "preprod_director.auto_step", "reason": note}] if note else []),
        extra={"stage": stage},
    )
    return EXIT_WAIT, info


def _verdict(project_dir: Path, st: Dict[str, Any], findings: Sequence[Mapping[str, Any]], why: str
             ) -> Tuple[int, Dict[str, Any]]:
    waived = recorded_waivers(project_dir)
    still = [f for f in findings if f["key"] not in waived]
    s1 = [f for f in still if f["s"] == "S1"]
    if s1:
        verdict, code = "BLOCKED", EXIT_BLOCKED
    elif still or waived:
        verdict, code = "WARN", EXIT_WARN
    else:
        verdict, code = "PASS", EXIT_PASS
    rep = {"schema": SCHEMA, "verdict": verdict, "reason": why, "rounds": st["round"], "reviews": st["reviews"],
           "open": [{k: f.get(k) for k in ("key", "s", "severity", "source", "class", "beat_id", "shot_id", "finding")}
                    for f in still],
           "waived": [{"finding": k, "reason": v} for k, v in waived.items()],
           "owner_questions": recorded_questions(project_dir)}
    path = director_dir(project_dir) / "MODEL_FIRST_REPORT.json"
    P._write_json(path, rep)
    st["verdict"] = verdict
    _save_state(project_dir, st)
    P.record_provenance_event(
        project_dir,
        stage="auto_verdict",
        mode="auto",
        author="auto:preprod_director",
        output_hashes={
            "story_bible.json": P._sha256_safe(project_dir / "story_bible.json"),
            "beats.json": P._sha256_safe(project_dir / "beats.json"),
            "shots_manifest.json": P._sha256_safe(project_dir / "shots_manifest.json"),
        },
        pending_tasks=[],
        decisions=[{"kind": "auto_verdict", "target": verdict, "source": "preprod_director.auto_step", "reason": why}],
        extra={"rounds": st["round"], "open_s1": len(s1), "waived": len(waived)},
    )
    per = ", ".join(f"r{r['round']} {r['counts']['total']}" for r in st["reviews"])
    c = _counts(still)
    line = (f"preprod auto: {verdict} after {st['round']} director round(s) ({why}); open S1 {c['S1']} S2 {c['S2']} "
            f"S3 {c['S3']}, waived {len(waived)}, owner questions {len(rep['owner_questions'])}; per review [{per}]; "
            f"report {path}")
    return code, {"code": code, "verdict": verdict, "summary": line, "report": str(path), "open": rep["open"]}


def _per_beat_step(project_dir: Path, st: Dict[str, Any], info: Dict[str, Any], found: Sequence[Mapping[str, Any]],
                   live: Sequence[Mapping[str, Any]], rnd: int, task: Path, ans: Path, audio_mode: str,
                   cinematic_cutaways: bool, max_rounds: int) -> Optional[Tuple[int, Dict[str, Any]]]:
    """WP R5 (flag on): judge the round's director answer per beat. None = accepted (round `rnd` recorded), else the
    WAIT / verdict to return. Write order (Codex r1 #6, r2 #4/#5): a reject saves the kept file, the `.rejectedN` copy
    and auto_state (counter + the answer's sha256 in `pb_judged`) before the answer is removed; a resume that finds the
    same answer bytes again does not count it twice. A cap acceptance saves auto_state (counter, `partial`) before it
    rewrites the answer, and the round after it; a clean acceptance writes the answer, then the round. The kept file
    goes last."""
    beats = P._read_json(project_dir / "beats.json")
    bible = P._read_json(project_dir / "story_bible.json")
    kp = kept_path(project_dir, rnd)
    kept_data, kerr = load_patch(kp) if kp.is_file() else ({"ops": []}, None)
    kept = (kept_data or {}).get("ops") or [] if not kerr else []
    sha = hashlib.sha256(ans.read_bytes()).hexdigest()
    seen = st.setdefault("pb_judged", {}).get(ans.name) == sha   # counted before a crash (Codex r2 #4)
    data, err = load_patch(ans)
    red: Optional[Dict[str, Any]] = None
    if err:
        errs = [err]
    elif data.get("round") != rnd:
        errs = [f"round must be {rnd}"]
    else:
        red = reduce_answer(bible, beats, merge_kept(kept, data["ops"]), _segments(project_dir), live,
                            fact_source=_fact_source(project_dir), audio_mode=audio_mode,
                            cinematic_cutaways=cinematic_cutaways)
        errs = ((red.get("all") or red["whole"]) if red["whole"]   # a whole reject lists every error (as today)
                else [e for d in red["dropped"] for e in d["errors"]] + red["residual"])
    if not seen:
        _log_answer(st, "director", task, ans, errs)

    def accept(ops: List[Any], extra: Optional[Dict[str, Any]] = None) -> None:
        if extra:   # the record of the dropped ops is on disk before the answer file loses them (Codex r2 #5)
            st.setdefault("partial", {})[str(rnd)] = extra
            _save_state(project_dir, st)
        ans.write_text(json.dumps({**data, "round": rnd, "ops": ops}, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8")
        st["round"] = rnd
        _save_state(project_dir, st)
        kp.unlink(missing_ok=True)

    if not errs and red is not None:
        accept(red["kept"])
        return None
    n = st["rejects"].get(ans.name, 0) + (0 if seen else 1)
    st["rejects"][ans.name] = n
    st["pb_judged"][ans.name] = sha
    reducible = red is not None and not red["whole"] and bool(red["kept"])
    if red is not None and not red["whole"]:   # (an unattributable reject says nothing about the kept ops)
        kp.write_text(json.dumps({"round": rnd, "ops": red["kept"]}, indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    rej = ans.with_suffix(f".rejected{n}.json")
    if not (rej.is_file() and rej.read_bytes() == ans.read_bytes()):   # (a resume reuses its own copy)
        rej = _rejected_path(ans, n)
        shutil.copyfile(ans, rej)
    if n >= MAX_REJECTS and reducible:
        # the kept ops passed every gate together (the last reduction pass); the beats they leave open keep their
        # findings, which the next review raises again and which still block the verdict
        accept(red["kept"], {"kept": len(red["kept"]), "dropped": sum(len(d["ops"]) for d in red["dropped"]),
                             "unfixed": red["unfixed"]})
        return None
    _save_state(project_dir, st)
    ans.unlink()
    st["pb_judged"].pop(ans.name, None)   # consumed: the next answer (even byte-equal) is a new attempt
    _save_state(project_dir, st)
    if n >= MAX_REJECTS:
        return _verdict(project_dir, st, found, f"director answer r{rnd:02d} rejected {n} times "
                                                f"({len(errs)} errors): " + " | ".join(errs))
    # the task is rewritten with this attempt's errors only: keep every earlier one binding (b5pb2 lens B012 brought a
    # rejected RED back on the next attempt; the director task loses its history the same way)
    hist = st.setdefault("director_reject_hist", {}).setdefault(ans.name, [])
    earlier = [e for e in hist if e not in errs]
    hist.extend(e for e in errs if e not in hist)
    _save_state(project_dir, st)
    note = None
    shown = list(errs)
    if reducible:
        judged = merge_kept(kept, data["ops"])
        note = (f"{len(red['kept'])} ops passed and are kept ({kp}); answer ONLY ops for the beats named below - "
                "they are added to the kept ops (an op on a beat id a kept op names replaces that op). `ops[N]` "
                "below counts the kept ops first, then your answer's ops.")
        shown += [f"dropped ops[{i}]: {json.dumps(judged[i], ensure_ascii=False)[:400]}"
                  for d in red["dropped"] for i in d["ops"]]
    write_director_task(project_dir, rnd, live, rejected=shown, max_rounds=max_rounds, prev_answer=rej,
                        kept_note=note, earlier=earlier)
    t = {"task": str(task), "answer": str(ans), "model": "opus", "rejected": list(shown), "previous": str(rej)}
    if earlier:
        t["earlier"] = earlier
    return _wait(project_dir, info, f"director r{rnd:02d} (rejected: {len(errs)} errors, all listed below and in the task)", [t])


def auto_step(project_dir: Path, srt: Optional[Path] = None, force: bool = False, audio_mode: str = "native_drama",
              cinematic_cutaways: bool = False, wave_size: int = P.DEFAULT_WAVE_SIZE, director: bool = True,
              max_rounds: Optional[int] = None, fresh: bool = False) -> Tuple[int, Dict[str, Any]]:
    """One resumable pass of `preprod auto`. Returns (exit, info): 2 WAIT (info["tasks"] to answer, then call again),
    0 PASS / 7 WARN / 8 BLOCKED (info["summary"]), 3/4/5 errors (info["summary"]).

    ``fresh`` (first call of a new run only) archives the previous run's director / patch / review files first, so
    the run starts at round 1; a later call without it resumes. ``max_rounds`` caps the director rounds (None: the
    cap this run's state recorded, else MAX_ROUNDS)."""
    project_dir = Path(project_dir).resolve()
    info: Dict[str, Any] = {}

    def fail(code: int, msg: str) -> Tuple[int, Dict[str, Any]]:
        info.update(code=code, summary=f"preprod auto: STOPPED exit {code}: {msg}")
        return code, info

    if not P._manifest_path(project_dir).is_file():
        if srt is None:
            return fail(EXIT_ERROR, "not prepared: give --srt <source> (or run `preprod prepare`)")
        project_dir.mkdir(parents=True, exist_ok=True)
        P.prepare(project_dir, Path(srt).resolve(), _mode="auto")
    if not force and _dw._takes_shot_ids(project_dir):
        return fail(EXIT_ERROR, "takes exist for this project; pre-production would re-cut them (use --force)")
    if fresh:   # before any WAIT: a `--fresh` call that stops at a chunk wave has still started the new run
        try:
            arch = archive_run(project_dir)
        except (ValueError, OSError) as exc:
            return fail(EXIT_ERROR, f"--fresh: {exc}")
        if arch is not None:
            info["archived"] = str(arch)
    elif not _state_path(project_dir).is_file():
        left = [p for p in leftover_run_files(project_dir) if _PATCH_RE.match(p.name)]
        if left:
            # with no auto_state.json every patch on disk would be replayed into beats as if accepted
            return fail(EXIT_ERROR, f"{len(left)} director/lens patch file(s) of an earlier run but no auto_state.json "
                                    f"(e.g. {left[0].name}): re-run with --fresh to archive them, or restore the state")
    if max_rounds is not None:   # M9: an explicit cap is kept in the state (even past a chunk WAIT): a plain resume
        st0 = _load_state(project_dir)   # keeps it
        if st0.get("max_rounds") != int(max_rounds):
            st0["max_rounds"] = int(max_rounds)
            _save_state(project_dir, st0)
    cp = P.plan_waves(project_dir, "chunks", wave_size, _mode="auto")
    if cp["next_wave"]:
        if cp["next_wave"]["wave"] != "bible":
            bad = P.axis_mod.verify_briefs(project_dir)
            if not bad["ok"]:
                return fail(EXIT_ERROR, f"chunk briefs lack the bible screen axis ({bad['problems'][0]['problem']})")
        return _wait(project_dir, info, f"chunks:{cp['next_wave']['wave']}", cp["next_wave"]["tasks"])
    st = _load_state(project_dir)
    max_rounds = int(MAX_ROUNDS if st.get("max_rounds") is None else st["max_rounds"])
    if st.get("verdict"):
        st["verdict"] = None   # a re-run after a verdict re-checks from the files (answers may have changed)
    flags = {FLAG: True} if director else None
    for _ in range(4 * (max_rounds + 2)):   # finish -> review -> director per round; a hard bound, never an endless loop
        fp = _fingerprint(project_dir, {"audio": audio_mode, "cut": cinematic_cutaways, "director": director})
        if fp != st.get("finish_fp") or not (project_dir / "beats.json").is_file():
            code, rep = P.finish(project_dir, audio_mode=audio_mode, cinematic_cutaways=cinematic_cutaways,
                                 force=force, flag_overrides=flags, _mode="auto")
            if code == 2:
                return _wait(project_dir, info, "finish", [], "chunk answers missing: re-run `preprod waves`")
            if code:
                return fail(code, f"finish: {rep.get('error') or rep.get('validation', {}).get('rejected') or rep.get('coverage')}")
            # MF2: this finish may have just written the flag (and so the code version) into the bible
            st["finish_fp"] = _fingerprint(project_dir, {"audio": audio_mode, "cut": cinematic_cutaways,
                                                         "director": director}) if _mf2_project(project_dir) else fp
            st["review_for"] = P._sha256(project_dir / "beats.json")
            st["reviewed_for"] = None
            _archive_review(project_dir, st["round"])
            _save_state(project_dir, st)
        if st.get("reviewed_for") != st["review_for"]:
            if not (R.review_dir(project_dir) / "review_state.json").is_file():
                R.review_prepare(project_dir)
            cpr = P.plan_waves(project_dir, "review", wave_size, _mode="auto")
            if cpr["next_wave"]:
                return _wait(project_dir, info, f"review r{st['round']:02d}", cpr["next_wave"]["tasks"])
            # the gate appends its feedback to a rejected lens task: take the answer times first
            lens_t = {Path(t["answer"]).name: (t, _mtimes(Path(t["task"]), Path(t["answer"])))
                      for t in P._read_json(R.review_dir(project_dir) / "review_state.json")["lens_tasks"]}
            code, rep = R.review_gate(project_dir, audio_mode=audio_mode, cinematic_cutaways=cinematic_cutaways)
            if code in (0, R.EXIT_REVIEW_OPEN, R.EXIT_REVIEW_REJECTED):
                rej0 = (rep.get("lens_answers") or {}).get("rejected") or {} if code == R.EXIT_REVIEW_REJECTED else {}
                for name, (t, times) in lens_t.items():
                    if times:
                        _log_answer(st, "lens", Path(t["task"]), Path(t["answer"]), rej0.get(name) or [], times)
            if code == R.EXIT_REVIEW_REJECTED:
                rej = (rep.get("lens_answers") or {}).get("rejected") or {}
                per_beat = P.patch_per_beat_enabled(P._read_json(project_dir / "story_bible.json"))
                tasks = []
                for t in P._read_json(R.review_dir(project_dir) / "review_state.json")["lens_tasks"]:
                    if Path(t["answer"]).name in rej:
                        # lens answer names repeat every round: MAX_REJECTS counts per round, not per film
                        rk = _lens_reject_key(st, Path(t["answer"]).name)
                        n = _bump_reject(st, rk)
                        if n > MAX_REJECTS:
                            _save_state(project_dir, st)
                            return fail(EXIT_REJECTED, f"lens answer {Path(t['answer']).name} rejected {n} times: "
                                                       + " | ".join(rej[Path(t['answer']).name]))
                        kept = _rejected_path(Path(t["answer"]), n)
                        Path(t["answer"]).replace(kept)
                        # the gate wrote every error under its own mark: add any it did not, and where the copy is
                        text = Path(t["task"]).read_text(encoding="utf-8")
                        extra = [e for e in rej[Path(t["answer"]).name] if f"- {e}" not in text]
                        # R5: the gate rewrites the task on every run, so an earlier rejection of this answer is
                        # gone from it; a retry then brings that defect back (b5pb2 B012: phone -> axis -> phone).
                        # Keep the history and show every earlier error as a do-not-repeat list.
                        earlier: List[str] = []
                        if per_beat:
                            hist = st.setdefault("lens_reject_hist", {}).setdefault(rk, [])
                            now = rej[Path(t["answer"]).name]
                            earlier = [e for e in hist if e not in now]
                            hist.extend(e for e in now if e not in hist)
                        with open(t["task"], "a", encoding="utf-8") as fh:
                            if extra:
                                fh.write("\n## Previous answer REJECTED\n" + "\n".join(f"- {e}" for e in extra) + "\n")
                            if earlier:
                                fh.write("\n## Earlier answers REJECTED (still binding: do not bring any of these "
                                         "back while fixing the errors above)\n"
                                         + "\n".join(f"- {e}" for e in earlier) + "\n")
                            fh.write(f"\nYour previous answer is kept at {kept}: start from it, keep every finding "
                                     "that is not named above and fix only the ones named.\n")
                        # WP P round 4: the WAIT line lists every error of the answer, never only the first
                        tasks.append({"task": t["task"], "answer": t["answer"],
                                      "rejected": list(rej[Path(t["answer"]).name]), "previous": str(kept)})
                        if earlier:
                            tasks[-1]["earlier"] = earlier
                _save_state(project_dir, st)
                return _wait(project_dir, info, f"review r{st['round']:02d} (rejected answers)", tasks)
            if code == R.EXIT_REVIEW_WAITING and (rep.get("merge") or {}).get("tasks"):
                # R5: same-field lens collisions wait on their merge tasks; the gate counts and caps their rejects
                _save_state(project_dir, st)
                return _wait(project_dir, info, f"review r{st['round']:02d} (merge)", rep["merge"]["tasks"])
            if code == R.EXIT_REVIEW_WAITING:  # stale or missing lens answers (D30): the gate rewrote the tasks
                cpr = P.plan_waves(project_dir, "review", wave_size, _mode="auto")
                if cpr["next_wave"]:
                    _save_state(project_dir, st)
                    return _wait(project_dir, info, f"review r{st['round']:02d}", cpr["next_wave"]["tasks"])
            if code not in (0, R.EXIT_REVIEW_OPEN):
                return _wait(project_dir, info, f"review r{st['round']:02d}", [], f"review exit {code}")
            harvest_lens_patches(project_dir, st["round"])
            # the harvested lens patch is already in beats.json: it does not call for another finish
            st["finish_fp"] = _fingerprint(project_dir, {"audio": audio_mode, "cut": cinematic_cutaways,
                                                         "director": director})
            st["reviewed_for"] = st["review_for"]
            found = open_findings(project_dir)
            st["reviews"] = [r for r in st["reviews"] if r["round"] != st["round"]] + [
                {"round": st["round"], "counts": _counts(found), "keys": sorted(f["key"] for f in found),
                 "sigs": _sigs(found)}]
            _save_state(project_dir, st)
        found = open_findings(project_dir)
        waived = recorded_waivers(project_dir)
        live = [f for f in found if f["key"] not in waived]
        if not live:
            return _verdict(project_dir, st, found, "no open findings")
        if _mf2_project(project_dir) and any(f.get("class") in (R.SEGMENT_SPEAKER_MERGE, "SEGMENT_SOURCE_UNREADABLE")
                                           for f in live):
            # no patch op splits a segment: a director round cannot close it, the source must be prepared again
            return _verdict(project_dir, st, found, "stale segmentation or unreadable source: re-run "
                                                    "`preprod prepare` and the waves; no director op can split them")
        if not director or not enabled(P._read_json(project_dir / "story_bible.json")):
            return _verdict(project_dir, st, found, f"{FLAG} off: no director loop")
        if st["round"] >= max_rounds:
            # WP P round 4b: the last review applied lens patches that no lens saw again. ONE lens-only verify pass
            # over those beats may close findings or report new ones; it never tasks the director (the cap holds).
            # It runs only when a lens S1 row sits on such a beat: anything else cannot turn the verdict BLOCKED.
            # Behind world_rules.preprod_verify_v1 (default OFF): off, the verdict is the pre-4b one.
            why = f"{max_rounds} director rounds done"
            bible_v = P._read_json(project_dir / "story_bible.json")
            if not R.verify_enabled(bible_v):
                return _verdict(project_dir, st, found, why)
            vrnd = st["round"]
            ids = R.verify_beats(project_dir, vrnd)
            if R.s1_enabled(bible_v) and any(
                    f.get("source") in R.LENSES and f["s"] == "S1" and str(f.get("beat_id")) in ids for f in live):
                vstate = R.verify_prepare(project_dir, vrnd, ids)
                times = {Path(t["answer"]).name: (t, _mtimes(Path(t["task"]), Path(t["answer"])))
                         for t in vstate["tasks"]}
                code, vinfo = R.verify_gate(project_dir, vrnd, ids)
                if code == R.EXIT_REVIEW_WAITING:
                    return _wait(project_dir, info, f"verify r{vrnd:02d}", vinfo["tasks"])
                rej = vinfo.get("rejected") or {}
                for name, (t, tm) in times.items():
                    if tm:
                        _log_answer(st, "verify", Path(t["task"]), Path(t["answer"]), rej.get(name) or [], tm)
                if code == R.EXIT_REVIEW_REJECTED:
                    _save_state(project_dir, st)
                    return _wait(project_dir, info, f"verify r{vrnd:02d} (rejected answers)", vinfo["tasks"])
                v = vinfo["verify"]
                st["verified"] = vrnd
                for r in st["reviews"]:
                    if r["round"] == vrnd:
                        r["verify"] = {k: v[k] for k in ("beats", "closed", "kept_open", "new", "skipped")}
                _save_state(project_dir, st)
                found = open_findings(project_dir)
                live = [f for f in found if f["key"] not in waived]
                if not live:
                    return _verdict(project_dir, st, found, "no open findings after the verify pass")
                why += (f"; verify pass r{vrnd:02d} on {len(v['beats'])} beat(s): closed {v['closed']}, "
                        f"new {v['new']}" + (f", skipped {', '.join(v['skipped'])}" if v["skipped"] else ""))
            return _verdict(project_dir, st, found, why)
        prev = [r for r in st["reviews"] if r["round"] == st["round"] - 1]
        # same keys AND same text: a grouped finding whose fact list shrank is progress (one key, fewer facts)
        if prev and prev[0].get("sigs", prev[0]["keys"]) == (_sigs(found) if "sigs" in prev[0]
                                                            else sorted(f["key"] for f in found)):
            return _verdict(project_dir, st, found, f"no progress in round {st['round']} (same open findings)")
        rnd = st["round"] + 1
        ans = director_answer(project_dir, rnd)
        task = director_task(project_dir, rnd)
        if not task.is_file():
            write_director_task(project_dir, rnd, live, max_rounds=max_rounds)
        if not ans.is_file():
            return _wait(project_dir, info, f"director r{rnd:02d}", [{"task": str(task), "answer": str(ans), "model": "opus"}])
        if P.patch_per_beat_enabled(P._read_json(project_dir / "story_bible.json")):
            waiting = _per_beat_step(project_dir, st, info, found, live, rnd, task, ans, audio_mode,
                                     cinematic_cutaways, max_rounds)
            if waiting is not None:
                return waiting
            continue
        errs = validate_director_answer(project_dir, rnd, live, audio_mode, cinematic_cutaways)
        _log_answer(st, "director", task, ans, errs)
        if errs:
            n = st["rejects"].get(ans.name, 0) + 1
            st["rejects"][ans.name] = n
            kept = ans.with_suffix(f".rejected{n}.json")
            ans.replace(kept)
            _save_state(project_dir, st)
            if n >= MAX_REJECTS:
                return _verdict(project_dir, st, found, f"director answer r{rnd:02d} rejected {n} times "
                                                        f"({len(errs)} errors): " + " | ".join(errs))
            # WP P round 4: every error goes back, in the task and on the WAIT line (round 3 read only the first)
            write_director_task(project_dir, rnd, live, rejected=errs, max_rounds=max_rounds, prev_answer=kept)
            return _wait(project_dir, info, f"director r{rnd:02d} (rejected: {len(errs)} errors, all listed below and in the task)",
                         [{"task": str(task), "answer": str(ans), "model": "opus", "rejected": list(errs),
                           "previous": str(kept)}])
        st["round"] = rnd
        _save_state(project_dir, st)
    return fail(EXIT_ERROR, "auto loop did not settle (bound reached)")


def auto_run(project_dir: Path, llm_callable: Callable[[str], Any], max_calls: int = 40, **kw: Any
             ) -> Tuple[int, Dict[str, Any]]:
    """Drive `auto_step` with any `llm_callable(prompt) -> dict | JSON str` (tests, API runners): every WAIT task is
    answered by the callable (task text as the prompt) and the step runs again."""
    calls = 0
    while True:
        code, info = auto_step(project_dir, **kw)
        kw = {**kw, "fresh": False}   # M7: `fresh` starts the run once; the resumes after a WAIT keep its answers
        if code != EXIT_WAIT:
            return code, info
        tasks = info.get("tasks") or []
        if not tasks or calls >= max_calls:
            return code, info
        bible_answer = P.resolve_preprod_path(project_dir, P._read_json(P._manifest_path(project_dir))["bible"]["answer"])
        for t in tasks:
            prompt = Path(t["task"]).read_text(encoding="utf-8")
            if str(info.get("stage", "")).startswith("chunks") and Path(t["answer"]) != Path(bible_answer) \
                    and Path(bible_answer).is_file():
                prompt += (f"\n\nSTORY BIBLE ({Path(bible_answer).as_posix()})\n```json\n"
                           f"{Path(bible_answer).read_text(encoding='utf-8')}\n```\n")
            P._write_json(Path(t["answer"]), P._parse_llm_output(llm_callable(prompt)))
            calls += 1


ANSWER_AGENT = "preprod-answerer"   # WP P round 3: the agent type with no shell, so an answer cannot dry-run the pipeline


def wait_lines(info: Mapping[str, Any]) -> List[str]:
    """CLI text for a WAIT: one subagent per task, each writes only its answer file, then re-run."""
    out = [f"preprod auto: WAIT at {info.get('stage')}" + (f" ({info['note']})" if info.get("note") else "")]
    for t in info.get("tasks") or []:
        model = f" [model {t['model']}]" if t.get("model") else ""
        out.append(f"    task{model}: {t['task']}")
        for e in t.get("rejected") or []:   # WP P round 4: every error of the rejected answer, never only the first
            out.append(f"      rejected: {e}")
        for e in t.get("earlier") or []:   # R5: earlier rejections of this answer, still binding
            out.append(f"      rejected earlier (do not bring back): {e}")
        if t.get("previous"):
            out.append(f"      previous answer: {t['previous']} (start from it; fix only what is rejected)")
        out.append(f"      subagent prompt: Read the task file {t['task']} and do exactly what it says. "
                   f"Write only the answer JSON file it names ({t['answer']}). Answer from the task alone: do not "
                   "run, copy or dry-run the pipeline.")
    out.append(f"    agent: {ANSWER_AGENT} (tools Read + Write only, .claude/agents/{ANSWER_AGENT}.md)")
    out.append("    then re-run `preprod auto`")
    return out
