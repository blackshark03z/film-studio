"""D33: a beat locked by a still must not keep stale staging silently (`world_rules.stale_lock_v1`, JSON true only).

The director pass keeps a frozen beat (approved still or take) exactly as it was directed then
(`director_wiring.direct`). When the source beat is edited afterwards, `beats.directed.json` still holds the old
staging and every later compile and review reports success. With the flag on:

* :func:`check` lists every source beat whose directed copy no longer comes from it;
* compile, preflight, `preprod finish` and `preprod review` report each frozen one as HARD `STALE_LOCKED_BEAT`;
* :func:`unlock` (`cli unlock-stale <P> --apply`) is the only sanctioned fix: it drops the still binding of exactly
  those beats, moves the old stills to `assets/keyframes_unlocked/<stamp>/` (nothing is deleted) and logs it. The next
  compile then rebuilds those beats from the source; the still is redrawn (or re-verified) and stamped again through
  `keyframe_bindings`;
* a directed file that keeps an UNLOCKED beat which differs from its source is rebuilt, never resumed.

A beat with a recorded take is never unlocked. Flag off: nothing here runs.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

try:
    from . import director_wiring, keyframe_bindings
    from .film_ledger_lock import film_ledger_lock
except ImportError:  # pragma: no cover - legacy flat import path
    from core import director_wiring, keyframe_bindings
    from core.film_ledger_lock import film_ledger_lock

KEY = "stale_lock_v1"
CODE = "STALE_LOCKED_BEAT"
ARCHIVE_DIR = "keyframes_unlocked"          # under assets/, outside assets/keyframes (has_keyframes scans that tree)
LOG_NAME = "unlock_log.json"
REMEDY = ("run `cli unlock-stale <project> --apply`, compile again, then redraw (or re-verify and re-stamp) the still")

_RESTAGE_FIELDS = ("action_summary", "opening_state", "framing", "staging")
_PIPELINE_KEYS = ("director_pass", "order", "restage_from", "restage_note")
_ADJUSTED_FIELDS = ("framing", "characters_present")   # director_pass.adjusted fields the pass writes on a directed copy


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(KEY) is True


def carry_flag(project_dir: Path, bible: Dict[str, Any]) -> None:
    """Keep an Owner-set `world_rules.stale_lock_v1: true` of the project's existing story_bible.json when preprod rebuilds
    the bible from the answers (as `beat_merge.carry_flag` does for its flag). Never turns the flag on."""
    old = director_wiring._read_json(Path(project_dir) / "story_bible.json")
    if enabled(old if isinstance(old, dict) else None):
        bible.setdefault("world_rules", {})[KEY] = True


# ------------------------------------------------------------------------------------------------ detection
def changed_fields(directed: Mapping[str, Any], source: Mapping[str, Any]) -> List[str]:
    """Fields of the source beat that `directed` was not built from. What the pipeline itself writes on a directed copy
    is undone first: director framing / lens / `lead_face_required` marks, a RED restage made on the directed copy only,
    `order`, and the derived `generability` annotation."""
    d = json.loads(json.dumps(dict(directed)))
    s = json.loads(json.dumps(dict(source)))

    def strip(x: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in x.items() if k not in _PIPELINE_KEYS and v is not None}

    if "generability" not in s:
        d.pop("generability", None)
    if strip(d) == strip(s):
        return []
    restaged = d.get("restage_from") or []
    n = len(s.get("restage_from") or [])
    if len(restaged) > n:   # restaged on the directed copy only: back to what that restage started from
        for k, v in restaged[n].items():
            if k in _RESTAGE_FIELDS:
                if v is None:
                    d.pop(k, None)
                else:
                    d[k] = v
    reverted: Set[str] = set()
    for a in (d.get("director_pass") or {}).get("adjusted") or []:   # the pass records the first value of each field
        field = a.get("field")
        if field not in _ADJUSTED_FIELDS or field in reverted:
            continue
        reverted.add(field)
        if a.get("before") is None:
            d.pop(field, None)
        else:
            d[field] = a["before"]
    if "framing" in reverted:
        # lens_mm is set together with the framing and the pass does not record the old value, so a lens edit on such a
        # beat cannot be told from the pass's own lens (a beat the pass did not touch compares its lens normally)
        d.pop("lens_mm", None)
        s.pop("lens_mm", None)
    if "lead_face_required" not in s and d.get("lead_face_required") is False:
        d.pop("lead_face_required")
    d, s = strip(d), strip(s)
    return sorted(k for k in set(d) | set(s) if d.get(k) != s.get(k))


def source_beats(project_dir: Path, beats_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The source beat list a compile reads: `beats_path`, else `beats.json`, else the first `*beats*.json` with beats."""
    project_dir = Path(project_dir)
    if beats_path:
        candidates = [Path(beats_path)]
    elif (project_dir / "beats.json").is_file():
        candidates = [project_dir / "beats.json"]
    else:
        candidates = sorted(project_dir.glob("*beats*.json"))
    for path in candidates:
        if path.name == director_wiring.DIRECTED_NAME:
            continue
        data = director_wiring._read_json(path)
        beats = data.get("beats") if isinstance(data, dict) else data
        if isinstance(beats, list) and beats:
            return [b for b in beats if isinstance(b, dict)]
    return []


