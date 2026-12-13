"""DEV design still handoff to image tools available in the active host.

The CLI is a local exchange for prompts, reviewed PNGs and provenance. An
agent calls the named host tool and observes its result before importing it.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image

try:
    from . import lane_plan as lp
except ImportError:  # standalone Muse CLI
    from core import lane_plan as lp


STORE = "host_images"
FLAG = "host_images_v1"
FALLBACK = "muse-owner-approval-required"
SHA256 = re.compile(r"[a-f0-9]{64}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}")
RUNTIME_TAG = re.compile(r"studio-rt-[0-9]{8}-[0-9]+")
SCOPE_FIELDS = {"wave_id", "muse_tag", "shot_version", "take_index", "parallel", "quality"}


def _encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _project_digest(project: Path) -> str:
    return _digest(os.path.normcase(str(project.resolve())).encode("utf-8"))


def _artifact(project: Path, *parts: str) -> Path:
    path = project / STORE / Path(*parts)
    lp._relative(path, project, "host image artifact")
    return path


def _load(path: Path, code: str) -> dict[str, Any]:
    value = lp._read_json(path, code)
    if not isinstance(value, dict):
        raise lp.LanePlanError(code, f"{path.name} must hold a JSON object")
    return value


def _record(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        lp._install_bytes(path, data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise lp.LanePlanError("HOST_IMAGE_RECORD_CONFLICT", f"{path.name} already records different data") from None


def _required_text(value: Any, name: str, limit: int, *, code: str = "USAGE") -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise lp.LanePlanError(code, f"{name} must be nonempty text of at most {limit} characters")
    return value


def _route(host: str, tool: str | None, unavailable: str | None) -> dict[str, Any]:
    if host not in {"codex", "antigravity", "other"}:
        raise lp.LanePlanError("USAGE", "choose --host codex, antigravity or other")
    if tool and (not LABEL.fullmatch(tool) or re.search(r"muse|flow|vilao", tool, flags=re.IGNORECASE)):
        raise lp.LanePlanError("USAGE", "provide the active host image tool name")
    if host == "codex" and tool not in {None, "gpt-image"}:
        raise lp.LanePlanError("USAGE", "Codex uses built-in gpt-image")
    if unavailable is not None:
        reason = _required_text(unavailable, "host image unavailability reason", 500)
        return {"host": host, "tool": tool or ("gpt-image" if host == "codex" else None),
                "status": FALLBACK, "unavailable_reason": reason}
    if host == "codex":
        tool = "gpt-image"
    if not tool:
        raise lp.LanePlanError("HOST_IMAGE_CAPABILITY_REQUIRED", "name a supported image tool in this host or "
                               "record its unavailability and ask the Owner before a Muse image fallback")
    return {"host": host, "tool": tool, "status": "host-image"}


def enabled(project: Path) -> bool:
    project = Path(project).resolve()
    from .native_readiness import host_project

    # Standalone legacy dry planning has no registered host. Every tagged
    # runtime and every native project must verify approval before Muse IMAGE.
    if os.environ.get("STUDIO_RUNTIME_MANIFEST"):
        return True
    bible_path = project / lp.BIBLE_NAME
    bible = _load(bible_path, "BIBLE_INVALID") if bible_path.is_file() else {}
    try:
        return host_project(project, bible)
    except (ValueError, AttributeError) as exc:
        raise lp.LanePlanError("HOST_IMAGE_PROJECT_INVALID", str(exc)) from exc


def _design_items(project: Path) -> dict[str, dict[str, Any]]:
    try:
        return lp.load_design_items(project)
    except (OSError, ValueError) as exc:
        raise lp.LanePlanError("DESIGN_STILLS_INVALID", str(exc)) from None


def _task(project: Path, item: Mapping[str, Any], correction: str) -> dict[str, Any]:
    refs = []
    for relative in item["extra_refs"]:
        ref = project / relative
        lp._relative(ref, project, "image reference")
        if not ref.is_file():
            raise lp.LanePlanError("REF_MISSING", f"{item['shot_id']}: reference {relative} is missing")
        refs.append({"path": relative, "sha256": _file_digest(ref)})
    prompt = lp.video_prompt(item["compiled_prompt"], correction)
    return {"shot_id": item["shot_id"], "design_target": item["design_target"],
            "design_kind": item["design_kind"], "design_sha256": _digest(_encoded(item)),
            "aspect_ratio": item["aspect_ratio"], "references": refs, "correction": correction,
            "prompt_text": prompt, "prompt_sha256": _digest(prompt.encode("utf-8"))}


def _check_task(project: Path, item: Mapping[str, Any], task: Mapping[str, Any]) -> None:
    if _task(project, item, task["correction"]) != task:
        raise lp.LanePlanError("HOST_IMAGE_REQUEST_STALE", f"{item['shot_id']}: design or reference bytes changed")


def export_request(project: Path, ids: Sequence[str], *, host: str, tool: str | None = None,
                   unavailable: str | None = None, corrections: Mapping[str, str] | None = None,
                   out: Path | None = None) -> dict[str, Any]:
    project = Path(project).resolve()
    ids = list(ids)
    if not ids or len(set(ids)) != len(ids) or any(not lp.NAME_RE.fullmatch(sid) for sid in ids):
        raise lp.LanePlanError("USAGE", "provide distinct planned still ids with --ids")
    corrections = corrections or {}
    if any(k not in ids or not isinstance(v, str) for k, v in corrections.items()):
        raise lp.LanePlanError("USAGE", "corrections must be {id: text} for listed ids")
    route = _route(host, tool, unavailable)
    with lp.film_ledger_lock(project):
        design = _design_items(project)
        lp._fresh_design_items(project, ids, design)
        tasks = [_task(project, design[sid], corrections.get(sid, "").strip()) for sid in ids]
        request = {"version": 1, "project_sha256": _project_digest(project), "route": route, "tasks": tasks}
        request["request_sha256"] = _digest(_encoded(request))
        path = _artifact(project, "requests", f"{request['request_sha256']}.json")
        _record(path, request)
        if out is not None and out.resolve() != path.resolve():
            _record(out, request)
            path = out.resolve()
    return {"ok": True, "request_path": str(path), "request": request}


def _request(project: Path, path: Path) -> dict[str, Any]:
    code = "HOST_IMAGE_REQUEST_INVALID"
    request = _load(path, code)
    digest = request.get("request_sha256")
    if (not isinstance(digest, str) or not SHA256.fullmatch(digest)
            or request.get("project_sha256") != _project_digest(project)
            or request.get("version") != 1
            or digest != _digest(_encoded({k: v for k, v in request.items() if k != "request_sha256"}))):
        raise lp.LanePlanError(code, "request hash, version or project scope does not match")
    registry = _artifact(project, "requests", f"{digest}.json")
    if _encoded(request) != _encoded(_load(registry, code)):
        raise lp.LanePlanError(code, "request differs from the project export")
    return request


def _approval(request: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any]:
    code = "MUSE_IMAGE_APPROVAL_INVALID"
    if (set(value) != {"version", "request_sha256", "scope", "owner_confirmation"}
            or type(value["version"]) is not int or value["version"] != 1
            or value["request_sha256"] != request["request_sha256"]):
        raise lp.LanePlanError(code, "approval must identify this exact version 1 fallback request")
    scope = value["scope"]
    if (not isinstance(scope, dict) or set(scope) != SCOPE_FIELDS or
            not isinstance(scope["wave_id"], str) or not LABEL.fullmatch(scope["wave_id"]) or
            not isinstance(scope["muse_tag"], str) or not RUNTIME_TAG.fullmatch(scope["muse_tag"]) or
            any(type(scope[k]) is not int or scope[k] < 1 for k in ("shot_version", "take_index")) or
            type(scope["parallel"]) is not bool or scope["quality"] != "max"):
        raise lp.LanePlanError(code, "approval must pin wave_id, tagged runtime, shot_version, take_index, "
                               "parallel and max quality")
    _required_text(value["owner_confirmation"], "explicit Owner confirmation", 2000, code=code)
    return dict(value)


def _fallback_approval(project: Path, request_file: Path | None,
                       approval_file: Path | None) -> tuple[dict[str, Any], dict[str, Any]]:
    if not request_file or not approval_file:
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_REQUIRED", "ask the Owner before using Muse for stills and "
                               "provide --host-request and --muse-image-approval for this exact request")
    request = _request(project, request_file)
    if request["route"]["status"] != FALLBACK:
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_INVALID", "export a request identifying why the host tool is unavailable")
    approval = _approval(request, _load(approval_file, "MUSE_IMAGE_APPROVAL_INVALID"))
    return request, approval


def check_muse_spec(project: Path, request_file: Path | None, approval_file: Path | None, *,
                    scope: Mapping[str, Any], slots: Sequence[Mapping[str, Any]],
                    corrections: Mapping[str, str]) -> dict[str, str] | None:
    if not (request_file or approval_file or enabled(project)):
        return None
    request, approval = _fallback_approval(project, request_file, approval_file)
    if _encoded(approval["scope"]) != _encoded(scope):
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_INVALID", "approval scope differs from this stills wave")
    by_id = {task["shot_id"]: task for task in request["tasks"]}
    ids = [slot["shot_id"] for slot in slots]
    if set(ids) != set(by_id):
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_INVALID", "approval covers a different set of design stills")
    with lp.film_ledger_lock(project):
        design = _design_items(project)
        lp._fresh_design_items(project, ids, design)
        for slot in slots:
            sid = slot["shot_id"]
            task = by_id[sid]
            _check_task(project, design[sid], task)
            refs = [str(project / ref["path"]) for ref in task["references"]]
            if (slot["prompt_text"] != task["prompt_text"] or slot["aspect_ratio"] != task["aspect_ratio"]
                    or corrections.get(sid, "").strip() != task["correction"]
                    or [r["path"] for r in slot["inputs"]] != refs):
                raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_INVALID", f"{sid}: approved prompt or references differ")
        # AFP's batch schema carries no policy extensions. Persist the exact
        # approval locally and recheck it where the frozen job is created.
        _record(_wave_path(project, scope), approval)
    return {"request_sha256": request["request_sha256"], "approval_sha256": _digest(_encoded(approval))}


def _wave_path(project: Path, scope: Mapping[str, Any]) -> Path:
    return _artifact(project, "approved_waves", _digest(_encoded(scope)) + ".json")


def require_approved_batch(project: Path, batch: Mapping[str, Any]) -> None:
    """A raw AFP stills request must match the authorized wave even if it skipped spec."""
    if not enabled(project):
        return
    slots = batch["slots"]
    first = slots[0]
    scope = {name: batch.get(name) for name in ("wave_id", "muse_tag", "quality")}
    scope.update(shot_version=first.get("shot_version"), take_index=first.get("take_index"),
                 parallel=str(first.get("child_key")).endswith(lp.PARALLEL_TAKE_SUFFIX))
    path = _wave_path(project, scope)
    if not path.is_file():
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_REQUIRED", "no approved fallback for this stills wave")
    code = "MUSE_IMAGE_APPROVAL_INVALID"
    approval = _load(path, code)
    digest = approval.get("request_sha256")
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise lp.LanePlanError(code, "missing fallback request identity")
    request, approval = _fallback_approval(project, _artifact(project, "requests", digest + ".json"), path)
    tasks = {task["shot_id"]: task for task in request["tasks"]}
    ids = [slot["shot_id"] for slot in slots]
    if (_encoded(approval["scope"]) != _encoded(scope) or len(ids) != len(tasks) or set(ids) != set(tasks)):
        raise lp.LanePlanError(code, "batch differs from approved wave")
    designs = _design_items(project)
    lp._fresh_design_items(project, ids, designs)
    for slot in slots:
        sid = slot["shot_id"]
        task, still = tasks[sid], slot["still"]
        _check_task(project, designs[sid], task)
        child = f"{sid}_v{scope['shot_version']}_t{scope['take_index']}"
        if scope["parallel"]:
            child += lp.PARALLEL_TAKE_SUFFIX
        if (slot["slot_id"] != sid or slot.get("child_key") != child
                or any(type(slot.get(k)) is not int or slot[k] != scope[k] for k in ("shot_version", "take_index"))
                or still["prompt"] != task["prompt_text"] or still["aspect_ratio"] != task["aspect_ratio"]
                or [ref["sha256"] for ref in still["refs"]] != [ref["sha256"] for ref in task["references"]]):
            raise lp.LanePlanError(code, f"{sid}: batch inputs differ from approved still")


def _receipt_path(project: Path, shot_id: str, digest: str) -> Path:
    return _artifact(project, "reviews", shot_id, f"{digest}.json")


def _effective_prompt(path: Path) -> str:
    try:
        prompt = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        raise lp.LanePlanError("HOST_IMAGE_PROMPT_INVALID", "effective prompt file must be readable UTF-8") from None
    return _required_text(prompt, "effective prompt", 64000, code="HOST_IMAGE_PROMPT_INVALID")


def import_reviewed(project: Path, request_file: Path, shot_id: str, take: Path, *,
                    expect_sha256: str, reviewer: str, note: str, effective_prompt_file: Path,
                    approval_file: Path | None = None) -> dict[str, Any]:
    project = Path(project).resolve()
    if not SHA256.fullmatch(expect_sha256):
        raise lp.LanePlanError("USAGE", "--expect-sha256 must be a lowercase SHA-256 of the reviewed image")
    reviewer = _required_text(reviewer, "reviewer", 128)
    note = _required_text(note, "review note", 2000)
    request = _request(project, request_file)
    approval = None
    if request["route"]["status"] == FALLBACK:
        request, approval = _fallback_approval(project, request_file, approval_file)
    elif approval_file:
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_INVALID", "Muse approval applies only to a fallback request")
    task = next((task for task in request["tasks"] if task["shot_id"] == shot_id), None)
    if task is None:
        raise lp.LanePlanError("HOST_IMAGE_REQUEST_INVALID", "the request does not contain this shot id")
    prompt = _effective_prompt(effective_prompt_file)
    if approval and prompt != task["prompt_text"]:
        raise lp.LanePlanError("MUSE_IMAGE_APPROVAL_INVALID", "effective prompt differs from the approved Muse prompt")
    if not take.is_file():
        raise lp.LanePlanError("TAKE_MISSING", "the reviewed image file is missing")
    data = take.read_bytes()
    if _digest(data) != expect_sha256:
        raise lp.LanePlanError("TAKE_SHA_MISMATCH", "source image differs from the reviewed SHA-256")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG" or image.n_frames != 1:
                raise ValueError("expected a single PNG image")
            width, height = image.size
            image.verify()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise lp.LanePlanError("TAKE_REJECTED", "return a single valid PNG image for review") from None
    # A native wide raster can be rounded by one row or column. Keep the reviewed original bytes.
    if task["aspect_ratio"] == "16:9" and abs(width * 9 - height * 16) > 16:
        raise lp.LanePlanError("TAKE_REJECTED", f"review the final 16:9 PNG before import (got {width}x{height})")
    path = _receipt_path(project, shot_id, expect_sha256)
    receipt = {"version": 1, "request_sha256": request["request_sha256"], "shot_id": shot_id,
               "design_target": task["design_target"], "image_sha256": expect_sha256,
               "route": request["route"], "review": {"verdict": "PASS", "reviewer": reviewer, "note": note},
               "planned_prompt_sha256": task["prompt_sha256"],
               "effective_prompt": prompt, "effective_prompt_sha256": _digest(prompt.encode("utf-8"))}
    if approval:
        receipt["muse_image_approval"] = approval

    def retain_review(item: dict[str, Any], _target: Path, _digest: str, status: str) -> None:
        _check_task(project, item, task)
        if status == "ALREADY_PROMOTED":
            if not path.is_file() or _encoded(_load(path, "HOST_IMAGE_RECEIPT_INVALID")) != _encoded(receipt):
                raise lp.LanePlanError("HOST_IMAGE_RECEIPT_INVALID", "existing image has no matching import receipt")
        else:
            lp._fresh_design_items(project, [shot_id], {shot_id: item})
            _record(path, receipt)

    result = lp.promote(project, shot_id, take, expect_sha256=expect_sha256, before_install=retain_review)
    return {**result, "receipt_path": str(path), "receipt": receipt}


def review_receipt(project: Path, shot_id: str, digest: str) -> dict[str, Any] | None:
    """Return the matching accepted review only while design, refs and target still match."""
    if not lp.NAME_RE.fullmatch(shot_id) or not SHA256.fullmatch(digest):
        return None
    project = Path(project).resolve()
    try:
        receipt = _load(_receipt_path(project, shot_id, digest), "HOST_IMAGE_RECEIPT_INVALID")
        request_sha = receipt["request_sha256"]
        if not SHA256.fullmatch(request_sha):
            return None
        request = _request(project, _artifact(project, "requests", f"{request_sha}.json"))
        task = next(task for task in request["tasks"] if task["shot_id"] == shot_id)
        item = _design_items(project)[shot_id]
        _check_task(project, item, task)
        target = project / item["design_target"]
        lp._relative(target, project, "design target")
        if (shot_id in lp._manifest_ids(project) or shot_id not in lp._wanted_designs(project, {shot_id: item})
                or receipt["version"] != 1 or receipt["shot_id"] != shot_id
                or receipt["image_sha256"] != digest or receipt["design_target"] != task["design_target"]
                or receipt["route"] != request["route"] or _file_digest(target) != digest
                or receipt["planned_prompt_sha256"] != task["prompt_sha256"]
                or receipt["effective_prompt_sha256"] != _digest(receipt["effective_prompt"].encode("utf-8"))
                or receipt["review"]["verdict"] != "PASS"):
            return None
        _required_text(receipt["review"]["reviewer"], "reviewer", 128)
        _required_text(receipt["review"]["note"], "review note", 2000)
        _required_text(receipt["effective_prompt"], "effective prompt", 64000)
        if request["route"]["status"] == FALLBACK:
            _approval(request, receipt["muse_image_approval"])
            if receipt["effective_prompt"] != task["prompt_text"]:
                return None
        return receipt
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError, lp.LanePlanError):
        return None
