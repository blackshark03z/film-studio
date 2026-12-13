"""Muse project -> AFP stills / video lane slots (P1 onboarding).

``plan``    runs the keyframe planner (``KeyframeComposer.plan_missing_*``) and records each missing design still
            (character anchor, character turnaround, location plate, scene keyframe ``KF_<first shot>``) in
            ``design_stills.json``: same prompts, same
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
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from studio_face.characters import view_stem

try:
    from .design_check import WaveInFlightError, load_shots, outstanding_wave_conflicts, render_fingerprint, resolve_paths
    from . import framing_gate, kf_face_check, kf_staging, scene_row_review, still_continuity, still_presence
    from .design_stills import DESIGN_STILLS_NAME, NAME_RE, load_design_items, validate_item
    from .film_ledger_lock import film_ledger_lock
    from .job_dir import video_prompt
except ImportError:  # dual-import fallback (muse_studio dir on sys.path)
    from core.design_check import (WaveInFlightError, load_shots, outstanding_wave_conflicts, render_fingerprint,
                                   resolve_paths)
    from core import framing_gate, kf_face_check, kf_staging, scene_row_review, still_continuity, still_presence
    from core.design_stills import DESIGN_STILLS_NAME, NAME_RE, load_design_items, validate_item
    from core.film_ledger_lock import film_ledger_lock
    from core.job_dir import video_prompt


def _kf_composer():
    """Lazy-load KeyframeComposer (pulls Playwright/numpy/PIL) only for `plan` and `promote`, never `spec`."""
    kc = globals().get("KeyframeComposer")
    if kc is not None:
        return kc
    try:
        from .keyframe_composer import KeyframeComposer as _KC
    except ImportError:
        from core.keyframe_composer import KeyframeComposer as _KC
    globals()["KeyframeComposer"] = _KC
    return _KC


def __getattr__(name: str) -> Any:
    if name == "KeyframeComposer":
        return _kf_composer()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

BIBLE_NAME = "story_bible.json"
MANIFEST_NAME = "shots_manifest.json"
GROUPS = ("anchors", "plates", "turnarounds", "scenes")
STILLS_MAX_SLOTS = 4
VIDEO_MAX_SLOTS = 6
MUSE_REQUESTS_PER_SLOT = 1
# D25: must equal the broker's PARALLEL_TAKE_SUFFIX (Muse imports nothing from the AFP package; a test pins both)
PARALLEL_TAKE_SUFFIX = "_par"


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


def _load_manifest(project: Path) -> Dict[str, Any]:
    manifest = _read_json(project / MANIFEST_NAME, "MANIFEST_INVALID")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("shots"), list):
        raise LanePlanError("MANIFEST_INVALID", f"{project / MANIFEST_NAME} has no shots list")
    return manifest


def _manifest_ids(project: Path) -> set:
    return {s.get("shot_id") for s in _load_manifest(project)["shots"] if isinstance(s, dict)}


def _excerpt_bible(bible: Dict[str, Any], manifest: Dict[str, Any]) -> Dict[str, Any]:
    shots = [s for s in manifest["shots"] if isinstance(s, dict)]
    cast = {c.get("id") or c.get("character_id") if isinstance(c, dict) else c
            for s in shots for key in ("cast", "characters_present") for c in s.get(key) or []}
    locations = {s.get("location") or s.get("location_id") for s in shots}
    return {**bible, "characters": [c for c in bible.get("characters", []) if c.get("id") in cast],
            "locations": [loc for loc in bible.get("locations", []) if loc.get("id") in locations]}


def _wanted_designs(project: Path, items: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    manifest = _load_manifest(project)
    bible = _excerpt_bible(_read_json(project / BIBLE_NAME, "BIBLE_INVALID"), manifest)
    anchors = {Path(c["anchor_image"]).stem for c in bible["characters"] if c.get("anchor_image")}
    anchors |= {view_stem(stem, "front_neutral") for stem in anchors}
    locations = {loc["id"] for loc in bible["locations"]}
    first = {}
    mfc_wanted_stems: set = set()
    try:
        from . import model_first_contracts as _mfc_wd
    except ImportError:
        from core import model_first_contracts as _mfc_wd  # type: ignore[no-redef]
    mfc_active = _mfc_wd.enabled(bible)
    if mfc_active:
        for sp in _mfc_wd.load_scene_packages(bible, project):
            views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
            for vinfo in views.values():
                if isinstance(vinfo, Mapping) and vinfo.get("plate_ref"):
                    mfc_wanted_stems.add(Path(str(vinfo["plate_ref"])).stem)
    for shot in manifest["shots"]:
        if isinstance(shot, dict) and shot.get("keyframe_key") and shot.get("shot_id"):
            first.setdefault(shot["keyframe_key"], "KF_" + shot["shot_id"])
            if mfc_active and shot.get("first_frame_path"):
                mfc_wanted_stems.add(Path(str(shot["first_frame_path"])).stem)
    wanted = {}
    for sid, item in items.items():
        stem = Path(item["design_target"]).stem
        if item["design_kind"] in ("anchor", "turnaround"):
            keep = any(stem == a or stem.startswith(a + "__") for a in anchors)
        else:
            keep = (sid in first.values() or stem in mfc_wanted_stems
                    or any(stem.startswith(loc + "__") for loc in locations)
                    or stem.endswith("__sheet"))  # prop sheets have their own manifest-aware planner
        if keep:
            wanted[sid] = item
    return wanted


def _planned(project: Path, bible: Dict[str, Any], manifest: Dict[str, Any], group: str):
    """``(design_kind, KeyframeItem, target, design_id)`` of the planner's missing stills of one group."""
    kc = _kf_composer()
    dirs = kc.ensure_asset_dirs(project)
    if group == "anchors":
        targets = {}
        for char in bible.get("characters", []):
            target = kc._anchor_path(char.get("anchor_image"), dirs["anchors"])
            if target is not None:
                targets[target.stem] = target
        for item in kc.plan_missing_character_anchors(bible, dirs["anchors"]):
            yield "anchor", item, targets[item.kf_id], item.kf_id
    elif group == "turnarounds":
        for item in kc.plan_missing_character_turnarounds(bible, dirs["anchors"], manifest=manifest):
            yield "turnaround", item, dirs["anchors"] / f"{item.kf_id}.png", item.kf_id
    elif group == "plates":
        try:
            from . import model_first_contracts as _mfc_lp
        except ImportError:
            from core import model_first_contracts as _mfc_lp  # type: ignore[no-redef]
        mfc_seen_sids: set = set()
        if _mfc_lp.enabled(bible):
            for kind_p, item_p, target_p, sid_p in _mfc_lp.plan_model_first_plates(project, bible, dirs["setups"]):
                mfc_seen_sids.add(sid_p)
                yield kind_p, item_p, target_p, sid_p
        for item in kc.plan_missing_location_plates(bible, dirs["setups"], manifest=manifest):
            if item.kf_id not in mfc_seen_sids:
                yield "plate", item, dirs["setups"] / f"{item.kf_id}.png", item.kf_id
    elif group == "scenes":
        try:
            from . import model_first_contracts as _mfc_lp
        except ImportError:
            from core import model_first_contracts as _mfc_lp  # type: ignore[no-redef]
        if _mfc_lp.enabled(bible):
            mfc_scene_kfs = _mfc_lp.plan_model_first_scene_keyframes(project, manifest, dirs["setups"])
            if mfc_scene_kfs is not None:
                for kind_s, item_s, target_s, sid_s in mfc_scene_kfs:
                    yield kind_s, item_s, target_s, sid_s
                return
        # a scene keyframe is drawn as a plate-kind design still named after the first manifest shot of its key
        first_shot: Dict[str, str] = {}
        for shot in manifest["shots"]:
            if isinstance(shot, dict) and shot.get("keyframe_key") and shot.get("shot_id"):
                first_shot.setdefault(shot["keyframe_key"], shot["shot_id"])
        try:
            scene_items = kc.plan_missing_scene_keyframes(bible, manifest, project)
        except (OSError, ValueError) as exc:
            raise LanePlanError("MANIFEST_INVALID", f"scene keyframe planner: {type(exc).__name__}: {exc}") from None
        for item in scene_items:
            sid = "KF_" + str(first_shot.get(item.kf_id, item.kf_id))
            yield "plate", item, dirs["setups"] / f"{sid}.png", sid
    else:
        raise LanePlanError("USAGE", f"group must be one of {GROUPS}: {group!r}")


