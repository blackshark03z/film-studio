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
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from film_studio.flow_gateway import (
    is_halted,
    read_halt,
    get_capability,
    DEFAULT_ENDPOINT_COOLDOWN_S,
    DEFAULT_MAX_INFLIGHT,
    commit_staggered_submit_spacing,
    record_uploaded_frame_token,
    wait_staggered_submit_spacing_async,
    HARD_HALT_MARKERS,
    FlowQueueItem,
    FlowStaggeredQueue,
    UltraRouteDecision,
    _classify_stop,
    _is_confirmed_provider_failure,
    _omni_credits,
    route_ultra_job,
    image_client,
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
    model: str = "",
) -> int:
    """Validate duration in `3..15s` (or `[4, 8]s` when `model` is Veo 3.1 Lite) and snap `5->6` / `7->8` safely (`L076`)."""
    if isinstance(duration_s, bool):
        raise ValueError(f"Invalid boolean duration_s={duration_s!r}")
    raw_f = float(duration_s)
    if raw_f < 3.0 - 1e-6 or raw_f > 15.0 + 1e-6:
        raise ValueError(f"Unsupported shot duration_s={duration_s!r}: must be within 3..15s before rounding")
    if exact_duration_required and abs(raw_f - round(raw_f)) > 1e-3:
        raise ValueError(f"Exact integer duration required on Flow lane, got fractional duration_s={duration_s!r}")
    dur = int(round(raw_f))
    model_low = str(model or "").strip().lower()
    is_veo_lite = "veo-3.1-lite" in model_low or "veo_3_1" in model_low or "veo 3.1" in model_low
    if is_veo_lite and (dur < 4 or dur > 8):
        raise ValueError(f"Model {model!r} supports 4..8s only, got duration_s={dur}s")
    lane_key = str(lane or "hybrid_saver").strip().lower()
    if lane_key == "hybrid_saver" and not has_dialogue and not exact_duration_required:
        if dur == 5:
            return 6
        if dur == 7:
            return 8
    return dur


def _build_char_visual_map(story_bible: Mapping[str, Any] | None) -> tuple[dict[str, str], list[tuple[re.Pattern[str], str]]]:
    """Build character ID -> unique concise visual role anchor (zero proper names) for Flow `max_refs=0` lanes (`L076`)."""
    if not isinstance(story_bible, Mapping):
        return {}, []
    chars = story_bible.get("characters")
    if not isinstance(chars, list) or not chars:
        return {}, []
    id_to_vis: dict[str, str] = {}
    raw_tokens_by_cid: dict[str, list[str]] = {}
    used_labels: dict[str, str] = {}
    for ch in chars:
        if not isinstance(ch, Mapping):
            continue
        cid = str(ch.get("id") or "").strip()
        if not cid:
            continue
        age = ch.get("age")
        valid_age = isinstance(age, (int, float)) and not isinstance(age, bool) and int(age) > 0
        gender = str(ch.get("gender") or "").strip().lower()
        noun = "woman" if gender in ("female", "woman") else ("man" if gender in ("male", "man") else "person")
        look = str(ch.get("look_verbatim") or ch.get("look") or "").strip()
        wear_m = re.search(r"\bwearing\s+([^.,;]+)", look, re.I)
        # Fixed `L076`: `[a-z-]*` matches plain hair colors ("brown hair", "black hair") AND compound ("silver-gray hair")
        hair_m = re.search(
            r"\b((?:(?:short|long|shoulder-length|cropped|tidy|neatly\s+trimmed|wavy|curly)\s+)?"
            r"[a-z-]*(?:gray|grey|blonde|blond|brown|white|black|silver|sandy|chestnut|auburn|red)[a-z-]*\s+hair)\b",
            look,
            re.I,
        )
        age_part = f"{int(age)}-year-old " if valid_age else ""
        hair_part = f" with {hair_m.group(1).lower()}" if hair_m else ""
        wear_raw = wear_m.group(1).strip() if wear_m else ""
        wear_part = f" in {wear_raw}" if wear_raw else ""
        vis_label = f"the {age_part}{noun}{hair_part}{wear_part}".strip()
        if len(vis_label) > 95 and wear_raw:
            # Proportionally trim wardrobe tokens instead of discarding wardrobe completely!
            short_wear = " ".join(wear_raw.split()[:5]).rstrip(",;")
            short_wear = re.sub(r"\s+(?:and|over|with|a|an|the)$", "", short_wear, flags=re.I)
            vis_label = f"the {age_part}{noun}{hair_part} in {short_wear}".strip()
        if vis_label.lower() in used_labels:
            role_hint = " ".join(str(ch.get("role") or "").strip().lower().split()[:2])
            if role_hint and role_hint not in vis_label.lower():
                vis_label = f"{vis_label} ({role_hint})"
            else:
                vis_label = f"{vis_label} [{cid.lower().replace('char_', '')}]"
        used_labels[vis_label.lower()] = cid
        id_to_vis[cid] = vis_label

        c_toks = [cid]
        full_name = str(ch.get("name") or "").strip()
        if full_name:
            c_toks.append(full_name)
            for part in full_name.split():
                if len(part) >= 3 and part.lower().rstrip(".") not in {"the", "and", "will", "may", "can", "art", "pat", "dr", "mr", "ms", "mrs", "nurse"}:
                    c_toks.append(part)
        aliases_val = ch.get("aliases")
        if isinstance(aliases_val, (list, tuple)):
            for al in aliases_val:
                al_s = str(al or "").strip()
                if len(al_s) >= 3 and al_s.lower() not in {"chief", "deputy", "coach", "sir", "ma'am", "doctor", "nurse"}:
                    c_toks.append(al_s)
        raw_tokens_by_cid[cid] = c_toks

    # Exclude shared surname/token collisions across multiple characters so a shared family surname never resolves to the wrong person!
    tok_owners: dict[str, set[str]] = {}
    for cid, tlist in raw_tokens_by_cid.items():
        for t in tlist:
            tok_owners.setdefault(t.lower(), set()).add(cid)

    token_pairs: list[tuple[str, str]] = []
    for cid, tlist in raw_tokens_by_cid.items():
        for t in tlist:
            owners = tok_owners.get(t.lower(), set())
            if len(owners) == 1 or t == cid or " " in t.strip():
                token_pairs.append((t, id_to_vis[cid]))

    seen_tok: set[str] = set()
    compiled_subs: list[tuple[re.Pattern[str], str]] = []
    for raw_tok, repl in sorted(token_pairs, key=lambda kv: -len(kv[0])):
        k_low = raw_tok.lower()
        if k_low in seen_tok:
            continue
        seen_tok.add(k_low)
        compiled_subs.append((re.compile(rf"\b{re.escape(raw_tok)}\b", re.I), repl))
    return id_to_vis, compiled_subs


def _sanitize_outside_quotes(text: str, subs: Sequence[tuple[re.Pattern[str], str]]) -> str:
    """Replace proper character names/IDs simultaneously in a single pass ONLY outside double-quoted dialogue spans."""
    if not text or not subs:
        return text
    tok_to_repl: list[tuple[re.Pattern[str], str]] = list(subs)
    master_pat = re.compile("|".join(f"(?P<g{i}>{p.pattern})" for i, (p, _) in enumerate(tok_to_repl)), re.I)

    def _repl_match(m: re.Match[str]) -> str:
        for i, (_, r_txt) in enumerate(tok_to_repl):
            if m.group(f"g{i}") is not None:
                return r_txt
        return m.group(0)

    parts = re.split(r'("[^"]*")', text)
    for idx in range(0, len(parts), 2):
        seg = master_pat.sub(_repl_match, parts[idx])
        seg = re.sub(r"\b(?:Chief|Deputy|Chair|Coach|Mr\.|Ms\.|Mrs\.|Dr\.|Nurse)\s+the\b", "the", seg, flags=re.I)
        parts[idx] = seg
    return "".join(parts)


