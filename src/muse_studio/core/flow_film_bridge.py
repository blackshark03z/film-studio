"""Production Muse-to-Google-Flow Bridge (`python -m muse_studio.core.flow_film_bridge`).

Reads a Muse FilmStudio project (`shots_manifest.json`, `story_bible.json`, `KEYFRAMES/`),
snaps/routes shots onto Google Flow lanes (`hybrid_saver` default: discrete `{4, 6, 8}s`
no-dialogue shots -> 0-credit `Veo 3.1 - Lite [Lower Priority]`; `5->6` & `7->8` snap
when no dialogue needs exact length; `9..15s` -> `Omni 1.2 Flash 720p`), drives
`FlowStaggeredQueue` with `auto_resume_on_rate_limit=True`, updates `shots_manifest.json`
atomically under `film_ledger_lock`, runs optional inline `FilmQCEngine` per clip,
and emits `FLOW_JOBS/flow_run_report.json`.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from film_pipeline.providers.capability import get_capability
from film_pipeline.providers.flow_rate_guard import (
    DEFAULT_ENDPOINT_COOLDOWN_S,
    DEFAULT_MAX_INFLIGHT,
)
from film_pipeline.providers.flow_staggered_queue import (
    HARD_HALT_MARKERS,
    FlowQueueItem,
    FlowStaggeredQueue,
    UltraRouteDecision,
    _classify_stop,
    _is_confirmed_provider_failure,
    _omni_credits,
    route_ultra_job,
)

try:
    from .film_ledger_lock import film_ledger_lock
    from .film_qc_engine import FilmQCEngine
except ImportError:  # pragma: no cover
    from muse_studio.core.film_ledger_lock import film_ledger_lock
    from muse_studio.core.film_qc_engine import FilmQCEngine


MIN_VALID_CLIP_BYTES = 10_000
VALID_BRIDGE_LANES = ("hybrid_saver", "relaxed_0cr", "paid_standard", "paid_omni", "auto")
UNSETTLED_SUBMISSION_PHASES = frozenset(
    {"SUBMITTING", "SUBMITTED", "WAITING", "RENDERING", "RECONCILING"}
)
UNSETTLED_RECEIPT_RESULTS = frozenset(
    {
        "PENDING",
        "UNBOUND",
        "AMBIGUOUS",
        "SUBMITTED_DEFERRED",
        "SUBMIT_UNCONFIRMED",
        "DOWNLOAD_FAILED",
        "NO_VIDEO_UNDER_TILE",
        "FLOW_RATE_LIMITED",
        "TIMEOUT",
    }
)
UNSETTLED_RECEIPT_PREFIXES = (
    "DOWNLOAD_FAILED",
    "NO_VIDEO_UNDER_TILE",
    "FLOW_RATE_LIMITED",
    "TIMEOUT",
    "SUBMIT_UNCONFIRMED",
)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_copy_file(src: Path, dst: Path) -> None:
    src = Path(src)
    dst = Path(dst)
    if src.resolve() == dst.resolve():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dst.name + ".", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with src.open("rb") as src_fh, os.fdopen(fd, "wb") as dst_fh:
            shutil.copyfileobj(src_fh, dst_fh)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.replace(tmp_path, dst)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _read_json_optional(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _resolution_label(height: int | None) -> str:
    if not height or height <= 0:
        return ""
    if height >= 2160:
        return "2160p"
    if height >= 1080:
        return "1080p"
    if height >= 720:
        return "720p"
    if height <= 400:
        return "360p"
    return f"{int(height)}p"


def _probe_video_metadata(clip_path: Path) -> dict[str, Any]:
    info, err = FilmQCEngine.probe_clip(clip_path)
    if err or not isinstance(info, Mapping):
        return {}
    height = int(info.get("height") or 0)
    duration = float(info.get("duration") or 0.0)
    return {
        "duration_s": round(duration, 3) if duration > 0 else None,
        "width": int(info.get("width") or 0),
        "height": height,
        "resolution": _resolution_label(height),
        "size_bytes": int(info.get("size_bytes") or 0),
    }


def _shot_has_native_dialogue(shot: Mapping[str, Any]) -> bool:
    audio_mode = str(shot.get("audio_mode") or "").strip().upper()
    if audio_mode == "HYBRID_VO":
        return False
    dialogue = str(shot.get("dialogue") or shot.get("dialogue_text") or "").strip()
    return bool(dialogue)


def snap_duration_for_bridge(
    duration_s: Any,
    *,
    lane: str = "hybrid_saver",
    has_dialogue: bool = False,
    exact_duration_required: bool = False,
) -> int:
    """Validate duration in `3..15s` and snap `5->6` / `7->8` on `hybrid_saver` when no dialogue needs exact length."""
    if isinstance(duration_s, bool):
        raise ValueError(f"Invalid boolean duration_s={duration_s!r}")
    dur = int(round(float(duration_s)))
    if dur < 3 or dur > 15:
        raise ValueError(f"Unsupported shot duration_s={dur}: must be within 3..15s")
    lane_key = str(lane or "hybrid_saver").strip().lower()
    if lane_key == "hybrid_saver" and not has_dialogue and not exact_duration_required:
        if dur == 5:
            return 6
        if dur == 7:
            return 8
    return dur


def _build_char_visual_map(story_bible: Mapping[str, Any] | None) -> tuple[dict[str, str], list[tuple[re.Pattern[str], str]]]:
    """Build character ID -> concise visual role anchor (zero proper names) to prevent Veo celebrity-name false blocks."""
    if not isinstance(story_bible, Mapping):
        return {}, []
    chars = story_bible.get("characters")
    if not isinstance(chars, list) or not chars:
        return {}, []
    id_to_vis: dict[str, str] = {}
    token_pairs: list[tuple[str, str]] = []
    for ch in chars:
        if not isinstance(ch, Mapping):
            continue
        cid = str(ch.get("id") or "").strip()
        if not cid:
            continue
        age = ch.get("age")
        gender = str(ch.get("gender") or "").strip().lower()
        noun = "woman" if gender in ("female", "woman") else ("man" if gender in ("male", "man") else "person")
        look = str(ch.get("look_verbatim") or ch.get("look") or "").strip()
        # Extract wearing clause if available for crisp wardrobe anchor
        wear_m = re.search(r"\bwearing\s+([^.,;]+)", look, re.I)
        hair_m = re.search(r"\b([a-z-]+(?:gray|blonde|brown|white|black|silver|sandy|chestnut)[a-z-]*\s+hair)\b", look, re.I)
        age_part = f"{int(age)}-year-old " if isinstance(age, (int, float)) and int(age) > 0 else ""
        hair_part = f" with {hair_m.group(1).lower()}" if hair_m else ""
        wear_part = f" in {wear_m.group(1).strip()}" if wear_m else ""
        vis_label = f"the {age_part}{noun}{hair_part}{wear_part}".strip()
        # Cap length cleanly
        if len(vis_label) > 95:
            vis_label = f"the {age_part}{noun}{hair_part}".strip()
        id_to_vis[cid] = vis_label
        token_pairs.append((cid, vis_label))
        full_name = str(ch.get("name") or "").strip()
        if full_name:
            token_pairs.append((full_name, vis_label))
            for part in full_name.split():
                if len(part) >= 3:
                    token_pairs.append((part, vis_label))
        for al in ch.get("aliases") or []:
            al_s = str(al or "").strip()
            if len(al_s) >= 3 and al_s.lower() not in {"chief", "deputy", "coach", "sir", "ma'am"}:
                token_pairs.append((al_s, vis_label))
    # Longest tokens first so "Franklyn Olson" matches before "Franklyn"
    seen_tok: set[str] = set()
    compiled_subs: list[tuple[re.Pattern[str], str]] = []
    for raw_tok, repl in sorted(token_pairs, key=lambda kv: -len(kv[0])):
        k_low = raw_tok.lower()
        if k_low in seen_tok:
            continue
        seen_tok.add(k_low)
        compiled_subs.append((re.compile(rf"\b{re.escape(raw_tok)}\b"), repl))
    return id_to_vis, compiled_subs


def _sanitize_outside_quotes(text: str, subs: Sequence[tuple[re.Pattern[str], str]]) -> str:
    """Replace proper character names/IDs ONLY outside double-quoted spoken dialogue spans."""
    if not text or not subs:
        return text
    parts = re.split(r'("[^"]*")', text)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        for pat, repl in subs:
            seg = pat.sub(repl, seg)
        seg = re.sub(r"\b(?:Chief|Deputy|Chair|Coach|Mr\.|Ms\.|Mrs\.)\s+the\b", "the", seg)
        parts[idx] = seg
    return "".join(parts)


def build_flow_cinema_prompt(
    shot: Mapping[str, Any],
    *,
    beat: Mapping[str, Any] | None = None,
    story_bible: Mapping[str, Any] | None = None,
    duration_s: int | None = None,
) -> str:
    """Build a concise, celebrity-filter-safe Directing v3 Flow video prompt when `story_bible` has cast; else raw prompt."""
    raw_prompt = str(shot.get("compiled_prompt") or shot.get("video_prompt") or shot.get("prompt") or "").strip()
    id_to_vis, subs = _build_char_visual_map(story_bible)
    if not id_to_vis:
        return raw_prompt

    src_b = beat if isinstance(beat, Mapping) else {}
    dur = int(duration_s or shot.get("duration_s") or src_b.get("duration_s") or 8)
    framing = str(shot.get("framing") or src_b.get("framing") or "Medium Wide Shot").strip()
    angle = _sanitize_outside_quotes(str(shot.get("camera_angle") or src_b.get("camera_angle") or "").strip(), subs)
    motion_doc = shot.get("intentional_camera_motion") or src_b.get("intentional_camera_motion") or {}
    native_3d = bool(motion_doc.get("native_3d")) if isinstance(motion_doc, Mapping) else False
    motion_kind = str(motion_doc.get("kind") or "static") if isinstance(motion_doc, Mapping) else "static"

    if native_3d:
        cam_lead = f"Smooth continuous 3D cinema camera movement ({motion_kind.replace('_', ' ')}), {dur} seconds, 16:9: {framing}, {angle}."
    else:
        cam_lead = f"Locked-off static 35mm cinema tripod shot, {dur} seconds, 16:9: {framing}, {angle}."

    loc_id = str(shot.get("location") or src_b.get("location") or "").strip()
    loc_desc = ""
    amb_sound = "quiet natural room tone and winter air"
    if isinstance(story_bible, Mapping):
        for loc in story_bible.get("locations") or []:
            if isinstance(loc, Mapping) and str(loc.get("id") or "").strip() == loc_id:
                raw_loc = str(loc.get("look_verbatim") or loc.get("name") or "").strip()
                # First concise clause of location look
                loc_desc = _sanitize_outside_quotes(raw_loc.split(";")[0].strip().rstrip("."), subs)
                amb_sound = str(loc.get("ambient_sound") or amb_sound).strip()
                break

    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    in_frame = list(blk.get("in_frame") or []) if "in_frame" in blk else list(shot.get("characters_present") or [])
    spatial_anchor = _sanitize_outside_quotes(str(blk.get("spatial_anchor") or "").strip(), subs)

    action_raw = str(src_b.get("action_summary") or shot.get("action_summary") or shot.get("action") or "").strip()
    action_clean = _sanitize_outside_quotes(action_raw, subs)
    if not in_frame and re.search(r"\bthe \d+-year-old\b", action_clean):
        # Faceless establishing/cutaway shot: drop trailing human action clause so empty plate stays human-free
        action_clean = re.split(r"\s+(?:and|while|as)\s+the \d+-year-old\b", action_clean, maxsplit=1)[0].strip()

    audio_mode = str(shot.get("audio_mode") or src_b.get("audio_mode") or "").strip().upper()
    vo_text = str(shot.get("voiceover_text") or src_b.get("voiceover_text") or "").strip()
    dlg_text = str(shot.get("dialogue") or src_b.get("dialogue") or "").strip()
    spk_id = str(shot.get("speaker_id") or src_b.get("speaker_id") or shot.get("speaker") or "").strip()
    addr_id = str(shot.get("addressee") or src_b.get("addressee") or "").strip()

    if audio_mode == "NATIVE_OFFSCREEN_VO" or bool(shot.get("offscreen_narrator")):
        spoken_text = vo_text or dlg_text
        audio_clause = (
            f'Off-screen voiceover by a calm, weathered 55-year-old American male narrator in a steady warm baritone voice says: '
            f'"{spoken_text}". Any visible characters in frame keep their mouths completely closed with zero lip movement.'
        )
    elif audio_mode == "NATIVE_DIALOGUE" and dlg_text:
        spk_vis = id_to_vis.get(spk_id, "the speaker")
        addr_vis = id_to_vis.get(addr_id, "")
        toward = f" toward {addr_vis}" if addr_vis and addr_id != spk_id else ""
        audio_clause = (
            f'{spk_vis.capitalize()} speaks clearly in natural American English{toward}: "{dlg_text}". '
            f"Only the speaker moves their lips; any listener keeps their mouth closed."
        )
    else:
        if not in_frame:
            audio_clause = "Empty architectural/prop shot with zero people and no speech."
        else:
            audio_clause = "All visible characters keep their mouths completely closed, no speaking."

    pieces = [cam_lead]
    if loc_desc:
        pieces.append(f"Setting: {loc_desc}.")
    if action_clean:
        pieces.append(action_clean if action_clean.endswith(".") else f"{action_clean}.")
    if spatial_anchor:
        pieces.append(spatial_anchor)
    pieces.append(audio_clause)
    pieces.append(
        f"Ambient sound: {amb_sound}, no background music. Photorealistic 35mm cinema film, natural film grain, zero on-screen text or watermarks."
    )
    return " ".join(p for p in pieces if p).strip()


def resolve_shot_prompt(
    shot: Mapping[str, Any],
    *,
    beat: Mapping[str, Any] | None = None,
    story_bible: Mapping[str, Any] | None = None,
    duration_s: int | None = None,
) -> str:
    """Extract deterministic Flow video prompt from a manifest shot entry (celebrity-filter-safe when `story_bible` has cast)."""
    if isinstance(story_bible, Mapping) and story_bible.get("characters"):
        built = build_flow_cinema_prompt(shot, beat=beat, story_bible=story_bible, duration_s=duration_s)
        if built:
            return built
    return str(shot.get("compiled_prompt") or shot.get("video_prompt") or shot.get("prompt") or "").strip()


def _resolve_candidate_path(raw: Any, project_dir: Path) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    p = Path(text)
    if p.is_absolute():
        return p if p.is_file() else None
    rel = project_dir / p
    if rel.is_file():
        return rel
    return p if p.is_file() else None


def resolve_shot_keyframe(shot: Mapping[str, Any], project_dir: Path) -> Path | None:
    """Resolve the start keyframe for `shot`, preferring `keyframe_path`, then `KEYFRAMES/<shot_id>.png`."""
    sid = str(shot.get("shot_id") or shot.get("id") or "").strip()
    for field in ("keyframe_path",):
        hit = _resolve_candidate_path(shot.get(field), project_dir)
        if hit is not None:
            return hit
    if sid:
        for folder in ("KEYFRAMES", "keyframes"):
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                cand = project_dir / folder / f"{sid}{ext}"
                if cand.is_file():
                    return cand
    for field in ("first_frame_path",):
        hit = _resolve_candidate_path(shot.get(field), project_dir)
        if hit is not None:
            return hit
    return None


def resolve_shot_end_frame(shot: Mapping[str, Any], project_dir: Path) -> Path | None:
    """Resolve optional end frame for `shot`, if explicitly specified and present on disk."""
    for field in ("end_keyframe_path", "last_frame_path"):
        hit = _resolve_candidate_path(shot.get(field), project_dir)
        if hit is not None:
            return hit
    return None


def _parse_filter_tokens(values: Sequence[str] | str | None) -> set[str]:
    if not values:
        return set()
    raw_list = [values] if isinstance(values, str) else list(values)
    out: set[str] = set()
    for item in raw_list:
        for part in str(item or "").split(","):
            clean = part.strip()
            if clean:
                out.add(clean)
    return out


def _shot_scene_id(shot: Mapping[str, Any], beat_scene_map: Mapping[str, str]) -> str:
    sc = str(shot.get("scene_id") or "").strip()
    if sc:
        return sc
    bid = str(shot.get("beat_id") or "").strip()
    if bid and bid in beat_scene_map:
        return beat_scene_map[bid]
    return str(shot.get("chapter_id") or "").strip()


def _load_beat_scene_map(project_dir: Path) -> dict[str, str]:
    raw_beats = _read_json_optional(project_dir / "beats.json")
    if isinstance(raw_beats, Mapping):
        raw_beats = raw_beats.get("beats") or []
    out: dict[str, str] = {}
    if isinstance(raw_beats, list):
        for b in raw_beats:
            if isinstance(b, Mapping):
                bid = str(b.get("beat_id") or "").strip()
                sc = str(b.get("scene_id") or "").strip()
                if bid and sc:
                    out[bid] = sc
    return out


def _build_eval_shot(
    shot: Mapping[str, Any],
    story_bible: Mapping[str, Any] | None,
    keyframe_path: Path,
    prompt_text: str,
) -> dict[str, Any]:
    eval_shot = dict(shot)
    eval_shot.setdefault("shot_id", str(shot.get("shot_id") or shot.get("id") or ""))
    eval_shot.setdefault("prompt", prompt_text)
    eval_shot["first_frame_path"] = str(keyframe_path)
    if isinstance(story_bible, Mapping) and isinstance(story_bible.get("world_rules"), Mapping):
        eval_shot.setdefault("world_rules", dict(story_bible["world_rules"]))
    return eval_shot


def _attempts_dir(project_dir: Path) -> Path:
    return Path(project_dir) / "FLOW_JOBS" / "attempts"


def _discover_attempt_files(project_dir: Path, shot_id: str) -> list[tuple[int, Path, Path]]:
    """Return sorted `[(attempt_no, take_json_path, mp4_path), ...]` for `shot_id`."""
    attempts_dir = _attempts_dir(project_dir)
    clips_dir = Path(project_dir) / "CLIPS"
    flow_jobs_dir = Path(project_dir) / "FLOW_JOBS"
    pat = re.compile(rf"^{re.escape(shot_id)}_att(\d+)$")
    by_no: dict[int, tuple[Path, Path]] = {}

    if attempts_dir.is_dir():
        for take_p in attempts_dir.glob(f"{shot_id}_att*.take.json"):
            base = take_p.name[: -len(".take.json")]
            m = pat.match(base)
            if m:
                att_no = int(m.group(1))
                by_no[att_no] = (take_p, attempts_dir / f"{base}.mp4")
        for mp4_p in attempts_dir.glob(f"{shot_id}_att*.mp4"):
            m = pat.match(mp4_p.stem)
            if m:
                att_no = int(m.group(1))
                by_no.setdefault(att_no, (attempts_dir / f"{mp4_p.stem}.take.json", mp4_p))

    legacy_takes = [
        (flow_jobs_dir / f"{shot_id}.take.json", clips_dir / f"{shot_id}.mp4"),
        (clips_dir / f"{shot_id}.take.json", clips_dir / f"{shot_id}.mp4"),
    ]
    for l_take, l_mp4 in legacy_takes:
        if l_take.is_file() and 0 not in by_no:
            by_no[0] = (l_take, l_mp4)
            break

    return [(n, *by_no[n]) for n in sorted(by_no)]


def _is_unsettled_submitted_receipt(doc: Mapping[str, Any]) -> bool:
    if bool(doc.get("provider_no_clip")):
        return False
    phase = str(doc.get("submission_phase") or "").strip().upper()
    res = str(doc.get("result") or "").strip().upper()
    if res.startswith("PRE_SUBMIT_ERROR") or phase == "PREPARING":
        return False
    if phase in UNSETTLED_SUBMISSION_PHASES and (
        res in UNSETTLED_RECEIPT_RESULTS
        or res.startswith(UNSETTLED_RECEIPT_PREFIXES)
        or not res
    ):
        return True
    return False


def _find_latest_unpromoted_passed_attempt(
    project_dir: Path, shot_id: str
) -> dict[str, Any] | None:
    """Detect a completed `PASSED` attempt `.mp4` downloaded before a crash prior to `CLIPS/` promotion."""
    discovered = _discover_attempt_files(project_dir, shot_id)
    for att_no, take_p, mp4_p in reversed(discovered):
        if not take_p.is_file() or not mp4_p.is_file():
            continue
        try:
            if mp4_p.stat().st_size <= MIN_VALID_CLIP_BYTES:
                continue
            doc = json.loads(take_p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, Mapping) and str(doc.get("result") or "").strip().upper() == "PASSED":
            return {
                "attempt_no": att_no,
                "take_path": take_p,
                "mp4_path": mp4_p,
                "receipt": dict(doc),
            }
    return None


def _find_latest_unsettled_receipt(
    project_dir: Path, shot_id: str
) -> dict[str, Any] | None:
    discovered = _discover_attempt_files(project_dir, shot_id)
    for att_no, take_p, mp4_p in reversed(discovered):
        if not take_p.is_file():
            continue
        try:
            doc = json.loads(take_p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, Mapping) and _is_unsettled_submitted_receipt(doc):
            return {
                "attempt_no": att_no,
                "take_path": take_p,
                "mp4_path": mp4_p,
                "receipt": dict(doc),
            }
    return None


def _route_from_receipt(
    doc: Mapping[str, Any],
    fallback_item: FlowQueueItem,
    lane_key: str,
) -> UltraRouteDecision:
    raw_route = doc.get("route")
    if isinstance(raw_route, Mapping):
        try:
            return UltraRouteDecision(
                lane=str(raw_route.get("lane") or lane_key),
                model=str(raw_route.get("model") or "Omni 1.2 Flash"),
                priority=str(raw_route.get("priority") or ""),
                resolution=str(raw_route.get("resolution") or "720p"),
                duration_s=int(raw_route.get("duration_s") or fallback_item.duration_s),
                outputs=str(raw_route.get("outputs") or "x1"),
                expected_credits=float(raw_route.get("expected_credits") or 0.0),
                upscale_1080p=bool(raw_route.get("upscale_1080p", True)),
            )
        except (TypeError, ValueError):
            pass

    model_str = str(doc.get("model") or "").strip()
    prio_str = str(doc.get("priority") or "").strip().lower()
    raw_dur = doc.get("duration_s", doc.get("duration", fallback_item.duration_s))
    try:
        dur = max(3, min(15, int(round(float(raw_dur)))))
    except (TypeError, ValueError):
        dur = fallback_item.duration_s

    ml = model_str.lower()
    if "[lower priority]" in ml or prio_str == "relaxed":
        return UltraRouteDecision(
            lane="relaxed_0cr",
            model="Veo 3.1 - Lite",
            priority="relaxed",
            resolution="720p",
            duration_s=dur,
            outputs="x1",
            expected_credits=0.0,
            upscale_1080p=fallback_item.upscale_1080p,
        )
    if "veo 3.1" in ml:
        return UltraRouteDecision(
            lane="paid_standard",
            model="Veo 3.1 - Lite",
            priority="standard",
            resolution="720p",
            duration_s=dur,
            outputs="x1",
            expected_credits=5.0,
            upscale_1080p=fallback_item.upscale_1080p,
        )
    if "omni" in ml:
        raw_cr = doc.get("flow_credits", doc.get("expected_credits"))
        exp_cr = float(raw_cr) if raw_cr is not None else _omni_credits(dur)
        return UltraRouteDecision(
            lane="paid_omni",
            model="Omni 1.2 Flash",
            priority="",
            resolution=str(doc.get("resolution") or "720p"),
            duration_s=dur,
            outputs="x1",
            expected_credits=exp_cr,
            upscale_1080p=fallback_item.upscale_1080p,
        )
    return route_ultra_job(fallback_item, default_lane=lane_key)


def _registry_model_for_route(route: Mapping[str, Any]) -> str:
    lane = str(route.get("lane") or "").strip().lower()
    model = str(route.get("model") or "").strip().lower()
    prio = str(route.get("priority") or "").strip().lower()
    res = str(route.get("resolution") or "720p").strip().lower()
    if lane == "relaxed_0cr" or prio == "relaxed" or "[lower priority]" in model:
        return "veo-3.1-lite-relaxed"
    if "veo 3.1" in model or lane == "paid_standard":
        return "veo-3.1-lite"
    if "omni" in model or lane == "paid_omni":
        return "omni-1.2-flash" if res == "360p" else "omni-1.2-flash-720p"
    return "omni-1.2-flash-720p"


def _attempt_charged_credits(attempt_entry: Mapping[str, Any]) -> tuple[float, str, bool]:
    """Compute actual credits spent on one attempt using `registry/flow.json` `charged_on` rules."""
    route = attempt_entry.get("route") or {}
    manifest = attempt_entry.get("manifest") or {}
    raw_res = str(attempt_entry.get("result") or manifest.get("result") or "").strip()
    upper_res = raw_res.upper()
    phase = str(
        attempt_entry.get("submission_phase") or manifest.get("submission_phase") or ""
    ).strip().upper()
    reg_model = _registry_model_for_route(route)
    cap = get_capability("flow", reg_model)

    if upper_res.startswith(
        ("ABORTED", "MISSING_RESULT", "NOT_SUBMITTED", "PREPARING", "BASELINE_SCAN_FAILED")
    ) or (upper_res == "PENDING" and phase == "PREPARING"):
        norm = "NOT_SUBMITTED"
    else:
        norm = cap.normalize(raw_res or "MISSING_RESULT")

    is_charged = bool(cap.charged(norm))
    if not is_charged:
        return (0.0, norm, False)

    credits_val = manifest.get("flow_credits")
    if credits_val is None:
        credits_val = route.get("expected_credits", 0.0)
    return (round(float(credits_val or 0.0), 4), norm, True)


def _sum_shot_attempt_credits(
    attempt_history: Sequence[Mapping[str, Any]],
) -> tuple[float, list[dict[str, Any]]]:
    total = 0.0
    annotated: list[dict[str, Any]] = []
    for entry in attempt_history:
        charged, norm, is_charged = _attempt_charged_credits(entry)
        total += charged
        rec = dict(entry)
        rec["normalized_result"] = norm
        rec["charged"] = is_charged
        rec["credits_charged"] = round(charged, 2)
        annotated.append(rec)
    return (round(total, 2), annotated)


def prepare_bridge_jobs(
    project_dir: Path,
    *,
    scene: Sequence[str] | str | None = None,
    shot_ids: Sequence[str] | str | None = None,
    lane: str = "hybrid_saver",
    force: bool = False,
) -> dict[str, Any]:
    """Load `shots_manifest.json`, detect unsettled custody receipts, allocate `_att<N>.mp4` paths, and emit `FlowQueueItem`s."""
    project_dir = Path(project_dir)
    manifest_path = project_dir / "shots_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"shots_manifest.json not found in {project_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    shots = manifest.get("shots")
    if not isinstance(shots, list):
        raise ValueError(f"Invalid shots_manifest.json in {project_dir}: expected 'shots' list")

    lane_key = str(lane or "hybrid_saver").strip().lower()
    if lane_key not in VALID_BRIDGE_LANES:
        raise ValueError(f"Unsupported lane={lane!r}; expected one of {VALID_BRIDGE_LANES}")

    scene_filter = _parse_filter_tokens(scene)
    shot_filter = _parse_filter_tokens(shot_ids)
    beat_scene_map = _load_beat_scene_map(project_dir)
    raw_beats_doc = _read_json_optional(project_dir / "beats.json")
    if isinstance(raw_beats_doc, Mapping):
        raw_beats_list = raw_beats_doc.get("beats") or []
    elif isinstance(raw_beats_doc, list):
        raw_beats_list = raw_beats_doc
    else:
        raw_beats_list = []
    beat_by_id: dict[str, Mapping[str, Any]] = {
        str(b.get("beat_id") or "").strip(): b
        for b in raw_beats_list
        if isinstance(b, Mapping) and str(b.get("beat_id") or "").strip()
    }
    story_bible = _read_json_optional(project_dir / "story_bible.json")

    prompts_dir = project_dir / "FLOW_JOBS" / "prompts"
    attempts_dir = _attempts_dir(project_dir)
    clips_dir = project_dir / "CLIPS"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    attempts_dir.mkdir(parents=True, exist_ok=True)
    clips_dir.mkdir(parents=True, exist_ok=True)

    items: list[FlowQueueItem] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    unsettled_by_id: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []

    for shot in shots:
        if not isinstance(shot, Mapping):
            continue
        sid = str(shot.get("shot_id") or shot.get("id") or "").strip()
        if not sid:
            continue
        sc_id = _shot_scene_id(shot, beat_scene_map)
        if scene_filter and sc_id not in scene_filter:
            continue
        if shot_filter and sid not in shot_filter:
            continue

        clip_mp4 = clips_dir / f"{sid}.mp4"
        unsettled = _find_latest_unsettled_receipt(project_dir, sid)
        unpromoted_passed = (
            _find_latest_unpromoted_passed_attempt(project_dir, sid)
            if (unsettled is None and not force)
            else None
        )
        status_now = str(shot.get("status") or "").strip().upper()
        if (
            unsettled is None
            and not force
            and status_now in ("GENERATED", "QC_PASSED")
            and clip_mp4.is_file()
            and clip_mp4.stat().st_size > MIN_VALID_CLIP_BYTES
        ):
            skipped.append({"shot_id": sid, "reason": f"ALREADY_{status_now}", "video_path": str(clip_mp4)})
            continue

        raw_dur = shot.get("duration_s", 8)
        has_dialogue = _shot_has_native_dialogue(shot)
        exact_req = bool(shot.get("exact_duration_required", False))
        snapped_dur = snap_duration_for_bridge(
            raw_dur,
            lane=lane_key,
            has_dialogue=has_dialogue,
            exact_duration_required=exact_req,
        )

        beat_obj = beat_by_id.get(str(shot.get("beat_id") or "").strip())
        prompt_text = resolve_shot_prompt(
            shot,
            beat=beat_obj,
            story_bible=story_bible,
            duration_s=snapped_dur,
        )
        if not prompt_text:
            raise ValueError(f"Shot {sid!r} has no compiled_prompt / video_prompt / prompt")
        keyframe = resolve_shot_keyframe(shot, project_dir)
        if keyframe is None:
            raise FileNotFoundError(
                f"Start keyframe not found for shot {sid!r} (checked keyframe_path, KEYFRAMES/{sid}.png, first_frame_path)"
            )
        end_frame = resolve_shot_end_frame(shot, project_dir)

        discovered = _discover_attempt_files(project_dir, sid)
        next_att = max((n for n, _, _ in discovered), default=0) + 1
        attempt_mp4 = attempts_dir / f"{sid}_att{next_att}.mp4"
        prompt_file = prompts_dir / f"{sid}_att{next_att}.txt"
        legacy_prompt_file = prompts_dir / f"{sid}.txt"

        common_meta = {
            "shot_id": sid,
            "scene_id": sc_id,
            "raw_duration_s": raw_dur,
            "snapped_duration_s": snapped_dur,
            "has_dialogue": has_dialogue,
            "keyframe_path": keyframe,
            "end_frame_path": end_frame,
            "prompt_file": prompt_file,
            "prompt_text": prompt_text,
            "clip_mp4": clip_mp4,
            "out_mp4": clip_mp4,
            "attempt_mp4": attempt_mp4,
            "next_attempt_no": next_att,
            "eval_shot": _build_eval_shot(shot, story_bible, keyframe, prompt_text),
            "unpromoted_passed": unpromoted_passed,
        }

        if unpromoted_passed is not None:
            meta_by_id[sid] = common_meta
            continue

        if unsettled is not None:
            u_rec = unsettled["receipt"]
            rec_pf_raw = str(u_rec.get("prompt_file") or "").strip()
            rec_pf = Path(rec_pf_raw) if rec_pf_raw else None
            if rec_pf is not None and rec_pf.is_file():
                u_prompt_file = rec_pf
            elif legacy_prompt_file.is_file():
                u_prompt_file = legacy_prompt_file
            else:
                prompt_file.write_text(prompt_text, encoding="utf-8")
                u_prompt_file = prompt_file

            u_mp4 = Path(unsettled["mp4_path"])
            if u_mp4.exists() or u_mp4 == clip_mp4:
                recovery_mp4 = attempts_dir / f"{sid}_att{next_att}.mp4"
                next_att += 1
                common_meta["next_attempt_no"] = next_att
                common_meta["attempt_mp4"] = attempts_dir / f"{sid}_att{next_att}.mp4"
                common_meta["prompt_file"] = prompts_dir / f"{sid}_att{next_att}.txt"
            else:
                recovery_mp4 = u_mp4

            # Prepare fresh prompt file only for a potential post-recovery fresh attempt, never overwriting u_prompt_file
            if common_meta["prompt_file"] != u_prompt_file:
                Path(common_meta["prompt_file"]).write_text(prompt_text, encoding="utf-8")

            u_item = FlowQueueItem(
                job_id=sid,
                prompt_file=u_prompt_file,
                out_mp4=recovery_mp4,
                start_file=keyframe,
                end_file=end_frame,
                duration_s=snapped_dur,
                lane=lane_key,
                upscale_1080p=True,
            )
            u_route = _route_from_receipt(unsettled["receipt"], u_item, lane_key)
            unsettled_by_id[sid] = {
                **unsettled,
                "item": u_item,
                "route": u_route,
                "recovery_mp4": recovery_mp4,
            }
            meta_by_id[sid] = common_meta
            continue

        prompt_file.write_text(prompt_text, encoding="utf-8")
        if not legacy_prompt_file.is_file() or legacy_prompt_file != prompt_file:
            legacy_prompt_file.write_text(prompt_text, encoding="utf-8")

        item = FlowQueueItem(
            job_id=sid,
            prompt_file=prompt_file,
            out_mp4=attempt_mp4,
            start_file=keyframe,
            end_file=end_frame,
            duration_s=snapped_dur,
            lane=lane_key,
            upscale_1080p=True,
        )
        items.append(item)
        meta_by_id[sid] = common_meta

    return {
        "project_dir": project_dir,
        "manifest": manifest,
        "story_bible": story_bible,
        "items": items,
        "meta_by_id": meta_by_id,
        "unsettled": unsettled_by_id,
        "skipped": skipped,
    }


def _summarize_credit_ledger(shot_reports: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total_expected = 0.0
    total_spent = 0.0
    zero_cr = 0
    paid_clips = 0
    by_model: dict[str, dict[str, Any]] = {}
    for rep in shot_reports:
        route = rep.get("route") or {}
        model = str(route.get("model") or "unknown")
        exp_cr = float(route.get("expected_credits") or 0.0)
        spent = float(rep.get("flow_credits_spent") or 0.0)
        total_expected += exp_cr
        total_spent += spent
        if rep.get("queue_status") == "PASSED":
            if spent == 0.0:
                zero_cr += 1
            else:
                paid_clips += 1

        att_history = rep.get("attempt_history") or []
        if att_history:
            counted_shot_for_models: set[str] = set()
            for att in att_history:
                att_model = str((att.get("route") or {}).get("model") or model)
                att_cr = float(att.get("credits_charged") or 0.0)
                bucket = by_model.setdefault(
                    att_model, {"count": 0, "passed": 0, "credits_spent": 0.0}
                )
                if att_model not in counted_shot_for_models:
                    bucket["count"] += 1
                    counted_shot_for_models.add(att_model)
                if str(att.get("result") or "") == "PASSED":
                    bucket["passed"] += 1
                bucket["credits_spent"] = round(bucket["credits_spent"] + att_cr, 2)
        else:
            bucket = by_model.setdefault(model, {"count": 0, "passed": 0, "credits_spent": 0.0})
            bucket["count"] += 1
            if rep.get("queue_status") == "PASSED":
                bucket["passed"] += 1
            bucket["credits_spent"] = round(bucket["credits_spent"] + spent, 2)
    return {
        "total_expected_credits": round(total_expected, 2),
        "total_credits_spent": round(total_spent, 2),
        "zero_credit_clips": zero_cr,
        "paid_clips": paid_clips,
        "by_model": by_model,
    }


async def run_flow_bridge_async(
    project_dir: Path,
    *,
    cdp: str = "http://127.0.0.1:9333",
    project_id: str = "",
    scene: Sequence[str] | str | None = None,
    shot_ids: Sequence[str] | str | None = None,
    lane: str = "hybrid_saver",
    max_inflight: int = DEFAULT_MAX_INFLIGHT,
    min_submit_spacing_s: float = 8.0,
    owner_approved_spend: bool = False,
    force: bool = False,
    inline_qc: bool = True,
    dry_run: bool = False,
    reconcile_mode: str = "shared_wave",
    auto_resume_on_rate_limit: bool = True,
    max_cooldown_resumes: int = 3,
    rate_limit_cooldown_s: float = DEFAULT_ENDPOINT_COOLDOWN_S,
    state_dir: Path | None = None,
    queue_factory: Callable[..., FlowStaggeredQueue] | None = None,
    qc_fn: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None,
    probe_fn: Callable[[Path], dict[str, Any]] | None = None,
    queue_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Prepare Muse shots, reconcile unsettled receipts FIRST, run `FlowStaggeredQueue`, promote clips to `CLIPS/`, run inline QC, and update `shots_manifest.json`."""
    project_dir = Path(project_dir)
    prepared = prepare_bridge_jobs(
        project_dir,
        scene=scene,
        shot_ids=shot_ids,
        lane=lane,
        force=force,
    )
    items: list[FlowQueueItem] = list(prepared["items"])
    meta_by_id: dict[str, dict[str, Any]] = prepared["meta_by_id"]
    unsettled_by_id: dict[str, dict[str, Any]] = prepared.get("unsettled") or {}
    skipped: list[dict[str, Any]] = prepared["skipped"]

    q_kw: dict[str, Any] = {
        "endpoint": cdp,
        "relaxed_project_id": project_id,
        "paid_project_ids": (project_id,) if project_id else (),
        "max_inflight": max_inflight,
        "min_submit_spacing_s": min_submit_spacing_s,
        "owner_approved_spend": owner_approved_spend,
        "state_dir": state_dir,
        "reconcile_mode": reconcile_mode,
        "default_lane": lane,
        "auto_resume_on_rate_limit": auto_resume_on_rate_limit,
        "max_cooldown_resumes": max_cooldown_resumes,
        "rate_limit_cooldown_s": rate_limit_cooldown_s,
        **dict(queue_kwargs or {}),
    }
    queue = queue_factory(**q_kw) if queue_factory is not None else FlowStaggeredQueue(**q_kw)

    if dry_run:
        plan_doc = queue.plan(items)
        plan_report = {
            "schema": "flow_film_bridge_plan/v1",
            "project_dir": str(project_dir),
            "lane": lane,
            "skipped": skipped,
            "unsettled_pending_reconcile": [
                {
                    "shot_id": sid,
                    "take_path": str(u["take_path"]),
                    "receipt": u["receipt"],
                    "route": asdict(u["route"]),
                }
                for sid, u in unsettled_by_id.items()
            ],
            "plan": plan_doc,
        }
        _atomic_write_json(project_dir / "FLOW_JOBS" / "flow_run_plan.json", plan_report)
        return plan_report

    # Phase 1: Custody recovery — promote unpromoted PASSED attempts and reconcile unsettled receipts BEFORE any fresh send!
    recovered_results: dict[str, dict[str, Any]] = {}
    prior_attempts_by_sid: dict[str, list[dict[str, Any]]] = {}
    recovery_halted_reason = ""
    for sid, meta in meta_by_id.items():
        up = meta.get("unpromoted_passed")
        if not isinstance(up, Mapping):
            continue
        up_mp4 = Path(up["mp4_path"])
        up_rec = dict(up["receipt"])
        up_dummy_item = FlowQueueItem(
            job_id=sid,
            prompt_file=meta["prompt_file"],
            out_mp4=up_mp4,
            start_file=meta["keyframe_path"],
            end_file=meta["end_frame_path"],
            duration_s=int(meta["snapped_duration_s"]),
            lane=lane,
            upscale_1080p=True,
        )
        up_route = _route_from_receipt(up_rec, up_dummy_item, lane)
        up_att = {
            "attempt": int(up["attempt_no"]),
            "attempt_key": Path(up["take_path"]).stem,
            "route": asdict(up_route),
            "project_id": str(up_rec.get("project") or ""),
            "result": "PASSED",
            "submission_phase": str(up_rec.get("submission_phase") or "DONE"),
            "manifest": up_rec,
            "recovered_from_restart": True,
        }
        recovered_results[sid] = {
            "job_id": sid,
            "status": "PASSED",
            "result": "PASSED",
            "attempts": 1,
            "project_id": str(up_rec.get("project") or ""),
            "route": asdict(up_route),
            "out_mp4": str(up_mp4),
            "manifest": up_rec,
            "attempt_history": [up_att],
            "error": "",
        }
    if unsettled_by_id:
        rec_fn = queue.reconcile_check_fn or queue.batch_reconcile_fn
        uses_mock_without_rec = rec_fn is None and (
            queue.submit_fn is not None or queue.execute_attempt_fn is not None
        )
        grouped: dict[tuple[str, tuple[str, ...]], list[tuple[str, dict[str, Any]]]] = {}
        for sid, u in unsettled_by_id.items():
            u_route: UltraRouteDecision = u["route"]
            u_proj = str(u["receipt"].get("project") or queue._select_project_id(u_route, 0) or "")
            u_before = tuple(str(x) for x in (u["receipt"].get("before_ids") or ()) if str(x))
            grouped.setdefault((u_proj, u_before), []).append((sid, u))

        for (u_proj, u_before), group in grouped.items():
            if recovery_halted_reason:
                break
            rec_entries = [
                {
                    "item": u["item"],
                    "route": u["route"],
                    "submit_manifest": dict(u["receipt"]),
                    "project_id": u_proj,
                }
                for _, u in group
            ]
            merged_map = await queue._reconcile_entries_with_dl_retry(
                u_proj,
                rec_entries,
                list(u_before),
                uses_mock_wave=uses_mock_without_rec,
                allow_default_mock_pass=False,
                dl_retry_sleep_s=0.0,
                missing_default_error="MISSING_FROM_RESTART_RECONCILE",
                prefer_reconcile_check=True,
            )
            for sid, u in group:
                u_route = u["route"]
                u_item = u["item"]
                merged = merged_map.get(sid, dict(u["receipt"]))
                _atomic_write_json(u["take_path"], merged)
                rec_res = str(merged.get("result") or "")
                rec_err = str(merged.get("error") or rec_res)
                rec_attempt = {
                    "attempt": int(u["attempt_no"]),
                    "route": asdict(u_route),
                    "project_id": u_proj,
                    "result": rec_res,
                    "submission_phase": str(merged.get("submission_phase") or ""),
                    "manifest": dict(merged),
                    "recovered_from_restart": True,
                }
                is_hard, _, hard_reason = _classify_stop(rec_res, rec_err)
                if is_hard:
                    recovery_halted_reason = hard_reason
                if rec_res == "PASSED":
                    recovered_results[sid] = {
                        "job_id": sid,
                        "status": "PASSED",
                        "result": "PASSED",
                        "attempts": 1,
                        "project_id": u_proj,
                        "route": asdict(u_route),
                        "out_mp4": str(u_item.out_mp4),
                        "manifest": merged,
                        "attempt_history": [rec_attempt],
                        "error": "",
                    }
                elif _is_confirmed_provider_failure(merged) and not is_hard:
                    prior_attempts_by_sid[sid] = [rec_attempt]
                    meta = meta_by_id[sid]
                    fresh_mp4 = Path(meta["attempt_mp4"])
                    items.append(
                        FlowQueueItem(
                            job_id=sid,
                            prompt_file=meta["prompt_file"],
                            out_mp4=fresh_mp4,
                            start_file=meta["keyframe_path"],
                            end_file=meta["end_frame_path"],
                            duration_s=int(meta["snapped_duration_s"]),
                            lane=lane,
                            upscale_1080p=True,
                        )
                    )
                else:
                    recovered_results[sid] = {
                        "job_id": sid,
                        "status": "FAILED",
                        "result": rec_res or "UNSETTLED",
                        "attempts": 1,
                        "project_id": u_proj,
                        "route": asdict(u_route),
                        "out_mp4": str(u_item.out_mp4),
                        "manifest": merged,
                        "attempt_history": [rec_attempt],
                        "error": hard_reason if is_hard else rec_err,
                    }

    if recovery_halted_reason:
        queue_summary = {
            "status": "HALTED",
            "halted": True,
            "halt_reason": recovery_halted_reason,
            "reconcile_mode": reconcile_mode,
            "total_items": 0,
            "passed": 0,
            "failed": 0,
            "aborted": len(items),
            "total_expected_credits": 0.0,
            "max_concurrent_observed": 0,
            "reloads_triggered": 0,
            "cooldown_resumes": 0,
            "results": [],
        }
    else:
        queue_summary = await queue.run(items) if items else {
            "status": "COMPLETED",
            "halted": False,
            "halt_reason": "",
            "reconcile_mode": reconcile_mode,
            "total_items": 0,
            "passed": 0,
            "failed": 0,
            "aborted": 0,
            "total_expected_credits": 0.0,
            "max_concurrent_observed": 0,
            "reloads_triggered": 0,
            "cooldown_resumes": 0,
            "results": [],
        }

    res_by_id: dict[str, dict[str, Any]] = dict(recovered_results)
    for r in queue_summary.get("results") or []:
        res_by_id[str(r["job_id"])] = r

    probe_callable = probe_fn or _probe_video_metadata
    qc_callable = qc_fn or (
        lambda clip, spec: FilmQCEngine.evaluate_generated_clip(
            clip,
            spec,
            min_duration_s=min(3.0, float(spec.get("duration_s") or 3.0)),
        )
    )

    shot_reports: list[dict[str, Any]] = []
    manifest_updates: dict[str, dict[str, Any]] = {}
    credit_deltas: dict[str, float] = {}
    qc_passed_count = 0
    qc_rejected_count = 0
    generated_unverified_count = 0
    overall_failed = 0
    overall_aborted = 0

    for sid, meta in meta_by_id.items():
        q_res = res_by_id.get(sid) or {
            "status": "ABORTED" if recovery_halted_reason else "FAILED",
            "result": "ABORTED_BY_HALT" if recovery_halted_reason else "MISSING_RESULT",
            "route": {},
            "error": recovery_halted_reason,
        }
        q_status = str(q_res.get("status") or "FAILED")
        if q_status == "FAILED":
            overall_failed += 1
        elif q_status == "ABORTED":
            overall_aborted += 1

        q_manifest = q_res.get("manifest") or {}
        route_doc = q_res.get("route") or {}
        source_mp4 = Path(q_res.get("out_mp4") or meta["attempt_mp4"])
        clip_mp4: Path = meta["clip_mp4"]

        prior_atts = list(prior_attempts_by_sid.get(sid) or [])
        q_atts = list(q_res.get("attempt_history") or [])
        if not q_atts and sid not in recovered_results and sid in {it.job_id for it in items}:
            q_atts = [
                {
                    "attempt": int(q_res.get("attempts") or 1),
                    "route": route_doc,
                    "project_id": q_res.get("project_id", ""),
                    "result": str(q_res.get("result") or q_manifest.get("result") or q_status),
                    "submission_phase": str(q_manifest.get("submission_phase") or ""),
                    "manifest": q_manifest,
                }
            ]
        all_attempts = prior_atts + q_atts
        flow_credits_spent, annotated_attempts = _sum_shot_attempt_credits(all_attempts)

        actual_duration_s: float | None = None
        downloaded_resolution = ""
        qc_doc: dict[str, Any] | None = None
        final_shot_status: str | None = None

        if q_status == "PASSED" and source_mp4.is_file():
            _atomic_copy_file(source_mp4, clip_mp4)
            probed = probe_callable(clip_mp4) or {}
            actual_duration_s = probed.get("duration_s")
            if actual_duration_s is None:
                raw_m_dur = q_manifest.get("duration_s")
                actual_duration_s = float(raw_m_dur) if raw_m_dur is not None else float(meta["snapped_duration_s"])
            downloaded_resolution = str(
                probed.get("resolution")
                or q_manifest.get("downloaded_resolution")
                or ("1080p" if route_doc.get("upscale_1080p") else route_doc.get("resolution") or "720p")
            )

            if inline_qc:
                eval_shot = dict(meta["eval_shot"])
                eval_shot["duration_s"] = meta["snapped_duration_s"]
                qc_doc = qc_callable(clip_mp4, eval_shot)
                if str(qc_doc.get("verdict") or "").upper() == "PASS":
                    final_shot_status = "QC_PASSED"
                    qc_passed_count += 1
                else:
                    final_shot_status = "QC_REJECTED"
                    qc_rejected_count += 1
            else:
                final_shot_status = "GENERATED"
                generated_unverified_count += 1

            rel_video_path = f"CLIPS/{sid}.mp4"
            update_fields: dict[str, Any] = {
                "video_path": rel_video_path,
                "status": final_shot_status,
                "actual_duration_s": actual_duration_s,
                "downloaded_resolution": downloaded_resolution,
                "flow_route": route_doc,
            }
            if qc_doc is not None:
                update_fields["qc_verdict"] = qc_doc.get("verdict")
                update_fields["qc_defects"] = list(qc_doc.get("defects") or [])
            manifest_updates[sid] = update_fields
            credit_deltas[sid] = flow_credits_spent
        elif flow_credits_spent > 0.0:
            manifest_updates[sid] = {
                "flow_route": route_doc,
                "flow_last_error": str(q_res.get("error") or q_res.get("result") or q_status),
            }
            credit_deltas[sid] = flow_credits_spent

        shot_reports.append(
            {
                "shot_id": sid,
                "scene_id": meta["scene_id"],
                "raw_duration_s": meta["raw_duration_s"],
                "snapped_duration_s": meta["snapped_duration_s"],
                "queue_status": q_status,
                "queue_result": q_res.get("result"),
                "final_shot_status": final_shot_status or q_status,
                "route": route_doc,
                "flow_credits_spent": flow_credits_spent,
                "attempt_history": annotated_attempts,
                "attempt_mp4": str(source_mp4) if source_mp4.exists() else "",
                "actual_duration_s": actual_duration_s,
                "downloaded_resolution": downloaded_resolution,
                "video_path": f"CLIPS/{sid}.mp4" if final_shot_status else "",
                "qc": qc_doc,
                "error": q_res.get("error", ""),
            }
        )

    manifest_path = project_dir / "shots_manifest.json"
    if manifest_updates or credit_deltas:
        attempts_by_sid: dict[str, list[dict[str, Any]]] = {
            str(r["shot_id"]): list(r.get("attempt_history") or []) for r in shot_reports
        }
        with film_ledger_lock(project_dir):
            latest_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for shot_entry in latest_manifest.get("shots") or []:
                if not isinstance(shot_entry, dict):
                    continue
                sid = str(shot_entry.get("shot_id") or shot_entry.get("id") or "").strip()
                if sid in manifest_updates:
                    shot_entry.update(manifest_updates[sid])
                if sid in credit_deltas:
                    existing_map = shot_entry.get("flow_charged_attempts")
                    if isinstance(existing_map, Mapping):
                        charged_map = {str(k): float(v or 0.0) for k, v in existing_map.items()}
                        legacy_base = float(shot_entry.get("flow_legacy_credits_base") or 0.0)
                    else:
                        charged_map = {}
                        legacy_base = float(shot_entry.get("flow_credits_spent") or 0.0)
                        if legacy_base > 0.0:
                            shot_entry["flow_legacy_credits_base"] = round(legacy_base, 2)
                    atts_here = attempts_by_sid.get(sid) or []
                    if atts_here:
                        next_no_base = int((meta_by_id.get(sid) or {}).get("next_attempt_no") or 1)
                        for idx_a, att in enumerate(atts_here):
                            if att.get("attempt_key"):
                                a_key = str(att["attempt_key"])
                            elif att.get("recovered_from_restart"):
                                a_key = f"{sid}_att{int(att.get('attempt') or 0)}"
                            else:
                                a_key = f"{sid}_att{next_no_base + idx_a}"
                            charged_map[a_key] = round(float(att.get("credits_charged") or 0.0), 2)
                        shot_entry["flow_charged_attempts"] = charged_map
                        shot_entry["flow_credits_spent"] = round(legacy_base + sum(charged_map.values()), 2)
                    else:
                        shot_entry["flow_credits_spent"] = round(legacy_base + credit_deltas[sid], 2)
            _atomic_write_json(manifest_path, latest_manifest)

    if queue_summary.get("halted") or recovery_halted_reason:
        overall_status = "HALTED"
    elif overall_failed == 0 and overall_aborted == 0:
        overall_status = "COMPLETED"
    else:
        overall_status = "PARTIAL_FAILURE"

    report = {
        "schema": "flow_film_bridge_report/v1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "project_dir": str(project_dir),
        "endpoint": cdp,
        "flow_project_id": project_id,
        "lane": lane,
        "inline_qc": inline_qc,
        "status": overall_status,
        "skipped": skipped,
        "queue_summary": {k: v for k, v in queue_summary.items() if k != "results"},
        "credit_ledger": _summarize_credit_ledger(shot_reports),
        "qc_summary": {
            "qc_passed": qc_passed_count,
            "qc_rejected": qc_rejected_count,
            "generated_unverified": generated_unverified_count,
        },
        "shots": shot_reports,
    }
    _atomic_write_json(project_dir / "FLOW_JOBS" / "flow_run_report.json", report)
    return report


