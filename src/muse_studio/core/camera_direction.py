"""A director-authored opening composition and one bounded native camera cue.

The scene axis, reference view and performance stay with the shot. Never
invent a move, flip a plate or turn a post crop into a camera trajectory.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

FLAG = "camera_direction_v1"
LOCKED = {"locked_static", "static_face_free"}
MOVES = {"lateral_slider", "dolly_push_in", "vertical_tilt_up_face_free", "rack_focus"}


def _field(cc: Mapping, key: str) -> str:
    value = cc.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"camera_contract.{key} must be non-empty text")
    return value.strip()


def _number(cc: Mapping, key: str) -> float:
    value = cc.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"camera_contract.{key} must be finite")
    return float(value)


def direction(shot: Mapping[str, Any]) -> dict:
    cc = shot.get("camera_contract")
    if not isinstance(cc, Mapping):
        raise ValueError("camera_contract required")
    lens = _number(cc, "lens_mm")
    if lens <= 0:
        raise ValueError("lens_mm must be positive")
    framing, angle = _field(cc, "framing"), _field(cc, "camera_angle")
    kind = _field(cc, "motion_primitive").lower()
    reason = _field(cc, "motivation")
    opening = f"{framing}, {angle}, {lens:g}mm lens."
    if kind in LOCKED:
        cue = "Locked-off camera throughout."
    else:
        if kind not in MOVES:
            raise ValueError(f"unverified camera move {kind}")
        if shot.get("lock_static_camera") or cc.get("lock_static_camera"):
            raise ValueError("move conflicts with camera lock")
        start, end = _number(cc, "move_start_s"), _number(cc, "move_end_s")
        duration = _number(shot, "duration_s")
        trim = _number(shot, "target_trim_duration_s") if "target_trim_duration_s" in shot else duration
        if not 0 <= start < end <= min(duration, trim):
            raise ValueError("move must finish inside the usable edit")
        source, target = _field(cc, "from_mark"), _field(cc, "to_mark")
        if source.casefold() == target.casefold():
            raise ValueError("move requires distinct marks")
        if kind == "lateral_slider":
            side = _field(cc, "direction").lower()
            if side not in {"left", "right"}:
                raise ValueError("slider requires left or right")
            operation = f"slide camera {side} with foreground parallax"
        elif kind == "dolly_push_in":
            operation = "physical dolly forward at fixed focal length"
        elif kind == "vertical_tilt_up_face_free":
            if cc.get("forbid_faces") is not True:
                raise ValueError("vertical tilt requires a face-free path")
            operation = "tilt up on a fixed head, faces out of frame"
        else:
            if cc.get("focus_direction") not in {"fg_to_bg", "bg_to_fg"}:
                raise ValueError("specify rack focus depth direction")
            depth = "near to far" if cc["focus_direction"] == "fg_to_bg" else "far to near"
            operation = f"rack focus {depth} on a fixed camera"
        cue = f"At {start:g}–{end:g}s {operation} from {source} to {target}, then settle."
    return {"opening": opening, "cue": cue, "motivation": reason, "kind": kind}


def check_prompts(shot: Mapping, limit: int) -> None:
    plan = direction(shot)
    raw = shot.get("prompt_authored") or {}
    if not isinstance(raw, Mapping):
        raise ValueError("missing authored prompt")
    # Exclude dialogue such as "Don't move the camera" from prose checks.
    video = str(raw.get("video_prompt") or "")
    prose = re.sub(r'["“][^"”]*["”]', "", video)
    locked = r"\b(?:locked[ -](?:off|static|camera)|static (?:tripod|camera)|fixed camera|camera (?:stays|remains) (?:fixed|still)|no camera movement)\b"
    if plan["kind"] in MOVES - {"rack_focus"} and re.search(locked, prose, re.I):
        raise ValueError("authored prompt locks a moving camera")
    if plan["kind"] in LOCKED and re.search(r"\b(?:dolly (?:forward|in|out)|tracking shot|camera (?:pans|slides|tilts))\b", prose, re.I):
        raise ValueError("authored prompt moves a locked camera")
    kf, vid = render(plan, str(raw.get("keyframe_prompt") or ""), video)
    if max(len(kf), len(vid)) > limit:
        raise ValueError("camera direction exceeds prompt budget")


def render(plan: Mapping, still: str, video: str) -> tuple[str, str]:
    opening = f"16:9. {plan['opening']}"
    request = f"{opening} {plan['cue']} {video}"
    if re.search(r"hand|finger|phone|badge|hold|touch|pocket|grip|clipboard|tablet|throttle", request, re.I):
        request += " Preserve natural hand anatomy wherever visible."
    return f"{opening} {still}", request


def frame_suffix(location: str, view: str, still: str, refs: Sequence[str]) -> str:
    """Bind the opening to its setup, independently of shot timing."""
    key = json.dumps([location, view, still, list(refs)], separators=(",", ":"))
    return "__" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def frame_matches(shot: Mapping) -> bool:
    prompt = shot.get("authored_keyframe_prompt")
    plan = shot.get("camera_direction")
    if not isinstance(plan, Mapping) or not prompt or not plan.get("opening"):
        return False
    if not prompt.startswith(f"16:9. {plan['opening']} "):
        return False
    suffix = frame_suffix(shot.get("location", ""), shot.get("view_id", ""), prompt,
                          shot.get("authored_keyframe_refs") or [])
    return Path(str(shot.get("first_frame_path") or "")).stem.endswith(suffix)


def coverage(shots: Sequence[Mapping]) -> dict:
    """Describe coverage without assigning artistic merit to a move count."""
    scenes = {}
    for s in shots:
        cc = s.get("camera_contract") or {}
        if not isinstance(cc, Mapping):
            continue
        row = scenes.setdefault(str(s.get("scene_id") or "SC01"), {
            "shots": [], "sizes": Counter(), "angles": Counter(), "moves": Counter(), "longest_repeat": 0})
        size = str(cc.get("framing") or "unknown").strip().casefold()
        angle = str(cc.get("camera_angle") or "unknown").strip().casefold()
        move = str(cc.get("motion_primitive") or "unknown").strip().lower()
        row["shots"].append(s.get("shot_id"))
        for key, value in (("sizes", size), ("angles", angle), ("moves", move)):
            row[key][value] += 1
        setup = (size, angle, s.get("view_id"), move)
        row["_run"] = row.get("_run", 0) + 1 if row.get("_last") == setup else 1
        row["_last"] = setup
        row["longest_repeat"] = max(row["longest_repeat"], row["_run"])
    for row in scenes.values():
        row.pop("_run")
        row.pop("_last")
        issues = []
        if len(row["shots"]) >= 4:
            if len(row["sizes"]) == 1:
                issues.append("SINGLE_SIZE")
            if len(row["angles"]) == 1:
                issues.append("SINGLE_ANGLE")
            if not set(row["moves"]) & (MOVES - {"rack_focus"}):
                issues.append("NO_CAMERA_TRAVEL")
            if row["longest_repeat"] >= 4:
                issues.append("REPEATED_SETUP")
        row["review"] = issues
    return scenes
