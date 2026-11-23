"""Muse project -> AFP stills / video lane slots (P1 onboarding).

``plan``    runs the keyframe planner (``KeyframeComposer.plan_missing_*``) and records each missing design still
            (character anchor, character turnaround, location plate) in ``design_stills.json``: same prompts, same
            reference images and same target files as ``pool_runner keyframes --include-setups --include-turnarounds``.
``spec``    builds an ``afp-film lane prepare`` spec for design stills (kind=stills) or manifest shots (kind=video),
            with each slot's ``input_digest`` taken from ``design_check.render_fingerprint`` (the lane's own check),
            and the matching ``afp-film broker acquire --child`` arguments.
``promote`` copies one reviewed lane take into the design target (anchors / setups) under the film-ledger lock and
            syncs the story bible's turnaround list. It never overwrites a different image.

Nothing here sends, opens a browser or calls the broker.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

try:
    from .design_check import load_shots, render_fingerprint
    from .design_stills import DESIGN_STILLS_NAME, NAME_RE, load_design_items, validate_item
    from .film_ledger_lock import film_ledger_lock, write_design_bytes
    from .keyframe_composer import KeyframeComposer
except ImportError:  # dual-import fallback (muse_studio dir on sys.path)
    from core.design_check import load_shots, render_fingerprint
    from core.design_stills import DESIGN_STILLS_NAME, NAME_RE, load_design_items, validate_item
    from core.film_ledger_lock import film_ledger_lock, write_design_bytes
    from core.keyframe_composer import KeyframeComposer

BIBLE_NAME = "story_bible.json"
MANIFEST_NAME = "shots_manifest.json"
GROUPS = ("anchors", "plates", "turnarounds")
STILLS_MAX_SLOTS = 4
VIDEO_MAX_SLOTS = 6
MUSE_REQUESTS_PER_SLOT = 1


class LanePlanError(Exception):
    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code, self.reason = code, reason


def _read_json(path: Path, code: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LanePlanError(code, f"{path} is unreadable: {type(exc).__name__}") from None


def _relative(path: Path, project: Path, what: str) -> str:
    try:
        return Path(path).resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        raise LanePlanError("DESIGN_PATH_OUTSIDE", f"{what} {path} is outside {project}") from None


def _manifest_ids(project: Path) -> set:
    manifest = _read_json(project / MANIFEST_NAME, "MANIFEST_INVALID")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("shots"), list):
        raise LanePlanError("MANIFEST_INVALID", f"{project / MANIFEST_NAME} has no shots list")
    return {s.get("shot_id") for s in manifest["shots"] if isinstance(s, dict)}


def _planned(project: Path, bible: Dict[str, Any], group: str):
    """``(design_kind, KeyframeItem, target)`` of the planner's missing stills of one group."""
    dirs = KeyframeComposer.ensure_asset_dirs(project)
    if group == "anchors":
        targets = {KeyframeComposer._anchor_path(c["anchor_image"], dirs["anchors"]).stem:
                   KeyframeComposer._anchor_path(c["anchor_image"], dirs["anchors"])
                   for c in bible.get("characters", []) if c.get("anchor_image")}
        for item in KeyframeComposer.plan_missing_character_anchors(bible, dirs["anchors"]):
            yield "anchor", item, targets[item.kf_id]
    elif group == "turnarounds":
        for item in KeyframeComposer.plan_missing_character_turnarounds(bible, dirs["anchors"]):
            yield "turnaround", item, dirs["anchors"] / f"{item.kf_id}.png"
    elif group == "plates":
        for item in KeyframeComposer.plan_missing_location_plates(bible, dirs["setups"]):
            yield "plate", item, dirs["setups"] / f"{item.kf_id}.png"
    else:
        raise LanePlanError("USAGE", f"group must be one of {GROUPS}: {group!r}")