def _current_plan(project: Path, groups: Sequence[str] = GROUPS) -> Dict[str, Dict[str, Any]]:
    """``{design_id: validated item}`` of what the planner would record now for ``groups`` (nothing is written). The one
    code path of both ``plan`` and the freshness check of ``spec``."""
    bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
    if not isinstance(bible, dict):
        raise LanePlanError("BIBLE_INVALID", f"{project / BIBLE_NAME} is not an object")
    manifest = _load_manifest(project)
    bible = _excerpt_bible(bible, manifest)
    manifest_ids = {s.get("shot_id") for s in manifest["shots"] if isinstance(s, dict)}
    this_run: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        for kind, kf, target, sid in _planned(project, bible, manifest, group):
            if not NAME_RE.match(sid):
                raise LanePlanError("DESIGN_ID_INVALID", f"{sid!r} is not a lane slot name")
            if sid in manifest_ids:
                raise LanePlanError("DESIGN_ID_CONFLICT", f"{sid} is also a manifest shot id")
            if target.suffix.lower() != ".png":
                raise LanePlanError("DESIGN_TARGET_INVALID", f"{sid}: the design target {target} is not a .png")
            item = validate_item({
                "shot_id": sid, "design_kind": kind, "kf_id": kf.kf_id, "compiled_prompt": kf.prompt,
                "aspect_ratio": kf.aspect_ratio,
                "extra_refs": [_relative(r, project, f"{sid} ref") for r in kf.reference_images],
                "design_target": _relative(target, project, f"{sid} target")})
            if sid in this_run and this_run[sid] != item:
                raise LanePlanError("DESIGN_ID_CONFLICT", f"{sid} names two different design stills")
            this_run[sid] = item
    return this_run


