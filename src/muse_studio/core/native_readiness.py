"""Read-only native film readiness shared by routing, video spec and frozen job creation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from .design_check import resolve_in_film_path
from .design_stills import load_design_items


def host_project(project: Path, bible: dict) -> bool:
    rules = bible.get("world_rules") or {}
    route_path = project / "route_init.json"
    route = read_document(route_path).get("route")
    if route_path.exists() and not route:
        raise ValueError("Missing or unreadable project route")
    return (route == "muse_native" or rules.get("model_first_contracts_v1") is True
            or rules.get("host_images_v1") is True or (project / "host_images/requests").exists()
            or (project / "authored_shots.json").is_file())


def read_document(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def board_issues(project: Path, shots: list[dict], *, host: bool) -> dict[str, str]:
    """Accept a shared setup only if the shot has the planned key and exact target."""
    items = load_design_items(project)
    by_key = {d["kf_id"]: d for d in items.values() if d["shot_id"].startswith("KF_")}
    issues = {}
    for shot in shots:
        sid = shot["shot_id"]
        raw = resolve_in_film_path(project, shot.get("first_frame_path"))
        frame = Path(raw).resolve() if raw else None
        design = by_key.get(shot.get("keyframe_key")) or items.get("KF_" + sid)
        if not frame or not frame.is_file():
            issues[sid] = "FIRST_FRAME_MISSING"
        elif not frame.is_relative_to(project.resolve()):
            issues[sid] = "KEYFRAME_OUTSIDE_PROJECT"
        elif frame.is_relative_to((project / "assets/anchors").resolve()):
            issues[sid] = "ANCHOR_INSTEAD_OF_KEYFRAME"
        elif design and frame != (project / design["design_target"]).resolve():
            issues[sid] = "KEYFRAME_TARGET_MISMATCH"
        elif host:
            from .host_images import review_receipt

            if not design or design["kf_id"] != shot.get("keyframe_key"):
                issues[sid] = "KEYFRAME_DESIGN_MISSING"
            elif shot.get("model_first_authored") and (
                design["compiled_prompt"] != shot.get("authored_keyframe_prompt")
                or design["extra_refs"] != shot.get("authored_keyframe_refs")
            ):
                issues[sid] = "KEYFRAME_DESIGN_CHANGED"
            elif not review_receipt(project, design["shot_id"], file_digest(frame)):
                issues[sid] = "KEYFRAME_REVIEW_MISSING_OR_STALE"
    return issues


def input_digest(project: Path, manifest: Mapping[str, Any]) -> str:
    """Bind preflight and previews to the same authored inputs and actual frame bytes."""
    hashes = {}
    for name in ("story_bible.json", "beats.json", "shots_manifest.json", "scene_packages.json", "authored_shots.json"):
        path = project / name
        if path.is_file():
            hashes[name] = file_digest(path)
    for shot in manifest["shots"]:
        for raw in [shot.get("first_frame_path"), *(shot.get("extra_refs") or [])]:
            path = resolve_in_film_path(project, raw)
            if path and path not in hashes:
                hashes[path] = file_digest(Path(path)) if Path(path).is_file() else None
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def next_native_step(project: Path, manifest: dict) -> tuple[str, str] | None:
    """The first missing pre-video receipt for a host-image project."""
    from .continuity_forensics import check_cold_audience_gate
    from .preprod_review import keyframes_block

    if not manifest.get("shots"):
        return "compile_contracts", "Missing or empty shot manifest"
    block = keyframes_block(project)
    if block:
        return "preprod_review", block
    issues = board_issues(project, manifest["shots"], host=True)
    if issues:
        return "keyframes", str(list(issues.items())[:6])
    digest = input_digest(project, manifest)
    flight = read_document(project / "preflight_report.json")
    if flight.get("passed") is not True or flight.get("inputs_sha256") != digest:
        return "preflight", "Missing, failed or stale preflight"
    continuity = check_cold_audience_gate(project, stage="keyframes")
    if not continuity["ok"]:
        return "continuity", continuity["reason"]
    report = read_document(project / "ANIMATIC/animatic_report.json")
    preview = project / "ANIMATIC/animatic_preview.mp4"
    if (report.get("animatic_verdict_tier") != "CREATIVE_ANIMATIC_ELIGIBLE"
            or report.get("scratch_audio_enabled") is not True or report.get("speech_clipping_shots") != []
            or report.get("placeholder_slates_count") != 0
            or report.get("real_boards_count") != len(manifest["shots"])
            or report.get("shots_count") != len(manifest["shots"])
            or report.get("inputs_sha256") != digest or not preview.is_file()
            or report.get("preview_sha256") != file_digest(preview)):
        return "animatic", "Missing, incomplete or stale internal preview"
    return None


def require_native_inputs(project: Path) -> None:
    """Recheck before booking a wave and again before freezing media."""
    bible_path = project / "story_bible.json"
    bible = json.loads(bible_path.read_text(encoding="utf-8-sig")) if bible_path.exists() else {}
    if not isinstance(bible, dict):
        raise ValueError("Invalid story bible")
    manifest = read_document(project / "shots_manifest.json")
    authored = any(s.get("model_first_authored") for s in manifest.get("shots", []) if isinstance(s, dict))
    if not bible and (authored or host_project(project, {})):
        raise ValueError("Missing or unreadable story bible")
    if not authored and not host_project(project, bible):
        return
    step = next_native_step(project, manifest)
    if step:
        raise ValueError(f"{step[0]}: {step[1]}")