def plan(project: Path, groups: Sequence[str] = GROUPS) -> Dict[str, Any]:
    """Record the planner's missing design stills of ``groups`` in ``design_stills.json``. Existing items are kept; an
    item the planner lists again is replaced by its current form (prompt or refs may have changed). Turnarounds are
    planned only for characters whose anchor file exists (the planner's own rule), so they come in a second wave."""
    project = Path(project)
    bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
    if not isinstance(bible, dict):
        raise LanePlanError("BIBLE_INVALID", f"{project / BIBLE_NAME} is not an object")
    manifest_ids = _manifest_ids(project)
    try:
        items = load_design_items(project)
    except (OSError, ValueError) as exc:
        raise LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None
    planned: List[str] = []
    this_run: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        for kind, kf, target in _planned(project, bible, group):
            if not NAME_RE.match(kf.kf_id):
                raise LanePlanError("DESIGN_ID_INVALID", f"{kf.kf_id!r} is not a lane slot name")
            if kf.kf_id in manifest_ids:
                raise LanePlanError("DESIGN_ID_CONFLICT", f"{kf.kf_id} is also a manifest shot id")
            if target.suffix.lower() != ".png":
                raise LanePlanError("DESIGN_TARGET_INVALID", f"{kf.kf_id}: the design target {target} is not a .png")
            item = validate_item({
                "shot_id": kf.kf_id, "design_kind": kind, "kf_id": kf.kf_id, "compiled_prompt": kf.prompt,
                "aspect_ratio": kf.aspect_ratio,
                "extra_refs": [_relative(r, project, f"{kf.kf_id} ref") for r in kf.reference_images],
                "design_target": _relative(target, project, f"{kf.kf_id} target")})
            if item["shot_id"] in this_run and this_run[item["shot_id"]] != item:
                raise LanePlanError("DESIGN_ID_CONFLICT", f"{item['shot_id']} names two different design stills")
            old = items.get(item["shot_id"])
            if old and (old["design_kind"], old["design_target"]) != (item["design_kind"], item["design_target"]):
                raise LanePlanError("DESIGN_ID_CONFLICT", f"{item['shot_id']} is already planned as another design still")
            this_run[item["shot_id"]] = item
            items[item["shot_id"]] = item
            if item["shot_id"] not in planned:
                planned.append(item["shot_id"])
    doc = {"version": 1, "items": [items[k] for k in sorted(items)]}
    data = (json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    write_design_bytes(project, project / DESIGN_STILLS_NAME, data)
    return {"ok": True, "planned": planned, "items_total": len(items), "design_stills": str(project / DESIGN_STILLS_NAME)}


def _abs_shot(item: Dict[str, Any], project: Path) -> Dict[str, Any]:
    return {**item, "extra_refs": [str(project / r) for r in item["extra_refs"]]}


def spec(project: Path, *, kind: str, ids: Iterable[str], film_root: Path, wave_id: str, account_id: str,
         lease_key: str, epoch: int, muse_tag: str, quality: str = "max", shot_version: int = 1,
         take_index: int = 1) -> Dict[str, Any]:
    """The ``afp-film lane prepare`` spec for ``ids`` plus the broker ``--child`` arguments. Stills: design still ids
    (``design_stills.json``); video: manifest shot ids with an existing first frame. A missing reference image is
    refused here, because the fingerprint silently drops it and the take would be made without it."""
    project = Path(project).resolve()
    ids = [i for i in ids if i]
    if not ids:
        raise LanePlanError("USAGE", "no ids")
    if len(set(ids)) != len(ids):
        raise LanePlanError("USAGE", "an id is listed twice")
    limit = STILLS_MAX_SLOTS if kind == "stills" else VIDEO_MAX_SLOTS if kind == "video" else 0
    if not limit:
        raise LanePlanError("USAGE", f"kind must be stills or video: {kind!r}")
    if len(ids) > limit:
        raise LanePlanError("USAGE", f"a {kind} batch holds at most {limit} slots")
    try:
        shots = load_shots(project)
        design = load_design_items(project)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LanePlanError("DESIGN_STILLS_INVALID", f"{type(exc).__name__}: {exc}") from None
    slots: List[Dict[str, Any]] = []
    children: List[str] = []
    for sid in ids:
        child_key = f"{sid}_v{shot_version}_t{take_index}"
        if kind == "stills":
            if sid not in design:
                raise LanePlanError("DESIGN_STILL_UNKNOWN", f"{sid} is not in {DESIGN_STILLS_NAME} (run plan first)")
            shot = shots[sid]
            refs = [Path(r) for r in shot["extra_refs"]]
            missing = [str(r) for r in refs if not r.is_file()]
            if missing:
                raise LanePlanError("REF_MISSING", f"{sid}: reference image(s) not on disk: {', '.join(missing)}")
            slot = {"inputs": [{"role": "ref", "path": str(r)} for r in refs], "aspect_ratio": shot["aspect_ratio"]}
        else:
            if sid in design or sid not in shots:
                raise LanePlanError("SHOT_NOT_IN_MANIFEST", f"{sid} is not a manifest shot")
            shot = shots[sid]
            first = shot.get("first_frame_path")
            if not first or not Path(first).is_file():
                raise LanePlanError("FIRST_FRAME_MISSING", f"{sid}: first frame {first!r} is not a file")
            slot = {"inputs": [{"role": "first_frame", "path": str(Path(first))}]}
        prompt = shot.get("compiled_prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise LanePlanError("PROMPT_MISSING", f"{sid} has no compiled_prompt")
        slots.append({"slot_id": sid, "child_key": child_key, "shot_id": sid, "shot_version": shot_version,
                      "take_index": take_index, "input_digest": render_fingerprint(shot, False),
                      "prompt_text": prompt, **slot})
        children.append(f"{child_key}={MUSE_REQUESTS_PER_SLOT}@{sid}:v{shot_version}")
    out = {"film_root": str(Path(film_root).resolve()), "muse_film": str(project), "wave_id": wave_id, "kind": kind,
           "account_id": account_id, "lease_key": lease_key, "epoch": int(epoch), "muse_tag": muse_tag,
           "quality": quality, "slots": slots}
    return {"ok": True, "spec": out, "broker_children": children}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def promote(project: Path, shot_id: str, take: Path) -> Dict[str, Any]:
    """Copy a reviewed lane take of design still ``shot_id`` to its design target. Same bytes already there:
    ``ALREADY_PROMOTED``; different bytes: ``DESIGN_STILL_CONFLICT`` (a design image is never silently replaced; move
    the old one away by hand if a redo is wanted). A turnaround also updates the bible's ``turnaround_images``."""
    project = Path(project)
    try:
        design = load_design_items(project)
    except (OSError, ValueError) as exc:
        raise LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None
    item = design.get(shot_id)
    if item is None:
        raise LanePlanError("DESIGN_STILL_UNKNOWN", f"{shot_id} is not in {DESIGN_STILLS_NAME}")
    take = Path(take)
    if not take.is_file():
        raise LanePlanError("TAKE_MISSING", f"{take} is not a file")
    ok, errors, _ = KeyframeComposer.verify_keyframe_image(take)
    if not ok:
        raise LanePlanError("TAKE_REJECTED", f"{take.name}: {', '.join(map(str, errors))[:300]}")
    data = take.read_bytes()
    dest = project / item["design_target"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    _relative(dest, project, f"{shot_id} target")  # a junction/symlink on the way must not lead outside the project
    # the id checks, the existence check, the write and the bible sync under one lock: never two promotions to one
    # target, never a promotion racing a design writer that turns the id into a manifest shot
    with film_ledger_lock(project):
        try:
            current = load_design_items(project).get(shot_id)
        except (OSError, ValueError) as exc:
            raise LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None
        if current != item:
            raise LanePlanError("DESIGN_STILL_CHANGED", f"{shot_id} changed in {DESIGN_STILLS_NAME}; promote again")
        if shot_id in _manifest_ids(project):
            raise LanePlanError("DESIGN_ID_CONFLICT", f"{shot_id} is also a manifest shot id")
        try:
            with open(dest, "xb") as fh:  # exclusive create: an existing file is never replaced
                fh.write(data)
            status = "PROMOTED"
        except FileExistsError:
            if _sha(dest.read_bytes()) != _sha(data):
                raise LanePlanError("DESIGN_STILL_CONFLICT", f"{dest} exists with other bytes; not replaced") from None
            status = "ALREADY_PROMOTED"
        if item["design_kind"] == "turnaround":  # nothing planned: the call only syncs and saves the bible
            bible_path = project / BIBLE_NAME
            bible = _read_json(bible_path, "BIBLE_INVALID")
            report: Dict[str, Any] = {"rejected": [], "turnarounds_generated": []}
            KeyframeComposer.save_character_turnarounds(bible_path, bible, project / "assets" / "anchors", [], [],
                                                        report)
    return {"ok": True, "status": status, "shot_id": shot_id, "design_target": str(dest), "sha256": _sha(data)}


def main_json(action: str, project: Path, **kw: Any) -> Dict[str, Any]:
    """CLI entry: one result object, ``{"ok": False, "code", "reason"}`` on a refusal."""
    try:
        if action == "plan":
            return plan(project, kw.get("groups") or GROUPS)
        if action == "spec":
            return spec(project, **kw)
        if action == "promote":
            return promote(project, kw["shot_id"], kw["take"])
        raise LanePlanError("USAGE", f"unknown action {action!r}")
    except LanePlanError as exc:
        return {"ok": False, "code": exc.code, "reason": exc.reason}
