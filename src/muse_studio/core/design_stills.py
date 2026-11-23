"""Design stills of a film project as lane slots (P1 onboarding).

Character anchors, character turnarounds and location plates are not manifest shots: they are the images the keyframe
step makes before any shot can be drawn. To send them through the AFP stills lane each one needs a stable shot id and
a render fingerprint, exactly like a manifest shot. ``design_stills.json`` (written by ``lane_plan.plan``) lists them as
shot-like items::

    {"version": 1, "items": [{"shot_id": "CHAR_ANDRE", "design_kind": "anchor", "kf_id": "CHAR_ANDRE",
                              "compiled_prompt": "...", "aspect_ratio": "16:9", "extra_refs": [],
                              "design_target": "assets/anchors/CHAR_ANDRE.png"}]}

The prompt is the keyframe planner's own prompt (``KeyframeComposer.plan_missing_*``), never written by hand. An item
has no ``first_frame_path``: its output is the lane slot's image, and its fingerprint covers prompt + reference images.

Stdlib only: ``design_check`` (run in a child process by AFP intake) and ``job_dir`` read this file.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Dict

DESIGN_STILLS_NAME = "design_stills.json"
DESIGN_KINDS = ("anchor", "turnaround", "plate")
# the AFP lane's own name rule for slot_id / shot_id (lane_jobs._NAME)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
TARGET_ROOTS = (("assets", "anchors"), ("assets", "setups"))
ITEM_KEYS = {"shot_id", "design_kind", "kf_id", "compiled_prompt", "aspect_ratio", "extra_refs", "design_target"}


def safe_relative(raw: Any, what: str) -> str:
    """``raw`` as a posix path relative to the film dir, without ``..``; ValueError otherwise."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{what} must be a non-empty relative path")
    pure = PurePosixPath(raw.replace("\\", "/"))
    if pure.is_absolute() or re.match(r"^[A-Za-z]:", raw) or ".." in pure.parts:
        raise ValueError(f"{what} must stay inside the film dir: {raw!r}")
    return pure.as_posix()


def validate_item(item: Any) -> Dict[str, Any]:
    if not isinstance(item, dict) or set(item) != ITEM_KEYS:
        raise ValueError(f"a design still item has exactly the keys {sorted(ITEM_KEYS)}")
    sid = item["shot_id"]
    if not isinstance(sid, str) or not NAME_RE.match(sid):
        raise ValueError(f"design still shot_id must match {NAME_RE.pattern}: {sid!r}")
    if item["design_kind"] not in DESIGN_KINDS:
        raise ValueError(f"{sid}: design_kind must be one of {DESIGN_KINDS}")
    if not isinstance(item["compiled_prompt"], str) or not item["compiled_prompt"].strip():
        raise ValueError(f"{sid}: compiled_prompt is empty")
    if not isinstance(item["extra_refs"], list):
        raise ValueError(f"{sid}: extra_refs must be a list")
    refs = [safe_relative(r, f"{sid}.extra_refs") for r in item["extra_refs"]]
    target = safe_relative(item["design_target"], f"{sid}.design_target")
    parts = PurePosixPath(target).parts
    if len(parts) != 3 or tuple(parts[:2]) not in TARGET_ROOTS or not target.lower().endswith(".png"):
        raise ValueError(f"{sid}: design_target must be assets/anchors/<name>.png or assets/setups/<name>.png")
    return {**item, "extra_refs": refs, "design_target": target}


def load_design_items(film: Path) -> Dict[str, Dict[str, Any]]:
    """``{shot_id: item}`` of ``<film>/design_stills.json``; ``{}`` when the file does not exist. Raises ValueError /
    OSError when it exists but is malformed (callers fail closed)."""
    path = Path(film) / DESIGN_STILLS_NAME
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("items"), list):
        raise ValueError(f"{path}: expected {{version: 1, items: [...]}}")
    items: Dict[str, Dict[str, Any]] = {}
    for raw in doc["items"]:
        item = validate_item(raw)
        if item["shot_id"] in items:
            raise ValueError(f"{path}: duplicate design still {item['shot_id']}")
        items[item["shot_id"]] = item
    return items


def merge_into(shots: Dict[str, Any], items: Dict[str, Dict[str, Any]], where: str) -> None:
    """Add design ``items`` to ``shots`` (``{shot_id: shot}``) in place. An id already used by a manifest shot is a
    ValueError: one id never names two different renders."""
    clash = sorted(set(shots) & set(items))
    if clash:
        raise ValueError(f"{where}: design still id(s) {', '.join(clash)} collide with manifest shot ids")
    shots.update(items)
