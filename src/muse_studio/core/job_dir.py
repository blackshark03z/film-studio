"""Lane job-dir builder (contract §5 "Job dir helper", Round B step A3).

    python -m muse_studio.cli job-dir <film_project> <batch_request.json>

Builds ``<film_project>/jobs/<batch_id>/`` from a frozen ``batch_request.json``:

    batch_request.json        byte copy of the request (read-only for Muse; holds no capability)
    shots_manifest.json       subset: only the shots named by the request's slots (Muse schema), paths rewritten
    assets/keyframes/...      frozen copies of the first frames and extra references of those shots
    render_fingerprints.json  shot_id -> input digest, from the engine's own ``_render_fingerprint`` (simulate=False)
    stills_inputs.json        stills batches only: slot_id -> frozen ``still`` block (prompt, aspect_ratio, refs)

Properties:
  * Deterministic: the same inputs give a byte-identical job dir (sorted keys, fixed JSON layout, content-addressed
    asset names, no timestamps, no pids). The only location-dependent text is the absolute asset paths in the manifest.
  * Sends nothing: no network, no browser, no account, no lease. Imports nothing from the AFP package.
  * Atomic: the tree is staged in a sibling temp dir and renamed into place. A job dir that already exists is never
    overwritten: it is accepted only when every file in it is byte-identical to the staged one (AFP creates the dir with
    ``batch_request.json`` inside before calling the helper, so that subset case is completed in place, manifest last).
  * Refuses with a code and writes nothing when the request is malformed, a shot or first frame is missing, an
    ``input_digest`` differs from the recomputed render fingerprint (STALE_INPUT), or the job dir holds anything else.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from .design_check import render_fingerprint as _render_fingerprint
    from .design_stills import load_design_items, merge_into
except ImportError:  # dual-import fallback (muse_studio dir on sys.path)
    from core.design_check import render_fingerprint as _render_fingerprint
    from core.design_stills import load_design_items, merge_into

CONTRACT = "afp-muse-lane/1"
KINDS = ("video", "stills")
MANIFEST_NAME = "shots_manifest.json"
REQUEST_NAME = "batch_request.json"
FINGERPRINTS_NAME = "render_fingerprints.json"
STILLS_INPUTS_NAME = "stills_inputs.json"   # kind=stills only: per slot prompt, aspect ratio, frozen reference copies
STILL_ASPECTS = ("16:9", "9:16", "1:1")
# <slot>_receipt.json of these would be a stills batch receipt (batch_receipt.json / kf_receipt.json)
STILL_RESERVED_SLOT_IDS = ("batch", "kf")
STILL_MAX_REFS = 4
KEYFRAMES_REL = ("assets", "keyframes")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SECRET_KEY_RE = re.compile(r"token|secret|password|cookie|credential", re.IGNORECASE)


class JobDirError(Exception):
    """A refusal: ``code`` is stable (tests and the AFP caller match on it), ``reason`` is for humans."""

    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _find_secret_key(node: Any, trail: str = "") -> Optional[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{trail}.{key}" if trail else str(key)
            if _SECRET_KEY_RE.search(str(key)):
                return here
            hit = _find_secret_key(value, here)
            if hit:
                return hit
    elif isinstance(node, list):
        for i, value in enumerate(node):
            hit = _find_secret_key(value, f"{trail}[{i}]")
            if hit:
                return hit
    return None


def video_prompt(compiled: str, suffix: Any = "") -> str:
    """The prompt a video slot is sent with: the shot's compiled prompt, plus the slot's ``prompt_suffix`` (the
    correction of a retried take) when it has one. ``lane-design spec`` freezes the take's provenance through this same
    function, so the frozen ``prompt.txt`` and the sent prompt cannot differ. Without a suffix: the prompt unchanged."""
    extra = suffix.strip() if isinstance(suffix, str) else ""
    return compiled.rstrip() + " " + extra if extra else compiled


def _parse_request(raw: bytes) -> Dict[str, Any]:
    try:
        req = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise JobDirError("REQUEST_INVALID", f"batch_request.json is not valid JSON: {exc}") from exc
    if not isinstance(req, dict):
        raise JobDirError("REQUEST_INVALID", "batch_request.json must be a JSON object")
    if req.get("contract") != CONTRACT:
        raise JobDirError("REQUEST_INVALID", f"contract must be {CONTRACT!r}")
    secret = _find_secret_key(req)
    if secret:
        raise JobDirError("REQUEST_HAS_SECRET", f"batch_request.json carries a secret-like key: {secret}")
    batch_id = req.get("batch_id")
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.match(batch_id):
        raise JobDirError("REQUEST_INVALID", "batch_id must be a path-safe name")
    if req.get("kind") not in KINDS:
        raise JobDirError("REQUEST_INVALID", f"kind must be one of {list(KINDS)}")
    slots = req.get("slots")
    if not isinstance(slots, list) or not slots:
        raise JobDirError("REQUEST_INVALID", "slots must be a non-empty list")
    seen_slots = set()
    digests: Dict[str, str] = {}
    for i, slot in enumerate(slots):
        if not isinstance(slot, dict):
            raise JobDirError("REQUEST_INVALID", f"slots[{i}] must be an object")
        for field in ("slot_id", "shot_id", "input_digest"):
            if not isinstance(slot.get(field), str) or not slot[field]:
                raise JobDirError("REQUEST_INVALID", f"slots[{i}].{field} must be a non-empty string")
        if slot["slot_id"] in seen_slots:
            raise JobDirError("REQUEST_INVALID", f"duplicate slot_id {slot['slot_id']}")
        seen_slots.add(slot["slot_id"])
        if digests.setdefault(slot["shot_id"], slot["input_digest"]) != slot["input_digest"]:
            raise JobDirError("REQUEST_INVALID", f"slots of {slot['shot_id']} carry different input_digest values")
        if req["kind"] == "stills":
            _check_still(slot, i)
        elif "still" in slot:
            raise JobDirError("REQUEST_INVALID", f"slots[{i}].still is only valid for kind=stills")
    return req


def _check_still(slot: Dict[str, Any], i: int) -> None:
    """A stills slot names its prompt, aspect ratio and reference images (path + sha256) under ``still`` (S5)."""
    if str(slot.get("slot_id") or "").casefold() in STILL_RESERVED_SLOT_IDS:   # Windows file names ignore case
        raise JobDirError("REQUEST_INVALID", f"slots[{i}].slot_id {slot['slot_id']!r} collides with a batch receipt name")
    still = slot.get("still")
    if not isinstance(still, dict) or set(still) != {"prompt", "aspect_ratio", "refs"}:
        raise JobDirError("REQUEST_INVALID", f"slots[{i}].still must be {{prompt, aspect_ratio, refs}}")
    if not isinstance(still["prompt"], str) or not still["prompt"].strip():
        raise JobDirError("REQUEST_INVALID", f"slots[{i}].still.prompt must be a non-empty string")
    if still["aspect_ratio"] not in STILL_ASPECTS:
        raise JobDirError("REQUEST_INVALID", f"slots[{i}].still.aspect_ratio must be one of {list(STILL_ASPECTS)}")
    refs = still["refs"]
    if not isinstance(refs, list) or len(refs) > STILL_MAX_REFS:
        raise JobDirError("REQUEST_INVALID", f"slots[{i}].still.refs must be a list of at most {STILL_MAX_REFS}")
    for j, ref in enumerate(refs):
        if not (isinstance(ref, dict) and set(ref) == {"role", "path", "sha256"}
                and all(isinstance(ref[k], str) and ref[k] for k in ref) and _SHA_RE.match(ref["sha256"])
                and Path(ref["path"]).is_absolute() and ref["role"] == "ref"):
            raise JobDirError("REQUEST_INVALID", f"slots[{i}].still.refs[{j}] must be {{role: 'ref', absolute path, sha256}}")


def _freeze_still_refs(req: Dict[str, Any], assets: "_Assets") -> Dict[str, Any]:
    """``stills_inputs.json``: per slot the prompt, aspect ratio and the job-dir copies of its references. Each source
    file must still hash to the sha256 the request names (else STALE_INPUT; a missing file is INPUT_MISSING)."""
    slots: Dict[str, Any] = {}
    for slot in req["slots"]:
        still = slot["still"]
        refs: List[str] = []
        for ref in still["refs"]:
            src = Path(ref["path"])
            if not src.is_file():
                raise JobDirError("INPUT_MISSING", f"{slot['slot_id']}: reference {src} is not a file")
            if _sha256_bytes(src.read_bytes()) != ref["sha256"]:
                raise JobDirError("STALE_INPUT", f"{slot['slot_id']}: reference {src.name} differs from its sha256")
            refs.append(assets.add(src))
        slots[slot["slot_id"]] = {"prompt": still["prompt"], "aspect_ratio": still["aspect_ratio"], "refs": refs,
                                  "ref_sha256": [r["sha256"] for r in still["refs"]]}
    return {"batch_id": req["batch_id"], "slots": slots}


def _load_manifest(film_project: Path) -> Dict[str, Any]:
    path = film_project / MANIFEST_NAME
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise JobDirError("MANIFEST_MISSING", f"{path} does not exist") from exc
    except (OSError, ValueError) as exc:
        raise JobDirError("MANIFEST_INVALID", f"{path} is unreadable: {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("shots"), list):
        raise JobDirError("MANIFEST_INVALID", f"{path} has no shots list")
    return manifest


def _resolve(raw: Any, film_project: Path) -> Optional[Path]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        from .design_check import resolve_in_film_path
    except ImportError:
        from core.design_check import resolve_in_film_path
    resolved = resolve_in_film_path(film_project, raw)
    return Path(resolved) if isinstance(resolved, str) and resolved else None


def _link_or_copy(src: Path, dst: Path) -> str:
    """Hard link ``src`` as ``dst`` (staged under a temp name, then ``os.replace``) so a frozen asset takes no second
    copy on disk; on any OSError (other volume, FAT, link limit, permission) copy instead. Returns "link" or "copy".
    Safe only while sources are replaced atomically (a new inode), never rewritten in place."""
    tmp = dst.with_name(f".{dst.name}.lnk.{os.getpid()}")
    try:
        tmp.unlink(missing_ok=True)
        os.link(src, tmp)
        os.replace(tmp, dst)
        return "link"
    except OSError:
        tmp.unlink(missing_ok=True)
    shutil.copy2(src, dst)
    return "copy"


class _Assets:
    """Content-addressed frozen copies: ``assets/keyframes/<sha12>_<name>``. One entry per distinct file content."""

    def __init__(self, final_dir: Path):
        self.final_dir = final_dir
        self.files: Dict[str, bytes] = {}  # relative posix path -> bytes
        self.sources: Dict[str, Path] = {}  # relative posix path -> the source file the bytes were read from

    def add(self, src: Path) -> str:
        data = src.read_bytes()
        name = f"{_sha256_bytes(data)[:12]}_{src.name}"
        rel = "/".join((*KEYFRAMES_REL, name))
        self.files[rel] = data
        self.sources[rel] = src
        return str(self.final_dir.joinpath(*KEYFRAMES_REL, name))


def _freeze_shot(shot: Dict[str, Any], kind: str, film_project: Path, assets: _Assets) -> Dict[str, Any]:
    sid = shot.get("shot_id")
    frozen = copy.deepcopy(shot)
    first = _resolve(shot.get("first_frame_path"), film_project)
    if first is not None and first.is_file():
        frozen["first_frame_path"] = assets.add(first)
    elif kind == "video":
        raise JobDirError("FIRST_FRAME_MISSING", f"{sid}: first frame {shot.get('first_frame_path')!r} is not a file")
    elif first is not None:
        # stills: the first frame is an output of the batch; it lands under the job dir's keyframes folder
        frozen["first_frame_path"] = str(assets.final_dir.joinpath(*KEYFRAMES_REL, first.name))
    refs: List[str] = []
    for raw in shot.get("extra_refs") or []:
        ref = _resolve(raw, film_project)
        if ref is not None and ref.is_file():  # same rule as the engine: a missing reference is dropped
            refs.append(assets.add(ref))
    if "extra_refs" in frozen:
        frozen["extra_refs"] = refs
    return frozen


def _stage(film_project: Path, req: Dict[str, Any], req_bytes: bytes, final_dir: Path,
           sources: Optional[Dict[str, Path]] = None) -> Dict[str, bytes]:
    manifest = _load_manifest(film_project)
    by_id: Dict[str, Dict[str, Any]] = {}
    for shot in manifest["shots"]:
        if isinstance(shot, dict) and isinstance(shot.get("shot_id"), str):
            if shot["shot_id"] in by_id:
                raise JobDirError("MANIFEST_INVALID", f"duplicate shot_id {shot['shot_id']} in the manifest")
            by_id[shot["shot_id"]] = shot
    if req["kind"] == "stills":   # design stills (anchors / turnarounds / plates) are stills-only lane shots
        try:
            merge_into(by_id, load_design_items(film_project), str(film_project))
        except (OSError, ValueError) as exc:
            raise JobDirError("MANIFEST_INVALID", f"design stills: {exc}") from exc
    order: List[str] = []
    for slot in req["slots"]:
        if slot["shot_id"] not in by_id:
            raise JobDirError("SHOT_NOT_IN_MANIFEST", f"{slot['shot_id']} is not in {MANIFEST_NAME}")
        if slot["shot_id"] not in order:
            order.append(slot["shot_id"])

    if req["kind"] == "stills":
        from . import host_images
        from .lane_plan import LanePlanError

        try:
            host_images.require_approved_batch(film_project, req)
        except LanePlanError as exc:
            raise JobDirError(exc.code, str(exc)) from exc
    if req["kind"] == "video":
        from .native_readiness import require_native_inputs

        try:
            require_native_inputs(film_project)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise JobDirError("NATIVE_INPUTS_BLOCKED", str(exc)) from exc
    assets = _Assets(final_dir)
    frozen_shots = [_freeze_shot(by_id[sid], req["kind"], film_project, assets) for sid in order]

    fingerprints: Dict[str, str] = {}
    stale: List[str] = []
    # The frozen copies do not exist at their final path yet: materialise them in a scratch dir and fingerprint the
    # shot with its paths remapped there, so the engine's own function sees exactly the bytes the lane will send.
    verify_dir = Path(tempfile.mkdtemp(prefix="jobdir-verify-"))
    try:
        for rel, data in assets.files.items():
            dest = verify_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        fp_by_sid = {sid: _render_fingerprint(_remap_paths(frozen, final_dir, verify_dir), False)
                     for sid, frozen in zip(order, frozen_shots)}
    finally:
        shutil.rmtree(verify_dir, ignore_errors=True)
    for sid, frozen in zip(order, frozen_shots):
        fp = fp_by_sid[sid]
        src_fp = _render_fingerprint(
            {**by_id[sid], "first_frame_path": _abs_or_none(by_id[sid].get("first_frame_path"), film_project),
             "extra_refs": [str(_resolve(r, film_project)) for r in by_id[sid].get("extra_refs") or [] if r]}, False)
        if fp != src_fp:
            raise JobDirError("FREEZE_MISMATCH", f"{sid}: the frozen copy does not match its source")
        fingerprints[sid] = fp
        digest = next(s["input_digest"] for s in req["slots"] if s["shot_id"] == sid)
        if digest != fp:
            stale.append(sid)
    if stale:
        raise JobDirError("STALE_INPUT", f"input_digest differs from the render fingerprint for: {', '.join(stale)}")

    subset = {k: v for k, v in manifest.items() if k != "shots"}
    subset["shots"] = frozen_shots
    subset["total_shots"] = len(frozen_shots)
    subset["target_duration_s"] = sum(float(s.get("duration_s") or 0) for s in frozen_shots)

    files: Dict[str, bytes] = {
        REQUEST_NAME: req_bytes,
        FINGERPRINTS_NAME: _json_bytes({"batch_id": req["batch_id"], "simulate": False, "shots": fingerprints}),
        MANIFEST_NAME: _json_bytes(subset),
    }
    if req["kind"] == "stills":
        files[STILLS_INPUTS_NAME] = _json_bytes(_freeze_still_refs(req, assets))
    files.update(assets.files)
    if sources is not None:
        sources.update(assets.sources)
    return files


def _remap_paths(shot: Dict[str, Any], src_root: Path, dst_root: Path) -> Dict[str, Any]:
    def remap(raw: Any) -> Any:
        if not isinstance(raw, str):
            return raw
        try:
            return str(dst_root / Path(raw).relative_to(src_root))
        except ValueError:
            return raw

    out = copy.deepcopy(shot)
    if "first_frame_path" in out:
        out["first_frame_path"] = remap(out["first_frame_path"])
    if "extra_refs" in out:
        out["extra_refs"] = [remap(r) for r in out["extra_refs"]]
    return out


def _abs_or_none(raw: Any, film_project: Path) -> Optional[str]:
    p = _resolve(raw, film_project)
    return str(p) if p is not None else None


def _existing_files(job_dir: Path) -> Dict[str, bytes]:
    out: Dict[str, bytes] = {}
    for path in sorted(job_dir.rglob("*")):
        if path.is_file():
            out[path.relative_to(job_dir).as_posix()] = path.read_bytes()
    return out


def _write_tree(root: Path, files: Dict[str, bytes], only: Optional[List[str]] = None,
                sources: Optional[Dict[str, Path]] = None) -> None:
    """Write ``files`` under ``root``. An entry named in ``sources`` is hard-linked from that file when it still holds
    exactly the staged bytes (it is re-read after the link; any difference or OSError writes the bytes instead)."""
    for rel in sorted(only if only is not None else files, key=lambda r: (r == MANIFEST_NAME, r)):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = (sources or {}).get(rel)
        if src is not None:
            try:
                _link_or_copy(src, dest)
                if dest.stat().st_size == len(files[rel]) and dest.read_bytes() == files[rel]:
                    continue
            except OSError:
                pass
            dest.unlink(missing_ok=True)   # a changed source never reaches the job dir: write the staged bytes below
        tmp = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
        tmp.write_bytes(files[rel])
        os.replace(tmp, dest)


def build_job_dir(film_project: Path, batch_request_path: Path) -> Dict[str, Any]:
    """Build (or verify) ``<film_project>/jobs/<batch_id>``. Returns a summary; raises ``JobDirError`` on refusal."""
    film_project = Path(film_project).resolve()
    if not film_project.is_dir():
        raise JobDirError("FILM_PROJECT_MISSING", f"{film_project} is not a directory")
    try:
        req_bytes = Path(batch_request_path).read_bytes()
    except OSError as exc:
        raise JobDirError("REQUEST_UNREADABLE", f"{batch_request_path}: {type(exc).__name__}") from exc
    req = _parse_request(req_bytes)

    jobs_root = film_project / "jobs"
    final_dir = jobs_root / req["batch_id"]
    sources: Dict[str, Path] = {}
    files = _stage(film_project, req, req_bytes, final_dir, sources)

    jobs_root.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{req['batch_id']}.tmp-", dir=jobs_root))
    try:
        _write_tree(stage_dir, files, sources=sources)
        status = _publish(stage_dir, final_dir, files, sources)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return {
        "ok": True,
        "status": status,
        "job_dir": str(final_dir),
        "batch_id": req["batch_id"],
        "shots": [s["shot_id"] for s in json.loads(files[MANIFEST_NAME].decode("utf-8"))["shots"]],
        "files": len(files),
    }


def _publish(stage_dir: Path, final_dir: Path, files: Dict[str, bytes],
             sources: Optional[Dict[str, Path]] = None) -> str:
    if not final_dir.exists():
        try:
            os.rename(stage_dir, final_dir)
            return "created"
        except OSError:
            if not final_dir.exists():
                raise
    if not final_dir.is_dir():
        raise JobDirError("JOB_DIR_EXISTS_DIFFERENT", f"{final_dir} exists and is not a directory")
    existing = _existing_files(final_dir)
    for rel, data in existing.items():
        if rel not in files or files[rel] != data:
            raise JobDirError("JOB_DIR_EXISTS_DIFFERENT", f"{final_dir} already holds a different {rel}; not overwritten")
    missing = [rel for rel in files if rel not in existing]
    if not missing:
        return "unchanged"
    _write_tree(final_dir, files, only=missing, sources=sources)  # completes a partial dir; the manifest goes last
    return "completed"