def _directed_axis(shot: Mapping, labels: Mapping, gaze: str) -> str:
    """A frame mark is a position. An eyeline points from it toward a target."""
    block = shot.get("blocking") or {}
    positions = block.get("screen_positions") or {}
    visible = block.get("in_frame", shot.get("characters_present") or [])
    clauses = []
    for cid in visible:
        side = str(positions.get(cid) or "").removeprefix("screen-")
        if side in ("left", "right", "center"):
            clauses.append(f"{labels.get(cid, 'the subject')} occupies screen-{side}")
    primary = shot.get("primary_character_id")
    if primary in visible and gaze:
        clauses.append(f"{labels.get(primary, 'the subject')}'s gaze: {gaze.rstrip('.')}")
    return "Opening marks: " + "; ".join(clauses) + "." if clauses else ""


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

    plan = shot.get("camera_direction") or src_b.get("camera_direction")
    if plan:
        cam_lead = _sanitize_outside_quotes(f"16:9, {dur} seconds. {plan['opening']} {plan['cue']}", subs)
    elif native_3d:
        cam_lead = f"Smooth continuous 3D cinema camera movement ({motion_kind.replace('_', ' ')}), {dur} seconds, 16:9: {framing}, {angle}."
    else:
        cam_lead = f"Locked-off static 35mm cinema tripod shot, {dur} seconds, 16:9: {framing}, {angle}."

    loc_id = str(shot.get("location") or src_b.get("location") or "").strip()
    loc_desc = ""
    loc_obj_flow: Mapping[str, Any] = {}
    if isinstance(story_bible, Mapping):
        for loc in story_bible.get("locations") or []:
            if isinstance(loc, Mapping) and str(loc.get("id") or "").strip() == loc_id:
                loc_obj_flow = loc
                raw_loc = str(loc.get("look_verbatim") or loc.get("name") or "").strip()
                # First concise clause of location look
                loc_desc = _sanitize_outside_quotes(raw_loc.split(";")[0].strip().rstrip("."), subs)
                break
    from muse_studio.core.cinematic_camera_v2 import (
        has_large_parked_vehicle,
        has_worn_head_or_eye_gear,
        is_exterior_setting,
        reconcile_opening_state_for_carried_prop,
        sanitize_absent_cast_touch,
        sanitize_carry_then_load_action,
        sanitize_crowd_onlooker_lead_in,
        sanitize_facial_micro_detail_for_wide_scale,
        sanitize_heavy_case_bench_setdown,
        sanitize_off_frame_accompaniment,
        sanitize_pedestrian_ghost_vehicle_departure,
        sanitize_phantom_tailgate_lean,
        sanitize_semicolon_secondary_clause,
        sanitize_solo_unnamed_bystanders,
        sanitize_t0_arrival_action,
        sanitize_trailing_before_walk_clause,
        sanitize_wide_tabletop_micro_action,
        sanitize_worn_gear_manipulation,
    )

    is_ext_flow_vid = is_exterior_setting(
        loc_id,
        loc_name=f"{shot.get('location_name') or ''} {loc_obj_flow.get('name') or ''}".strip(),
        loc_desc=f"{loc_desc} {loc_obj_flow.get('description') or ''} {loc_obj_flow.get('look_verbatim') or ''}".strip(),
        env_type=f"{loc_obj_flow.get('environment_type') or ''} {loc_obj_flow.get('setting_type') or ''}".strip(),
    )
    default_amb = "open outdoor air and natural environmental ambience" if is_ext_flow_vid else "quiet natural room tone and winter air"
    amb_sound = str(loc_obj_flow.get("ambient_sound") or default_amb).strip()
    if plan:
        cue = (shot.get("editorial_sound") or {}).get("offscreen_sound_cue")
        if cue:
            amb_sound = amb_sound.rstrip(". ") + ". " + str(cue)
        amb_sound = _sanitize_outside_quotes(amb_sound, subs)

    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    in_frame = list(blk.get("in_frame") or []) if "in_frame" in blk else list(shot.get("characters_present") or [])
    spatial_anchor = _sanitize_outside_quotes(str(blk.get("spatial_anchor") or "").strip(), subs)

    action_raw = str(src_b.get("action_summary") or shot.get("action_summary") or shot.get("action") or "").strip()
    char_map_flow: dict[str, Mapping[str, Any]] = {}
    if isinstance(story_bible, Mapping):
        for ch_f in story_bible.get("characters") or []:
            if isinstance(ch_f, Mapping) and ch_f.get("id"):
                char_map_flow[str(ch_f["id"]).strip()] = ch_f
    off_frame = list(blk.get("off_frame") or [])
    action_sanitized = sanitize_semicolon_secondary_clause(
        action_raw,
        off_frame_ids=off_frame,
        char_map=char_map_flow,
        has_exit=bool(blk.get("exit_side")),
    )
    action_sanitized = sanitize_wide_tabletop_micro_action(
        action_sanitized,
        framing=str(shot.get("framing") or src_b.get("framing") or ""),
        is_insert=("insert" in str(shot.get("framing") or "").lower() or str(shot.get("cutaway_type") or "") == "prop_insert"),
    )
    action_sanitized = sanitize_heavy_case_bench_setdown(
        action_sanitized,
        is_insert=("insert" in str(shot.get("framing") or "").lower() or str(shot.get("cutaway_type") or "") == "prop_insert"),
    )
    action_sanitized = sanitize_facial_micro_detail_for_wide_scale(
        action_sanitized,
        framing=str(shot.get("framing") or src_b.get("framing") or ""),
        is_insert=("insert" in str(shot.get("framing") or "").lower() or str(shot.get("cutaway_type") or "") == "prop_insert"),
    )
    action_sanitized = sanitize_worn_gear_manipulation(action_sanitized)
    action_sanitized = sanitize_carry_then_load_action(action_sanitized)
    action_sanitized = sanitize_phantom_tailgate_lean(action_sanitized)
    action_sanitized = sanitize_trailing_before_walk_clause(
        action_sanitized, has_exit=bool(blk.get("exit_side"))
    )
    if in_frame:
        action_sanitized = sanitize_pedestrian_ghost_vehicle_departure(
            action_sanitized, in_frame_ids=in_frame, char_map=char_map_flow
        )
    if in_frame:
        action_sanitized = sanitize_crowd_onlooker_lead_in(action_sanitized, in_frame_count=len(in_frame))
    _enter_map = blk.get("enter_side") if isinstance(blk.get("enter_side"), Mapping) else {}
    if in_frame and all(str(ec) in in_frame for ec in _enter_map):
        action_sanitized = sanitize_t0_arrival_action(action_sanitized)
    if off_frame:
        action_sanitized = sanitize_off_frame_accompaniment(
            action_sanitized,
            off_frame_ids=off_frame,
            in_frame_ids=in_frame,
            char_map=char_map_flow,
        )
    action_sanitized = sanitize_solo_unnamed_bystanders(
        action_sanitized,
        in_frame_ids=in_frame,
        has_enter=bool(blk.get("enter_side")),
    )
    action_sanitized = sanitize_absent_cast_touch(
        action_sanitized,
        in_frame_ids=in_frame,
        char_map=char_map_flow,
        has_enter=bool(blk.get("enter_side")),
    )
    action_clean = _sanitize_outside_quotes(action_sanitized, subs)
    if not in_frame and re.search(r"\bthe \d+-year-old\b", action_clean):
        # Faceless establishing/cutaway shot: drop trailing human action clause so empty plate stays human-free
        action_clean = re.split(r"\s+(?:and|while|as)\s+the \d+-year-old\b", action_clean, maxsplit=1)[0].strip()

    opening_raw = str(shot.get("opening_state") or src_b.get("opening_state") or "").strip()
    opening_raw = reconcile_opening_state_for_carried_prop(opening_raw, action_sanitized) if opening_raw else ""
    opening_clean = _sanitize_outside_quotes(opening_raw, subs) if opening_raw else ""
    pre_act_raw = str(shot.get("pre_action") or src_b.get("pre_action") or "").strip()
    pre_act_clean = _sanitize_outside_quotes(pre_act_raw, subs) if pre_act_raw else ""
    try:
        pre_act_s = max(0.0, float(shot.get("pre_action_s") or src_b.get("pre_action_s") or 0.0))
    except (TypeError, ValueError):
        pre_act_s = 0.0

    audio_mode = str(shot.get("audio_mode") or src_b.get("audio_mode") or "").strip().upper()
    vo_text = str(shot.get("voiceover_text") or src_b.get("voiceover_text") or "").strip()
    dlg_text = str(
        shot.get("dialogue") or shot.get("dialogue_text")
        or src_b.get("dialogue") or src_b.get("dialogue_text") or ""
    ).strip()
    spk_id = str(
        shot.get("voice_character_id")
        or shot.get("speaker_id")
        or src_b.get("speaker_id")
        or shot.get("speaker")
        or ""
    ).strip()
    addr_id = str(shot.get("addressee") or src_b.get("addressee") or "").strip()
    listener_id = str(
        shot.get("on_camera_listener")
        or src_b.get("on_camera_listener")
        or shot.get("primary_character_id")
        or addr_id
        or ""
    ).strip()
    lip_vis = str(
        shot.get("lip_visibility")
        or src_b.get("lip_visibility")
        or ("offscreen_speaker" if (shot.get("on_camera_listener") or src_b.get("on_camera_listener")) else "on_camera")
    ).strip().lower()

    is_off_vo_flag = shot.get("offscreen_narrator") is True
    if audio_mode == "NATIVE_OFFSCREEN_VO" or is_off_vo_flag:
        spoken_text = vo_text or dlg_text
        nar_prof = str(
            ((story_bible or {}).get("narrator_voice_profile") if isinstance(story_bible, Mapping) else "")
            or (((story_bible or {}).get("world_rules") or {}).get("narrator_voice_profile") if isinstance(story_bible, Mapping) else "")
            or "a calm, weathered 55-year-old American narrator in a steady warm measured voice"
        ).strip()
        audio_clause = (
            f'Off-screen voiceover by {nar_prof} says: '
            f'"{spoken_text}". Any visible characters in frame keep their mouths completely closed with zero lip movement. '
            f"Strictly no subtitles, no closed captions, and no burned-in text on screen."
        )
    elif audio_mode == "NATIVE_DIALOGUE" and dlg_text:
        spk_vis = id_to_vis.get(spk_id, "the speaker")
        addr_vis = id_to_vis.get(addr_id, "")
        lst_vis = id_to_vis.get(listener_id, addr_vis or "the listener")
        pre_lead = f"[0-{pre_act_s:g}s] Before speaking: {pre_act_clean.rstrip('.')}. " if (pre_act_clean and pre_act_s > 0) else ""
        ots_sh_id = str(shot.get("ots_shoulder_cid") or src_b.get("ots_shoulder_cid") or "").strip()
        if lip_vis == "offscreen_speaker":
            if ots_sh_id and ots_sh_id == spk_id:
                audio_clause = (
                    f"{pre_lead}Over the soft out-of-focus foreground back shoulder of {spk_vis} (face and mouth completely unseen), "
                    f'{spk_vis} speaks clearly in natural American English: "{dlg_text}". '
                    f"In sharp focus, {lst_vis} listens and reacts silently with mouth completely closed and zero lip movement. "
                    f"Strictly no subtitles, no closed captions, and no burned-in text on screen."
                )
            else:
                audio_clause = (
                    f'{pre_lead}Off-screen voice of {spk_vis} speaks clearly in natural American English: "{dlg_text}". '
                    f"In frame, {lst_vis} listens and reacts silently with mouth completely closed and zero lip movement; "
                    f"the speaker remains completely off screen. "
                    f"Strictly no subtitles, no closed captions, and no burned-in text on screen."
                )
        elif lip_vis == "back_of_speaker":
            audio_clause = (
                f"{pre_lead}Over the foreground back shoulder of {spk_vis} (seen strictly from behind with face and mouth unseen), "
                f'{spk_vis} speaks clearly in natural American English: "{dlg_text}", while the camera holds sharp focus '
                f"on {lst_vis} listening and reacting silently with mouth completely closed. "
                f"Strictly no subtitles, no closed captions, and no burned-in text on screen."
            )
        elif lip_vis == "distant_wide":
            toward = f" across the space toward {addr_vis}" if addr_vis and addr_id != spk_id else ""
            audio_clause = (
                f'{pre_lead}From an elevated wide architectural vantage, {spk_vis} speaks clearly in natural American English{toward}: "{dlg_text}", '
                f"while any listener holds grounded posture with mouth closed. "
                f"Strictly no subtitles, no closed captions, and no burned-in text on screen."
            )
        else:
            toward = f" toward {addr_vis}" if addr_vis and addr_id != spk_id else ""
            spk_lead = (spk_vis[:1].upper() + spk_vis[1:]) if spk_vis else "The speaker"
            audio_clause = (
                f'{pre_lead}{spk_lead} speaks clearly in natural English{toward}: "{dlg_text}". '
                f"Only the speaker moves their lips; any listener keeps their mouth closed. "
                f"Strictly no subtitles, no closed captions, and no burned-in text on screen."
            )
    else:
        planned_base_s = float(shot.get("target_trim_duration_s") or shot.get("duration_s") or src_b.get("duration_s") or dur)
        snapped_tail_note = (
            f" [{max(1, dur - 1)}-{dur}s] Calm occupational settle on mark holding steady eyeline with zero idle head-nodding."
            if dur >= planned_base_s + 0.9 and in_frame
            else ""
        )
        if not in_frame:
            audio_clause = "Empty architectural/prop shot with zero people and no speech."
        else:
            audio_clause = f"All visible characters keep their mouths completely closed, no speaking.{snapped_tail_note}"

    prop_cont_raw = str(shot.get("prop_continuity") or src_b.get("prop_continuity") or "").strip()
    prop_cont_clean = ""
    if prop_cont_raw:
        try:
            from .screenplay_compiler import ScreenplayCompiler as _SC
        except ImportError:  # pragma: no cover
            from muse_studio.core.screenplay_compiler import ScreenplayCompiler as _SC
        is_ins = "insert" in framing.lower() or str(shot.get("cutaway_type") or "") == "prop_insert"
        prop_cont_clean = _sanitize_outside_quotes(
            _SC.filter_prop_description_for_scale(prop_cont_raw, framing, is_insert=is_ins), subs
        )

    light_dir = _sanitize_outside_quotes(
        str(shot.get("lighting_directive") or src_b.get("lighting_directive") or shot.get("lighting_mood") or "").strip(),
        subs,
    )
    look_room = str(shot.get("look_room_grammar") or src_b.get("look_room_grammar") or "").strip()
    travel_bits: list[str] = []
    if isinstance(blk.get("enter_side"), Mapping):
        for cid_e, side_e in blk["enter_side"].items():
            if str(cid_e) in in_frame:
                travel_bits.append(f"{id_to_vis.get(str(cid_e), 'the character')} steps forward from near screen-{side_e}.")
            else:
                travel_bits.append(f"{id_to_vis.get(str(cid_e), 'the character')} enters frame from screen-{side_e}.")
    if isinstance(blk.get("exit_side"), Mapping):
        for cid_x, side_x in blk["exit_side"].items():
            travel_bits.append(f"{id_to_vis.get(str(cid_x), 'the character')} exits frame toward screen-{side_x}.")

    gaze_vid = _sanitize_outside_quotes(str(shot.get("gaze") or src_b.get("gaze") or "").strip(), subs)
    eyeline_vid_clause = ""
    if plan:
        eyeline_vid_clause = _directed_axis(shot, id_to_vis, gaze_vid)
    elif in_frame and gaze_vid and ("screen-left" in gaze_vid.lower() or "screen-right" in gaze_vid.lower()):
        foc_cid = str(shot.get("on_camera_listener") or shot.get("primary_character_id") or in_frame[0]).strip()
        eyeline_vid_clause = f"180-degree eyeline lock: {id_to_vis.get(foc_cid, 'the subject')} is {gaze_vid.rstrip('.')}."

    pieces = [cam_lead]
    if loc_desc:
        pieces.append(f"Setting: {loc_desc}.")
    if light_dir:
        pieces.append(f"Lighting: {light_dir.rstrip('.')}.")
    if look_room == "short_sided_tension":
        pieces.append("Short-sided framing: subject positioned near the looked-at frame edge with negative shadow space behind.")
    if eyeline_vid_clause:
        pieces.append(eyeline_vid_clause)
    scene_entry_raw = str(shot.get("scene_entry_motivate") or src_b.get("scene_entry_motivate") or "").strip()
    scene_entry_clean = _sanitize_outside_quotes(scene_entry_raw, subs) if scene_entry_raw else ""
    if opening_clean and in_frame:
        pieces.append(f"Opening state: {opening_clean.rstrip('.')}.")
    elif scene_entry_clean and in_frame:
        pieces.append(f"Opening state: {scene_entry_clean.rstrip('.')}.")
    if scene_entry_clean and opening_clean and scene_entry_clean.lower() not in opening_clean.lower() and in_frame:
        pieces.append(f"Arrival continuity: {scene_entry_clean.rstrip('.')}.")
    if action_clean:
        pieces.append(action_clean if action_clean.endswith(".") else f"{action_clean}.")
    if travel_bits:
        pieces.append("Screen direction: " + " ".join(travel_bits))
    scene_exit_raw = str(shot.get("scene_exit_motivate") or src_b.get("scene_exit_motivate") or "").strip()
    scene_exit_clean = _sanitize_outside_quotes(scene_exit_raw, subs) if scene_exit_raw else ""
    link_out_fl = str(shot.get("continuity_link_out") or src_b.get("continuity_link_out") or "").strip()
    if link_out_fl.startswith("eyeline_to_") and in_frame:
        prop_lbl_fl = _sanitize_outside_quotes(link_out_fl[len("eyeline_to_") :].replace("_", " ").strip() or "object", subs)
        pieces.append(
            f"Edit lead-out: near the end of the shot, eyes shift naturally toward the {prop_lbl_fl} off-frame to motivate the next insert cut."
        )
    elif scene_exit_clean and in_frame:
        pieces.append(f"Departure continuity: {scene_exit_clean.rstrip('.')}.")
    elif (link_out_fl.startswith("departure_to_") or link_out_fl == "cast_exit") and in_frame:
        pieces.append(
            "Departure continuity: near the end of the beat, subject shifts posture toward the exit to motivate the scene transition."
        )
    elif link_out_fl.startswith("bridge_to_") and not dlg_text and not vo_text:
        pieces.append("Scene bridge tail: hold final beat with settled transitional poise before the location cut.")
    if prop_cont_clean:
        pieces.append(prop_cont_clean if prop_cont_clean.endswith(".") else f"{prop_cont_clean}.")
    prop_gone_vid = str(shot.get("prop_state_carried") or src_b.get("prop_state_carried") or "").strip()
    if prop_gone_vid:
        prop_gone_vid_clean = _sanitize_outside_quotes(re.sub(r"'[^']*'|\"[^\"]*\"", "plain unlettered", prop_gone_vid), subs)
        if prop_gone_vid_clean:
            pieces.append(prop_gone_vid_clean if prop_gone_vid_clean.endswith(".") else f"{prop_gone_vid_clean}.")
    if in_frame and re.search(
        r"\b(?:hug(?:s|ged|ging)?|clutch(?:es|ed|ing)?|carr(?:y|ies|ied|ying)|cradl(?:es?|ed|ing)|"
        r"clasp(?:s|ed|ing)?|grasps?|grasped|grasping|wraps?\s+arms|arms\s+(?:crossed|folded|around))\b",
        f"{action_clean} {prop_cont_clean} {opening_clean}",
        re.I,
    ):
        pieces.append(
            "Arms and hands maintain steady continuous hold on carried items and layered garments from start to finish, "
            "with zero abrupt arm drops or vanishing props."
        )
    if spatial_anchor:
        pieces.append(spatial_anchor)
    pieces.append(audio_clause)
    if not in_frame:
        pieces.append("Keep all people, hands, and arms completely out of frame from start to finish.")
    elif len(in_frame) == 1 and not blk.get("enter_side"):
        pieces.append("Solo single-person frame: no extra people, hands, or arms entering from off-screen edges.")
    elif len(in_frame) >= 2 and not str(shot.get("ots_shoulder_cid") or src_b.get("ots_shoulder_cid") or "").strip():
        if plan:
            # The opening marks bind frame one. Actors can move even with a locked camera.
            pieces.append(
                "Start at the marks and poses in Image 1. Follow the described action, changing position "
                "or posture only as directed. Preserve identities and screen order without sudden swaps or disappearances."
            )
        else:
            pieces.append(
                "Multi-character spatial lock: every person in frame holds their opening screen-left/screen-right mark and seated/standing posture from Image 1 without swapping sides or vanishing."
            )
    if in_frame:
        gear_probe = " ".join(
            f"{char_map_flow.get(str(c), {}).get('look_verbatim', '')} {char_map_flow.get(str(c), {}).get('visual_description', '')}"
            for c in in_frame
        ) + f" {shot.get('wardrobe_resolved') or ''} {action_raw}"
        if has_worn_head_or_eye_gear(gear_probe):
            pieces.append(
                "Worn eyewear, face shield, or headgear stays firmly in its opening position from start to finish without vanishing or shifting."
            )
        if has_large_parked_vehicle(f"{action_raw} {prop_cont_clean}"):
            pieces.append(
                "Any parked vehicle in frame stays stationary as one single vehicle in its opening position with zero duplicate vehicles."
            )
    if plan:
        pieces.append("One continuous take without digital zoom. "
                      f"Ambient sound: {amb_sound.rstrip('.')}. No background music. "
                      "Natural film grain, zero on-screen text or watermarks.")
        return " ".join(p for p in pieces if p).strip()
    pieces.append(
        "Single continuous shot scale from start to finish with zero mid-shot jump cut or macro zoom-in. "
        f"Ambient sound: {amb_sound}, no background music. Photorealistic 35mm cinema film, natural film grain, zero on-screen text or watermarks."
    )
    return " ".join(p for p in pieces if p).strip()


