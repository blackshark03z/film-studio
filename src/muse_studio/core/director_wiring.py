"""3B wiring of the T5 director pass: run point, `beats.directed.json`, frozen beats, reports, preflight items.

Gate: `world_rules.director_pass` (story bible) or an explicit override; a missing key is OFF, so a project without the
key compiles exactly as before. Files written here:

* `beats.directed.json`   {"schema_version", "source_sha256", "inputs_sha256", "beats"}; `source_sha256` is the hash of the
  source beat list (`beats.json`) the pass ran on, `inputs_sha256` the hash of the bible / blocking fields the pass reads
  (`inputs_sha256()`). A file whose two hashes match is authoritative (resume: no re-direct); a file that no longer
  matches, or has no `inputs_sha256` (legacy), is stale and is rebuilt, never read. Both files are written atomically
  (temp file in the same folder, then `os.replace`): an interrupted write leaves the old file, never a broken one.
* `director_pass_report.json`  what the pass added / adjusted / found, or the error that stopped it.

The pass never runs twice inside one preprod `finish`: `finish` builds the directed candidate once, restages it, and
writes the files once from the final list.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import a1_fields, framing_gate
from .director_pass import LINE_SPLIT_KEY, DirectorPassConfig, run_director_pass, story_fields_enabled
from .screenplay_compiler import ScreenplayCompiler

DIRECTED_NAME = "beats.directed.json"
REPORT_NAME = "director_pass_report.json"
SCHEMA_VERSION = 1
KEY = ScreenplayCompiler.DIRECTOR_PASS_KEY


class DirectorPassError(ValueError):
    """The merge / director pass could not produce a beat list: the caller reports an error, never a silent fallback."""


def enabled(bible: Mapping[str, Any], override: Optional[bool] = None) -> bool:
    if override is not None:
        return bool(override)
    return bool(((bible or {}).get("world_rules") or {}).get(KEY))


def beats_sha256(beats: Sequence[Mapping[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(list(beats), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _pick(items: Any, keys: Sequence[str]) -> List[Dict[str, Any]]:
    return [{k: i[k] for k in keys if k in i} for i in (items if isinstance(items, list) else []) if isinstance(i, Mapping)]


def _mark_sides(marks: Any) -> Dict[str, str]:
    """`{character id: "left" | "right"}` of authored marks, normalised the way `blocking.resolve` does (a mark without a
    valid side is dropped). The pass reads only the side of a mark (never depth / at)."""
    from . import blocking
    out: Dict[str, str] = {}
    for cid, m in (marks.items() if isinstance(marks, Mapping) else []):
        nm = blocking._norm_mark(m)
        if nm:
            out[str(cid)] = nm["side"]
    return out


def inputs_sha256(bible: Optional[Mapping[str, Any]]) -> str:
    """Hash of the story-bible fields `run_director_pass` reads (a field it does not read never changes the hash).

    Always read: character `id` / `name` / `axis_gaze` (the pass via blocking, preprod restage always); location `id` /
    `name` / `look_verbatim` / `lighting_mood`; `props_ledger` `id` / `name` / `keywords` / `state_tracking`;
    `world_rules.muse_request_10s` (fill trims). Read only when `world_rules.blocking_v1` is JSON true:
    `scene_blocking` per scene `present` (who is in the scene at a beat) and the `side` of each authored mark (the
    off-frame addressee's side). Read only when `world_rules.location_graph_v1` is JSON true: the whole
    `location_graph` block (travel fills). Read only when `world_rules.persona_v1` is JSON true: character `traits` /
    `emotion_line` / `reaction_rules`; `world_rules.addressee_v1` is hashed as a flag only. Read only when
    `world_rules.scene_turn_v1` is JSON true: the flag itself (no bible
    field: the turn is read from the beats). Read only when `world_rules.chain_fill_v1` is JSON true: the flag itself (the
    fills read `props_ledger`, already hashed above). Read only when `world_rules.line_split_v1` is JSON true: the flag
    itself (the split reads the beats, the cast and the blocking presence, hashed already). Read only when
    `world_rules.a1_fields_v1` is JSON true: the flag itself (the story fields live in the beats). Not hashed: mark `depth` / `at` and location `set_facts` (they only shape the mark text
    the pass never reads). Per-beat `blocking` / `contract` live in the beats and are covered by `source_sha256`."""
    b = bible if isinstance(bible, Mapping) else {}
    rules = b.get("world_rules") if isinstance(b.get("world_rules"), Mapping) else {}
    blocking = rules.get("blocking_v1") is True
    proj: Dict[str, Any] = {
        "blocking_v1": blocking, "request_10s": bool(rules.get(ScreenplayCompiler.REQUEST_10S_KEY)),
        "characters": _pick(b.get("characters"), ("id", "name", "axis_gaze")),
        "locations": _pick(b.get("locations"), ("id", "name", "look_verbatim", "lighting_mood")),
        "props_ledger": _pick(b.get("props_ledger"), ("id", "name", "keywords", "state_tracking")),
    }
    if blocking:
        sb = b.get("scene_blocking") if isinstance(b.get("scene_blocking"), Mapping) else {}
        scenes: Dict[str, Any] = {}
        for k, v in sb.items():
            if not isinstance(v, Mapping):
                continue
            present = v.get("present") or []
            scenes[str(k)] = {"present": [str(c) for c in present] if isinstance(present, (list, tuple)) else str(present),
                              "marks": _mark_sides(v.get("marks"))}
        proj["scene_blocking"] = scenes
    if rules.get("location_graph_v1") is True:   # the travel fills read the whole map block (location_graph.load)
        proj["location_graph_v1"] = True
        proj["location_graph"] = b.get("location_graph")
    if rules.get("persona_v1") is True:   # reaction_rules / emotion_line / traits shape the listener fills and reactions
        proj["persona_v1"] = True
        proj["persona"] = _pick(b.get("characters"), ("id", "traits", "emotion_line", "reaction_rules"))
    if rules.get("addressee_v1") is True:   # the pass warns ADDRESSEE_AMBIGUOUS only with the flag on
        proj["addressee_v1"] = True
    if rules.get("scene_turn_v1") is True:   # the turn framing + reaction fill read no bible field, only the flag
        proj["scene_turn_v1"] = True
    if rules.get("craft_s2_v1") is True:
        proj["craft_s2_v1"] = True
    if rules.get("chain_fill_v1") is True:   # the chain fills read the beats and `props_ledger`, both hashed already
        proj["chain_fill_v1"] = True
    if rules.get("line_split_v1") is True:   # the long-line split
        proj["line_split_v1"] = True
    if rules.get("a1_fields_v1") is True:   # inserted shots and the report carry the scene's story fields
        proj["a1_fields_v1"] = True
    return hashlib.sha256(json.dumps(proj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _atomic_write(path: Path, text: str) -> None:
    """Write `text` to `path` through a temp file in the same folder + `os.replace`: a cut write leaves the old file."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------------- frozen beats


def _takes_shot_ids(project_dir: Path) -> List[str]:
    """Shot ids with a take recorded in `qc_audit_report.json` (passed clips, per-shot QC, render fingerprints)."""
    rep = _read_json(Path(project_dir) / "qc_audit_report.json")
    if not isinstance(rep, dict):
        return []
    ids = set()
    for key in ("passed_clips", "per_shot_qc", "render_fingerprints"):
        value = rep.get(key)
        if isinstance(value, dict):
            ids.update(str(k) for k in value)
    return sorted(ids)


_NO_MANIFEST = "no shots_manifest.json maps them to beats"


def _unmapped(frozen: Mapping[str, str]) -> bool:
    """True when `frozen` was built without knowing which beats the stills / takes belong to (every beat is frozen)."""
    return any(_NO_MANIFEST in why or "cannot be mapped" in why for why in frozen.values())


def frozen_beat_ids(project_dir: Path, beats: Sequence[Mapping[str, Any]] = ()) -> Dict[str, str]:
    """`{beat_id: why}` of beats that already have an approved still or a take: the pass never re-frames them and the
    merge never folds them. (a) stills: `framing_gate.frozen_beats` (keyframes_index.json mapped through the manifest,
    every beat when stills exist but no manifest maps them); (b) takes recorded in `qc_audit_report.json`, mapped to
    beats through the manifest or the beats' own `shot_id`, every beat when a take cannot be mapped. When stills / takes
    cannot be mapped to beats, the fills of the previous directed file are frozen too (a fill is a beat with a shot)."""
    project_dir = Path(project_dir)
    out: Dict[str, str] = dict(framing_gate.frozen_beats(project_dir, beats))
    prev_fills = [b for b in previous_directed(project_dir) if (b.get("director_pass") or {}).get("inserted")]
    takes = _takes_shot_ids(project_dir)
    # a fill's own still / take, by its own shot id or beat id: frozen whatever the manifest covers and whatever reason
    # a source beat already carries (invariant: a fill with a still or a take is never dropped by a rebuild)
    idx = framing_gate.keyframe_index(project_dir)
    for b in prev_fills:
        bid = str(b.get("beat_id"))
        for key in (str(b.get("shot_id") or ""), bid):
            if key and key in idx:
                out.setdefault(bid, f"fill still bound to {key}")
                break
            if key and key in takes:
                out.setdefault(bid, f"take recorded for {key}")
                break
    if takes:
        man = _read_json(project_dir / "shots_manifest.json")
        shots = man.get("shots") if isinstance(man, dict) else man
        by_shot: Dict[str, str] = {}
        for s in shots or []:
            if isinstance(s, dict) and s.get("shot_id") and s.get("beat_id"):
                by_shot[str(s["shot_id"])] = str(s["beat_id"])
        for b in list(beats) + prev_fills:
            if isinstance(b, Mapping) and b.get("shot_id") and b.get("beat_id"):
                by_shot.setdefault(str(b["shot_id"]), str(b["beat_id"]))
        for sid in takes:
            bid = by_shot.get(sid)
            if bid:
                why = f"take recorded for {sid}"
                out[bid] = f"{out[bid]}; {why}" if bid in out and not _has_take(out[bid]) else out.get(bid, why)
            else:
                why = f"take for {sid} cannot be mapped to a beat"
                for b in beats:
                    if isinstance(b, Mapping) and b.get("beat_id"):
                        bid = str(b["beat_id"])
                        out[bid] = f"{out[bid]}; {why}" if bid in out else why   # keep the marker next to a still reason
    if _unmapped(out):
        for bid in _fills_of(prev_fills):
            out.setdefault(bid, "fill kept: stills / takes exist but cannot be mapped to beats")
    return out


def _has_take(why: str) -> bool:
    """A `frozen_beat_ids` reason that names a take (recorded for the beat, or one that cannot be mapped to a beat)."""
    return "take recorded for " in why or "take for " in why


# ---------------------------------------------------------------------------------------------------- the pass


def config_for(bible: Mapping[str, Any], frozen: Sequence[str] = ()) -> DirectorPassConfig:
    request_10s = bool(((bible or {}).get("world_rules") or {}).get(ScreenplayCompiler.REQUEST_10S_KEY))
    kw = {"frozen_beat_ids": frozenset(frozen)}
    return DirectorPassConfig.for_request_10s(**kw) if request_10s else DirectorPassConfig(**kw)


def previous_directed(project_dir: Path) -> List[Dict[str, Any]]:
    """The beats of an existing `beats.directed.json` (any freshness), [] when there is none."""
    doc = _read_json(Path(project_dir) / DIRECTED_NAME)
    return [b for b in (doc.get("beats") if isinstance(doc, dict) else None) or [] if isinstance(b, dict)]


def previous_for_rebuild(project_dir: Path, source_beats: Sequence[Mapping[str, Any]],
                         frozen: Mapping[str, str]) -> List[Dict[str, Any]]:
    """`previous_directed`, but a file that exists and cannot be read is an error when approved fills may be in it (a
    any frozen beat: stills / takes exist): re-directing them from the
    sources would change shots that already have a still. Delete the file only to accept that."""
    path = Path(project_dir) / DIRECTED_NAME
    if path.is_file():
        doc = _read_json(path)
        if not isinstance(doc, dict) or not isinstance(doc.get("beats"), list):
            if frozen:   # fills cannot be told apart from the sources without the file: be conservative
                raise DirectorPassError(
                    f"{DIRECTED_NAME} is unreadable and approved stills / takes exist: its fills cannot be kept; "
                    f"restore the file (or delete it to accept re-directing the fills)")
    return previous_directed(project_dir)


def source_unchanged(project_dir: Path, source_beats: Sequence[Mapping[str, Any]]) -> bool:
    """The existing `beats.directed.json` was built from these very source beats (only the bible / flags changed)."""
    doc = _read_json(Path(project_dir) / DIRECTED_NAME)
    return isinstance(doc, dict) and doc.get("source_sha256") == beats_sha256(source_beats)


FILL_KEPT = "DIRECTOR_FILL_KEPT"


def _scene_cast(bible: Mapping[str, Any], beat: Mapping[str, Any]) -> set:
    """Who may be on screen at `beat`: its own cast plus the authored `scene_blocking` cast of its scene."""
    cast = {str(c) for c in beat.get("characters_present") or []}
    sb = (bible or {}).get("scene_blocking")
    if isinstance(sb, Mapping):
        for key in (beat.get("authored_scene_id"), beat.get("scene_id")):
            got = sb.get(str(key or "").strip())
            if isinstance(got, Mapping):
                cast |= {str(c) for c in got.get("present") or []}
                break
    return cast


def _keep_lost_fills(beats: List[Dict[str, Any]], previous: Sequence[Mapping[str, Any]], lost: Sequence[str],
                     frozen: Mapping[str, str], bible: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Put each approved fill the rebuilt pass no longer plans back next to its anchor, on the side it had (a `before`
    fill right before the next previous beat that survived, an `after` fill right after the previous one that did).
    Returns (kept rows, fills that cannot be kept: a line-split part, an anchor that is gone, or a fill that shows a
    character who is no longer in the anchor's scene)."""
    prev_ids = [str(b.get("beat_id")) for b in previous]
    by_id = {str(b.get("beat_id")): b for b in previous}
    kept: List[Dict[str, Any]] = []
    refused: List[str] = []
    for fid in lost:
        old = by_id[fid]
        mark = old.get("director_pass") or {}
        side = _side_of_anchor(previous, fid)
        ids = [str(b.get("beat_id")) for b in beats]
        anchor = fid.split("__dp_", 1)[0]
        if (mark.get("class") == "line_split" or side is None or anchor not in ids
                or not {str(c) for c in old.get("characters_present") or []} <= _scene_cast(bible, beats[ids.index(anchor)])):
            refused.append(fid)
            continue
        i = prev_ids.index(fid)
        if side == "before":
            nxt = next(p for p in prev_ids[i + 1:] if p in ids)   # at the latest the anchor itself
            at = ids.index(nxt)
        else:
            back = next(p for p in reversed(prev_ids[:i]) if p in ids)   # at the earliest the anchor itself
            at = ids.index(back) + 1
        beats.insert(at, copy.deepcopy(dict(old)))
        kept.append({"code": FILL_KEPT, "beat_id": fid, "class": mark.get("class"), "anchor_beat_id": anchor,
                     "detail": f"{fid} ({mark.get('class') or 'fill'} {side} {anchor}) is no longer planned by the "
                               f"rebuilt director pass but {frozen.get(fid) or 'has a still or take'}: kept verbatim. "
                               f"Remove its still / take and recompile to accept the new plan"})
    return kept, refused


def _lost_fill_error(previous: Sequence[Mapping[str, Any]], lost: Sequence[str], frozen: Mapping[str, str],
                     source_same: bool) -> str:
    by_id = {str(b.get("beat_id")): b for b in previous}
    rows = []
    for fid in lost:
        mark = by_id.get(fid, {}).get("director_pass") or {}
        side = _side_of_anchor(previous, fid) or "next to"
        rows.append(f"{fid} ({mark.get('class') or 'fill'} {side} {fid.split('__dp_', 1)[0]}; "
                    f"{frozen.get(fid) or 'still or take'})")
    why = ("beats.json is unchanged since beats.directed.json was built, so the story bible / world_rules changed what "
           "the pass plans; turn the changed flag(s) back off for this project, or re-author: " if source_same else
           "beats.json changed since beats.directed.json was built; restore the source beats, or re-author: ")
    return (f"the rebuilt director pass drops fill(s) that already have a still or take: {list(lost)}; "
            f"{'; '.join(rows)}. {why}remove the still / take of each listed fill (assets/keyframes/"
            f"keyframes_index.json, qc_audit_report.json) and recompile, then redraw the shots around it")


def direct(bible: Dict[str, Any], source_beats: List[Dict[str, Any]], frozen: Mapping[str, str],
           previous: Sequence[Mapping[str, Any]] = (), source_same: bool = False) -> Dict[str, Any]:
    """Run the pass on `source_beats`; returns the pass report with `source_sha256`. Failures raise DirectorPassError.

    `previous` = the beats of an earlier directed file. A frozen beat (approved still or take) enters the pass as it was
    directed then, so a rebuild never changes the framing its still was drawn for, and a frozen fill that the rebuilt
    list would drop is an error (the rebuild would orphan an approved shot). `source_same` (the previous file was built
    from these source beats: only the bible / flags changed, e.g. scene_boundary_v1 turned on for a project with stills)
    keeps such a fill verbatim next to its anchor instead, reported as a DIRECTOR_FILL_KEPT finding; a line-split part, a
    fill whose anchor is gone or one showing a character no longer in the scene is still an error naming what to re-author."""
    prev = {str(b.get("beat_id")): b for b in previous if not (b.get("director_pass") or {}).get("inserted")}
    inp = [prev[str(b.get("beat_id"))] if str(b.get("beat_id")) in frozen and str(b.get("beat_id")) in prev else b
           for b in source_beats]
    story = story_fields_enabled(bible)
    if story:   # a1_fields_v1: a frozen beat keeps its staging, never old story fields
        inp = a1_fields.refresh_frozen(inp, source_beats)
    try:
        cfg = config_for(bible, list(frozen))
        cfg.take_beat_ids = frozenset(b for b, why in frozen.items() if _has_take(why))
        report = run_director_pass(inp, bible, cfg)
    except Exception as exc:  # noqa: BLE001 - any failure is an error for the caller, never a PASS
        raise DirectorPassError(f"director pass failed: {type(exc).__name__}: {exc}") from exc
    kept = {str(b.get("beat_id")) for b in report["beats"]}
    lost = [bid for bid in _fills_of(previous) if bid in frozen and bid not in kept]
    kept_rows: List[Dict[str, Any]] = []
    if lost and source_same:
        kept_rows, lost = _keep_lost_fills(report["beats"], previous, lost, frozen, bible)
    if lost:
        raise DirectorPassError(_lost_fill_error(previous, lost, frozen, source_same))
    # a beat with a take keeps the words it was shot with: a split head that comes back with other words (the budget
    # changed) is an error, never a silent re-split
    new_by_id = {str(b.get("beat_id")): b for b in report["beats"]}
    resplit = sorted(bid for bid in cfg.take_beat_ids if (old := prev.get(bid)) and old.get(LINE_SPLIT_KEY)
                     and new_by_id.get(bid, {}).get("dialogue") != old.get("dialogue"))
    if resplit:
        raise DirectorPassError(
            f"the rebuilt director pass re-splits the line of beat(s) that already have a take: {resplit}; "
            f"restore the source beats or approve the change")
    # a frozen fill is the approved shot: keep the previous one verbatim, never the regenerated one (same id, new content)
    kept_fill = {str(b.get("beat_id")): b for b in previous
                 if (b.get("director_pass") or {}).get("inserted") and str(b.get("beat_id")) in frozen}
    rules = (bible or {}).get("world_rules") or {}
    new_fill_flag = any(rules.get(k) is True for k in ("scene_turn_v1", "chain_fill_v1", "line_split_v1", "craft_s2_v1"))
    # a split fill carries words: the approved one must still be the same part of the line, or words repeat / go missing
    reworded = [fid for b in report["beats"] if (fid := str(b.get("beat_id"))) in kept_fill
                and any(kept_fill[fid].get(k) != b.get(k) for k in ("dialogue", "speaker", "on_camera_listener"))
                and (kept_fill[fid].get("director_pass") or {}).get("class") == "line_split"]
    if reworded:
        raise DirectorPassError(
            f"the rebuilt director pass splits the line differently from approved shot(s): {reworded}; "
            f"restore the source beats or approve the change")

    def approved(b: Dict[str, Any]) -> Dict[str, Any]:
        old = copy.deepcopy(kept_fill[str(b.get("beat_id"))])
        if new_fill_flag:   # a new fill may now sit before it: a stale `order` would repeat another beat's
            old["order"] = b.get("order")
        return old

    report["beats"] = [approved(b) if str(b.get("beat_id")) in kept_fill else b for b in report["beats"]]
    if kept_rows:   # a kept fill shifted the positions after it: `order` is the position (director_pass._merge)
        for n, b in enumerate(report["beats"], 1):
            b["order"] = n
        report["kept_fills"] = [{k: r[k] for k in ("beat_id", "class", "anchor_beat_id")} for r in kept_rows]
        report["findings_after"] = list(report.get("findings_after") or []) + [
            {"code": r["code"], "beat_id": r["beat_id"], "detail": r["detail"]} for r in kept_rows]
    if story:
        a1_fields.inherit_fills(report["beats"])
    moved = [fid for fid in kept_fill
             if (old_side := _side_of_anchor(previous, fid)) and _side_of_anchor(report["beats"], fid) not in (None, old_side)]
    if moved:   # the same id now names another editorial slot (e.g. a reaction moved before its own line)
        raise DirectorPassError(
            f"the rebuilt director pass moves approved fill(s) to the other side of their source beat: {moved}; "
            f"restore the source beats or approve the change")
    report["source_sha256"] = beats_sha256(source_beats)
    report["inputs_sha256"] = inputs_sha256(bible)
    report["frozen_beat_ids"] = sorted(frozen)
    return report


def _side_of_anchor(beats: Sequence[Mapping[str, Any]], fill_id: str) -> Optional[str]:
    """`before` / `after`: where fill `fill_id` sits relative to its source beat (the id part before `__dp_`)."""
    ids = [str(b.get("beat_id")) for b in beats]
    anchor = fill_id.split("__dp_", 1)[0]
    if fill_id not in ids or anchor == fill_id or anchor not in ids:
        return None
    return "before" if ids.index(fill_id) < ids.index(anchor) else "after"


def _fills_of(beats: Sequence[Mapping[str, Any]]) -> List[str]:
    return [str(b.get("beat_id")) for b in beats if (b.get("director_pass") or {}).get("inserted")]


def write_directed(project_dir: Path, directed: Sequence[Mapping[str, Any]], pass_report: Mapping[str, Any]) -> None:
    """Write `beats.directed.json` and `director_pass_report.json` from the FINAL directed list."""
    project_dir = Path(project_dir)
    # report first: a write cut between the two leaves a directed file that is stale by its own hash, never a fresh
    # file next to a report of another input set
    slim = {k: v for k, v in pass_report.items() if k != "beats"}
    slim["beats_after"] = len(directed)
    _atomic_write(project_dir / REPORT_NAME, json.dumps(slim, indent=2, ensure_ascii=False))
    _atomic_write(project_dir / DIRECTED_NAME, json.dumps({
        "schema_version": SCHEMA_VERSION, "source_sha256": pass_report["source_sha256"],
        "inputs_sha256": pass_report.get("inputs_sha256"), "beats": list(directed)},
        indent=2, ensure_ascii=False))


def write_error(project_dir: Path, message: str, source_sha256: Optional[str] = None) -> None:
    _atomic_write(Path(project_dir) / REPORT_NAME, json.dumps(
        {"schema_version": SCHEMA_VERSION, "error": message, "source_sha256": source_sha256},
        indent=2, ensure_ascii=False))


def read_directed(project_dir: Path, source_beats: Sequence[Mapping[str, Any]],
                  bible: Optional[Mapping[str, Any]]) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """(beats, state): state is `fresh` (source beats AND the bible / blocking inputs match: authoritative), `stale`,
    `missing` or `unreadable`. A file written before `inputs_sha256` existed is stale once, then rewritten."""
    path = Path(project_dir) / DIRECTED_NAME
    if not path.is_file():
        return None, "missing"
    doc = _read_json(path)
    if not isinstance(doc, dict) or not isinstance(doc.get("beats"), list):
        return None, "unreadable"
    if doc.get("source_sha256") != beats_sha256(source_beats) or doc.get("inputs_sha256") != inputs_sha256(bible):
        return None, "stale"
    return [b for b in doc["beats"] if isinstance(b, dict)], "fresh"


def report_matches(project_dir: Path, source_beats: Sequence[Mapping[str, Any]],
                   bible: Optional[Mapping[str, Any]]) -> bool:
    """The saved `director_pass_report.json` is the report of THIS directed file: no error, same source and inputs
    hashes (the same rule `preprod.finish` applies before it resumes)."""
    rep = _read_json(Path(project_dir) / REPORT_NAME)
    return (isinstance(rep, dict) and not rep.get("error") and rep.get("source_sha256") == beats_sha256(source_beats)
            and rep.get("inputs_sha256") == inputs_sha256(bible))


def _restamp_report(project_dir: Path, directed: Sequence[Mapping[str, Any]],
                    source_beats: Sequence[Mapping[str, Any]], bible: Optional[Mapping[str, Any]]) -> None:
    """The directed file is fresh but its report is not (an error left by a refused rebuild of other inputs, or the
    report of another input set): rewrite the report for THIS file, atomically, so a stale error stops blocking
    preflight. Fields of a valid-looking old report (findings) are kept, the error and the hashes are replaced."""
    old = _read_json(Path(project_dir) / REPORT_NAME)
    slim = {k: v for k, v in old.items() if k != "error"} if isinstance(old, dict) else {}
    slim.update({"schema_version": SCHEMA_VERSION, "source_sha256": beats_sha256(source_beats),
                 "inputs_sha256": inputs_sha256(bible), "beats_after": len(directed)})
    _atomic_write(Path(project_dir) / REPORT_NAME, json.dumps(slim, indent=2, ensure_ascii=False))


def resolve(project_dir: Path, bible: Dict[str, Any], source_beats: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """The beat list a compile of `project_dir` uses when the director pass is on.

    A fresh `beats.directed.json` wins untouched (resume; only a report that does not match it is rewritten). Otherwise the pass runs once on `source_beats` with the frozen
    beats protected (they keep the framing they were directed to) and the files are written; a rebuild that would drop an
    approved fill is an error."""
    project_dir = Path(project_dir)
    directed, state = read_directed(project_dir, source_beats, bible)
    if directed is not None:
        from . import stale_lock
        if stale_lock.outdated(project_dir, bible, source_beats):   # D33, flag on: a beat that was unlocked is rebuilt
            directed, state = None, "unlocked"
    if directed is not None:
        if not report_matches(project_dir, source_beats, bible):
            _restamp_report(project_dir, directed, source_beats, bible)
        return directed, {"state": "resumed"}
    frozen = frozen_beat_ids(project_dir, source_beats)
    try:
        report = direct(bible, source_beats, frozen, previous_for_rebuild(project_dir, source_beats, frozen),
                        source_same=source_unchanged(project_dir, source_beats))
    except DirectorPassError as exc:
        write_error(project_dir, str(exc), beats_sha256(source_beats))
        raise
    write_directed(project_dir, report["beats"], report)
    return report["beats"], {"state": ("built" if state in ("missing", "unreadable") else
                                       "rebuilt_unlocked" if state == "unlocked" else "rebuilt_stale"),
                             "added": len(report.get("added") or [])}


def copy_lead_face_flags(shots: List[Dict[str, Any]], beats: Sequence[Mapping[str, Any]]) -> None:
    """Copy `lead_face_required` TOGETHER with its `framing_gate` provenance from the source beat onto the compiled shot
    (the compiler drops both). Without the provenance a machine-written false reads as authored (framing_gate.assess).
    A value the shot already carries is kept."""
    by_id = {str(b.get("beat_id")): b for b in beats if isinstance(b, Mapping) and b.get("beat_id")}
    for s in shots:
        b = by_id.get(str(s.get("beat_id")))
        if b is None or "lead_face_required" in s or not isinstance(b.get("lead_face_required"), bool):
            continue
        s["lead_face_required"] = b["lead_face_required"]
        if isinstance(b.get("framing_gate"), Mapping):
            s["framing_gate"] = dict(b["framing_gate"])


# ---------------------------------------------------------------------------------------------------- preflight


def preflight_items(project_dir: Path, bible: Optional[Mapping[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(HARD errors, WARN strings) for a project with the director pass on: pending or failed work is an error, the
    pass's `findings_after` are warnings (CHAIN_* and SCREEN_DIRECTION_FLIP block nothing). Empty for any other project."""
    project_dir = Path(project_dir)
    errors: List[Dict[str, Any]] = []
    warnings: List[str] = []
    rules = (bible or {}).get("world_rules") or {}

    def err(code: str, text: str) -> None:
        errors.append({"shot_id": code, "severity": "HARD", "error": f"{code}: {text}"})

    from . import beat_merge
    mrep = _read_json(project_dir / beat_merge.REPORT_NAME) if beat_merge.enabled(bible or {}) else None
    if beat_merge.enabled(bible or {}):
        if not isinstance(mrep, dict):
            err("BEAT_MERGE_PENDING", f"world_rules.beat_merge_v2 is on but {beat_merge.REPORT_NAME} is missing")
        elif mrep.get("error"):
            err("BEAT_MERGE_FAILED", str(mrep["error"]))
    if not rules.get(KEY):
        return errors, warnings
    report = _read_json(project_dir / REPORT_NAME)
    if isinstance(report, dict) and report.get("error"):
        err("DIRECTOR_PASS_FAILED", str(report["error"]))
        return errors, warnings
    src = _read_json(project_dir / "beats.json")
    src_beats = (src.get("beats") if isinstance(src, dict) else src) if src is not None else None
    if isinstance(src_beats, list):
        _, state = read_directed(project_dir, src_beats, bible)
        if state != "fresh":
            err("DIRECTOR_PASS_PENDING", f"world_rules.director_pass is on but {DIRECTED_NAME} is {state} for beats.json "
                f"(run compile)")
        else:
            from . import stale_lock
            for row in stale_lock.check(project_dir, src_beats) if stale_lock.enabled(bible) else ():
                if row["why"]:
                    err(stale_lock.CODE, stale_lock.message(row))
                else:
                    err("DIRECTOR_PASS_PENDING", f"{row['beat_id']} changed ({', '.join(row['fields'])}) since "
                        f"{DIRECTED_NAME} was built and is not locked (run compile)")
    findings = (report.get("findings_after") if isinstance(report, dict) else None) or []
    for f in findings:
        warnings.append(f"{f.get('code')}: {f.get('detail')} [{f.get('beat_id') or '-'}]")
    return errors, warnings
