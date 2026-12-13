"""Content Studio -> FilmStudio `fs_handoff/1` Contract Verifier & Project Importer (`A1/A3` bridge).

Zero runtime imports from `D:\\Content Studio`: verifies `story_truth_sha256` and `dialogue_lock_sha256`
independently per `FS_HANDOFF_V1_CONTRACT.md`, then compiles a complete, stabilized FilmStudio project
(`story_bible.json`, `segments.json`, `beats.json`, `shots_manifest.json`, `handoff_lock.json`).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cinematic_camera_v2 as _cam_v2
from . import preprod as _preprod
from .screenplay_compiler import ScreenplayCompiler

HANDOFF_SCHEMA_ID = "fs_handoff/1"

CS_OWNED_FIELDS: tuple[str, ...] = (
    "title",
    "treatment",
    "ownership_policy",
    "packaging_directives",
    "prop_id_map",
    "cs_audio_mode",
    "fs_audio_mode",
    "locale_context",
    "cast",
    "locations",
    "props",
    "story_calendar",
    "scene_weather",
    "knowledge_facts",
    "motifs",
    "must_show_evidence",
    "utterances",
    "scenes",
    "beats",
)

_PROCESS_KEYWORDS_RE = re.compile(
    r"\b(montage|time[- ]?lapse|hours?\s+pass|over\s+the\s+next|clearing|machining|calibrating|turning|polishing|assembling|measuring\s+each)\b",
    re.IGNORECASE,
)

_FIGURATIVE_RED_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\bOne single drop of thawed snow falls off ([^,]+?) into the concrete drain\b", re.IGNORECASE),
        r"Melted frost glistens quietly along \1 above the damp concrete drain",
    ),
    (
        re.compile(
            r"\b(?:drops|drop)\s+(his|her|their|[A-Z][A-Za-z]+['’]s)\s+(gaze|eyes|chin|head|shoulders)\b",
            re.IGNORECASE,
        ),
        r"lowers \1 \2",
    ),
    (
        re.compile(
            r"\b(?:drops|drop)\s+(his|her|their|[A-Z][A-Za-z]+['’]s)\s+(voice|tone)\b",
            re.IGNORECASE,
        ),
        r"lowers \1 \2",
    ),
    (
        re.compile(
            r"\bdropping\s+(his|her|their)\s+(voice|tone|gaze|eyes|chin|head|shoulders)\b",
            re.IGNORECASE,
        ),
        r"lowering \1 \2",
    ),
    (
        re.compile(r"\b(shoulders|eyes|gaze|chin|head)\s+dropping\b", re.IGNORECASE),
        r"\1 settling lower",
    ),
    (
        re.compile(r"\b(shoulders)\s+drop\b", re.IGNORECASE),
        r"\1 settle lower",
    ),
    (
        re.compile(r"\b(eyes|gaze)\s+drop\b", re.IGNORECASE),
        r"\1 shift downward",
    ),
    (
        re.compile(r"\b(voice|tone)\s+dropping\b", re.IGNORECASE),
        r"\1 growing quieter",
    ),
    (
        re.compile(r"\b(voice|tone)\s+drops\b", re.IGNORECASE),
        r"\1 grows quieter",
    ),
    (
        re.compile(r"\bdrops\s+heavily\s+onto\b", re.IGNORECASE),
        r"sinks heavily onto",
    ),
    (
        re.compile(r"\breleases\s+the\s+([^.;,]*?\bgate\b)", re.IGNORECASE),
        r"opens the \1",
    ),
    (
        re.compile(r"\b(sunlight|light|glare)\s+pours\b", re.IGNORECASE),
        r"\1 streams steadily",
    ),
    (
        re.compile(r"\b(mist|fog|air)\s+pours\b", re.IGNORECASE),
        r"\1 drifts steadily",
    ),
    (
        re.compile(r"\brain\s+pours\b", re.IGNORECASE),
        r"rain falls steadily",
    ),
    (
        re.compile(r"\bhalf-open\b", re.IGNORECASE),
        r"partly open",
    ),
    (
        re.compile(r"\bdial needle settles\b", re.IGNORECASE),
        r"brass gauge glows",
    ),
    (
        re.compile(r"\bdial needle\b", re.IGNORECASE),
        r"brass gauge",
    ),
    (
        re.compile(
            r"\badjusts the squelch dial steadily without rushing and keys the coiled microphone handset\b",
            re.IGNORECASE,
        ),
        r"stands poised at the utility desk speaking clearly toward the live microphone",
    ),
    (
        re.compile(r"\btears the paper cleanly in half\b", re.IGNORECASE),
        r"folds the notice firmly closed",
    ),
)


def _restage_figurative_red_action(text: str) -> str:
    out = text
    for pat, repl in _FIGURATIVE_RED_SUBS:
        out = pat.sub(repl, out)
    return out


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_story_truth_sha256(payload: Dict[str, Any]) -> str:
    proj: Dict[str, Any] = {}
    for k in CS_OWNED_FIELDS:
        if k not in payload:
            continue
        if k == "beats":
            proj[k] = [
                {bk: bv for bk, bv in b.items() if bk not in {"framing_hint", "estimated_screen_s"}}
                for b in (payload.get("beats") or [])
            ]
        elif k == "utterances":
            proj[k] = [
                {uk: uv for uk, uv in u.items() if uk not in {"estimated_start_s", "estimated_end_s"}}
                for u in (payload.get("utterances") or [])
            ]
        else:
            proj[k] = payload[k]
    return _canonical_sha256(proj)


def compute_dialogue_lock_sha256(utterances: List[Dict[str, Any]]) -> str:
    seq = [
        {
            "utt_id": str(u["utt_id"]),
            "beat_id": str(u["beat_id"]),
            "speaker_id": str(u["speaker_id"]),
            "role": str(u["role"]),
            "addressee": u.get("addressee"),
            "text": str(u["text"]),
            "track_owner": str(u["track_owner"]),
        }
        for u in utterances
    ]
    return _canonical_sha256(seq)


def verify_handoff_contract(payload: Dict[str, Any], *, require_ready: bool = True) -> List[str]:
    errors: List[str] = []
    if payload.get("handoff_schema") != HANDOFF_SCHEMA_ID:
        return [f"HANDOFF_VERSION_MISMATCH:{payload.get('handoff_schema')!r}"]
    if "world_rules" in payload:
        errors.append("FORBIDDEN_CS_WORLD_RULES")
    if require_ready and payload.get("needs_backfill"):
        errors.append(f"HANDOFF_NEEDS_BACKFILL:{payload.get('backfill_reasons')}")
    exp_truth = compute_story_truth_sha256(payload)
    if payload.get("story_truth_sha256") != exp_truth:
        errors.append(f"STORY_TRUTH_SHA256_MISMATCH:expected={exp_truth}")
    exp_dlg = compute_dialogue_lock_sha256(payload.get("utterances") or [])
    if payload.get("dialogue_lock_sha256") != exp_dlg:
        errors.append(f"DIALOGUE_LOCK_SHA256_MISMATCH:expected={exp_dlg}")
    return errors


def _format_scene_card(scene: Dict[str, Any], prev_scene: Optional[Dict[str, Any]]) -> Optional[str]:
    heading = str(scene.get("heading") or "").strip()
    if not heading:
        return None
    # Strip INT./EXT. prefix for clean cinema lower-third card
    clean = re.sub(r"^(?:INT\.|EXT\.|INT/EXT\.|I/E\.)\s*", "", heading, flags=re.IGNORECASE).strip()
    day = scene.get("story_day")
    if prev_scene is None:
        return clean[:64]
    if day != prev_scene.get("story_day") or scene.get("chapter_id") != prev_scene.get("chapter_id"):
        prefix = f"DAY {day} — " if isinstance(day, int) and day > 1 and day != prev_scene.get("story_day") else ""
        return f"{prefix}{clean}"[:64]
    return None


def import_fs_handoff_project(
    payload: Dict[str, Any],
    project_dir: Path,
    *,
    require_ready: bool = True,
    flow_native_all: bool = True,
    extra_world_rules: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Import a verified `fs_handoff/1` payload into a FilmStudio project directory."""
    errs = verify_handoff_contract(payload, require_ready=require_ready)
    if errs:
        raise ValueError("Invalid fs_handoff/1 payload: " + "; ".join(errs))

    project_dir = Path(project_dir)
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "assets" / "anchors").mkdir(parents=True, exist_ok=True)

    pkg_dir = payload.get("packaging_directives") or {}
    world_rules: Dict[str, Any] = {
        "camera_stabilize_v1": True,
        "cinematic_camera_v2": True,
        "spatial_continuity_v1": True,
        "cinema_staging_v2": False,
        "sequence_continuity_v1": False,
        "scene_boundary_v1": True,
        "live_action_grammar_v1": True,
        "editorial_continuity_v5": True,
        "jl_speech_v1": True,
        "flow_native_all_v1": bool(flow_native_all),
        "flow_duration_plan_v1": True,
        "blocking_v1": True,
        "scene_axis_v1": True,
        "pair_side_v1": True,
        "causal_state_v1": True,
        "prop_holder_v1": True,
        "character_state_v1": True,
        "foley_on_action_v1": True,
        "blank_sign_v1": True,
        "insert_still_v1": True,
        "gap_g3_v1": True,
        "sdh_v1": True,
        "name_tag_text_only_v1": True,
        "dialogue_speech_only_v1": True,
        "quoted_speech_dialogue_v1": True,
        "still_continuity_v1": True,
        "still_continuity_advisory_v1": True,
        "coverage_variety_v1": True,
        "scene_grade_v1": True,
        "speed_t_v1": True,
        "assemble_fast_v1": True,
        "assemble_prewarm_v1": True,
        "assemble_nvenc_v1": True,
        "asr_currency_norm_v1": True,
        "srt_include_narration": bool(pkg_dir.get("include_narration_in_srt", True)),
    }
    if extra_world_rules:
        world_rules.update(extra_world_rules)
    if world_rules.get("cinema_staging_v2") is True:
        if not (extra_world_rules and "addressee_v1" in extra_world_rules):
            world_rules["addressee_v1"] = True
        if not (extra_world_rules and "readable_insert_v1" in extra_world_rules):
            world_rules["readable_insert_v1"] = True
        if not (extra_world_rules and "sequence_continuity_v1" in extra_world_rules):
            world_rules["sequence_continuity_v1"] = True
    if flow_native_all is False:
        world_rules["flow_native_all_v1"] = False
    native_vo_on = bool(world_rules.get("flow_native_all_v1"))

    characters: List[Dict[str, Any]] = []
    for c_idx, c in enumerate(payload.get("cast") or []):
        cid = str(c["id"])
        role_parts = [str(c.get("role_archetype") or "").strip(), str(c.get("profession") or "").strip()]
        role_str = " — ".join(p for p in role_parts if p) or "Cast"
        characters.append(
            {
                "id": cid,
                "name": str(c["name"]),
                "aliases": list(c.get("aliases") or []),
                "age": c.get("age"),
                "gender": c.get("gender"),
                "role": role_str,
                "look_verbatim": str(c["look_verbatim"]),
                "wardrobe_by_chapter": dict(c.get("wardrobe_by_chapter") or {}),
                "voice_profile": c.get("voice_profile"),
                "traits": list(c.get("traits") or []),
                "reaction_rules": list(c.get("reaction_rules") or []),
                "axis_gaze": str(c.get("axis_gaze") or ("looking screen-right" if c_idx % 2 == 0 else "looking screen-left")),
                "anchor_image": f"{cid}.png",
            }
        )

    loc_env_by_id: Dict[str, str] = {}
    scenes_by_id_pre = {str(sc["scene_id"]): sc for sc in (payload.get("scenes") or []) if sc.get("scene_id")}
    for sc in payload.get("scenes") or []:
        s_lid = str(sc.get("location_id") or "").strip()
        ie_raw = str(sc.get("int_ext") or sc.get("heading") or "").strip().upper()
        if s_lid and s_lid not in loc_env_by_id:
            if ie_raw.startswith("INT"):
                loc_env_by_id[s_lid] = "interior"
            elif ie_raw.startswith("EXT"):
                loc_env_by_id[s_lid] = "exterior"
    for b_pre in payload.get("beats") or []:
        b_lid = str(b_pre.get("location_id") or "").strip()
        sc_pre = scenes_by_id_pre.get(str(b_pre.get("scene_id") or ""), {})
        ie_raw = str(sc_pre.get("int_ext") or sc_pre.get("heading") or "").strip().upper()
        if b_lid and b_lid not in loc_env_by_id:
            if ie_raw.startswith("INT"):
                loc_env_by_id[b_lid] = "interior"
            elif ie_raw.startswith("EXT"):
                loc_env_by_id[b_lid] = "exterior"

    from muse_studio.core import production_design as _pd_loc_san

    locations: List[Dict[str, Any]] = []
    for loc in payload.get("locations") or []:
        lid = str(loc["id"])
        raw_look = str(loc.get("look_verbatim") or loc.get("description") or lid)
        loc_rec: Dict[str, Any] = {
            "id": lid,
            "name": str(loc["name"]),
            "look_verbatim": _pd_loc_san.sanitize_fixture_affordances(raw_look),
            "ambient_sound": str(loc.get("ambient_sound") or "quiet interior room tone"),
            "lighting_mood": str(loc.get("lighting_mood") or "cinematic_natural"),
            "anchor_image": f"{lid}.png",
        }
        env_t = str(loc.get("environment_type") or loc_env_by_id.get(lid) or "").strip()
        if env_t:
            loc_rec["environment_type"] = env_t
        if loc.get("set_facts"):
            loc_rec["set_facts"] = [_pd_loc_san.sanitize_fixture_affordances(str(f)) for f in loc["set_facts"]]
        locations.append(loc_rec)

    props_ledger: List[Dict[str, Any]] = []
    for p in payload.get("props") or []:
        pid = str(p["id"])
        props_ledger.append(
            {
                "id": pid,
                "name": str(p["name"]),
                "kind": str(p.get("kind") or "object"),
                "description": str(p.get("look") or p["name"]),
                "look_verbatim": str(p.get("look") or p["name"]),
                "initial_state": str(p.get("initial_state") or ""),
                "keywords": list(p.get("keywords") or []),
                "must_show": bool(p.get("must_show", False)),
                "locations": list(p.get("locations") or []),
                "state_tracking": dict(p.get("state_by_beat") or {}),
                "holder_tracking": dict(p.get("holder_by_beat") or {}),
            }
        )

    story_bible: Dict[str, Any] = {
        "story_id": payload["story_id"],
        "channel_id": payload["channel_id"],
        "rev_no": payload["rev_no"],
        "film_title": payload["title"],
        "audio_mode": payload["fs_audio_mode"],
        "cs_audio_mode": payload["cs_audio_mode"],
        "locale_context": payload.get("locale_context") or {},
        "treatment": payload.get("treatment") or {},
        "world_rules": world_rules,
        "characters": characters,
        "locations": locations,
        "props_ledger": props_ledger,
        "story_calendar": payload.get("story_calendar") or [],
        "scene_weather": payload.get("scene_weather") or {},
        "knowledge_facts": payload.get("knowledge_facts") or [],
        "motifs": payload.get("motifs") or [],
        "must_show_evidence": payload.get("must_show_evidence") or [],
        "scene_drama": {
            str(sc["scene_id"]): {
                k: sc[k]
                for k in ("objective", "obstacle", "turn", "value_shift", "perceptible_action", "audience_before", "audience_after")
                if sc.get(k) is not None
            }
            for sc in (payload.get("scenes") or [])
            if isinstance(sc, dict) and sc.get("scene_id")
            and any(sc.get(k) is not None for k in ("objective", "obstacle", "turn", "value_shift", "perceptible_action", "audience_before", "audience_after"))
        },
    }

    utts_by_id = {str(u["utt_id"]): u for u in (payload.get("utterances") or [])}
    scenes_by_id = {str(sc["scene_id"]): sc for sc in (payload.get("scenes") or [])}
    scene_order = [str(sc["scene_id"]) for sc in (payload.get("scenes") or [])]
    prev_scene_map: Dict[str, Optional[Dict[str, Any]]] = {}
    for idx_sc, sc_id in enumerate(scene_order):
        prev_scene_map[sc_id] = scenes_by_id[scene_order[idx_sc - 1]] if idx_sc > 0 else None

    # Maintain consistent 180-degree screen-side axis per scene for cast blocking & name-tag placement
    scene_axis: Dict[str, Dict[str, str]] = {}
    raw_beats = payload.get("beats") or []
    fs_beats: List[Dict[str, Any]] = []
    narration_items: List[Dict[str, Any]] = []
    last_explicit_tod = "DAY"

    for idx_b, b in enumerate(raw_beats):
        bid = str(b["beat_id"])
        sc_id = str(b["scene_id"])
        sc_obj = scenes_by_id.get(sc_id, {})
        next_b = raw_beats[idx_b + 1] if idx_b + 1 < len(raw_beats) else None
        is_first_in_scene = idx_b == 0 or str(raw_beats[idx_b - 1]["scene_id"]) != sc_id
        is_last_in_scene = next_b is None or str(next_b["scene_id"]) != sc_id

        b_utts = [utts_by_id[uid] for uid in (b.get("utterance_ids") or []) if uid in utts_by_id]
        native_dlg = [u for u in b_utts if u.get("track_owner") == "video_native" and u.get("role") == "dialogue"]
        tts_utts = [
            u for u in b_utts
            if u.get("track_owner") == "voice_studio_tts"
            or (u not in native_dlg and (str(u.get("speaker_id") or "") == "NARRATOR" or u.get("role") == "narration"))
        ]

        dlg_text = " ".join(str(u["text"]).strip() for u in native_dlg if str(u["text"]).strip())
        vo_text = " ".join(str(u["text"]).strip() for u in tts_utts if str(u["text"]).strip())
        vo_utt_ids = [str(u["utt_id"]) for u in tts_utts]

        offscreen_narrator = False
        if vo_text and not dlg_text:
            if native_vo_on:
                audio_mode = "NATIVE_OFFSCREEN_VO"
                offscreen_narrator = True
                beat_dialogue = vo_text
                beat_speaker_id: Optional[str] = "NARRATOR"
                beat_speaker = "OFFSCREEN_NARRATOR"
            else:
                audio_mode = "HYBRID_VO"
                beat_dialogue = ""
                beat_speaker_id = None
                beat_speaker = ""
            utt_src = tts_utts
        elif dlg_text:
            audio_mode = "NATIVE_DIALOGUE"
            beat_dialogue = dlg_text
            beat_speaker_id = b.get("speaker_id")
            beat_speaker = str(b.get("speaker_name") or "")
            utt_src = native_dlg
        else:
            audio_mode = "SILENT_ACTION"
            beat_dialogue = ""
            beat_speaker_id = None
            beat_speaker = ""
            utt_src = []

        # Assign consistent left/right marks per scene so 180-degree axis and text-only name tags stay locked
        axis = scene_axis.setdefault(sc_id, {})
        cast_id_set = {str(c["id"]) for c in characters}
        present = [str(cid) for cid in (b.get("characters_present") or [])]
        if beat_speaker_id and beat_speaker_id in cast_id_set and beat_speaker_id not in present:
            present.insert(0, str(beat_speaker_id))
        act_raw_check = str(b.get("action_summary") or "")
        for c_entry in characters:
            cid_chk = str(c_entry["id"])
            if cid_chk in present:
                continue
            first_nm = str(c_entry.get("name") or "").split()[0].strip()
            if len(first_nm) >= 3 and re.search(rf"\b{re.escape(first_nm)}\b", act_raw_check):
                present.append(cid_chk)
        char_axis_by_id = {str(c["id"]): str(c.get("axis_gaze") or "").lower() for c in characters}
        for cid in present:
            if cid not in axis:
                g_pref = char_axis_by_id.get(cid, "")
                pref_s = "left" if "screen-right" in g_pref else ("right" if "screen-left" in g_pref else "")
                used_s = list(axis.values())
                if pref_s and (not used_s or pref_s not in used_s or len(used_s) >= 2):
                    axis[cid] = pref_s
                elif "left" not in used_s:
                    axis[cid] = "left"
                elif "right" not in used_s:
                    axis[cid] = "right"
                else:
                    axis[cid] = "left" if (used_s.count("left") <= used_s.count("right")) else "right"
        marks = {cid: {"side": axis[cid], "depth": "mid"} for cid in present}

        # Crisp 2-3 frame Dip-to-Black on major chapter/day leaps; cross-dissolve only on VO bridges
        transition_out = "cut"
        if is_last_in_scene and next_b is not None:
            if audio_mode in ("HYBRID_VO", "NATIVE_OFFSCREEN_VO"):
                transition_out = "dissolve"
            elif (
                str(next_b.get("chapter_id")) != str(b.get("chapter_id"))
                or next_b.get("story_day") != b.get("story_day")
            ):
                transition_out = "dip_black_fast"

        act_text = _pd_loc_san.sanitize_fixture_affordances(
            _restage_figurative_red_action(str(b.get("action_summary") or "").strip()),
            allow_portal_door=bool(re.search(r"\b(?:enters?|steps?\s+in|walks?\s+out|exits?|leaves?)\b", str(b.get("action_summary") or ""), re.I)),
        )
        pre_act_text = _pd_loc_san.sanitize_fixture_affordances(
            _restage_figurative_red_action(str(b.get("pre_action") or "").strip())
        )
        raw_b_tod = str(b.get("time_of_day") or sc_obj.get("time_of_day") or "DAY").strip().upper()
        if raw_b_tod and raw_b_tod not in ("CONTINUOUS", "SAME", "LATER"):
            last_explicit_tod = raw_b_tod
        resolved_b_tod = last_explicit_tod if raw_b_tod in ("CONTINUOUS", "SAME", "LATER", "") else raw_b_tod
        speed_factor: Optional[float] = None
        if audio_mode in ("SILENT_ACTION", "HYBRID_VO") and _PROCESS_KEYWORDS_RE.search(act_text):
            speed_factor = 1.35

        # Keep Scene 0 Hook (0:00) clean in-media-res on pure native_drama; emit card on VO/docu openers & later jumps
        is_vo_opener = audio_mode in ("HYBRID_VO", "NATIVE_OFFSCREEN_VO") or str(payload.get("fs_audio_mode") or "").lower() != "native_drama"
        scene_card = (
            _format_scene_card(sc_obj, prev_scene_map.get(sc_id))
            if (is_first_in_scene and (prev_scene_map.get(sc_id) is not None or is_vo_opener))
            else None
        )

        beat_entry: Dict[str, Any] = {
            "beat_id": bid,
            "scene_id": sc_id,
            "chapter_id": str(b["chapter_id"]),
            "story_day": b.get("story_day", 1),
            "time_of_day": resolved_b_tod,
            "location": str(b["location_id"]),
            "characters_present": present,
            "speaker_id": beat_speaker_id,
            "speaker": beat_speaker,
            "addressee": b.get("addressee") if dlg_text else None,
            "listener_anchor": str(b.get("listener_anchor") or ""),
            "dialogue": beat_dialogue,
            "dialogue_utterances": [
                {
                    "utt_id": u["utt_id"],
                    "speaker_id": u.get("speaker_id"),
                    "speaker_name": u.get("speaker_name"),
                    "text": u["text"],
                    "emotion": u.get("emotion", "neutral"),
                    "pause_after_ms": u.get("pause_after_ms", 0),
                }
                for u in utt_src
            ],
            "voiceover_text": vo_text,
            "voiceover_utt_ids": vo_utt_ids,
            "offscreen_narrator": offscreen_narrator,
            "audio_mode": audio_mode,
            "action_summary": act_text,
            "pre_action": pre_act_text,
            "pre_action_s": (
                float(b["pre_action_s"])
                if b.get("pre_action_s")
                else (
                    round(min(0.85, max(0.55, 0.45 + 0.05 * len(pre_act_text.split()))), 2)
                    if (pre_act_text and audio_mode == "NATIVE_DIALOGUE" and world_rules.get("cinema_staging_v2") is True)
                    else 0.0
                )
            ),
            "duration_s": int(b.get("duration_s") or 10),
            "target_trim_duration_s": float(b["target_trim_duration_s"])
            if b.get("target_trim_duration_s") is not None
            else float(b.get("estimated_screen_s") or 8.0),
            "framing": str(b.get("framing_hint") or "Medium Shot"),
            "prop_states": dict(b.get("prop_states") or {}),
            "prop_holders": dict(b.get("prop_holders") or {}),
            "fs_holder_tracking": dict(b.get("fs_holder_tracking") or {}),
            "prop_placements": dict(b.get("prop_placements") or {}),
            "is_scene_turn": bool(b.get("is_scene_turn", False)),
            "blocking": {"marks": marks},
            "transition_out": transition_out,
        }
        if b.get("opening_state"):
            beat_entry["opening_state"] = _restage_figurative_red_action(str(b["opening_state"]).strip())
        for _k_p1 in ("requires_beat_id", "requires_shot_id", "causal_precondition_shot_id", "causal_precondition_beat_id", "transition_bridge_for", "transition_motivation", "scene_transition"):
            if _k_p1 in b and b.get(_k_p1) is not None:
                beat_entry[_k_p1] = b[_k_p1]
        if b.get("scene_turn") is True or b.get("is_scene_turn") is True:
            beat_entry["scene_turn"] = True
        if b.get("scene_cast") is not None:
            beat_entry["scene_cast"] = list(b.get("scene_cast") or [])
        if b.get("scene_events") is not None:
            beat_entry["scene_events"] = list(b.get("scene_events") or [])
        if b.get("dramatic_intensity") is not None:
            beat_entry["dramatic_intensity"] = b.get("dramatic_intensity")
        if b.get("estimated_screen_s") is not None:
            beat_entry["estimated_screen_s"] = float(b["estimated_screen_s"])
        if scene_card:
            beat_entry["scene_card_overlay"] = scene_card
        if speed_factor is not None:
            beat_entry["speed_factor"] = speed_factor
        if isinstance(b.get("camera_craft"), dict):
            beat_entry["camera_craft"] = dict(b["camera_craft"])
            if world_rules.get("cinema_camera_craft_v3") is True:
                from muse_studio.core import cinema_grammar_v3 as _cg3_imp

                _prof_imp = _cg3_imp.CRAFT_PROFILES_V3.get(str(b["camera_craft"].get("technique") or "").strip())
                if _prof_imp is not None:
                    _has_spk_imp = bool(dlg_text) and not offscreen_narrator
                    _cap_imp = _prof_imp.max_dialogue_keep_s if _has_spk_imp else _prof_imp.max_keep_s
                    beat_entry["target_trim_duration_s"] = round(min(float(beat_entry["target_trim_duration_s"]), _cap_imp), 3)
                    if _prof_imp.technique == "environment_static":
                        beat_entry["characters_present"] = []
                        beat_entry["empty_scene"] = True

        fs_beats.append(beat_entry)
        if vo_text:
            narration_items.append(
                {
                    "beat_id": bid,
                    "scene_id": sc_id,
                    "chapter_id": str(b["chapter_id"]),
                    "utt_ids": vo_utt_ids,
                    "text": vo_text,
                    "emotion": tts_utts[0].get("emotion", "reflective") if tts_utts else "reflective",
                }
            )

    def _short_char_label(c_obj: Dict[str, Any]) -> str:
        raw_nm = str(c_obj.get("name") or c_obj["id"]).strip()
        toks = raw_nm.split()
        if not toks:
            return str(c_obj["id"])
        if len(toks) >= 2 and toks[0].lower().rstrip(".") in {
            "dr", "mr", "mrs", "ms", "prof", "capt", "sgt", "lt", "det", "rev", "fr", "chief", "officer", "coach",
        }:
            return f"{toks[0]} {toks[-1]}"
        return toks[0]

    char_first_by_id = {
        str(c["id"]): _short_char_label(c)
        for c in characters
        if isinstance(c, dict) and c.get("id")
    }
    use_flow_dur = bool(world_rules.get("flow_duration_plan_v1"))
    if world_rules.get("cinematic_camera_v2") is True:
        _cam_v2.plan_cinematic_coverage(
            fs_beats,
            apply_duration_plan=use_flow_dur,
            char_names=char_first_by_id,
            bible=story_bible,
        )
    elif use_flow_dur:
        _cam_v2.assign_flow_duration_and_model(fs_beats)

    # Humanize any internal CHAR_XXX IDs placed into camera_angle / foreground_element / spatial_anchor by camera_v2
    if char_first_by_id:
        cid_pat = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(char_first_by_id, key=len, reverse=True)) + r")\b")
        for be_h in fs_beats:
            for fld_h in ("camera_angle", "foreground_element", "opening_state", "pre_action"):
                val_h = be_h.get(fld_h)
                if isinstance(val_h, str) and "CHAR_" in val_h:
                    be_h[fld_h] = cid_pat.sub(lambda m: char_first_by_id.get(m.group(1), m.group(1)), val_h)
            blk_h = be_h.get("blocking")
            if isinstance(blk_h, dict) and isinstance(blk_h.get("spatial_anchor"), str) and "CHAR_" in blk_h["spatial_anchor"]:
                blk_h["spatial_anchor"] = cid_pat.sub(
                    lambda m: char_first_by_id.get(m.group(1), m.group(1)), blk_h["spatial_anchor"]
                )

    for be in fs_beats:
        dur_f = float(be.get("duration_s") or 10.0)
        trim_f = float(be.get("target_trim_duration_s") or dur_f)
        max_trim_allowed = dur_f - 0.5 if dur_f <= 10.0 else dur_f
        if trim_f > max_trim_allowed or use_flow_dur:
            mode_be = str(be.get("audio_mode") or "").upper()
            icm_be = be.get("intentional_camera_motion")
            is_native_reveal = (
                (isinstance(icm_be, dict) and icm_be.get("native_3d") is True)
                or str(be.get("continuity_role") or "") in ("arrival_bridge", "scene_establish", "scene_exit_beat", "reveal_action")
                or str(be.get("shot_craft") or "") in (
                    "architectural_establishing",
                    "establishing_wide_master",
                    "env_pan_to_subject_reveal",
                    "arrival_eyeline_bridge",
                    "pull_back_isolation_wide",
                    "departure_hold_lingering",
                    "prop_tilt_up_to_face_reveal",
                )
            )
            if str(be.get("continuity_role") or "") == "reverse_reaction_cut":
                cand_trim = float(be.get("target_trim_duration_s") or 1.8)
            elif str(be.get("continuity_role") or "") in ("character_entrance", "character_cross", "character_exit"):
                cand_trim = float(be.get("target_trim_duration_s") or 2.5)
            elif mode_be == "SILENT_ACTION" or (
                is_native_reveal and mode_be not in ("NATIVE_DIALOGUE", "NATIVE_OFFSCREEN_VO", "HYBRID_VO")
            ):
                est_s = float(be.get("estimated_screen_s") or (dur_f - 0.5))
                cand_trim = min(dur_f - 0.5, max(est_s, dur_f - 1.0))
            else:
                cand_trim = float(be.get("needed_duration_s") or trim_f)
            min_trim = (
                1.6
                if str(be.get("continuity_role") or "") in ("reverse_reaction_cut", "character_entrance", "character_cross", "character_exit")
                else 2.5
            )
            if world_rules.get("cinema_camera_craft_v3") is True and isinstance(be.get("camera_craft"), dict):
                from muse_studio.core import cinema_grammar_v3 as _cg3_imp2

                _prof2 = _cg3_imp2.CRAFT_PROFILES_V3.get(str(be["camera_craft"].get("technique") or "").strip())
                if _prof2 is not None:
                    _has_spk2 = bool(str(be.get("dialogue") or "").strip()) and not bool(be.get("offscreen_narrator"))
                    _cap2 = _prof2.max_dialogue_keep_s if _has_spk2 else _prof2.max_keep_s
                    max_trim_allowed = min(max_trim_allowed, _cap2)
                    min_trim = min(min_trim, _cap2)
                    cand_trim = min(float(be.get("target_trim_duration_s") or _cap2), _cap2)
            be["target_trim_duration_s"] = round(min(max_trim_allowed, max(min_trim, cand_trim)), 2)

    compiled = ScreenplayCompiler.compile_shots(story_bible, fs_beats, strict_bible=False)
    beat_by_id = {b["beat_id"]: b for b in fs_beats}
    for shot in compiled.get("shots") or []:
        src_b = beat_by_id.get(str(shot.get("beat_id") or ""))
        if not src_b:
            continue
        if isinstance(shot.get("blocking"), dict) and isinstance(src_b.get("blocking"), dict):
            merged_blk = dict(src_b["blocking"])
            src_tier = merged_blk.get("tier")
            src_plate = merged_blk.get("plate")
            merged_blk.update(shot["blocking"])
            if (
                story_bible.get("world_rules", {}).get("cinema_staging_v2") is True
                or story_bible.get("world_rules", {}).get("sequence_continuity_v1") is True
            ):
                if src_tier == "wide" and len(src_b["blocking"].get("in_frame") or []) >= 3:
                    merged_blk["tier"] = "wide"
                    merged_blk["in_frame"] = list(src_b["blocking"]["in_frame"])
                if src_plate in ("master", "detail", "reverse", "side_left", "side_right"):
                    merged_blk["plate"] = src_plate
            shot["blocking"] = merged_blk
        elif src_b.get("blocking") is not None:
            shot["blocking"] = src_b["blocking"]
        shot["transition_out"] = src_b["transition_out"]
        for k_copy in (
            "scene_id",
            "canonical_setup_slot",
            "canonical_kf_override",
            "camera_angle",
            "post_camera_motion",
            "foreground_element",
            "scene_card_overlay",
            "shot_craft",
            "camera_craft_v4",
            "continuity_role",
            "camera_setup_cache_key",
            "camera_angle_provenance",
            "intentional_camera_motion",
            "flow_model_hint",
            "lens_mm",
            "scene_cast",
            "lip_visibility",
            "on_camera_listener",
            "ots_shoulder_cid",
            "speaker_id",
            "opening_state",
            "pre_action",
            "lighting_directive",
            "live_archetype",
            "look_room_grammar",
            "subpixel_move",
            "kuleshov_role",
            "continuity_link_in",
            "continuity_link_out",
            "anchored_prop_context",
            "readable_insert",
            "addressee",
            "requires_beat_id",
            "requires_shot_id",
            "causal_precondition_shot_id",
            "causal_precondition_beat_id",
            "transition_bridge_for",
            "transition_motivation",
            "scene_transition",
        ):
            if src_b.get(k_copy) is not None and not shot.get(k_copy):
                shot[k_copy] = src_b[k_copy]
        if (
            not shot.get("is_flashback")
            and src_b.get("color_mood")
            and str(shot.get("color_mood") or "").strip().lower() in ("", "cinematic_neutral")
        ):
            shot["color_mood"] = src_b["color_mood"]
        if src_b.get("lock_static_camera") is True:
            shot["lock_static_camera"] = True
        if "speaker_in_frame" in src_b and "speaker_in_frame" not in shot:
            shot["speaker_in_frame"] = bool(src_b["speaker_in_frame"])
        if src_b.get("pre_action_s") and not shot.get("pre_action_s"):
            shot["pre_action_s"] = float(src_b["pre_action_s"])
        if src_b.get("allow_post_zoom") is True:
            shot["allow_post_zoom"] = True
        if "director_angle_locked" in src_b and "director_angle_locked" not in shot:
            shot["director_angle_locked"] = bool(src_b["director_angle_locked"])
        if "lead_face_required" in src_b and "lead_face_required" not in shot:
            shot["lead_face_required"] = src_b["lead_face_required"]
        if src_b.get("speed_factor") is not None and "speed_factor" not in shot:
            shot["speed_factor"] = src_b["speed_factor"]
        if src_b.get("voiceover_text"):
            shot["audio_mode"] = src_b.get("audio_mode") or "HYBRID_VO"
            shot["voiceover_text"] = src_b["voiceover_text"]
            shot["voiceover_utt_ids"] = src_b["voiceover_utt_ids"]
            shot["offscreen_narrator"] = bool(src_b.get("offscreen_narrator", False))
        if src_b.get("dialogue_utterances") and not shot.get("dialogue_utterances"):
            shot["dialogue_utterances"] = src_b["dialogue_utterances"]

    if world_rules.get("cinema_staging_v2") is True and world_rules.get("readable_insert_v1") is True:
        from muse_studio.core import production_design as _pd_imp

        _pd_imp.render_verified_readable_inserts(project_dir, story_bible, compiled)

    ratings = _preprod.rate_manifest(compiled, story_bible)
    for shot in compiled.get("shots") or []:
        sid = str(shot.get("shot_id") or "")
        if sid in ratings:
            shot["generability"] = ratings[sid]
            src_b = beat_by_id.get(str(shot.get("beat_id") or ""))
            if src_b is not None:
                src_b["generability"] = ratings[sid]
    compiled["generability_summary"] = _preprod._count_levels(ratings)

    bible_path = project_dir / "story_bible.json"
    beats_path = project_dir / "beats.json"
    segments_path = project_dir / "segments.json"
    manifest_path = project_dir / "shots_manifest.json"
    narration_path = project_dir / "narration_plan.json"
    lock_path = project_dir / "handoff_lock.json"

    bible_path.write_text(json.dumps(story_bible, indent=2, ensure_ascii=False), encoding="utf-8")
    beats_path.write_text(json.dumps(fs_beats, indent=2, ensure_ascii=False), encoding="utf-8")
    segments_path.write_text(
        json.dumps({"utterances": payload.get("utterances") or []}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    manifest_path.write_text(json.dumps(compiled, indent=2, ensure_ascii=False), encoding="utf-8")
    narration_path.write_text(json.dumps({"items": narration_items}, indent=2, ensure_ascii=False), encoding="utf-8")

    handoff_lock = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": payload["story_id"],
        "channel_id": payload["channel_id"],
        "rev_no": payload["rev_no"],
        "title": payload["title"],
        "cs_audio_mode": payload["cs_audio_mode"],
        "fs_audio_mode": payload["fs_audio_mode"],
        "story_truth_sha256": payload["story_truth_sha256"],
        "dialogue_lock_sha256": payload["dialogue_lock_sha256"],
        "ownership_policy": payload["ownership_policy"],
        "shot_count": len(compiled.get("shots") or []),
        "narration_count": len(narration_items),
        "imported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    lock_path.write_text(json.dumps(handoff_lock, indent=2, ensure_ascii=False), encoding="utf-8")
    return {
        "project_dir": str(project_dir),
        "story_bible": str(bible_path),
        "beats": str(beats_path),
        "segments": str(segments_path),
        "shots_manifest": str(manifest_path),
        "narration_plan": str(narration_path),
        "handoff_lock": str(lock_path),
        "shot_count": len(compiled.get("shots") or []),
        "narration_count": len(narration_items),
    }


import_cs_handoff = import_fs_handoff_project