def _spoken_span(shot: Mapping[str, Any], beat: Mapping[str, Any] | None) -> str:
    for source in (shot, beat):
        if isinstance(source, Mapping):
            for key in ("dialogue", "dialogue_text", "voiceover_text"):
                text = str(source.get(key) or "").strip()
                if text:
                    return text
    return ""


def estimate_required_speech_duration_s(
    shot: Mapping[str, Any],
    *,
    beat: Mapping[str, Any] | None = None,
    words_per_sec: float = 2.4,
    handle_s: float = 0.85,
) -> float:
    """Compute timed performance duration `pre_action_s + speech_words / words_per_sec + handle_s` (`L076`)."""
    dlg = _spoken_span(shot, beat)
    if not dlg:
        return 0.0
    words = [w for w in re.split(r"\s+", dlg) if w]
    try:
        pre_s = max(0.0, float(shot.get("pre_action_s") or 0.0))
    except (TypeError, ValueError):
        pre_s = 0.0
    return round(pre_s + (len(words) / max(1.0, float(words_per_sec))) + float(handle_s), 2)


def validate_flow_effective_request(
    shot: Mapping[str, Any],
    *,
    model: str,
    duration_s: int,
    effective_prompt: str,
    story_bible: Mapping[str, Any] | None = None,
    prev_shots_in_scene: Sequence[Mapping[str, Any]] = (),
    beat: Mapping[str, Any] | None = None,
    first_frame_path: Path | str | None = None,
    approval_receipt: Mapping[str, Any] | None = None,
    effective_request_binding: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Stage 5 Effective Provider Request Preflight for Google Flow v2 (`L076` + `L-PREVIEW-002`)."""
    findings: list[dict[str, str]] = []
    sid = str(shot.get("shot_id") or "UNKNOWN")
    m_low = str(model or "").strip().lower()
    is_veo = "veo-3.1-lite" in m_low or "veo_3_1" in m_low or "veo 3.1" in m_low
    if ((story_bible or {}).get("world_rules") or {}).get("camera_direction_v1") is True:
        from .camera_direction import direction
        try:
            plan = direction(shot)
            _, substitutions = _build_char_visual_map(story_bible)
            expected = _sanitize_outside_quotes(f"{plan['opening']} {plan['cue']}", substitutions)
            if shot.get("camera_direction") != plan or expected not in effective_prompt:
                raise ValueError("effective Flow request lost the authored composition or camera cue")
        except (ValueError, TypeError) as exc:
            findings.append({"code": "FLOW_CAMERA_DIRECTION_DRIFT", "severity": "HARD",
                             "shot_id": sid, "detail": str(exc)})

    if is_veo and (duration_s < 4 or duration_s > 8):
        findings.append(
            {
                "code": "FLOW_VEO_DURATION_OUT_OF_RANGE",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Model {model!r} supports 4..8s only; effective request asked for {duration_s}s.",
            }
        )
    elif duration_s < 3 or duration_s > 15:
        findings.append(
            {
                "code": "FLOW_OMNI_DURATION_OUT_OF_RANGE",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Flow duration must be 3..15s; got {duration_s}s.",
            }
        )

    req_s = estimate_required_speech_duration_s(shot, beat=beat)
    if req_s > float(duration_s) + 0.15:
        findings.append(
            {
                "code": "FLOW_SPEECH_DURATION_OVERFLOW",
                "severity": "HARD",
                "shot_id": sid,
                "detail": f"Spoken line requires ~{req_s:.2f}s with handles, exceeding {model!r} {duration_s}s clip budget.",
            }
        )

    dlg = _spoken_span(shot, beat)
    if dlg and f'"{dlg}"' not in effective_prompt:
        findings.append(
            {
                "code": "FLOW_QUOTED_DIALOGUE_MUTATED",
                "severity": "HARD",
                "shot_id": sid,
                "detail": "Exact spoken dialogue span was altered or lost in post-bridge Flow prompt.",
            }
        )

    if isinstance(story_bible, Mapping):
        id_to_vis, _ = _build_char_visual_map(story_bible)
        vals_low = [v.lower() for v in id_to_vis.values()]
        if len(vals_low) != len(set(vals_low)):
            findings.append(
                {
                    "code": "FLOW_VISUAL_LABEL_COLLISION",
                    "severity": "HARD",
                    "shot_id": sid,
                    "detail": f"Colliding character visual descriptors on max_refs=0 lane: {id_to_vis}",
                }
            )

    from muse_studio.core import machine_causality as _mc_fb

    for mc_f in _mc_fb.audit_shot_machine_causality(
        shot,
        prev_shots_in_scene=prev_shots_in_scene,
        effective_prompt=effective_prompt,
    ):
        findings.append(
            {
                "code": str(mc_f.get("code") or "MACHINE_CAUSALITY_ERROR"),
                "severity": str(mc_f.get("severity") or "HARD"),
                "shot_id": str(mc_f.get("shot_id") or sid),
                "detail": str(mc_f.get("detail") or ""),
            }
        )

    if beat is not None or approval_receipt is not None or effective_request_binding is not None:
        sync_shot = dict(shot)
        if first_frame_path is not None and not sync_shot.get("first_frame_path"):
            sync_shot["first_frame_path"] = str(first_frame_path)
        sync_res = _mc_fb.verify_artifact_sync(
            beats=[beat] if isinstance(beat, Mapping) else [],
            manifest_shots=[sync_shot],
            approval_receipts={sid: approval_receipt} if isinstance(approval_receipt, Mapping) else None,
            effective_requests={sid: effective_request_binding} if isinstance(effective_request_binding, Mapping) else None,
        )
        for sf in sync_res.get("findings") or []:
            findings.append(
                {
                    "code": str(sf.get("code") or "ARTIFACT_SYNC_ERROR"),
                    "severity": str(sf.get("severity") or "HARD"),
                    "shot_id": str(sf.get("shot_id") or sid),
                    "detail": str(sf.get("detail") or ""),
                }
            )
    return findings


def plan_flow_endpoint_frames(
    shot: Mapping[str, Any],
    next_shot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recommend `first_frame` + optional `last_frame` endpoint pairing on Flow (`character_cross`, `binder_close`, `static_fixture`)."""
    first_kf = str(shot.get("first_frame_path") or shot.get("keyframe_path") or "").strip()
    explicit_end = str(shot.get("last_frame_path") or shot.get("end_frame_path") or "").strip()
    role = str(shot.get("continuity_role") or "").strip()
    if explicit_end:
        return {"first_frame": first_kf, "last_frame": explicit_end, "endpoint_mode": "authored_start_end"}
    if (
        role == "character_cross"
        and isinstance(next_shot, Mapping)
        and str(next_shot.get("scene_id") or "") == str(shot.get("scene_id") or "")
        and set((shot.get("blocking") or {}).get("in_frame") or []) == set((next_shot.get("blocking") or {}).get("in_frame") or [])
    ):
        nxt_kf = str(next_shot.get("first_frame_path") or next_shot.get("keyframe_path") or "").strip()
        if nxt_kf:
            return {"first_frame": first_kf, "last_frame": nxt_kf, "endpoint_mode": "cross_arrival_pinned"}
    return {"first_frame": first_kf, "last_frame": "", "endpoint_mode": "start_only"}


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
    else:
        built = str(shot.get("compiled_prompt") or shot.get("video_prompt") or shot.get("prompt") or "").strip()
    if not built:
        return ""
    # Keep exact authored speech in the effective request even when the source prompt
    # is a terse compiled summary or the restart needs a fresh post-reconciliation try.
    spoken = _spoken_span(shot, beat)
    # Only expand an unquoted legacy summary. A conflicting quotation or a
    # dropped line from the cast-aware compiler must still fail preflight.
    if spoken and not (story_bible or {}).get("characters") and not any(q in built for q in ('"', '“', '”')):
        built = f'{built.rstrip()} Exact spoken words: "{spoken}".'
    return built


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


def _frame_stem(shot: Mapping) -> str:
    sid = str(shot.get("shot_id") or shot.get("id") or "").strip()
    if shot.get("camera_direction"):
        identity = str(shot.get("keyframe_key") or shot["camera_direction"]["opening"])
        return sid + "__" + hashlib.sha256(identity.encode()).hexdigest()[:12]
    return sid


def resolve_shot_keyframe(shot: Mapping[str, Any], project_dir: Path) -> Path | None:
    """Resolve the start keyframe for `shot`, preferring `keyframe_path`, then `KEYFRAMES/<shot_id>.png`."""
    sid = _frame_stem(shot)
    if shot.get("camera_direction"):
        from .camera_direction import frame_matches
        if not frame_matches(shot):
            raise ValueError("Stale first frame binding. Recompile camera direction before intake.")
    if not shot.get("camera_direction"):
        hit = _resolve_candidate_path(shot.get("keyframe_path"), project_dir)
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


def resolve_shot_end_frame(
    shot: Mapping[str, Any],
    project_dir: Path,
    *,
    next_shot: Mapping[str, Any] | None = None,
) -> Path | None:
    """Resolve optional end frame for `shot` (unifying `end_frame_path`, `end_keyframe_path`, `last_frame_path`, and `plan_flow_endpoint_frames`)."""
    for field in ("end_frame_path", "end_keyframe_path", "last_frame_path"):
        hit = _resolve_candidate_path(shot.get(field), project_dir)
        if hit is not None:
            return hit
    ep = plan_flow_endpoint_frames(shot, next_shot)
    if ep.get("last_frame"):
        return _resolve_candidate_path(ep["last_frame"], project_dir)
    return None


def resolve_keyframe_references(
    shot: Mapping[str, Any],
    story_bible: Mapping[str, Any] | None,
    project_dir: Path,
    *,
    max_refs: int = 3,
) -> tuple[list[Path], bool, list[str]]:
    """Resolve up to `max_refs` (`<= 3`) reference images `[location_plate, char1_anchor, char2_anchor]`."""
    project_dir = Path(project_dir)
    refs: list[Path] = []
    has_plate = False
    loc_id = str(shot.get("location") or "").strip()
    if loc_id:
        for folder in ("PLATES", "plates", "assets/setups"):
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                cand = project_dir / folder / f"{loc_id}{ext}"
                if cand.is_file():
                    refs.append(cand)
                    has_plate = True
                    break
            if has_plate:
                break
        if not has_plate and isinstance(story_bible, Mapping):
            for loc in story_bible.get("locations") or []:
                if isinstance(loc, Mapping) and str(loc.get("id") or "").strip() == loc_id:
                    cand = _resolve_candidate_path(loc.get("plate_image") or loc.get("anchor_image"), project_dir)
                    if cand is not None:
                        refs.append(cand)
                        has_plate = True
                    break

    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    raw_present = list(blk.get("in_frame") or []) if "in_frame" in blk else list(shot.get("characters_present") or [])
    primary = str(shot.get("primary_character_id") or "").strip()
    ots_shd = str(shot.get("ots_shoulder_cid") or "").strip()
    ordered_chars: list[str] = []
    if primary and primary in raw_present:
        ordered_chars.append(primary)
    for cid in raw_present:
        cs = str(cid or "").strip()
        # Never attach a frontal reference portrait for the back-turned OTS shoulder actor (prevents two-face swaps)
        if ots_shd and cs == ots_shd and cs != primary:
            continue
        if cs and cs not in ordered_chars:
            ordered_chars.append(cs)

    char_by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(story_bible, Mapping):
        for ch in story_bible.get("characters") or []:
            if isinstance(ch, Mapping) and ch.get("id"):
                char_by_id[str(ch["id"]).strip()] = ch

    kept_chars: list[str] = []
    for cid in ordered_chars:
        if len(refs) >= max_refs:
            break
        ch = char_by_id.get(cid, {})
        cand: Path | None = None
        raw_anc = str(ch.get("anchor_image") or "").strip()
        if raw_anc:
            cand = _resolve_candidate_path(raw_anc, project_dir)
            if cand is None:
                cand = _resolve_candidate_path(Path("ANCHORS") / Path(raw_anc).name, project_dir)
        if cand is None:
            slug = cid.lower().removeprefix("char_")
            for pat in (f"char_{slug}_anchor", cid.lower(), cid):
                for folder in ("ANCHORS", "anchors", "assets/anchors"):
                    for ext in (".png", ".jpg", ".jpeg", ".webp"):
                        p = project_dir / folder / f"{pat}{ext}"
                        if p.is_file():
                            cand = p
                            break
                    if cand is not None:
                        break
                if cand is not None:
                    break
        if cand is not None and cand not in refs:
            refs.append(cand)
            kept_chars.append(cid)
    return refs[:max_refs], has_plate, kept_chars


def build_flow_keyframe_prompt(
    shot: Mapping[str, Any],
    *,
    story_bible: Mapping[str, Any] | None = None,
    has_plate: bool = False,
    kept_char_ids: Sequence[str] = (),
) -> str:
    """Build a celebrity-safe 16:9 Directing v3 cinema keyframe prompt for Flow 0-credit Image mode."""
    id_to_vis, subs = _build_char_visual_map(story_bible)
    framing = str(shot.get("framing") or "Medium Wide Shot").strip()
    angle = _sanitize_outside_quotes(str(shot.get("camera_angle") or shot.get("camera") or "").strip(), subs)
    ch_id = str(shot.get("chapter_id") or "").strip()
    loc_id = str(shot.get("location") or "").strip()

    loc_desc = ""
    if isinstance(story_bible, Mapping):
        for loc in story_bible.get("locations") or []:
            if isinstance(loc, Mapping) and str(loc.get("id") or "").strip() == loc_id:
                raw_loc = str(loc.get("look_verbatim") or loc.get("name") or "").strip()
                loc_desc = _sanitize_outside_quotes(raw_loc.split(";")[0].strip().rstrip("."), subs)
                break

    char_by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(story_bible, Mapping):
        for ch in story_bible.get("characters") or []:
            if isinstance(ch, Mapping) and ch.get("id"):
                char_by_id[str(ch["id"]).strip()] = ch

    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    in_frame = list(blk.get("in_frame") or []) if "in_frame" in blk else list(shot.get("characters_present") or [])
    marks_kf = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
    scr_pos_kf = blk.get("screen_positions") if isinstance(blk.get("screen_positions"), Mapping) else {}
    postures_kf = blk.get("postures") if isinstance(blk.get("postures"), Mapping) else {}
    z_depth_kf = blk.get("z_depth") if isinstance(blk.get("z_depth"), Mapping) else {}

    def _slot_tag_for_char(cid_s: str) -> str:
        side_raw = ""
        m_entry = marks_kf.get(cid_s)
        if isinstance(m_entry, Mapping) and str(m_entry.get("side") or "") in ("left", "right"):
            side_raw = f"screen-{m_entry['side']}"
        elif scr_pos_kf.get(cid_s):
            side_raw = str(scr_pos_kf[cid_s]).strip()
        pos_raw = str(postures_kf.get(cid_s) or "").strip()
        z_raw = str(z_depth_kf.get(cid_s) or "").strip()
        qual: list[str] = []
        if side_raw and len(in_frame) >= 2:
            qual.append(f"positioned on {side_raw}")
        if z_raw in ("fore", "mid", "bg") and len(in_frame) >= 2:
            z_lbl = {"fore": "foreground", "mid": "midground", "bg": "background"}[z_raw]
            qual.append(z_lbl)
        if pos_raw in ("seated", "kneeling", "leaning"):
            qual.append(pos_raw)
        return (", " + ", ".join(qual)) if qual else ""

    ref_clauses: list[str] = []
    img_idx = 1
    if has_plate:
        ref_clauses.append(f"matching the exact architectural room/environment layout of Image {img_idx}")
        img_idx += 1
    for cid in kept_char_ids:
        ch = char_by_id.get(cid, {})
        vis = id_to_vis.get(cid, "the character")
        wb_map = ch.get("wardrobe_by_chapter") if isinstance(ch.get("wardrobe_by_chapter"), Mapping) else {}
        wb = _sanitize_outside_quotes(str(wb_map.get(ch_id) or shot.get("wardrobe_resolved") or "").strip().rstrip("."), subs)
        wb_clause = f" wearing {wb[0].lower() + wb[1:]}" if wb else ""
        slot_clause = _slot_tag_for_char(str(cid))
        ref_clauses.append(f"preserving the exact facial features and hair of Image {img_idx} ({vis}{wb_clause}{slot_clause})")
        img_idx += 1

    ots_shd_check = str(shot.get("ots_shoulder_cid") or "").strip()
    extra_ensemble_clauses: list[str] = []
    for extra_cid in in_frame:
        ecs = str(extra_cid or "").strip()
        if not ecs or ecs in kept_char_ids or (ots_shd_check and ecs == ots_shd_check):
            continue
        ch_ex = char_by_id.get(ecs, {})
        vis_ex = id_to_vis.get(ecs, "another present character")
        wb_map_ex = ch_ex.get("wardrobe_by_chapter") if isinstance(ch_ex.get("wardrobe_by_chapter"), Mapping) else {}
        wb_ex = _sanitize_outside_quotes(str(wb_map_ex.get(ch_id) or "").strip().rstrip("."), subs)
        wb_ex_clause = f" wearing {wb_ex[0].lower() + wb_ex[1:]}" if wb_ex else ""
        slot_ex = _slot_tag_for_char(ecs)
        extra_ensemble_clauses.append(f"{vis_ex}{wb_ex_clause}{slot_ex}")
    spatial_anchor = _sanitize_outside_quotes(str(blk.get("spatial_anchor") or "").strip(), subs)
    fg = _sanitize_outside_quotes(str(shot.get("foreground_element") or "").strip(), subs)
    from muse_studio.core.cinematic_camera_v2 import (
        is_exterior_setting,
        reconcile_opening_state_for_carried_prop,
    )
    opening_raw_kf = re.sub(r"'[^']*'|\"[^\"]*\"", "plain unlettered", str(shot.get("opening_state") or "").strip())
    opening_raw_kf = reconcile_opening_state_for_carried_prop(opening_raw_kf, str(shot.get("action_summary") or shot.get("action") or "")) if opening_raw_kf else ""
    opening_clean_kf = _sanitize_outside_quotes(opening_raw_kf, subs) if opening_raw_kf else ""
    ots_shd_kf = str(shot.get("ots_shoulder_cid") or "").strip()
    primary_kf = str(shot.get("primary_character_id") or "").strip()
    ots_clause_kf = ""
    if ots_shd_kf and primary_kf and ots_shd_kf != primary_kf:
        shd_vis = id_to_vis.get(ots_shd_kf, "the foreground person")
        tgt_vis = id_to_vis.get(primary_kf, "the facing subject")
        ots_clause_kf = (
            f"Over-the-shoulder staging: {shd_vis} is seen strictly from behind in soft foreground focus with face and mouth unseen, "
            f"while {tgt_vis} faces forward in sharp midground focus."
        )
    action_raw = str(shot.get("action_summary") or shot.get("action") or "").strip()
    # causal_state_v1 parity: when `kf_context` (`state_in`) is present on the shot, use it instead of raw
    # `action_summary` so Flow T0 keyframes never depict the end-state of the beat's action!
    causal_kf_raw = str(shot.get("kf_context") or "").strip()
    effective_scene_raw = causal_kf_raw if causal_kf_raw else action_raw
    # Strip any quoted text stamps from prop descriptions so image model never renders gibberish text
    action_no_quotes = re.sub(r"'[^']*'|\"[^\"]*\"", "plain unlettered", effective_scene_raw)
    action_clean = _sanitize_outside_quotes(action_no_quotes, subs)
    if not in_frame and re.search(r"\bthe \d+-year-old\b", action_clean):
        action_clean = re.split(r"\s+(?:and|while|as)\s+the \d+-year-old\b", action_clean, maxsplit=1)[0].strip()
    prop_gone_raw = str(shot.get("prop_state_carried") or "").strip()
    prop_gone_clean = _sanitize_outside_quotes(re.sub(r"'[^']*'|\"[^\"]*\"", "plain unlettered", prop_gone_raw), subs) if prop_gone_raw else ""

    pieces = [
        f"Wide 16:9 horizontal photorealistic 35mm cinema film still (ARRI Alexa Mini LF, natural film grain): {framing}, {angle}."
    ]
    if shot.get("camera_direction"):
        pieces[0] = "16:9 horizontal film still. " + _sanitize_outside_quotes(shot["camera_direction"]["opening"], subs)
    if ref_clauses:
        pieces.append("Reference continuity: " + "; ".join(ref_clauses) + ".")
    if extra_ensemble_clauses:
        prefix = "Visible cast: " if shot.get("camera_direction") else "Additional co-present cast in frame: "
        pieces.append(prefix + "; ".join(extra_ensemble_clauses) + ".")
    if loc_desc:
        pieces.append(f"Setting: {loc_desc}.")
    if fg:
        pieces.append(f"Foreground depth: {fg}.")
    light_kf = _sanitize_outside_quotes(
        str(shot.get("lighting_directive") or shot.get("lighting_mood") or "").strip(),
        subs,
    )
    look_room_kf = str(shot.get("look_room_grammar") or "").strip()
    if light_kf:
        pieces.append(f"Lighting: {light_kf.rstrip('.')}.")
    if look_room_kf == "short_sided_tension":
        pieces.append("Short-sided tension composition: subject placed near the looked-at frame edge with 60%+ negative shadow space behind.")

    loc_obj_kf: Mapping[str, Any] = {}
    if isinstance(story_bible, Mapping):
        for loc_k in story_bible.get("locations") or []:
            if isinstance(loc_k, Mapping) and str(loc_k.get("id") or "").strip() == loc_id:
                loc_obj_kf = loc_k
                break
    is_ext_flow = is_exterior_setting(
        loc_id,
        loc_name=f"{shot.get('location_name') or ''} {loc_obj_kf.get('name') or ''}".strip(),
        loc_desc=f"{loc_desc} {loc_obj_kf.get('description') or ''} {loc_obj_kf.get('look_verbatim') or ''}".strip(),
        env_type=f"{loc_obj_kf.get('environment_type') or ''} {loc_obj_kf.get('setting_type') or ''}".strip(),
    )
    if in_frame and isinstance(blk.get("enter_side"), Mapping) and blk["enter_side"]:
        if is_ext_flow:
            ent_kf = [
                f"{id_to_vis.get(str(ec), 'the arriving subject')} positioned at the screen-{es} frame edge stepping forward across open exterior depth ahead (no indoor doorway or wooden doorjamb)"
                for ec, es in blk["enter_side"].items()
                if str(ec) in in_frame
            ]
            if ent_kf:
                pieces.append("Exterior approach T0 staging: " + "; ".join(ent_kf) + ".")
        else:
            ent_kf = [
                f"{id_to_vis.get(str(ec), 'the arriving subject')} positioned at the screen-{es} entry threshold stepping inward with open room depth ahead"
                for ec, es in blk["enter_side"].items()
                if str(ec) in in_frame
            ]
            if ent_kf:
                pieces.append("Threshold entrance T0 staging: " + "; ".join(ent_kf) + ".")
    gaze_kf = _sanitize_outside_quotes(str(shot.get("gaze") or "").strip(), subs)
    if shot.get("camera_direction"):
        pieces.append(_directed_axis(shot, id_to_vis, gaze_kf))
    elif in_frame and gaze_kf and ("screen-left" in gaze_kf.lower() or "screen-right" in gaze_kf.lower()):
        foc_kf = str(shot.get("on_camera_listener") or shot.get("primary_character_id") or in_frame[0]).strip()
        pieces.append(f"180-degree eyeline lock: {id_to_vis.get(foc_kf, 'the subject')} is {gaze_kf.rstrip('.')}.")
    if ots_clause_kf:
        pieces.append(ots_clause_kf)
    if opening_clean_kf and in_frame and opening_clean_kf != action_clean:
        pieces.append(f"Opening posture & state: {opening_clean_kf.rstrip('.')}.")
    if action_clean:
        pieces.append(action_clean if action_clean.endswith(".") else f"{action_clean}.")
    if prop_gone_clean:
        pieces.append(f"Continuity: {prop_gone_clean.rstrip('.')}; do not draw it.")
    if spatial_anchor:
        pieces.append(spatial_anchor)
    if not in_frame:
        pieces.append(
            "Empty outdoor environmental composition with zero human figures or faces in frame."
            if is_ext_flow
            else "Empty architectural/prop composition with zero human figures or faces in frame."
        )
    else:
        pieces.append("Every visible person has their mouth naturally closed (calm/tense expression, never open mid-speech).")
    pieces.append(
        "Zero readable text, letters, numbers, stamps, subtitles, logos, or watermarks anywhere in the image."
    )
    return " ".join(p for p in pieces if p).strip()


def _verify_minted_png(path: Path) -> tuple[bool, str]:
    if not path.is_file() or path.stat().st_size < 4096:
        return False, "missing_or_too_small"
    try:
        from PIL import Image
        with Image.open(path) as im:
            im.load()
            w, h = im.size
        if w <= 0 or h <= 0 or w <= h:
            return False, f"non_landscape_{w}x{h}"
        return True, f"{w}x{h}"
    except Exception as exc:  # noqa: BLE001
        return False, f"decode_error:{type(exc).__name__}"


async def mint_missing_keyframes_via_flow_async(
    project_dir: Path,
    *,
    cdp: str = "http://127.0.0.1:9333",
    project_id: str = "",
    scene: Sequence[str] | str | None = None,
    shot_ids: Sequence[str] | str | None = None,
    min_submit_spacing_s: float = 6.0,
    state_dir: Path | None = None,
    send_fn: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    """Mint missing `KEYFRAMES/<shot_id>.png` stills at 0.0 credits via Google Flow Image mode (`--image --force-image-mode`)."""
    project_dir = Path(project_dir)
    manifest_path = project_dir / "shots_manifest.json"
    manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_shots = manifest_doc.get("shots") if isinstance(manifest_doc, Mapping) else manifest_doc
    if not isinstance(raw_shots, list):
        raise ValueError(f"Invalid shots list in {manifest_path}")
    story_bible = _read_json_optional(project_dir / "story_bible.json")
    beat_scene_map = _load_beat_scene_map(project_dir)
    scene_filter = _parse_filter_tokens(scene)
    shot_filter = _parse_filter_tokens(shot_ids)

    kf_dir = project_dir / "KEYFRAMES"
    kf_dir.mkdir(parents=True, exist_ok=True)
    kf_prompts_dir = project_dir / "FLOW_JOBS" / "kf_prompts"
    kf_prompts_dir.mkdir(parents=True, exist_ok=True)

    proj_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", project_id or "default")
    uploaded_cache_path = project_dir / "FLOW_JOBS" / f"uploaded_refs_{proj_slug}.json"
    uploaded_ref_shas: set[str] = set()
    if uploaded_cache_path.is_file():
        try:
            cached_doc = json.loads(uploaded_cache_path.read_text(encoding="utf-8"))
            uploaded_ref_shas = set(cached_doc.get("uploaded_shas") or [])
        except (OSError, ValueError):
            uploaded_ref_shas = set()

    # Pass 1: index all existing keyframes by camera_setup_cache_key across the project
    staged_by_cache_key: dict[str, Path] = {}
    for shot in raw_shots:
        if not isinstance(shot, Mapping):
            continue
        ck = "" if shot.get("camera_direction") else str(shot.get("camera_setup_cache_key") or "").strip()
        existing = resolve_shot_keyframe(shot, project_dir)
        if ck and existing is not None and existing.is_file():
            staged_by_cache_key.setdefault(ck, existing)

    client = image_client()
    parse_fn = client.parse_args
    effective_send_fn = client.run if send_fn is None else send_fn

    minted_plates: list[str] = []
    minted_anchors: list[str] = []
    minted: list[str] = []
    reused: list[str] = []
    already_present: list[str] = []
    failed: list[dict[str, Any]] = []
    halted_reason = ""
    ref_sha_memo: dict[tuple[str, int, int], str] = {}

    def _memo_file_sha256(p: Path) -> str:
        try:
            st = p.stat()
            sk = (os.path.normcase(str(p.resolve())), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return hashlib.sha256(p.read_bytes()).hexdigest()
        hit = ref_sha_memo.get(sk)
        if hit is None:
            hit = hashlib.sha256(p.read_bytes()).hexdigest()
            ref_sha_memo[sk] = hit
        return hit

    # Pass 1.5: Auto-mint any missing PLATES/<loc_id>.png and ANCHORS/<char_id>.png via 0-credit Flow Image mode
    if isinstance(story_bible, Mapping):
        _, subs = _build_char_visual_map(story_bible)
        plates_dir = project_dir / "PLATES"
        anchors_dir = project_dir / "ANCHORS"
        plates_dir.mkdir(parents=True, exist_ok=True)
        anchors_dir.mkdir(parents=True, exist_ok=True)
        design_jobs: list[tuple[str, str, Path, str]] = []
        for loc in story_bible.get("locations") or []:
            if not isinstance(loc, Mapping) or not loc.get("id"):
                continue
            lid = str(loc["id"]).strip()
            has_loc = any((project_dir / fld / f"{lid}{ext}").is_file() for fld in ("PLATES", "plates", "assets/setups") for ext in (".png", ".jpg", ".jpeg", ".webp"))
            if not has_loc:
                look = _sanitize_outside_quotes(str(loc.get("look_verbatim") or loc.get("name") or lid).strip(), subs)
                p_txt = (
                    f"Wide 16:9 horizontal photorealistic 35mm cinema architectural location plate (ARRI Alexa Mini LF): "
                    f"{look} Completely empty room/environment with zero human figures, zero faces, and zero readable text or watermarks."
                )
                design_jobs.append(("plate", lid, plates_dir / f"{lid}.png", p_txt))
        for ch in story_bible.get("characters") or []:
            if not isinstance(ch, Mapping) or not ch.get("id"):
                continue
            cid = str(ch["id"]).strip()
            dummy_shot = {"location": "", "characters_present": [cid], "primary_character_id": cid}
            found_refs, _, _ = resolve_keyframe_references(dummy_shot, story_bible, project_dir, max_refs=3)
            if not found_refs:
                look = _sanitize_outside_quotes(str(ch.get("look_verbatim") or ch.get("role") or cid).strip(), subs)
                p_txt = (
                    f"Wide 16:9 horizontal photorealistic 35mm cinema medium-close three-quarter character reference portrait "
                    f"(fictional original character, natural film grain): {look} Neutral calm expression with mouth naturally closed, "
                    f"softly lit neutral architectural background, zero readable text or watermarks."
                )
                slug = cid.lower().removeprefix("char_")
                design_jobs.append(("anchor", cid, anchors_dir / f"char_{slug}_anchor.png", p_txt))

        for d_kind, d_id, d_target, d_prompt in design_jobs:
            if is_halted():
                halted_reason = f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                break
            d_pfile = kf_prompts_dir / f"DESIGN_{d_id}.txt"
            d_pfile.write_text(d_prompt, encoding="utf-8")
            await wait_staggered_submit_spacing_async(
                cdp,
                min_spacing_s=max(5.0, float(min_submit_spacing_s)),
                max_inline_wait_s=max(20.0, float(min_submit_spacing_s) + 10.0),
                state_dir=state_dir,
            )
            d_ns = parse_fn([str(d_pfile), str(d_target), "--image", "--force-image-mode", "--expected-credits", "0", "--timeout", "180"])
            old_env = {k: os.environ.get(k) for k in ("AFP_FLOW_CDP", "AFP_FLOW_PROJECT", "AFP_FLOW_QUEUE_MANAGED")}
            os.environ["AFP_FLOW_CDP"] = cdp
            os.environ["AFP_FLOW_PROJECT"] = project_id
            os.environ["AFP_FLOW_QUEUE_MANAGED"] = "1"
            try:
                d_raw = effective_send_fn(d_ns)
                d_rec = await d_raw if asyncio.iscoroutine(d_raw) else dict(d_raw)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            commit_staggered_submit_spacing(cdp, state_dir=state_dir)
            d_res = str(d_rec.get("result") or "")
            d_err = str(d_rec.get("error") or d_res)
            is_h, is_r, stop_r = _classify_stop(d_res, d_err)
            if is_h or is_r:
                halted_reason = stop_r
                break
            if d_res == "PASSED" and _verify_minted_png(d_target)[0]:
                d_sha = hashlib.sha256(d_target.read_bytes()).hexdigest()
                uploaded_ref_shas.add(d_sha)
                _atomic_write_json(uploaded_cache_path, {"uploaded_shas": sorted(uploaded_ref_shas)})
                if d_kind == "plate":
                    minted_plates.append(d_id)
                else:
                    minted_anchors.append(d_id)
            else:
                failed.append({"shot_id": f"DESIGN_{d_id}", "result": d_res or "DESIGN_MINT_FAILED"})

    for shot in raw_shots:
        if not isinstance(shot, Mapping):
            continue
        sid = str(shot.get("shot_id") or shot.get("id") or "").strip()
        if not sid:
            continue
        sc = _shot_scene_id(shot, beat_scene_map)
        if scene_filter and sc not in scene_filter:
            continue
        if shot_filter and sid not in shot_filter:
            continue

        existing = resolve_shot_keyframe(shot, project_dir)
        if existing is not None and existing.is_file():
            already_present.append(sid)
            continue

        ck = "" if shot.get("camera_direction") else str(shot.get("camera_setup_cache_key") or "").strip()
        target_png = kf_dir / f"{_frame_stem(shot)}.png"
        if ck and ck in staged_by_cache_key and staged_by_cache_key[ck].is_file():
            _atomic_copy_file(staged_by_cache_key[ck], target_png)
            reused.append(sid)
            continue

        if is_halted():
            halted_reason = f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
            break

        refs, has_plate, kept_chars = resolve_keyframe_references(shot, story_bible, project_dir, max_refs=3)
        prompt_text = build_flow_keyframe_prompt(
            shot, story_bible=story_bible, has_plate=has_plate, kept_char_ids=kept_chars
        )
        prompt_file = kf_prompts_dir / f"{sid}.txt"
        prompt_file.write_text(prompt_text, encoding="utf-8")

        ref_shas = [(r, _memo_file_sha256(r)) for r in refs]
        success = False
        last_res = ""
        for att in range(1, 3):
            if is_halted():
                halted_reason = f"PRODUCTION_HALT: {(read_halt() or {}).get('reason', 'halted')}"
                break
            await wait_staggered_submit_spacing_async(
                cdp,
                min_spacing_s=max(5.0, float(min_submit_spacing_s)),
                max_inline_wait_s=max(20.0, float(min_submit_spacing_s) + 10.0),
                state_dir=state_dir,
            )
            to_upload = [str(r) for r, sha in ref_shas if sha not in uploaded_ref_shas]
            to_attach = [f"file:{r}" for r, _ in ref_shas]
            argv = [
                str(prompt_file),
                str(target_png),
                "--image",
                "--force-image-mode",
                "--expected-credits",
                "0",
                "--timeout",
                "180",
            ]
            if to_upload:
                argv.extend(["--upload", *to_upload])
            if to_attach:
                argv.extend(["--attach", *to_attach])

            parsed_ns = parse_fn(argv)
            old_env = {k: os.environ.get(k) for k in ("AFP_FLOW_CDP", "AFP_FLOW_PROJECT", "AFP_FLOW_QUEUE_MANAGED")}
            os.environ["AFP_FLOW_CDP"] = cdp
            os.environ["AFP_FLOW_PROJECT"] = project_id
            os.environ["AFP_FLOW_QUEUE_MANAGED"] = "1"
            try:
                rec_raw = effective_send_fn(parsed_ns)
                rec = await rec_raw if asyncio.iscoroutine(rec_raw) else dict(rec_raw)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            commit_staggered_submit_spacing(cdp, state_dir=state_dir)
            last_res = str(rec.get("result") or "")
            last_err = str(rec.get("error") or last_res)
            if rec.get("frames_uploaded") or to_upload and not last_res.startswith("PRE_SUBMIT_ERROR"):
                for _, sha in ref_shas:
                    uploaded_ref_shas.add(sha)
                _atomic_write_json(uploaded_cache_path, {"uploaded_shas": sorted(uploaded_ref_shas)})

            is_hard, is_rl, stop_reason = _classify_stop(last_res, last_err)
            if is_hard or is_rl:
                halted_reason = stop_reason
                break

            if last_res == "PASSED":
                ok_img, why_img = _verify_minted_png(target_png)
                if ok_img:
                    minted.append(sid)
                    if ck:
                        staged_by_cache_key[ck] = target_png
                    tok_tail = str(rec.get("token_tail") or "").strip()
                    if tok_tail and project_id:
                        try:
                            record_uploaded_frame_token(
                                cdp,
                                project_id,
                                target_png,
                                f"tok:{tok_tail.removeprefix('tok:')}",
                                state_dir=state_dir,
                            )
                        except Exception:  # noqa: BLE001
                            pass
                    success = True
                    break
                last_res = f"INVALID_IMAGE:{why_img}"
                target_png.unlink(missing_ok=True)
            elif att == 1 and "ATTACH_NOT_FOUND" in last_res:
                # Reference dropped or fresh project: re-upload refs on retry
                for _, sha in ref_shas:
                    uploaded_ref_shas.discard(sha)

        if halted_reason:
            failed.append({"shot_id": sid, "result": last_res or halted_reason})
            break
        if not success:
            failed.append({"shot_id": sid, "result": last_res})

    summary = {
        "schema": "flow_keyframe_mint_report/v1",
        "project_dir": str(project_dir),
        "flow_project_id": project_id,
        "status": "HALTED" if halted_reason else ("COMPLETED" if not failed else "PARTIAL_FAILURE"),
        "halt_reason": halted_reason,
        "already_present": len(already_present),
        "minted_plates": minted_plates,
        "minted_anchors": minted_anchors,
        "minted": len(minted),
        "reused_cache": len(reused),
        "failed": failed,
        "minted_ids": minted,
        "reused_ids": reused,
    }
    _atomic_write_json(project_dir / "FLOW_JOBS" / "flow_keyframe_mint_report.json", summary)
    return summary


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

    for idx_sh, shot in enumerate(shots):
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
        status_now = str(shot.get("status") or "").strip().upper()
        unpromoted_passed = (
            _find_latest_unpromoted_passed_attempt(project_dir, sid)
            if (unsettled is None and not force and status_now != "QC_REJECTED")
            else None
        )
        if (
            unsettled is None
            and not force
            and status_now in ("GENERATED", "QC_PASSED")
            and clip_mp4.is_file()
            and clip_mp4.stat().st_size > MIN_VALID_CLIP_BYTES
        ):
            skipped.append({"shot_id": sid, "reason": f"ALREADY_{status_now}", "video_path": str(clip_mp4)})
            continue

        discovered = _discover_attempt_files(project_dir, sid)
        effective_item_lane = lane_key
        if lane_key == "hybrid_saver":
            f_low = str(shot.get("framing") or "").strip().lower()
            is_tight_closeup = f_low in ("close-up", "closeup", "extreme close-up", "ecu", "cu")
            had_prior_reject = status_now in ("QC_REJECTED", "FAILED")
            if not had_prior_reject and discovered:
                for _, tp, _ in discovered:
                    if tp.is_file():
                        try:
                            td = json.loads(tp.read_text(encoding="utf-8"))
                            if str(td.get("result") or "").upper().startswith("FLOW_FAILED"):
                                had_prior_reject = True
                                break
                        except (OSError, ValueError):
                            pass
            if is_tight_closeup or had_prior_reject:
                effective_item_lane = "paid_omni"

        raw_dur = shot.get("duration_s", 8)
        has_dialogue = _shot_has_native_dialogue(shot)
        exact_req = bool(shot.get("exact_duration_required", False))
        snapped_dur = snap_duration_for_bridge(
            raw_dur,
            lane=effective_item_lane,
            has_dialogue=has_dialogue,
            exact_duration_required=exact_req,
        )
        # Resolve the actual model after snapping. A hybrid job can be longer
        # than Lite permits. An explicit zero-credit job must still fail closed.
        eff_flow_model = route_ultra_job(FlowQueueItem(
            job_id=sid, prompt_file=project_dir / "prompt", out_mp4=clip_mp4,
            lane=effective_item_lane, duration_s=snapped_dur,
        )).model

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
        cur_ch = str(shot.get("chapter_id") or "CH01")
        prev_scene_shots = [
            ps for ps in shots[:idx_sh]
            if isinstance(ps, Mapping)
            and str(ps.get("chapter_id") or "CH01") == cur_ch
            and _shot_scene_id(ps, beat_scene_map) == sc_id
        ]
        flow_pf_errs = validate_flow_effective_request(
            shot,
            model=eff_flow_model,
            duration_s=snapped_dur,
            effective_prompt=prompt_text,
            story_bible=story_bible,
            prev_shots_in_scene=prev_scene_shots,
            beat=beat_obj,
            first_frame_path=keyframe,
        )
        hard_flow_errs = [e for e in flow_pf_errs if e.get("severity") == "HARD"]
        if hard_flow_errs:
            raise ValueError(f"Flow effective request preflight failed for {sid!r}: {hard_flow_errs}")
        nxt_shot_obj = shots[idx_sh + 1] if (idx_sh + 1) < len(shots) else None
        end_frame = resolve_shot_end_frame(shot, project_dir, next_shot=nxt_shot_obj)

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

        if bool(shot.get("still_prop_insert_v1")) and keyframe.is_file() and not attempt_mp4.is_file():
            from . import cinematic_camera_v2 as _cam_v2_ins
            ins_dur = float(shot.get("target_trim_duration_s") or 1.8)
            ins_move = str(shot.get("post_camera_motion") or "push_in")
            rendered_ins = _cam_v2_ins.render_still_prop_insert_clip(
                keyframe, attempt_mp4, duration_s=max(1.0, min(3.2, ins_dur)), move=ins_move
            )
            if rendered_ins is not None and rendered_ins.is_file():
                shutil.copyfile(rendered_ins, clip_mp4)
                skipped.append({
                    "shot_id": sid,
                    "reason": "STILL_PROP_INSERT_0CR",
                    "video_path": str(clip_mp4),
                })
                meta_by_id[sid] = common_meta
                continue

        item = FlowQueueItem(
            job_id=sid,
            prompt_file=prompt_file,
            out_mp4=attempt_mp4,
            start_file=keyframe,
            end_file=end_frame,
            duration_s=snapped_dur,
            lane=effective_item_lane,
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
    mint_missing_keyframes: bool = False,
    keyframes_only: bool = False,
    kf_send_fn: Callable[[Any], Any] | None = None,
    queue_factory: Callable[..., FlowStaggeredQueue] | None = None,
    qc_fn: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None,
    probe_fn: Callable[[Path], dict[str, Any]] | None = None,
    queue_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Prepare Muse shots, optionally mint missing 0-credit keyframes via Flow Image mode, reconcile unsettled receipts FIRST, run `FlowStaggeredQueue`, promote clips to `CLIPS/`, run inline QC, and update `shots_manifest.json`."""
    project_dir = Path(project_dir)
    keyframe_mint_report: dict[str, Any] | None = None
    if (mint_missing_keyframes or keyframes_only) and not dry_run:
        keyframe_mint_report = await mint_missing_keyframes_via_flow_async(
            project_dir,
            cdp=cdp,
            project_id=project_id,
            scene=scene,
            shot_ids=shot_ids,
            min_submit_spacing_s=max(5.0, min(float(min_submit_spacing_s), 8.0)),
            state_dir=state_dir,
            send_fn=kf_send_fn,
        )
        if keyframes_only or keyframe_mint_report.get("status") != "COMPLETED":
            return keyframe_mint_report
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
    ap.add_argument("--mint-missing-keyframes", action="store_true",
                    help="Mint any missing KEYFRAMES/<shot_id>.png via 0-credit Flow Image 16:9 mode before video generation")
    ap.add_argument("--keyframes-only", action="store_true",
                    help="Mint missing KEYFRAMES/<shot_id>.png via 0-credit Flow Image mode and exit")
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
        mint_missing_keyframes=bool(args.mint_missing_keyframes),
        keyframes_only=bool(args.keyframes_only),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0
    return 0 if report.get("status") == "COMPLETED" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