def staging_gate(project: Path) -> List[Dict[str, Any]]:
    """HARD keyframe-staging findings (kf_staging: axis words, framing vs opening_state, key/prop-state collision) of
    the live manifest, plus (T2, under the film's strict face default) the framing-gate items still to settle: a lead
    framing the face gate cannot verify that is neither restaged nor marked ``lead_face_required: false``. Empty when
    the manifest or bible cannot be read (the planner reports that itself)."""
    try:
        bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
        manifest = _load_manifest(project)
    except LanePlanError:
        return []
    if not isinstance(bible, dict):
        return []
    shots = framing_gate.with_beat_flags([s for s in manifest["shots"] if isinstance(s, dict)],
                                         framing_gate.load_beats(project))
    found = [f for f in kf_staging.check(shots, bible) if f["severity"] == "HARD"]
    if framing_gate.strict_face(bible):
        found += [f for f in framing_gate.check_project_shots(manifest["shots"], bible, project, strict=True)[0]
                  if f["severity"] == "HARD"]
    return found


def plan(project: Path, groups: Sequence[str] = GROUPS, *, allow_staging: bool = False,
         allow_wave_conflict: bool = False) -> Dict[str, Any]:
    """Record the planner's missing design stills of ``groups`` in ``design_stills.json``. Unused excerpt items are
    dropped (their images stay on disk); existing items still used by the manifest are kept. An
    item the planner lists again is replaced by its current form (prompt or refs may have changed). Turnarounds are
    planned only for characters whose anchor file exists (the planner's own rule), so they come in a second wave.

    Two gates (WS-B), both refusals with a fix hint and an explicit override recorded in the result:
    ``KF_STAGING_BLOCKED`` (a scene keyframe would be drawn from a staging defect) and ``WAVE_IN_FLIGHT`` (the write
    would re-fingerprint a slot of a wave still outstanding: D6)."""
    project = Path(project)
    overrides: List[str] = []
    if "scenes" in groups:
        blocked = staging_gate(project)
        if blocked and not allow_staging:
            raise LanePlanError("KF_STAGING_BLOCKED", "; ".join(kf_staging.format_finding(f) for f in blocked[:5])
                                + (f" (+{len(blocked) - 5} more)" if len(blocked) > 5 else ""))
        if blocked:
            overrides.append("allow_staging")
    current = _current_plan(project, groups)
    try:
        items = load_design_items(project)
    except (OSError, ValueError) as exc:
        raise LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None
    wanted = _wanted_designs(project, items)
    removed = set(items) - set(wanted)
    items = wanted
    planned: List[str] = []
    for sid, item in current.items():
        old = items.get(sid)
        if old and (old["design_kind"], old["design_target"]) != (item["design_kind"], item["design_target"]):
            raise LanePlanError("DESIGN_ID_CONFLICT", f"{sid} is already planned as another design still")
        items[sid] = item
        planned.append(sid)
    doc = {"version": 1, "items": [items[k] for k in sorted(items)]}
    data = (json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    # D6: the check and the write are ONE step under the film-ledger lock (a lane may record PENDING_SEND any time before)
    with film_ledger_lock(project):
        try:
            conflicts = outstanding_wave_conflicts(
                project, {**{sid: {} for sid in removed},
                          **{sid: resolve_paths(project, it) for sid, it in current.items()}})
        except (OSError, ValueError) as exc:
            raise LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None
        if conflicts and not allow_wave_conflict:
            raise LanePlanError("WAVE_IN_FLIGHT", str(WaveInFlightError(conflicts)))
        if conflicts:
            overrides.append("allow_wave_conflict")
        (project / DESIGN_STILLS_NAME).write_bytes(data)
        _write_ref_pack_manifest(project)
    result = {"ok": True, "planned": planned, "items_total": len(items),
              "design_stills": str(project / DESIGN_STILLS_NAME)}
    if overrides:
        result["overrides"] = overrides
    return result


def _write_ref_pack_manifest(project: Path) -> None:
    """Flag ON only: record the tier of every character / location and why (``ref_pack_manifest.json``)."""
    try:
        bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
        kc = _kf_composer()
        if isinstance(bible, dict) and kc.ref_pack_on(bible):
            kc.write_ref_pack_manifest(project, bible, _load_manifest(project))
    except (LanePlanError, OSError):
        pass            # a report only: it never blocks the plan


def _abs_shot(item: Dict[str, Any], project: Path) -> Dict[str, Any]:
    return {**item, "extra_refs": [str(project / r) for r in item["extra_refs"]]}


def _fresh_design_items(project: Path, ids: Sequence[str],
                        design: Mapping[str, Dict[str, Any]]) -> None:
    groups = GROUPS if any(sid.startswith("KF_") for sid in ids) else ("anchors", "plates", "turnarounds")
    fresh = _current_plan(project, groups)
    for sid in ids:
        if sid not in design:
            raise LanePlanError("DESIGN_STILL_UNKNOWN", f"{sid} is not in {DESIGN_STILLS_NAME} (run plan first)")
        if sid not in fresh:
            raise LanePlanError("DESIGN_STALE", f"{sid} is not planned any more (already made or the plan "
                                "changed); run lane-design plan again")
        for field in ("compiled_prompt", "extra_refs", "aspect_ratio", "kf_id", "design_kind", "design_target"):
            if design[sid][field] != fresh[sid][field]:
                raise LanePlanError("DESIGN_STALE", f"{sid}: design_stills.json differs from the current planner "
                                    f"({field}); run lane-design plan again")


def spec(project: Path, *, kind: str, ids: Iterable[str], film_root: Path, wave_id: str, account_id: str,
         lease_key: str, epoch: int, muse_tag: str, quality: str = "max", shot_version: int = 1,
         take_index: int = 1, corrections: Optional[Mapping[str, str]] = None,
         parallel: bool = False, strict_face: Optional[bool] = None,
         host_request: Optional[Path] = None, muse_image_approval: Optional[Path] = None) -> Dict[str, Any]:
    """The ``afp-film lane prepare`` spec for ``ids`` plus the broker ``--child`` arguments. Stills: design still ids
    (``design_stills.json``); video: manifest shot ids with an existing first frame. A missing reference image is
    refused here, because the fingerprint silently drops it and the take would be made without it. ``corrections``
    (``{id: sentence}``) is appended to that id's prompt text; the input digest stays the design fingerprint. A video
    slot also carries the sentence as ``prompt_suffix``: the video lane builds the prompt it sends from the job dir
    manifest, so without that key the correction would only be recorded, never sent. ``parallel`` (D25, opt-in) marks this wave as one of several takes of the same shot version made in
    one round on different accounts: its child key ends with ``PARALLEL_TAKE_SUFFIX`` and its broker shot key carries the
    take (``<shot>:v<N>#t<take>``), so a sibling parallel take (different ``take_index``) is not refused as an unresolved
    send of the same shot version. Without it nothing changes.

    Video only (L69b): each lead shot's first frame is measured with the take face gate's detector and thresholds
    (``kf_face_check``); the result carries ``face_warnings`` (``KF_LEAD_FACE_WEAK`` findings) and ``face_check`` (the
    summary). Strict face (T2: the default; ``strict_face=None`` reads the film's opt-out ``story_bible.json``
    ``face_gate.strict``, an explicit bool wins) refuses the spec with ``KF_LEAD_FACE_WEAK`` instead, and also when the
    check could not run (no models): never a silent pass. Shots marked ``lead_face_required: false`` are not measured."""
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
    corrections = dict(corrections or {})
    if any(k not in ids for k in corrections) or any(not isinstance(v, str) for v in corrections.values()):
        raise LanePlanError("USAGE", "corrections must be {id: text} for listed ids")
    try:
        shots = load_shots(project)
        design = load_design_items(project)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LanePlanError("DESIGN_STILLS_INVALID", f"{type(exc).__name__}: {exc}") from None
    if kind == "stills":
        _fresh_design_items(project, ids, design)
    slots: List[Dict[str, Any]] = []
    children: List[str] = []
    for sid in ids:
        child_key = f"{sid}_v{shot_version}_t{take_index}" + (PARALLEL_TAKE_SUFFIX if parallel else "")
        if kind == "stills":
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
        correction = corrections.get(sid, "").strip()
        if correction and kind == "video":   # the lane sends the manifest prompt: the request must carry the sentence
            slot["prompt_suffix"] = correction
        slots.append({"slot_id": sid, "child_key": child_key, "shot_id": sid, "shot_version": shot_version,
                      "take_index": take_index, "input_digest": render_fingerprint(shot, False),
                      "prompt_text": video_prompt(prompt, correction), **slot})
        children.append(f"{child_key}={MUSE_REQUESTS_PER_SLOT}@{sid}:v{shot_version}"
                        + (f"#t{take_index}" if parallel else ""))
    out = {"film_root": str(Path(film_root).resolve()), "muse_film": str(project), "wave_id": wave_id, "kind": kind,
           "account_id": account_id, "lease_key": lease_key, "epoch": int(epoch), "muse_tag": muse_tag,
           "quality": quality, "slots": slots}
    result: Dict[str, Any] = {"ok": True, "spec": out, "broker_children": children}
    if kind == "stills":
        try:
            from . import host_images
        except ImportError:
            from core import host_images
        fallback = host_images.check_muse_spec(
            project, host_request, muse_image_approval, scope={
                "wave_id": wave_id, "muse_tag": muse_tag, "shot_version": shot_version,
                "take_index": take_index, "parallel": bool(parallel), "quality": quality,
            }, slots=slots, corrections=corrections,
        )
        if fallback is not None:
            result["muse_image_fallback"] = fallback
    if kind == "video":
        from .native_readiness import require_native_inputs

        try:
            require_native_inputs(project)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise LanePlanError("NATIVE_INPUTS_BLOCKED", str(exc)) from exc
        if strict_face is None:
            try:
                film_bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
            except LanePlanError:
                film_bible = None
            strict_face = framing_gate.strict_face(film_bible if isinstance(film_bible, dict) else None)
        findings, summary = _face_check(project, shots, ids, strict_face)
        if strict_face:
            hard = [f for f in findings if f.get("severity") == "HARD"]
            if hard:
                raise LanePlanError("KF_LEAD_FACE_WEAK", "; ".join(
                    f"{f.get('shot_id')}: {f.get('finding')}" for f in hard)[:600] + f" | fix: {kf_face_check.FIX}")
            if kf_face_check.unverified(summary):
                raise LanePlanError("KF_LEAD_FACE_UNVERIFIED", f"strict face could not measure the keyframes "
                                    f"({kf_face_check.why_unverified(summary)}); --no-strict-face (or the film's "
                                    f"face_gate.strict false) accepts an unchecked send")
        g8 = _g8_gate(project, shots, ids)
        if g8:
            result["gap_g8"] = g8
        sc = _still_continuity_gate(project, ids)
        if sc:
            result["still_continuity"] = sc
        result["face_warnings"] = [kf_staging.format_finding(f) for f in findings]
        result["face_check"] = {k: summary.get(k) for k in ("checked", "weak", "skipped", "unmeasured", "not_required")}
        result["strict_face"] = bool(strict_face)
    return result


def _g8_gate(project: Path, shots: Mapping[str, Any], ids: Sequence[str]) -> Optional[Dict[str, Any]]:
    """WP G8 (``world_rules.gap_g8_v1``, default OFF -> None, the spec is byte-identical): before any video spend the
    stills must show who the card lists (a measured duplicate / extra / unlisted person is HARD; what cannot be measured
    is UNKNOWN for the reviewer, never a pass) and every scene row holding these shots needs a recorded still-row
    verdict (``scene_row_review.still_row_check``)."""
    try:
        bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
    except LanePlanError:
        return None
    if not scene_row_review.g8_enabled(bible):
        return None
    film = [s for s in shots.values() if isinstance(s, dict)]
    try:
        findings, psum = still_presence.check_shots(film, bible, project, only_ids=list(ids))
    except Exception as exc:  # noqa: BLE001 - an unmeasurable still is UNKNOWN, reported; the row review still decides
        findings, psum = [], {"checked": 0, "hard": 0, "unknown": len(ids), "skipped": f"ERROR: {type(exc).__name__}: {exc}"[:160], "rows": {}}
    if findings:
        raise LanePlanError("STILL_PRESENCE_MISMATCH", "; ".join(
            f"{f.get('shot_id')}: {f['class']}: {f.get('finding')}" for f in findings)[:600] + f" | fix: {still_presence.FIX}")
    # a still whose presence is not OK (UNKNOWN / HARD / not measured) needs a recorded review, also alone in its scene
    prows = psum.get("rows") or {}
    presence = {str(sid): prows.get(str(sid)) or {"status": still_presence.UNKNOWN} for sid in ids}
    rows = scene_row_review.still_row_check(project, {"shots": film}, bible, presence=presence)
    held = scene_row_review.still_row_blocking(rows, ids)
    if held:
        raise LanePlanError("STILL_ROW_UNREVIEWED", "; ".join(
            f"{k}: {v['status']} ({v['why']})" for k, v in held.items())[:600]
            + " | fix: run `muse still-row build`, look at STILL_ROW_REVIEW/<scene>.jpg, then `still-row record` "
              "(PASS needs a posture + people tile per still)")
    return {"presence": {k: psum.get(k) for k in ("checked", "hard", "unknown", "skipped")},
            "presence_unknown": {sid: r.get("unknown") for sid, r in (psum.get("rows") or {}).items() if r.get("unknown")},
            "still_rows": {k: v["status"] for k, v in rows.items()}}


def _still_continuity_gate(project: Path, ids: Sequence[str]) -> Optional[Dict[str, Any]]:
    """WP-C (``world_rules.still_continuity_v1``, default OFF -> None, the spec is byte-identical): a video shot goes out
    only with a current PASS of the still-continuity judge on its keyframe (``STILL_CONTINUITY.json`` bound to the
    window's still bytes). RESTAGE, UNCLEAR, STALE, unjudged or no still: refused, naming each shot. The autopilot only
    picks judged shots; this is the backstop for every other path (requeue, repair, a hand-built spec). A bible that
    exists but cannot be read may hold the flag: refused (fail closed), never treated as OFF."""
    try:
        bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
    except LanePlanError as exc:
        if (project / BIBLE_NAME).exists():
            raise LanePlanError("STILL_CONTINUITY_UNCHECKED", f"{', '.join(ids)}: {exc}"[:600]) from None
        return None
    if not still_continuity.enabled(bible):
        return None
    try:
        manifest = _read_json(project / MANIFEST_NAME, "MANIFEST_INVALID")
        blocked = still_continuity.video_block(project, manifest, bible, list(ids))
    except Exception as exc:  # noqa: BLE001 - what cannot be checked is not a PASS
        raise LanePlanError("STILL_CONTINUITY_UNCHECKED", f"{', '.join(ids)}: {type(exc).__name__}: {exc}"[:600]) from None
    if blocked:
        raise LanePlanError("STILL_CONTINUITY_NOT_PASSED", "; ".join(
            f"{sid}: {why}" for sid, why in blocked.items())[:600]
            + " | fix: the autopilot judges the scene's keyframe row (python -m muse_studio.core.still_continuity judge)")
    return {"passed": len(ids)}


def _face_check(project: Path, shots: Mapping[str, Any], ids: Sequence[str], strict: bool):
    """``(findings, summary)`` of the keyframe face preflight for the listed video ids. The lead is picked from the
    whole film (so a wave of supporting shots still has a lead); a crash is reported as ``skipped``, never raised."""
    try:
        bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
        film = [s for s in shots.values() if isinstance(s, dict)]
        return kf_face_check.check_shots(film, bible, project, strict=strict, only_ids=list(ids))
    except Exception as exc:  # noqa: BLE001 - a WARN-only check must not break a send; strict reports it as unverified
        return [], {"checked": 0, "weak": 0, "skipped": f"ERROR: {type(exc).__name__}: {exc}"[:160], "rows": []}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _install_bytes(path: Path, data: bytes, *, replace: bool = False) -> None:
    """Publish complete bytes on the target filesystem. Exclusive installs preserve a concurrent winner."""
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def promote(project: Path, shot_id: str, take: Path, *, replace: bool = False,
            expect_sha256: Optional[str] = None,
            before_install: Optional[Callable[[Dict[str, Any], Path, str, str], None]] = None) -> Dict[str, Any]:
    """Copy a reviewed lane take of design still ``shot_id`` to its design target. Same bytes already there:
    ``ALREADY_PROMOTED``; different bytes: ``DESIGN_STILL_CONFLICT`` (a design image is never silently replaced). With
    ``replace`` (a deliberate re-key, agy S407) the old image is first archived (exclusive create) under
    ``_archive/design_replaced/`` and the new one is written atomically: ``REPLACED`` with ``archived`` and
    ``previous_sha256``. A turnaround also updates the bible's ``turnaround_images``."""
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
    ok, errors, _ = _kf_composer().verify_keyframe_image(take)
    if not ok:
        raise LanePlanError("TAKE_REJECTED", f"{take.name}: {', '.join(map(str, errors))[:300]}")
    data = take.read_bytes()
    if expect_sha256 and hashlib.sha256(data).hexdigest() != expect_sha256:
        # SO2: the bytes read for the copy are not the judged bytes: nothing reaches the design target
        raise LanePlanError("TAKE_SHA_MISMATCH", f"{take.name}: SHA-256 is not the expected {expect_sha256[:12]}")
    dest = project / item["design_target"]
    precheck = _still_face_precheck(project, item, dest, data)   # WP slice2 fixes; None (flag OFF) = nothing changes
    _relative(dest, project, f"{shot_id} target")
    dest.parent.mkdir(parents=True, exist_ok=True)
    # the id checks, the existence check, the write and the bible sync under one lock: never two promotions to one
    # target, never a promotion racing a design writer that turns the id into a manifest shot
    extra: Dict[str, Any] = {}
    with film_ledger_lock(project):
        try:
            current = load_design_items(project).get(shot_id)
        except (OSError, ValueError) as exc:
            raise LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None
        if current != item:
            raise LanePlanError("DESIGN_STILL_CHANGED", f"{shot_id} changed in {DESIGN_STILLS_NAME}; promote again")
        if shot_id in _manifest_ids(project):
            raise LanePlanError("DESIGN_ID_CONFLICT", f"{shot_id} is also a manifest shot id")
        _relative(dest, project, f"{shot_id} target")
        digest = _sha(data)
        prev = dest.read_bytes() if dest.exists() else None
        if prev is None:
            status = "PROMOTED"
        elif _sha(prev) == digest:
            status = "ALREADY_PROMOTED"
        elif not replace:
            raise LanePlanError("DESIGN_STILL_CONFLICT", f"{dest} exists with other bytes; not replaced "
                                "(promote --replace archives it and re-keys the still)")
        else:
            status = "REPLACED"
        if before_install:
            before_install(item, dest, digest, status)
        if status == "PROMOTED":
            try:
                _install_bytes(dest, data)
            except FileExistsError:
                raise LanePlanError("DESIGN_STILL_CONFLICT", f"{dest} appeared during promotion") from None
        elif status == "REPLACED":
            extra["archived"] = str(_archive_design(project, dest, prev))
            extra["previous_sha256"] = _sha(prev)
            _install_bytes(dest, data, replace=True)
        if item["design_kind"] == "turnaround":  # nothing planned: the call only syncs and saves the bible
            bible_path = project / BIBLE_NAME
            bible = _read_json(bible_path, "BIBLE_INVALID")
            report: Dict[str, Any] = {"rejected": [], "turnarounds_generated": []}
            _kf_composer().save_character_turnarounds(bible_path, bible, project / "assets" / "anchors", [], [],
                                                      report)
    return {"ok": True, "status": status, "shot_id": shot_id, "design_target": str(dest), "sha256": _sha(data),
            **extra, **({"face_precheck": precheck} if precheck is not None else {})}


STILL_FACE_PRECHECK_FLAG = "still_face_precheck_v1"


def _still_face_precheck(project: Path, item: Mapping[str, Any], dest: Path, data: bytes) -> Optional[Dict[str, Any]]:
    """WP slice2 fixes (``world_rules.still_face_precheck_v1``, JSON ``true``; default OFF -> None, promote unchanged).
    A scene keyframe (``KF_*``, plate kind) is the first frame of the manifest shots whose ``first_frame_path`` is its
    design target. The video spec refuses such a shot with KF_LEAD_FACE_WEAK when the lead's face would fail
    (``kf_face_check``); slice 2 S052b was approved and only then refused, so the agent's approval was unsendable.
    This runs the SAME check (same function, thresholds and exemptions: ``lead_face_required: false`` is advisory, an
    off-face-by-design opening is UNVERIFIED_BY_DESIGN, a chain frame is advisory) on the CANDIDATE image as the shots'
    first frame (a temp copy of the very bytes ``promote`` will write, outside the project: never a reopened file, never
    judged by where the candidate lives, e.g. ``assets/chain``), before anything is written. A shot belongs to the still
    when its first frame resolves to the design target (any spelling the video resolver accepts) or its
    ``keyframe_key`` is the item's ``kf_id`` (before binding the compiler may still hold the anchor). Under the film's strict face default a HARD finding refuses the promote
    (``KF_LEAD_FACE_WEAK``; the still is re-keyed, not approved); otherwise it is reported. A crash, missing models or an
    unmeasurable still never blocks (the video spec still decides); the reason is in ``skipped``."""
    try:
        bible = _read_json(project / BIBLE_NAME, "BIBLE_INVALID")
    except LanePlanError:
        return None
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    if not (isinstance(rules, dict) and rules.get(STILL_FACE_PRECHECK_FLAG) is True):
        return None
    if item.get("design_kind") != "plate" or not str(item.get("shot_id") or "").startswith("KF_"):
        return None   # anchors, turnarounds and location plates carry no lead shot
    try:
        film = [s for s in _load_manifest(project)["shots"] if isinstance(s, dict)]

        root = Path(os.path.abspath(project))

        def norm(path: Path) -> str:
            return os.path.normcase(os.path.realpath(path))
        want = norm(root / item["design_target"])
        kf_id = str(item.get("kf_id") or "")

        def uses(s: Mapping[str, Any]) -> bool:
            if kf_id and s.get("keyframe_key") == kf_id:
                return True
            raw = s.get("first_frame_path")
            if not (isinstance(raw, str) and raw):
                return False
            p = Path(raw)
            if p.is_absolute():
                return norm(p) == want
            parts, root_parts = p.parts, root.parts
            cands = [root / p]   # film-relative, then the legacy prefix-relative spellings (design_check.resolve_in_film_path)
            for k in range(min(len(parts) - 1, len(root_parts)), 0, -1):
                if tuple(x.lower() for x in parts[:k]) == tuple(x.lower() for x in root_parts[-k:]):
                    cands.append(root / Path(*parts[k:]))
            return any(norm(c) == want for c in cands)
        users = [str(s.get("shot_id")) for s in film if uses(s)]
        if not users:
            return {"checked": 0, "weak": 0, "skipped": "NO_SHOT_USES_THIS_STILL"}
        strict = framing_gate.strict_face(bible)
        with tempfile.TemporaryDirectory(prefix="still_face_") as tmp:
            cand = Path(tmp) / f"candidate{dest.suffix or '.png'}"
            cand.write_bytes(data)
            film = [{**s, "first_frame_path": str(cand)} if str(s.get("shot_id")) in users else s for s in film]
            findings, summary = kf_face_check.check_shots(film, bible, project, strict=strict, only_ids=users)
    except Exception as exc:  # noqa: BLE001 - a precheck that cannot run must not stop an approval; the spec still checks
        return {"checked": 0, "weak": 0, "skipped": f"ERROR: {type(exc).__name__}: {exc}"[:160]}
    hard = [f for f in findings if f.get("severity") == "HARD"]
    if strict and hard:
        raise LanePlanError("KF_LEAD_FACE_WEAK", "; ".join(
            f"{f.get('shot_id')}: {f.get('finding')}" for f in hard)[:600]
            + f" | not promoted: re-key this still | fix: {kf_face_check.FIX}")
    out = {k: summary.get(k) for k in ("checked", "weak", "skipped", "unmeasured", "not_required")}
    out["warnings"] = [kf_staging.format_finding(f) for f in findings][:5]
    return out


def _archive_design(project: Path, dest: Path, data: bytes) -> Path:
    """Keep the design image a ``--replace`` promotion displaces: ``<project>/_archive/design_replaced/<stem>.<utc>.
    <sha12><suffix>``, exclusive create (an archive is never overwritten). Returns the archive path."""
    folder = project / "_archive" / "design_replaced"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    arc = folder / f"{dest.stem}.{stamp}.{_sha(data)[:12]}{dest.suffix}"
    try:
        with open(arc, "xb") as fh:   # same stamp + same bytes in one second is the only collision: refuse it
            fh.write(data)
    except FileExistsError:
        raise LanePlanError("DESIGN_ARCHIVE_EXISTS", f"{arc} exists; promote --replace again") from None
    return arc


def main_json(action: str, project: Path, **kw: Any) -> Dict[str, Any]:
    """CLI entry: one result object, ``{"ok": False, "code", "reason"}`` on a refusal."""
    try:
        if action == "plan":
            return plan(project, kw.get("groups") or GROUPS, allow_staging=bool(kw.get("allow_staging")),
                        allow_wave_conflict=bool(kw.get("allow_wave_conflict")))
        if action == "spec":
            return spec(project, **kw)
        if action == "promote":
            return promote(project, kw["shot_id"], kw["take"], replace=bool(kw.get("replace")),
                           expect_sha256=kw.get("expect_sha256"))
        raise LanePlanError("USAGE", f"unknown action {action!r}")
    except LanePlanError as exc:
        return {"ok": False, "code": exc.code, "reason": exc.reason}