def check(project_dir: Path, beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """``[{beat_id, fields, why}]`` for every source beat the saved directed file was not built from, in source order.
    ``why`` is the reason the beat is frozen, None for an unlocked beat (the next compile rebuilds it)."""
    project_dir = Path(project_dir)
    previous = {str(b.get("beat_id")): b for b in director_wiring.previous_directed(project_dir)
                if not (b.get("director_pass") or {}).get("inserted")}
    if not previous:
        return []
    frozen = director_wiring.frozen_beat_ids(project_dir, beats)
    out: List[Dict[str, Any]] = []
    for b in beats:
        bid = str(b.get("beat_id"))
        if bid not in previous:
            continue
        fields = changed_fields(previous[bid], b)
        if fields:
            out.append({"beat_id": bid, "fields": fields, "why": frozen.get(bid)})
    return out


def locked(project_dir: Path, bible: Optional[Mapping[str, Any]],
           beats: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The stale beats that are still frozen ([] with the flag off or the director pass off)."""
    if not enabled(bible):
        return []
    return [r for r in check(project_dir, beats) if r["why"]]


def outdated(project_dir: Path, bible: Optional[Mapping[str, Any]],
             beats: Sequence[Mapping[str, Any]]) -> List[str]:
    """Unlocked beats the saved directed file no longer matches: that file must be rebuilt, not resumed."""
    if not enabled(bible):
        return []
    return [r["beat_id"] for r in check(project_dir, beats) if not r["why"]]


def compile_rows(project_dir: Path, beats_path: Optional[Path] = None,
                 director_pass: Optional[bool] = None) -> List[Dict[str, Any]]:
    """The locked stale beats a compile of `project_dir` just kept ([] unless the flag and the director pass are on)."""
    project_dir = Path(project_dir)
    bible = director_wiring._read_json(project_dir / "story_bible.json")
    if not isinstance(bible, dict) or not enabled(bible) or not director_wiring.enabled(bible, director_pass):
        return []
    return locked(project_dir, bible, source_beats(project_dir, beats_path))


def message(row: Mapping[str, Any]) -> str:
    return (f"{row['beat_id']} is locked ({row['why']}) but its source changed ({', '.join(row['fields'])}): the "
            f"compiled shot keeps the OLD staging; {REMEDY}")


# --------------------------------------------------------------------------------------------------- unlock
def _take_beats(project_dir: Path, shots: Sequence[Mapping[str, Any]],
                beats: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    """``{beat_id: shot id}`` of beats with a recorded take; ``{"*": shot id}`` when a take cannot be mapped."""
    by_shot = {str(s.get("shot_id")): str(s.get("beat_id")) for s in shots if s.get("shot_id") and s.get("beat_id")}
    for b in list(beats) + director_wiring.previous_directed(project_dir):
        if b.get("shot_id") and b.get("beat_id"):
            by_shot.setdefault(str(b["shot_id"]), str(b["beat_id"]))
    return {by_shot.get(sid, "*"): sid for sid in director_wiring._takes_shot_ids(project_dir)}


def _still_path(project_dir: Path, value: Any) -> Path:
    p = Path(str(value))
    return (p if p.is_absolute() else project_dir / p).resolve()


def unlock(project_dir: Path, beat_ids: Optional[Sequence[str]] = None, apply: bool = False,
           beats_path: Optional[Path] = None) -> Dict[str, Any]:
    """Drop the still binding of the stale locked beats (all of them, or only those in ``beat_ids``). Dry run unless
    ``apply``. Raises ValueError when the project cannot be mapped safely. Report keys: ``unlock`` (beat rows),
    ``blocked`` ({beat_id: why}), ``not_stale`` (asked for but not stale locked), ``dropped_bindings``, ``kept``
    (shots that shared a dropped binding), ``moved``, ``left_in_place``."""
    project_dir = Path(project_dir).resolve()
    bible = director_wiring._read_json(project_dir / "story_bible.json")
    if not enabled(bible):
        raise ValueError(f"world_rules.{KEY} is not true in story_bible.json")
    if not director_wiring.enabled(bible):
        raise ValueError(f"world_rules.{director_wiring.KEY} is off: there is no directed file to unlock")
    if not apply:   # a dry run writes nothing, not even the lock file
        return _unlock_locked(project_dir, bible, beat_ids, False, beats_path)
    with film_ledger_lock(project_dir):
        return _unlock_locked(project_dir, bible, beat_ids, True, beats_path)


def _unlock_locked(project_dir: Path, bible: Mapping[str, Any], beat_ids: Optional[Sequence[str]], apply: bool,
                   beats_path: Optional[Path]) -> Dict[str, Any]:
    man = director_wiring._read_json(project_dir / "shots_manifest.json")
    shots = man.get("shots") if isinstance(man, dict) else man
    shots = [s for s in shots or [] if isinstance(s, dict)]
    if not shots:
        raise ValueError("shots_manifest.json is missing or empty: stills cannot be mapped to beats (compile first)")
    beats = source_beats(project_dir, beats_path)
    stale = locked(project_dir, bible, beats)
    asked = {str(b) for b in beat_ids or []}
    if asked:
        stale_asked = [r for r in stale if r["beat_id"] in asked]
    else:
        stale_asked = stale
    takes = _take_beats(project_dir, shots, beats)
    blocked: Dict[str, str] = {}
    chosen: List[Dict[str, Any]] = []
    for r in stale_asked:
        bid = r["beat_id"]
        take = takes.get(bid) or takes.get("*")
        if take:
            blocked[bid] = f"a take is recorded for {take}: an approved take is never unlocked"
        elif not any(str(s.get("beat_id")) == bid for s in shots):
            blocked[bid] = "no manifest shot carries this beat: its still cannot be found"
        else:
            chosen.append(r)
    report: Dict[str, Any] = {"applied": False, "unlock": chosen, "blocked": blocked,
                              "not_stale": sorted(asked - {r["beat_id"] for r in stale}),
                              "dropped_bindings": [], "kept": {}, "moved": {}, "left_in_place": []}
    if not chosen:
        return report

    kf_dir = (project_dir / "assets" / "keyframes").resolve()
    index_path = kf_dir / "keyframes_index.json"
    if index_path.is_file():
        index = director_wiring._read_json(index_path)
        if not isinstance(index, dict):
            raise ValueError("keyframes_index.json is unreadable")
    else:
        raise ValueError("keyframes_index.json is missing: nothing binds these beats")
    ids = {r["beat_id"] for r in chosen}
    mine = [s for s in shots if str(s.get("beat_id")) in ids]
    others = [s for s in shots if str(s.get("beat_id")) not in ids]
    keys = {str(s["keyframe_key"]) for s in mine if s.get("keyframe_key")}
    drop = ({str(s["shot_id"]) for s in mine if s.get("shot_id")} | keys) & set(index)
    kept_index = {k: v for k, v in index.items() if k not in drop}

    def inside(path: Path) -> bool:
        return path == kf_dir or kf_dir in path.parents

    # files that must leave assets/keyframes: the dropped stills, and every `<key>.png` the keyframe step would adopt.
    # A key the edit moves the beat TO that already has a still was drawn for exactly that framing / cast / opening
    # state (the key encodes them), so reusing it is the pipeline's own key sharing, not a silent rebind of the old still.
    retire: Set[Path] = {_still_path(project_dir, index[k]) for k in drop}
    retire |= {(kf_dir / f"{k}.png").resolve() for k in keys}
    report["left_in_place"] = sorted(str(p) for p in retire if p.is_file() and not inside(p))
    retire = {p for p in retire if p.is_file() and inside(p)}

    # a shot of another beat that was bound through a dropped entry stays bound, by its own shot id
    rebind: Dict[str, str] = {}   # shot id -> keyframe key, newly bound by shot id (stamped)
    for s in others:
        sid, key = s.get("shot_id"), s.get("keyframe_key")
        if sid and key in drop and sid not in kept_index:
            kept_index[sid] = index[key]
            rebind[str(sid)] = str(key)
    # ... and an entry that stays on a retiring file gets its own copy (under a name nothing adopts)
    copies: Dict[Path, Path] = {}   # copy -> source
    repointed: Dict[str, str] = {}
    for k, v in list(kept_index.items()):
        src = _still_path(project_dir, v)
        if src not in retire:
            continue
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in k)
        dst = kf_dir / f"{safe}__kept{src.suffix}"
        n = 1
        while dst.resolve() in retire or (dst.exists() and copies.get(dst) != src):
            n += 1
            dst = kf_dir / f"{safe}__kept{n}{src.suffix}"
        copies[dst] = src
        kept_index[k] = repointed[k] = str(dst)

    report["dropped_bindings"] = sorted(drop)
    report["kept"] = {k: kept_index[k] for k in sorted(set(rebind) | set(repointed))}
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    archive = project_dir / "assets" / ARCHIVE_DIR / stamp
    if apply:
        try:
            archive.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            # A failed move preserves its evidence. A retry can share its clock tick.
            archive = Path(tempfile.mkdtemp(prefix=stamp + "_", dir=archive.parent))
    report["moved"] = {str(p): str(archive / p.relative_to(kf_dir)) for p in sorted(retire)}
    if not apply:
        return report

    shutil.copy2(index_path, archive / index_path.name)   # the bindings as they were
    sidecar = kf_dir / keyframe_bindings.SIDECAR
    had_sidecar = sidecar.is_file()
    if had_sidecar:
        shutil.copy2(sidecar, archive / sidecar.name)
    moved: List[Any] = []
    made: List[Path] = []
    try:
        for dst, src in copies.items():
            shutil.copy2(src, dst)
            made.append(dst)
        # the stills leave assets/keyframes BEFORE the bindings change: a move that fails (a viewer holds the file open
        # on Windows) is undone below and the film is exactly as it was, so the unlock can simply be run again
        for p in sorted(retire):
            target = archive / p.relative_to(kf_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(p, target)
            moved.append((p, target))
        director_wiring._atomic_write(index_path, json.dumps(kept_index, indent=2, ensure_ascii=False))
        records = keyframe_bindings.load(project_dir)
        for s in mine:
            records.pop(str(s.get("shot_id")), None)
        for k, path in repointed.items():
            if k in records:   # the record keeps the key the still was drawn under, only the file name moves
                records[k] = {**records[k], "still": path}
        if had_sidecar:
            director_wiring._atomic_write(sidecar, json.dumps(records, indent=2, ensure_ascii=False))
        for sid, key in rebind.items():
            keyframe_bindings.stamp(project_dir, sid, key, kept_index[sid])
    except BaseException:
        for p, target in reversed(moved):
            if target.is_file() and not p.exists():
                os.replace(target, p)
        director_wiring._atomic_write(index_path, (archive / index_path.name).read_text(encoding="utf-8"))
        if had_sidecar:
            director_wiring._atomic_write(sidecar, (archive / sidecar.name).read_text(encoding="utf-8"))
        elif sidecar.is_file():
            sidecar.unlink()
        for dst in made:
            if dst.is_file():
                dst.unlink()
        raise
    report["applied"] = True
    log_path = project_dir / "assets" / ARCHIVE_DIR / LOG_NAME
    log = director_wiring._read_json(log_path)
    log = log if isinstance(log, list) else []
    log.append({"at": stamp, **{k: report[k] for k in ("unlock", "blocked", "dropped_bindings", "kept", "moved",
                                                       "left_in_place")}})
    director_wiring._atomic_write(log_path, json.dumps(log, indent=2, ensure_ascii=False))
    return report