def run_flow_bridge(project_dir: Path, **kwargs: Any) -> dict[str, Any]:
    """Synchronous wrapper around `run_flow_bridge_async`."""
    return asyncio.run(run_flow_bridge_async(project_dir, **kwargs))


def build_cli_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Muse-to-Google-Flow Production Bridge (Hybrid Saver + Inline QC)"
    )
    ap.add_argument("--project-dir", required=True, type=Path, help="Muse project folder with shots_manifest.json")
    ap.add_argument("--cdp", default="http://127.0.0.1:9333", help="GPM/Chrome CDP endpoint URL")
    ap.add_argument("--project-id", default="", help="Optional Google Flow project UUID")
    ap.add_argument("--scene", default="", help="Optional scene filter (e.g. S01 or S01,S02)")
    ap.add_argument("--shot-ids", nargs="*", default=[], help="Optional shot_id filter(s)")
    ap.add_argument("--lane", default="hybrid_saver", choices=VALID_BRIDGE_LANES)
    ap.add_argument("--max-inflight", type=int, default=DEFAULT_MAX_INFLIGHT)
    ap.add_argument("--min-submit-spacing-s", type=float, default=8.0)
    ap.add_argument("--max-cooldown-resumes", type=int, default=3)
    ap.add_argument("--rate-limit-cooldown-s", type=float, default=DEFAULT_ENDPOINT_COOLDOWN_S)
    ap.add_argument("--reconcile-mode", default="shared_wave", choices=("shared_wave", "per_job"))
    ap.add_argument("--owner-approved-spend", action="store_true")
    ap.add_argument("--force", action="store_true", help="Re-generate shots even if CLIPS/<id>.mp4 exists")
    ap.add_argument("--inline-qc", dest="inline_qc", action="store_true", default=True)
    ap.add_argument("--no-inline-qc", dest="inline_qc", action="store_false")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--state-dir", type=Path, default=None)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_cli_parser().parse_args(argv)
    report = run_flow_bridge(
        args.project_dir,
        cdp=args.cdp,
        project_id=args.project_id,
        scene=args.scene,
        shot_ids=args.shot_ids,
        lane=args.lane,
        max_inflight=args.max_inflight,
        min_submit_spacing_s=args.min_submit_spacing_s,
        owner_approved_spend=bool(args.owner_approved_spend),
        force=bool(args.force),
        inline_qc=bool(args.inline_qc),
        dry_run=bool(args.dry_run),
        reconcile_mode=args.reconcile_mode,
        max_cooldown_resumes=int(args.max_cooldown_resumes),
        rate_limit_cooldown_s=float(args.rate_limit_cooldown_s),
        state_dir=args.state_dir,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0
    return 0 if report.get("status") == "COMPLETED" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
