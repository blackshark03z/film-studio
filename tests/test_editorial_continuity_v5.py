"""End-to-end verification suite for Editorial & Continuity Grammar v5 (Shared + Muse + Flow + QC)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import cv2
import numpy as np

from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import flow_film_bridge as ffb
from muse_studio.core import kf_staging
from muse_studio.core import preprod
from muse_studio.core import preprod_review
from muse_studio.core import sdh_subtitles
from muse_studio.core.cs_handoff_importer import (
    HANDOFF_SCHEMA_ID,
    compute_dialogue_lock_sha256,
    compute_story_truth_sha256,
    import_fs_handoff_project,
)
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from studio_face import design_exempt, face_identity, speaker_lip


def _write_png(path: Path, color: tuple[int, int, int] = (90, 110, 130)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.full((180, 320, 3), color, dtype=np.uint8)
    cv2.rectangle(img, (90, 30), (230, 150), (195, 180, 165), -1)
    assert cv2.imwrite(str(path), img)
    return path


def _make_clip(path: Path, *, dur_s: float = 3.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=24:d={dur_s:.2f}",
        "-f", "lavfi", "-i", f"sine=frequency=240:sample_rate=48000:duration={dur_s:.2f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return path


def _sample_bible() -> Dict[str, Any]:
    return {
        "film_title": "Editorial Continuity v5 Test",
        "lead": "CHAR_MARCUS",
        "world_rules": {
            "cinematic_camera_v2": True,
            "editorial_continuity_v5": True,
            "flow_duration_plan_v1": True,
            "blocking_v1": True,
            "jl_speech_v1": True,
        },
        "characters": [
            {
                "id": "CHAR_MARCUS",
                "name": "Marcus Holt",
                "age": 48,
                "gender": "male",
                "role": "Lead",
                "is_lead": True,
                "axis_gaze": "looking screen-right",
                "anchor_image": "CHAR_MARCUS.png",
                "voice_profile": "low weathered baritone American male voice",
                "look_verbatim": "A 48-year-old man with short silver-gray hair wearing a dark navy wool work coat.",
            },
            {
                "id": "CHAR_ELENA",
                "name": "Elena Vance",
                "age": 39,
                "gender": "female",
                "role": "Lead",
                "axis_gaze": "looking screen-left",
                "anchor_image": "CHAR_ELENA.png",
                "voice_profile": "clear steady contralto American female voice",
                "look_verbatim": "A 39-year-old woman with dark brown hair wearing a slate-gray trench coat.",
            },
            {
                "id": "CHAR_DISPATCH",
                "name": "Dispatch Caller",
                "age": 52,
                "gender": "male",
                "role": "Supporting",
                "axis_gaze": "looking screen-left",
                "anchor_image": "CHAR_DISPATCH.png",
                "voice_profile": "crisp dispatch radio male voice",
                "look_verbatim": "A 52-year-old man with black hair wearing a utility vest.",
            },
        ],
        "locations": [
            {
                "id": "LOC_SHOP",
                "name": "Shipyard Weld Bay",
                "look_verbatim": " cavernous timber-and-steel shipyard bay with heavy oak workbenches and cold dawn light.",
                "ambient_sound": "low coastal wind against steel siding",
                "lighting_mood": "cold steel-blue dawn key light",
            }
        ],
        "props_ledger": [],
    }


def test_two_pass_roster_beat1_arrival_remote_voice_and_departure() -> None:
    beats: List[Dict[str, Any]] = [
        # loc_i == 0: ONLY Marcus in the weld bay -> scene head business, NOT Elena pre-posed!
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Still twenty below along the keel blocks.",
            "action_summary": "Marcus stands beside the main weld bench checking the cold bay.",
        },
        # loc_i == 1: Elena first appears in characters_present WITHOUT explicit scene_events -> MUST trigger arrival_eyeline_bridge!
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "scene_cast": ["CHAR_MARCUS", "CHAR_ELENA"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Elena steps inside from the frosty yard toward the bench.",
        },
        # Remote radio/phone voice must NOT add CHAR_DISPATCH to physical scene_cast or trigger arrival!
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_DISPATCH",
            "speaker": "Dispatch Caller",
            "addressee": "PHONE:CHAR_MARCUS",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Harbor gate closes at noon.",
            "action_summary": "The radio speaker crackles from the wall console.",
        },
        # Mid-scene evidenced departure of Elena -> departure_eyeline_bridge & removed from B05 scene_cast!
        {
            "beat_id": "B04",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Elena turns and walks out toward the dock office.",
        },
        {
            "beat_id": "B05",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Marcus watches the bay threshold in quiet resolve.",
        },
    ]
    names = {"CHAR_MARCUS": "Marcus Holt", "CHAR_ELENA": "Elena Vance", "CHAR_DISPATCH": "Dispatch Caller"}
    cam_v2.plan_cinematic_coverage(beats, char_names=names)

    b1, b2, b3, b4, b5 = beats
    # Beat 0 did NOT retroactively include Elena in scene_cast!
    assert b1["scene_cast"] == ["CHAR_MARCUS"]
    assert b1.get("opening_state") and "work bay" in b1["opening_state"].lower()

    # Beat 1 detected implicit arrival of Elena!
    assert b2["shot_craft"] == "arrival_eyeline_bridge"
    assert b2["continuity_role"] == "arrival_bridge"
    assert b2["blocking"].get("enters") == ["CHAR_ELENA"]
    assert "steps across the threshold" in b2["opening_state"].lower()

    # Remote caller was NOT added to physical scene_cast!
    assert "CHAR_DISPATCH" not in b3["scene_cast"]

    # Beat 4 detected named departure of Elena (not Marcus!) and Beat 5 dropped Elena from active scene_cast!
    assert b4["shot_craft"] == "departure_eyeline_bridge"
    assert b4["blocking"].get("exits") == ["CHAR_ELENA"]
    assert "CHAR_ELENA" not in b5["scene_cast"]


def test_dialogue_coverage_v5_cadence_same_side_axis_and_zero_hard_findings() -> None:
    bible = _sample_bible()
    lines = [
        ("CHAR_MARCUS", "CHAR_ELENA", "You walked past the drydock before sunrise.", "Marcus faces Elena beside the bay bench."),
        ("CHAR_ELENA", "CHAR_MARCUS", "I wanted to see the hull seam before the crew arrived.", "Elena answers steadily from across the aisle."),
        ("CHAR_MARCUS", "CHAR_ELENA", "Nobody signed off on grinding that weld.", "Marcus holds his ground beside the timber rig."),
        ("CHAR_ELENA", "CHAR_MARCUS", "Your foreman left the torch warm on the rack.", "Elena watches Marcus closely."),
        ("CHAR_MARCUS", "CHAR_ELENA", "He went home right after the evening bell.", "Marcus narrows his eyes slightly."),
        ("CHAR_ELENA", "CHAR_MARCUS", "Then somebody else used his key after midnight.", "Elena speaks quietly across the cold space."),
        ("CHAR_MARCUS", "CHAR_ELENA", "Only the yard owner carries the spare brass ring.", "Marcus steadies his posture."),
        ("CHAR_ELENA", "CHAR_MARCUS", "And his truck was parked by the slipway.", "Elena keeps her gaze fixed on Marcus."),
        ("CHAR_MARCUS", "CHAR_ELENA", "We bring this straight to the harbor board.", "Marcus nods once with quiet resolve."),
        ("CHAR_ELENA", "CHAR_MARCUS", "Before they haul the vessel out at tide.", "Elena agrees without looking away."),
    ]
    beats: List[Dict[str, Any]] = []
    for i, (spk, addr, dlg, act) in enumerate(lines, start=1):
        beats.append(
            {
                "beat_id": f"B{i:02d}",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
                "speaker_id": spk,
                "speaker": "Marcus Holt" if spk == "CHAR_MARCUS" else "Elena Vance",
                "addressee": addr,
                "audio_mode": "NATIVE_DIALOGUE",
                "dialogue": dlg,
                "action_summary": act,
                "framing": "Over-the-Shoulder" if i == 3 else "Medium Shot",
            }
        )

    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_MARCUS": "Marcus Holt", "CHAR_ELENA": "Elena Vance"})

    # 1) Voice/face anchoring: neither B01 (Marcus's first line) nor B02 (Elena's first line) can be off-lip!
    assert beats[0]["lip_visibility"] == "on_camera"
    assert beats[1]["lip_visibility"] == "on_camera"

    # 2) ~25%-35% non-lipsync dialogue coverage, NEVER two consecutive off-lip beats!
    off_lip_indices = [idx for idx, b in enumerate(beats) if b.get("lip_visibility") != "on_camera"]
    assert 2 <= len(off_lip_indices) <= 4, f"Expected 2..4 off-lip beats out of 10, got {off_lip_indices}"
    for a, b_next in zip(off_lip_indices, off_lip_indices[1:]):
        assert b_next - a >= 2, f"Adjacent off-lip dialogue beats at {a} and {b_next}!"

    off_crafts = {beats[idx]["shot_craft"] for idx in off_lip_indices}
    assert "ots_listener_reaction" in off_crafts
    assert ("offscreen_speaker_reaction" in off_crafts) or ("elevated_dialogue_geography" in off_crafts)

    # 3) Every beat has grounded anti-mannequin opening_state & zero RED / zero HARD staging or look findings!
    compiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    for b, sh in zip(beats, compiled["shots"]):
        assert str(b.get("opening_state") or "").strip(), f"Missing opening_state on {b['beat_id']}"
        for k_prop in ("lip_visibility", "on_camera_listener", "ots_shoulder_cid", "speaker_in_frame", "opening_state"):
            if k_prop in b and k_prop not in sh:
                sh[k_prop] = b[k_prop]

    ratings = preprod.rate_manifest(compiled, bible)
    for sh in compiled["shots"]:
        sh["generability"] = ratings[sh["shot_id"]]
        assert ratings[sh["shot_id"]]["level"] != "RED", f"RED shot {sh['shot_id']}: {ratings[sh['shot_id']]}"

    staging_findings = kf_staging.check(beats, bible)
    hard_staging = [f for f in staging_findings if f["severity"] == "HARD"]
    assert hard_staging == [], f"Unexpected HARD kf_staging findings: {hard_staging}"

    code_findings = preprod_review.code_checks(beats, bible, compiled)
    hard_code = [f for f in code_findings if f["severity"] == "HARD"]
    assert hard_code == [], f"Unexpected HARD preprod_review findings: {hard_code}"


def test_muse_flow_keyframe_face_lip_qc_and_sdh_contracts_v5(tmp_path: Path) -> None:
    bible = _sample_bible()
    proj = tmp_path / "v5_proj"
    anchors_dir = proj / "assets" / "anchors"
    setups_dir = proj / "assets" / "setups"
    _write_png(anchors_dir / "CHAR_MARCUS.png", (70, 90, 120))
    _write_png(anchors_dir / "CHAR_ELENA.png", (120, 95, 85))
    _write_png(setups_dir / "LOC_SHOP__master_plate.png", (55, 65, 75))

    beats: List[Dict[str, Any]] = [
        # B01: Speaker OTS (Marcus speaks on camera over Elena's shoulder)
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "addressee": "CHAR_ELENA",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Look at the weld coupon under the lamp.",
            "action_summary": "Marcus speaks firmly across the bench.",
            "shot_craft": "dirty_ots_axis_pair",
            "framing": "Over-the-Shoulder",
            "lens_mm": 50,
            "camera_angle": "180-degree axis dirty over-the-shoulder view past Elena's screen-right shoulder toward Marcus on screen-left",
            "lip_visibility": "on_camera",
            "ots_shoulder_cid": "CHAR_ELENA",
            "speaker_in_frame": True,
            "opening_state": "Elena is seen from behind in soft focus while Marcus faces forward mid-exchange, hands out of frame.",
            "pre_action": "shifts posture subtly forward before speaking",
            "pre_action_s": 0.5,
            "blocking": {
                "in_frame": ["CHAR_MARCUS", "CHAR_ELENA"],
                "screen_positions": {"CHAR_MARCUS": "screen-left", "CHAR_ELENA": "screen-right"},
            },
        },
        # B02: Listener OTS (Marcus speaks from foreground back-of-shoulder while camera focuses on Elena reacting silently!)
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "addressee": "CHAR_ELENA",
            "on_camera_listener": "CHAR_ELENA",
            "ots_shoulder_cid": "CHAR_MARCUS",
            "lip_visibility": "back_of_speaker",
            "speaker_in_frame": True,
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "You knew that seam failed acid etch.",
            "action_summary": "Elena absorbs the accusation in tense silence.",
            "shot_craft": "ots_listener_reaction",
            "framing": "Over-the-Shoulder",
            "lens_mm": 50,
            "camera_angle": "50mm over-the-shoulder reaction angle behind Marcus's screen-left shoulder onto Elena's silent reacting face on screen-right",
            "opening_state": "Marcus is seen from behind in soft focus while Elena faces forward listening intently with mouth closed, hands out of frame.",
            "blocking": {
                "in_frame": ["CHAR_ELENA", "CHAR_MARCUS"],
                "screen_positions": {"CHAR_MARCUS": "screen-left", "CHAR_ELENA": "screen-right"},
            },
        },
        # B03: Off-screen speaker reaction single (Marcus speaks O.S., only Elena in frame)
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "addressee": "CHAR_ELENA",
            "on_camera_listener": "CHAR_ELENA",
            "lip_visibility": "offscreen_speaker",
            "speaker_in_frame": False,
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Say it out loud for the record.",
            "action_summary": "Elena holds her breath without speaking.",
            "shot_craft": "offscreen_speaker_reaction",
            "framing": "Medium Shot",
            "lens_mm": 50,
            "camera_angle": "50mm reaction single framing Elena on screen-right looking toward off-screen Marcus on screen-left",
            "opening_state": "Elena holds steady eye contact listening intently with mouth closed, hands out of frame.",
            "blocking": {
                "in_frame": ["CHAR_ELENA"],
                "screen_positions": {"CHAR_MARCUS": "screen-left", "CHAR_ELENA": "screen-right"},
            },
        },
        # B04: Elevated dialogue geography (`distant_wide`)
        {
            "beat_id": "B04",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_ELENA",
            "speaker": "Elena Vance",
            "addressee": "CHAR_MARCUS",
            "lip_visibility": "distant_wide",
            "speaker_in_frame": True,
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Close the bay doors first.",
            "action_summary": "Both stand across the wide oak workbench.",
            "shot_craft": "elevated_dialogue_geography",
            "framing": "Medium Wide Two-Shot",
            "lens_mm": 28,
            "camera_angle": "30-degree elevated high-angle 28mm architectural two-shot looking down across Marcus and Elena",
            "opening_state": "Continuing the active exchange across the space, hands out of frame.",
            "blocking": {
                "in_frame": ["CHAR_MARCUS", "CHAR_ELENA"],
                "screen_positions": {"CHAR_MARCUS": "screen-left", "CHAR_ELENA": "screen-right"},
            },
        },
    ]

    compiled = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=anchors_dir, strict_bible=False)
    s1, s2, s3, s4 = compiled["shots"]

    # 1) Muse Compiler Contracts
    assert "[0-1s] Before the line, no words yet: shifts posture subtly forward before speaking" in s1["compiled_prompt"]
    assert s2["primary_character_id"] == "CHAR_ELENA"
    assert s2["voice_character_id"] == "CHAR_MARCUS"
    assert s2["lip_visibility"] == "back_of_speaker"
    assert s2["speaker_in_frame"] is True
    assert "never shown" not in s2["compiled_prompt"].lower()
    assert "clear view of lips" not in s2["compiled_prompt"].lower()
    assert "seen strictly from behind" in s2["compiled_prompt"].lower()
    assert bible["characters"][1]["look_verbatim"] in s2["compiled_prompt"]  # Elena's look in prompt -> 0 LOOK_TOKEN_DRIFT!

    assert s3["primary_character_id"] == "CHAR_ELENA"
    assert s3["voice_character_id"] == "CHAR_MARCUS"
    assert s3["lip_visibility"] == "offscreen_speaker"
    assert s3["speaker_in_frame"] is False
    assert "off screen, says verbatim" in s3["compiled_prompt"]

    assert s4["lip_visibility"] == "distant_wide"
    assert "clear view of lips" not in s4["compiled_prompt"].lower()

    # Distinct keyframe_key between Speaker-OTS (s1) and Listener-OTS (s2)!
    assert s1["keyframe_key"] != s2["keyframe_key"]

    # 2) KeyframeComposer OTS & Offscreen Ref Isolation
    kf_items = {it.kf_id: it for it in KeyframeComposer.plan_missing_scene_keyframes(bible, compiled, proj)}
    kf_s2 = kf_items[s2["keyframe_key"]]
    kf_s3 = kf_items[s3["keyframe_key"]]
    assert "over-the-shoulder cinema composition" in kf_s2.prompt.lower()
    assert any(Path(r).name == "CHAR_ELENA.png" for r in kf_s2.reference_images)
    assert not any(Path(r).name == "CHAR_MARCUS.png" for r in kf_s2.reference_images)  # Marcus's frontal face excluded!
    assert any(Path(r).name == "CHAR_ELENA.png" for r in kf_s3.reference_images)
    assert not any(Path(r).name == "CHAR_MARCUS.png" for r in kf_s3.reference_images)

    # 3) Face Identity Gate: Global film lead CHAR_MARCUS is back-to-camera in s2 -> UNVERIFIED_BY_DESIGN, lead switches to CHAR_ELENA!
    ex_s2 = design_exempt.unverified_by_design(s2, bible["characters"])
    assert "CHAR_MARCUS" in ex_s2
    ctx_s2 = face_identity.build_context(s2, bible["characters"], anchors_dir, lead="CHAR_MARCUS")
    assert ctx_s2["unverified_by_design"].get("CHAR_MARCUS")
    assert ctx_s2["lead"] == "CHAR_ELENA"

    # 4) SDH Subtitles: back-of-speaker OTS (s2, speaker_in_frame=True) is in-frame (""), whereas s3 (speaker_in_frame=False) tags [MARCUS HOLT]!
    cmap = {c["id"]: c for c in bible["characters"]}
    assert sdh_subtitles.resolve_speaker_label(s2, cmap) == ""
    assert sdh_subtitles.resolve_speaker_label(s3, cmap) == "[MARCUS HOLT]"

    # 5) Flow Bridge Prompts & Ref Selection
    flow_p2 = ffb.build_flow_cinema_prompt(s2, beat=beats[1], story_bible=bible, duration_s=8)
    flow_p3 = ffb.build_flow_cinema_prompt(s3, beat=beats[2], story_bible=bible, duration_s=8)
    flow_p4 = ffb.build_flow_cinema_prompt(s4, beat=beats[3], story_bible=bible, duration_s=8)
    assert "seen strictly from behind" in flow_p2.lower() and "48-year-old man" in flow_p2.lower()
    assert "off-screen voice of the 48-year-old man" in flow_p3.lower()
    assert "elevated wide architectural vantage" in flow_p4.lower()
    assert "marcus" not in flow_p2.lower() and "elena" not in flow_p2.lower()  # celebrity-filter safe!

    flow_refs_s2, _, flow_kept_s2 = ffb.resolve_keyframe_references(s2, bible, proj)
    assert flow_kept_s2 == ["CHAR_ELENA"]
    assert all("CHAR_MARCUS" not in p.name for p in flow_refs_s2)

    # 6) Speaker Lip / Listener Silence Pure Verdict & FilmQCEngine Routing
    quiet_res = speaker_lip.judge_listener_silence(
        {"CHAR_ELENA": {"activity": 0.55, "pairs": 8, "seen": 9, "samples": 10}}, "CHAR_ELENA"
    )
    assert quiet_res["status"] == "PASS"
    moving_res = speaker_lip.judge_listener_silence(
        {"CHAR_ELENA": {"activity": 1.45, "pairs": 8, "seen": 9, "samples": 10}}, "CHAR_ELENA"
    )
    assert moving_res["status"] == speaker_lip.LISTENER_MOVING
    assert "LISTENER_MOUTH_MOVING" in (speaker_lip.warning_message(moving_res) or "")

    clip = _make_clip(tmp_path / "dummy_dlg.mp4", dur_s=3.2)
    # Monkeypatch ASR to pass cleanly so we isolate Gate 5B/5D lip routing
    orig_asr = FilmQCEngine.verify_native_dialogue
    try:
        FilmQCEngine.verify_native_dialogue = classmethod(  # type: ignore[assignment]
            lambda cls, cp, txt, **kw: {
                "passed": True,
                "wer": 0.0,
                "transcript": txt,
                "speech_start_s": 0.5,
                "speech_end_s": 2.4,
                "words": [{"word": "test", "start": 0.5, "end": 2.4}],
            }
        )
        qc_ots_listener = FilmQCEngine.evaluate_generated_clip(
            clip,
            {**s2, "enforce_lipsync_qc": True},
            min_duration_s=2.0,
        )
        assert not any("LIPSYNC_FROZEN_MOUTH" in d for d in qc_ots_listener.get("defects", []))
        assert not any("VENTRILOQUIST_LIPSYNC" in w for w in qc_ots_listener.get("warnings", []))

        qc_distant = FilmQCEngine.evaluate_generated_clip(
            clip,
            {**s4, "enforce_lipsync_qc": True},
            min_duration_s=2.0,
        )
        assert qc_distant["metrics"]["speaker_lip"] == {"status": "SKIPPED_BY_DESIGN", "reason": "DISTANT_WIDE"}
    finally:
        FilmQCEngine.verify_native_dialogue = orig_asr  # type: ignore[assignment]

    # 7) preprod.rate_shot catches dangerous RED pre_action!
    bad_shot = {**s1, "pre_action": "Marcus pours hot oil and drops his keys onto the floor."}
    bad_rating = preprod.rate_shot(bad_shot, bible)
    assert bad_rating["level"] == "RED"
    assert any(r["phase"] == "pre_action" for r in bad_rating["reasons"])


def test_cs_handoff_importer_v5_end_to_end(tmp_path: Path) -> None:
    utts = [
        {
            "utt_id": f"U{i:02d}",
            "beat_id": f"B{i:02d}",
            "scene_id": "S01",
            "role": "dialogue",
            "speaker_id": "CHAR_MARCUS" if i % 2 == 1 else "CHAR_ELENA",
            "speaker_name": "Marcus Holt" if i % 2 == 1 else "Elena Vance",
            "addressee": "CHAR_ELENA" if i % 2 == 1 else "CHAR_MARCUS",
            "text": line,
            "track_owner": "video_native",
        }
        for i, line in enumerate(
            [
                "Morning frost settled thick across the drydock timbers.",
                "Did the harbor inspector check the keel bolts yet?",
                "He walked the starboard scaffolding before dawn.",
                "And nobody moved the calibration ledger from the loft?",
                "The loft door stayed latched since last evening.",
                "Then we open the main bay together right now.",
            ],
            start=1,
        )
    ]
    payload: Dict[str, Any] = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": "STORY_V5",
        "channel_id": "CH_V5",
        "rev_no": 1,
        "title": "Editorial v5 Handoff",
        "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama",
        "packaging_directives": {"include_narration_in_srt": True},
        "needs_backfill": False,
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "cast": [
            {
                "id": "CHAR_MARCUS",
                "name": "Marcus Holt",
                "role_archetype": "Lead",
                "profession": "Shipwright",
                "look_verbatim": "A 48-year-old man with silver-gray hair wearing a navy wool coat.",
            },
            {
                "id": "CHAR_ELENA",
                "name": "Elena Vance",
                "role_archetype": "Lead",
                "profession": "Surveyor",
                "look_verbatim": "A 39-year-old woman with dark brown hair wearing a slate-gray coat.",
            },
        ],
        "locations": [
            {
                "id": "LOC_SHOP",
                "name": "Shipyard Weld Bay",
                "look_verbatim": "Timber-and-steel shipyard bay with oak workbenches.",
            }
        ],
        "props": [],
        "scenes": [
            {
                "scene_id": "S01",
                "chapter_id": "CH01",
                "heading": "INT. SHIPYARD WELD BAY - DAWN",
                "story_day": 1,
                "beat_ids": [f"B{i:02d}" for i in range(1, 7)],
            }
        ],
        "utterances": utts,
        "beats": [
            {
                "beat_id": f"B{i:02d}",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "location_id": "LOC_SHOP",
                "characters_present": ["CHAR_MARCUS"] if i == 1 else ["CHAR_MARCUS", "CHAR_ELENA"],
                "speaker_id": "CHAR_MARCUS" if i % 2 == 1 else "CHAR_ELENA",
                "speaker_name": "Marcus Holt" if i % 2 == 1 else "Elena Vance",
                "addressee": "CHAR_ELENA" if i % 2 == 1 else "CHAR_MARCUS",
                "audio_mode": "NATIVE_DIALOGUE",
                "utterance_ids": [f"U{i:02d}"],
                "action_summary": "Elena steps into the bay." if i == 2 else "Steady exchange beside the oak workbench.",
                "estimated_screen_s": 6.0,
            }
            for i in range(1, 7)
        ],
    }
    payload["story_truth_sha256"] = compute_story_truth_sha256(payload)
    payload["dialogue_lock_sha256"] = compute_dialogue_lock_sha256(utts)

    out = import_fs_handoff_project(payload, tmp_path / "imported_v5")
    bible_doc = json.loads(Path(out["story_bible"]).read_text(encoding="utf-8"))
    manifest_doc = json.loads(Path(out["shots_manifest"]).read_text(encoding="utf-8"))

    assert bible_doc["world_rules"]["editorial_continuity_v5"] is True
    assert bible_doc["world_rules"]["jl_speech_v1"] is True
    shots = manifest_doc["shots"]
    assert len(shots) == 6
    # Beat 2 detected Elena's implicit arrival at loc_i == 1!
    assert shots[1]["shot_craft"] == "arrival_eyeline_bridge"
    # At least one subsequent beat selected off-lip listener coverage!
    assert any(s.get("lip_visibility") in ("back_of_speaker", "offscreen_speaker", "distant_wide") for s in shots[3:])
    for sh in shots:
        assert sh.get("opening_state")
        assert sh["generability"]["level"] != "RED"
        assert "CHAR_" not in str(sh.get("opening_state") or "")
        assert "CHAR_" not in str(sh.get("camera_angle") or "")


def test_stills_account_not_active_retires_and_refunds_without_false_flag(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from film_pipeline.agentic import lane_autopilot as ap, lane_runner as lr

    job_dir = tmp_path / "stills_refused_job"
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "lane_result.json").write_text(
        json.dumps(
            {
                "contract": "afp-muse-lane/1",
                "status": "BLOCKED_NO_ACCOUNTS",
                "reason": "ACCOUNT_NOT_ACTIVE",
                "batch_id": "stills_refused_job",
                "account_id": "acc_inactive",
                "simulate": False,
            }
        ),
        encoding="utf-8",
    )
    dummy_wave = SimpleNamespace(wave_id="w_stills_01", kind="stills")
    intake_doc = {
        "code": "OK",
        "state": "NOT_SENT",
        "children": [
            {"slot_id": "KF_SHOT_001_CH01", "state": "NOT_SENT"},
            {"slot_id": "KF_SHOT_002_CH01", "state": "NOT_SENT"},
        ],
        "refused_unsent": ["KF_SHOT_001_CH01", "KF_SHOT_002_CH01"],
    }
    runner_obj = object.__new__(lr.LaneRunner)
    assert lr.LaneRunner._account_refusal(runner_obj, dummy_wave, intake_doc, str(job_dir)) is True
    assert ap.LANE_REFUSED == "ACCOUNT_NOT_ACTIVE"


def test_expired_metaaivm_sandbox_and_download_start_timeout(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace
    from muse_studio.core import headless_muse_client as hmc, muse_rpc

    assert hmc.download_start_timeout_ms({}) == 60000
    assert hmc.download_start_timeout_ms({"AFP_DOWNLOAD_TIMEOUT_MS": "15000"}) == 15000
    assert hmc.download_start_timeout_ms({"AFP_DOWNLOAD_START_TIMEOUT_MS": "20000"}) == 20000

    hist = {
        "chat_events": [
            {
                "role": "user",
                "payload": {"metadata": {"attachments": [{"filename": "d5fa9291eef7_kf_handoff.zip"}]}},
            },
            {
                "role": "assistant",
                "payload": {
                    "data": {
                        "file": {
                            "byte_len": 11442802,
                            "label": "d5fa9291eef7_kf_result.zip",
                            "missing": False,
                            "path": "sandbox://workspace/d5fa9291eef7_kf_result.zip",
                            "variants": {
                                "original": "https://a3d2b424-fade-4c37-b05e-42e98188dc91.metaaivm.com/media/raw/workspace/d5fa9291eef7_kf_result.zip"
                            },
                        }
                    }
                },
            },
        ]
    }
    assert muse_rpc.result_file_entry(hist, "d5fa9291eef7_kf_result.zip") == {
        "path": "workspace/d5fa9291eef7_kf_result.zip",
        "byte_len": 11442802,
    }
    assert (
        muse_rpc.result_file_variant_url(hist, "d5fa9291eef7_kf_result.zip")
        == "https://a3d2b424-fade-4c37-b05e-42e98188dc91.metaaivm.com/media/raw/workspace/d5fa9291eef7_kf_result.zip"
    )
    hist_goals = {
        "chat_events": [
            {
                "role": "assistant",
                "payload": {
                    "data": {
                        "file": {
                            "byte_len": 18791924,
                            "label": "a6b4322665de_result.zip",
                            "missing": False,
                            "path": "sandbox://workspace/goals/video-batch-render-a6b4322665de-2/files/a6b4322665de_result.zip",
                            "variants": {
                                "original": "https://661c0568-26f2-4548-a45f-9eb214883be1.metaaivm.com/media/raw/workspace/goals/video-batch-render-a6b4322665de-2/files/a6b4322665de_result.zip"
                            },
                        }
                    }
                },
            }
        ]
    }
    assert muse_rpc.result_file_entry(hist_goals, "a6b4322665de_result.zip") == {
        "path": "workspace/goals/video-batch-render-a6b4322665de-2/files/a6b4322665de_result.zip",
        "byte_len": 18791924,
    }
    hist_sub = {
        "chat_events": [
            {
                "role": "assistant",
                "payload": {
                    "data": {
                        "file": {
                            "byte_len": 11993913,
                            "label": "8d015417609d_kf_result.zip",
                            "missing": False,
                            "path": "sandbox://workspace/kf_batch_8d015417609d/8d015417609d_kf_result.zip",
                        }
                    }
                },
            }
        ]
    }
    assert muse_rpc.result_file_entry(hist_sub, "8d015417609d_kf_result.zip") == {
        "path": "workspace/kf_batch_8d015417609d/8d015417609d_kf_result.zip",
        "byte_len": 11993913,
    }
    assert (
        muse_rpc.result_file_variant_url(hist_goals, "a6b4322665de_result.zip")
        == "https://661c0568-26f2-4548-a45f-9eb214883be1.metaaivm.com/media/raw/workspace/goals/video-batch-render-a6b4322665de-2/files/a6b4322665de_result.zip"
    )

    batch_dir = tmp_path / "d5fa9291eef7"
    batch_dir.mkdir(parents=True, exist_ok=True)
    hmc.write_dispatch_receipt(
        batch_dir,
        {
            "account_id": "acc_test",
            "handoff_zip": "d5fa9291eef7_kf_handoff.zip",
            "expected_result_zip": "d5fa9291eef7_kf_result.zip",
            "muse_session_id": "2941ebf5-b528-478b-bd18-a2b334e306da",
            "submitted_epoch": 1700000000.0,
        },
    )

    async def _fake_rpc_read(page, method, params, timeout_ms=10000):
        assert method == "chat.history"
        return hist

    monkeypatch.setattr(muse_rpc, "rpc_read", _fake_rpc_read)

    class _FakeReq:
        async def get(self, url, timeout=15000, max_redirects=0):
            return SimpleNamespace(status=502)

    class _FakePage:
        context = SimpleNamespace(request=_FakeReq())

    client = object.__new__(hmc.HeadlessMuseClient)

    async def _noop_check_errors(page, account_id):
        return None

    client._check_page_errors = _noop_check_errors  # type: ignore[method-assign]
    reason = asyncio.run(
        client._probe_expired_sandbox_zip(
            _FakePage(), batch_dir / "d5fa9291eef7_kf_result.zip", "d5fa9291eef7_kf_result.zip", "acc_test"
        )
    )
    assert reason == "sandbox_vm_expired_unreachable"

    # Fresh (<2h) batch must NEVER be marked expired even if download failed once
    import time as _time
    hmc.write_dispatch_receipt(
        batch_dir,
        {
            "account_id": "acc_test",
            "handoff_zip": "d5fa9291eef7_kf_handoff.zip",
            "expected_result_zip": "d5fa9291eef7_kf_result.zip",
            "muse_session_id": "2941ebf5-b528-478b-bd18-a2b334e306da",
            "submitted_epoch": _time.time() - 300.0,
        },
    )
    fresh_reason = asyncio.run(
        client._probe_expired_sandbox_zip(
            _FakePage(), batch_dir / "d5fa9291eef7_kf_result.zip", "d5fa9291eef7_kf_result.zip", "acc_test"
        )
    )
    assert fresh_reason == ""

    # Verify read_sandbox_file retries after cold-VM timeout on attempt 1 and succeeds on attempt 2
    import base64 as _b64
    monkeypatch.setattr(muse_rpc, "FS_RAW_RETRY_SLEEP_S", 0.01)
    payload_bytes = b"PK\x03\x04testzippayload"
    open_calls = {"n": 0}

    class _WakePage:
        async def evaluate(self, js, arg):
            if "fs.raw" in js:
                open_calls["n"] += 1
                if open_calls["n"] == 1:
                    raise RuntimeError("GatewayRequestError: media request timed out: fs.raw")
                return {"size": len(payload_bytes)}
            if "delete window" in js:
                return True
            return _b64.b64encode(payload_bytes).decode("ascii")

    got_bytes = asyncio.run(
        muse_rpc.read_sandbox_file(_WakePage(), "workspace/test_result.zip", expected_size=len(payload_bytes), timeout_ms=30000)
    )
    assert got_bytes == payload_bytes
    assert open_calls["n"] == 2


def test_stills_receipt_stripped_kf_shot_id_accepted_and_video_rejected(tmp_path: Path) -> None:
    import hashlib
    from muse_studio.core import lane_producer as lp
    from film_pipeline.agentic import lane_intake as li

    job_dir = tmp_path / "film" / "jobs" / "42d896c20fab"
    batch_dir = job_dir / "BATCHES_V2" / "42d896c20fab"
    kf_dir = batch_dir / "keyframes"
    kf_dir.mkdir(parents=True)

    png_bytes = b"\x89PNG\r\n\x1a\ntest_kf_bytes"
    png_sha = hashlib.sha256(png_bytes).hexdigest()
    (kf_dir / "KF_SHOT_006_CH01.png").write_bytes(png_bytes)
    (batch_dir / "42d896c20fab_kf_result.zip").write_bytes(b"PK\x03\x04dummyzip")
    (batch_dir / "integrity_failed.json").write_text(json.dumps({"clips": []}), encoding="utf-8")

    slot = {
        "slot_id": "KF_SHOT_006_CH01",
        "child_key": "KF_SHOT_006_CH01_v1_t6",
        "shot_id": "KF_SHOT_006_CH01",
        "shot_version": 1,
        "take_index": 6,
        "input_digest": "d" * 64,
        "request_id": "5c1733fc-7707-5795-806e-7d5393f1b9e3",
    }
    req = {
        "contract": lp.CONTRACT,
        "kind": "stills",
        "film_id": "at_twenty_below_a_night_cook",
        "wave_id": "ap7_stills_46",
        "batch_id": "42d896c20fab",
        "account_id": "acc_test",
        "quality": "max",
        "slots": [slot],
    }
    (job_dir / lp.REQUEST_NAME).write_text(json.dumps(req), encoding="utf-8")

    # Muse VM agent wrote shot_id without "KF_" prefix while slot_id & request_id match strictly
    slot_rec = {
        "batch_id": "42d896c20fab",
        "slot_id": "KF_SHOT_006_CH01",
        "shot_id": "SHOT_006_CH01",
        "request_id": slot["request_id"],
        "output_file": "KF_SHOT_006_CH01.png",
        "sha256": png_sha,
        "status": "ok",
    }
    (kf_dir / "KF_SHOT_006_CH01_receipt.json").write_text(json.dumps(slot_rec), encoding="utf-8")
    (kf_dir / "kf_receipt.json").write_text(
        json.dumps(
            {
                "batch_id": "42d896c20fab",
                "keyframes": [
                    {
                        "slot_id": "KF_SHOT_006_CH01",
                        "kf_id": "KF_SHOT_006_CH01",
                        "request_id": slot["request_id"],
                        "output_file": "KF_SHOT_006_CH01.png",
                        "sha256": png_sha,
                        "status": "ok",
                    }
                ],
                "failed_keyframes": [],
            }
        ),
        encoding="utf-8",
    )

    # 1) Producer classify_children & intake _receipt_problem accept stripped "KF_" shot_id on stills
    kids, problems = lp.classify_children([slot], batch_dir, "42d896c20fab", kind="stills")
    assert problems == []
    assert kids[0]["custody"] == lp.CUSTODY_RESULT
    assert li._receipt_problem(slot_rec, slot, req) == ""

    # 2) Reclassify flips an old SHOT_ID_MISMATCH result cleanly to COMPLETED / RESULT and cites result_zip
    old_res = lp.build_result(
        req=req,
        status="INCOMPLETE",
        reason="SLOTS_NOT_ALL_RESULT",
        children=[
            {
                "slot_id": slot["slot_id"],
                "child_key": slot["child_key"],
                "request_id": slot["request_id"],
                "custody": "AMBIGUOUS",
                "reason": "SHOT_ID_MISMATCH",
                "evidence": {},
            }
        ],
        ident={"tag": "studio-rt-test", "commit": "a" * 40, "manifest_sha256": "b" * 64},
        incarnation_id="inc-42",
        simulate=False,
    )
    lp.write_json_durable(job_dir / lp.LANE_RESULT_NAME, old_res)
    lp.write_json_durable(job_dir / lp.LEDGER_NAME, {"entries": [{"slot_id": slot["slot_id"], "status": "UNCONFIRMED"}]})
    reclass = lp.reclassify_job(job_dir, now=1_800_000_000)
    assert reclass["changed"] is True
    assert reclass["after"] == {"KF_SHOT_006_CH01": ["RESULT", "RESULT_RECEIVED"]}
    new_res = json.loads((job_dir / lp.LANE_RESULT_NAME).read_text(encoding="utf-8"))
    assert new_res["status"] == "COMPLETED"
    assert new_res["reclassified"]["result_zip"] == "42d896c20fab_kf_result.zip"

    # 3) Foreign shot stem on stills OR any mismatched shot_id on video MUST still fail closed!
    bad_stills_rec = {**slot_rec, "shot_id": "SHOT_999_CH01"}
    assert li._receipt_problem(bad_stills_rec, slot, req) == "RECEIPT_IDENTITY_MISMATCH:shot_id"
    (kf_dir / "KF_SHOT_006_CH01_receipt.json").write_text(json.dumps(bad_stills_rec), encoding="utf-8")
    bad_kids, _ = lp.classify_children([slot], batch_dir, "42d896c20fab", kind="stills")
    assert bad_kids[0]["custody"] == lp.CUSTODY_AMBIGUOUS
    assert bad_kids[0]["reason"] == "SHOT_ID_MISMATCH"

    video_req = {**req, "kind": "video"}
    assert li._receipt_problem(slot_rec, slot, video_req) == "RECEIPT_IDENTITY_MISMATCH:shot_id"


def test_kf_check_editorial_v5_ots_offscreen_and_distant_wide() -> None:
    from film_pipeline.agentic import kf_check as KC

    bible = _sample_bible()
    chars = bible["characters"]

    def _mk_face(cx: float, cid: str | None = None, top: float = 0.75) -> dict:
        cos = {"CHAR_MARCUS": 0.18, "CHAR_ELENA": 0.18}
        if cid:
            cos[cid] = top
        return {"cx": cx, "hr": 0.30, "score": 0.92, "cos": cos}

    # 1) OTS Listener Reaction (Marcus is ots_shoulder_cid back-of-shoulder speaker, Elena is focal reacting face)
    ots_listener_shot = {
        "shot_id": "SHOT_002_CH01",
        "is_multi_person": True,
        "characters_present": ["CHAR_ELENA", "CHAR_MARCUS"],
        "speaker_id": "CHAR_MARCUS",
        "speaker": "Marcus Holt",
        "on_camera_listener": "CHAR_ELENA",
        "ots_shoulder_cid": "CHAR_MARCUS",
        "lip_visibility": "back_of_speaker",
        "speaker_in_frame": True,
        "dialogue": "You knew that seam failed acid etch.",
        "audio_mode": "NATIVE_DIALOGUE",
        "opening_state": "Marcus is seen from behind in soft focus while Elena faces forward listening intently.",
        "blocking": {"marks": {"CHAR_MARCUS": {"side": "left"}, "CHAR_ELENA": {"side": "right"}}},
    }
    r_ots_ok = KC.judge_kf(ots_listener_shot, chars, [_mk_face(0.70, "CHAR_ELENA", top=0.78)], lead="CHAR_MARCUS")
    assert r_ots_ok["verdict"] == "PASS"
    assert r_ots_ok["items"]["speaker"]["status"] == "PASS"
    assert r_ots_ok["items"]["lead"]["lead"] == "CHAR_ELENA" and r_ots_ok["items"]["lead"]["status"] == "PASS"
    assert "OTS_SHOULDER_ANCHOR:CHAR_MARCUS" in r_ots_ok["notes"]

    # When the focal listener's face is NOT confirmed, judge_kf MUST NOT pass blindly!
    r_ots_unconfirmed = KC.judge_kf(ots_listener_shot, chars, [_mk_face(0.70, None)], lead="CHAR_MARCUS")
    assert r_ots_unconfirmed["verdict"] != "PASS"

    # 2) Off-screen Speaker Reaction (Marcus speaks O.S., only Elena in frame)
    offscreen_shot = {
        "shot_id": "SHOT_003_CH01",
        "is_multi_person": False,
        "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
        "speaker_id": "CHAR_MARCUS",
        "speaker": "Marcus Holt",
        "on_camera_listener": "CHAR_ELENA",
        "lip_visibility": "offscreen_speaker",
        "speaker_in_frame": False,
        "dialogue": "Say it out loud for the record.",
        "audio_mode": "NATIVE_DIALOGUE",
        "opening_state": "Elena holds steady eye contact listening intently with mouth closed.",
        "blocking": {"in_frame": ["CHAR_ELENA"]},
    }
    r_off_ok = KC.judge_kf(offscreen_shot, chars, [_mk_face(0.65, "CHAR_ELENA", top=0.76)], lead="CHAR_MARCUS")
    assert r_off_ok["verdict"] == "PASS"
    assert r_off_ok["items"]["speaker"]["reasons"] == ["SPEAKER_OFFSCREEN"]
    # If off-screen speaker accidentally appears in frame, IDENTITY_UNEXPECTED fails closed!
    r_off_leak = KC.judge_kf(
        offscreen_shot,
        chars,
        [_mk_face(0.30, "CHAR_MARCUS", top=0.75), _mk_face(0.70, "CHAR_ELENA", top=0.76)],
        lead="CHAR_MARCUS",
    )
    assert r_off_leak["verdict"] == "FAIL"
    assert "IDENTITY_UNEXPECTED:CHAR_MARCUS" in r_off_leak["reasons"]

    # 3) Elevated Dialogue Geography (distant_wide) does not block on SPEAKER_NOT_SEEN when wide faces are small
    distant_shot = {
        "shot_id": "SHOT_004_CH01",
        "is_multi_person": True,
        "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
        "speaker_id": "CHAR_ELENA",
        "speaker": "Elena Vance",
        "lip_visibility": "distant_wide",
        "speaker_in_frame": True,
        "dialogue": "Close the bay doors first.",
        "audio_mode": "NATIVE_DIALOGUE",
        "blocking": {"marks": {"CHAR_MARCUS": {"side": "left"}, "CHAR_ELENA": {"side": "right"}}},
    }
    r_wide = KC.judge_kf(distant_shot, chars, [_mk_face(0.30, "CHAR_MARCUS", top=0.68), _mk_face(0.72, None)], lead="CHAR_MARCUS")
    assert r_wide["verdict"] == "PASS"
    assert r_wide["items"]["speaker"]["reasons"] == ["SPEAKER_DISTANT_WIDE:CHAR_ELENA"]


def test_pre_enter_quota_banner_checked_after_upload_before_lease_guard() -> None:
    import inspect
    from muse_studio.core import headless_muse_client as hmc

    src = inspect.getsource(hmc.HeadlessMuseClient)
    idx_prompt_send = src.index('ph.begin("prompt_send")')
    idx_gate = src.index("await pre_submit_gate(page, account_id, lease_guard)", idx_prompt_send)
    between = src[idx_prompt_send:idx_gate]
    assert between.count("await self._check_page_errors(page, account_id)") >= 2


def test_reset_breaker_clears_inactive_accounts_on_stopped_run(tmp_path: Path) -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from film_pipeline.agentic import lane_autopilot as ap
    from test_s1_autopilot import World

    w = World(tmp_path, stills=(), video=("V1",), needs={})
    w.go()
    w.spec["run_id"] = "r1"
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    sp = w.film / "_autopilot" / "r1" / "autopilot_state.json"
    st = json.loads(sp.read_text("utf-8"))
    st["stop"] = "STOP_PAUSED"
    st["inactive_accounts"] = ["acc_1"]
    sp.write_text(json.dumps(st), encoding="utf-8")

    out, rc = ap.reset_breaker(w.spec_path)
    assert rc == 0 and out["ok"] is True, out
    assert out["was"]["inactive_accounts"] == ["acc_1"]
    after = json.loads(sp.read_text("utf-8"))
    assert "inactive_accounts" not in after


def test_prompt_repair_agent_preserves_editorial_v5_off_lip_coverage() -> None:
    from muse_studio.core.prompt_repair_agent import PromptRepairAgent

    for lv in ("offscreen_speaker", "back_of_speaker", "distant_wide"):
        shot = {
            "shot_id": f"SHOT_{lv}",
            "lip_visibility": lv,
            "dialogue": "You knew that seam failed acid etch.",
            "compiled_prompt": "Locked-off static tripod shot. Elena listens in tense silence. Framed in 16:9.",
        }
        repaired = PromptRepairAgent.repair_shot(shot, ["DEFECT_DIALOGUE_MISMATCH"])
        cp = repaired["compiled_prompt"]
        assert "Character speaks facing steady forward-diagonal axis" not in cp
        assert "visible lip synchronization" not in cp
        assert "mouth stays naturally closed" in cp


def test_d52_slot_handoff_hashes_and_relay_message_request_id(tmp_path: Path) -> None:
    import hashlib
    import zipfile
    from PIL import Image
    from muse_studio.core.batch_packager import BatchPackager, ShotItem
    from muse_studio.core import lane_producer as lp

    img = tmp_path / "f0.png"
    Image.new("RGB", (1280, 720), (40, 50, 60)).save(img)
    shots = [
        ShotItem(
            shot_id="SHOT_035_CH02",
            slot_id="SHOT_035_CH02",
            request_id="req-035",
            prompt="Locked-off static tripod shot. Framed in 16:9.",
            first_frame_path=img,
        )
    ]
    zpath, msg = BatchPackager.create_batch_handoff("5ad0cc6f52ac", shots, tmp_path / "b")
    assert "batch_id, slot_id, shot_id, request_id" in msg

    bdir = tmp_path / "b"
    ex = bdir / "verified_clips"
    ex.mkdir(parents=True)
    clip_bytes = b"mp4-video-bytes-" * 64
    clip_sha = hashlib.sha256(clip_bytes).hexdigest()
    (ex / "SHOT_035_CH02.mp4").write_bytes(clip_bytes)

    with zipfile.ZipFile(zpath) as zf:
        req_doc = json.loads(zf.read("shots/SHOT_035_CH02_SHOT_035_CH02/request.json").decode("utf-8"))

    slot_rec = {
        "batch_id": "5ad0cc6f52ac",
        "shot_id": "SHOT_035_CH02",
        "output_file": "SHOT_035_CH02.mp4",
        "snapshot_id": "snap-035:abc",
        "prompt_sha256": req_doc["prompt_sha256"],
        "first_frame_sha256": req_doc["first_frame"]["sha256"],
        "sha256": clip_sha,
        "status": "ok",
    }
    (ex / "SHOT_035_CH02_receipt.json").write_text(json.dumps(slot_rec), encoding="utf-8")
    (ex / "batch_receipt.json").write_text(
        json.dumps(
            {
                "batch_id": "5ad0cc6f52ac",
                "shots": [
                    {
                        "shot_id": "SHOT_035_CH02",
                        "output_file": "SHOT_035_CH02.mp4",
                        "sha256": clip_sha,
                        "status": "ok",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    slots = [{"slot_id": "SHOT_035_CH02", "shot_id": "SHOT_035_CH02", "child_key": "SHOT_035_CH02_v1_t1", "request_id": "req-035"}]
    kids, problems = lp.classify_children(slots, bdir, "5ad0cc6f52ac", kind="video", content_identity=False)
    assert not problems
    assert kids[0]["custody"] == "RESULT"
    assert kids[0]["evidence"]["identity_from"] == "slot_handoff_hashes"

    # Negative check: wrong prompt_sha256 stays AMBIGUOUS REQUEST_ID_MISMATCH
    slot_rec["prompt_sha256"] = "0" * 64
    (ex / "SHOT_035_CH02_receipt.json").write_text(json.dumps(slot_rec), encoding="utf-8")
    kids_bad, _ = lp.classify_children(slots, bdir, "5ad0cc6f52ac", kind="video", content_identity=False)
    assert kids_bad[0]["custody"] == "AMBIGUOUS"
    assert kids_bad[0]["reason"] == "REQUEST_ID_MISMATCH"


def test_cleanup_one_recognizes_flat_takes_dir_storage(tmp_path: Path) -> None:
    import zipfile
    from film_pipeline.agentic import lane_autopilot as ap

    muse = tmp_path / "muse"
    film = tmp_path / "film"
    jdir = muse / "jobs" / "b1"
    tdir = film / "takes" / "jobs" / "b1"  # intentionally absent; intake stored take in flat film/takes/
    (film / "takes").mkdir(parents=True)
    media = b"png-keyframe-bytes-" * 50
    (film / "takes" / "KF_SHOT_001_CH01_v1_t1.png").write_bytes(media)

    rz = jdir / "BATCHES_V2" / "b1" / "b1_kf_result.zip"
    rz.parent.mkdir(parents=True)
    with zipfile.ZipFile(rz, "w") as zf:
        zf.writestr("KF_SHOT_001_CH01.png", media)
        zf.writestr("kf_receipt.json", "{}")

    cx = ap.Ctx.__new__(ap.Ctx)
    cx.muse, cx.film_root, cx.D, cx.now = muse, film, film / "_autopilot" / "r1", lambda: 0.0
    cx.iso = lambda: "2026-12-06T00:00:00Z"
    freed = cx._cleanup_one(rz, jdir, tdir)
    assert freed > 0 and not rz.exists()


def test_scale_aware_prop_filter_and_single_scale_lock_muse_and_flow() -> None:
    cello_desc = (
        "Carved 1928 European spruce-top cello in warm amber-chestnut oil varnish with a pale diagonal "
        "maple graft scar along the upper pegbox cheek and faded pencil label inside the f-hole."
    )
    loaner_desc = "Dull laminated school loaner cello stenciled 'MCHS #04' with matte beige seam tape."

    # Wide / Medium-Wide strips microscopic interior f-hole/stencil text; Close-up / Insert keeps it verbatim!
    wide_cello = ScreenplayCompiler.filter_prop_description_for_scale(cello_desc, "Wide Shot")
    assert "f-hole" not in wide_cello.lower()
    assert "spruce-top cello" in wide_cello
    wide_loaner = ScreenplayCompiler.filter_prop_description_for_scale(loaner_desc, "Medium Wide Two-Shot")
    assert "stenciled" not in wide_loaner.lower()

    cu_cello = ScreenplayCompiler.filter_prop_description_for_scale(cello_desc, "Extreme Close-up")
    assert "f-hole" in cu_cello.lower()

    state_clean = ScreenplayCompiler.sanitize_prop_state_for_single_take(
        "at the start of the shot taped_rib_crack_visible; the on-screen action changes it to: carried_out_by_lila"
    )
    assert "carried_out_by_lila" not in state_clean
    assert "held steadily by lila" in state_clean

    # Verify both Muse ScreenplayCompiler and Flow build_flow_cinema_prompt apply scale-aware prop filtering + single-scale lock
    bible = _sample_bible()
    bible["props_ledger"] = [
        {
            "id": "PROP_CELLO",
            "name": "1928 Cello",
            "description": cello_desc,
            "keywords": ["cello"],
            "state_tracking": {"CH01": "carried_toward_auditorium_wings"},
        }
    ]
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Hold the cello steady right there.",
            "action_summary": "Marcus stands beside Elena near the cello.",
        }
    ]
    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_MARCUS": "Marcus Holt", "CHAR_ELENA": "Elena Vance"})
    assert beats[0].get("pre_action_synthetic") is True
    shots = ScreenplayCompiler.compile_shots(bible, beats)["shots"]
    s0 = shots[0]
    assert s0.get("pre_action_synthetic") is True
    assert "f-hole" not in s0["compiled_prompt"].lower()
    assert "single-scale continuity lock" in s0["compiled_prompt"].lower()

    flow_p = ffb.build_flow_cinema_prompt(
        {**s0, "prop_continuity": cello_desc}, beat=beats[0], story_bible=bible, duration_s=8
    )
    assert "f-hole" not in flow_p.lower()
    assert "single continuous shot scale" in flow_p.lower()


def test_open_three_quarter_keyframe_staging_on_wide_scene_stills(tmp_path: Path) -> None:
    bible = _sample_bible()
    proj = tmp_path / "proj"
    anchors = proj / "assets" / "anchors"
    setups = proj / "assets" / "setups"
    _write_png(anchors / "CHAR_MARCUS.png", color=(90, 110, 130))
    _write_png(anchors / "CHAR_ELENA.png", color=(120, 95, 130))
    _write_png(anchors / "CHAR_DISPATCH.png", color=(80, 120, 100))
    _write_png(setups / "LOC_SHOP__master_plate.png", color=(70, 85, 95))

    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS",
            "speaker": "Marcus Holt",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Check the starboard weld seam.",
            "action_summary": "Marcus and Elena stand beside the workbench.",
        }
    ]
    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_MARCUS": "Marcus Holt", "CHAR_ELENA": "Elena Vance"})
    manifest = ScreenplayCompiler.compile_shots(bible, beats, anchors_dir=anchors)
    items = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    assert items
    assert "open three-quarter facial clarity" in items[0].prompt.lower()


def test_qc_cut_on_motion_inertia_shave_and_pre_speech_jump_cut_gate(tmp_path: Path, monkeypatch) -> None:
    clip = _make_clip(tmp_path / "take.mp4", dur_s=6.0)

    # Case 1: synthetic pre_action + static keyframe inertia (motion_onset_s = 0.25s) + pre-speech jump cut at 1.15s
    # where speech starts at 1.00s -> cannot safely trim past 1.15s, MUST emit DEFECT_INTERNAL_SCENE_CUT!
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_temporal_motion_and_freeze",
        classmethod(lambda cls, *a, **kw: {
            "total_frames_sampled": 24, "sample_fps": 4, "mean_y_limited": 100.0,
            "burned_text": {"detected": False}, "avg_motion_energy": 1.8, "max_motion_energy": 3.2,
            "max_luma_jump": 4.0, "min_hist_corr": 0.9, "min_early_hist_corr": 0.85,
            "early_transition_cut_s": None, "motion_onset_s": 0.25, "is_frozen": False,
            "partial_freeze_speech": False, "has_flicker": False, "has_internal_cut": False,
            "has_black_out": False, "black_frames_count": 0, "hand_spike_time_s": None,
        }),
    )
    monkeypatch.setattr(
        FilmQCEngine,
        "verify_native_dialogue",
        classmethod(lambda cls, *a, **kw: {
            "passed": True, "wer": 0.0, "transcript": "Hold steady there",
            "speech_start_s": 1.00, "speech_end_s": 3.20,
            "words": [{"word": "Hold", "start": 1.0, "end": 1.5}], "warnings": [],
        }),
    )
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_spatial_continuity",
        staticmethod(lambda *a, **kw: {
            "has_internal_cut": False, "span_grid_corr": 0.82, "settled_in_s": 1.15, "settled_out_s": None,
        }),
    )
    shot_bad = {
        "shot_id": "SHOT_001",
        "dialogue": "Hold steady there.",
        "audio_mode": "NATIVE_DIALOGUE",
        "pre_action_s": 0.50,
        "pre_action_synthetic": True,
        "shot_role": "dialogue",
        "world_rules": {"editorial_continuity_v5": True},
    }
    res_bad = FilmQCEngine.evaluate_generated_clip(clip, shot_bad)
    assert any("DEFECT_INTERNAL_SCENE_CUT" in d for d in res_bad["defects"])

    # Case 2: clean spatial continuity + motion_onset_s = 0.25s on silent reaction shot (raw 6.0s, target 5.0s)
    # -> shaves 0.25s static keyframe inertia while keeping full 5.0s duration!
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_spatial_continuity",
        staticmethod(lambda *a, **kw: {
            "has_internal_cut": False, "span_grid_corr": 0.92, "settled_in_s": None, "settled_out_s": None,
        }),
    )
    monkeypatch.setattr(
        FilmQCEngine,
        "detect_stray_speech",
        classmethod(lambda cls, *a, **kw: {"checked": True, "lexical_words": [], "confident_words": 0, "words": []}),
    )
    shot_silent = {
        "shot_id": "SHOT_002",
        "dialogue": "",
        "audio_mode": "SILENT_ACTION",
        "target_trim_duration_s": 5.0,
        "shot_role": "reaction_or_action",
        "world_rules": {"editorial_continuity_v5": True},
    }
    res_ok = FilmQCEngine.evaluate_generated_clip(clip, shot_silent)
    tw = res_ok["metrics"]["trim_window"]
    assert tw["trim_in_s"] == 0.25
    assert round(tw["trim_out_s"] - tw["trim_in_s"], 2) == 5.0


def test_competitor_5_4m_subpixel_camera_motion_ratio_axial_cut_in_and_in_media_res() -> None:
    beats: List[Dict[str, Any]] = [
        {
            "beat_id": f"B{i:02d}",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "speaker_id": "CHAR_MARCUS" if i % 2 == 1 else "CHAR_ELENA",
            "speaker": "Marcus Holt" if i % 2 == 1 else "Elena Vance",
            "addressee": "CHAR_ELENA" if i % 2 == 1 else "CHAR_MARCUS",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": (
                "Drop that wrench." if i == 1
                else ("You owe $22,000 by midnight." if i in (3, 4, 5) else f"Steady line number {i} across the room.")
            ),
            "action_summary": "Marcus confronts Elena at the door." if i == 1 else "Elena listens quietly beside the timber post.",
            "in_media_res_hook": True if i == 1 else False,
            "dramatic_intensity": 3 if i == 1 else 2,
        }
        for i in range(1, 13)
    ]
    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_MARCUS": "Marcus Holt", "CHAR_ELENA": "Elena Vance"})

    # 1) In-media-res Hook opener skips forced 24mm Wide Shot and 4-word punchline gets 4s veo_lite!
    assert beats[0]["framing"] != "Wide Shot"
    assert beats[0]["duration_s"] == 4 and beats[0]["flow_model_hint"] == "veo_lite"

    # 2) Dialogue containing "$22,000" unlocked off-lip listener reaction!
    assert any(
        b["lip_visibility"] in ("back_of_speaker", "offscreen_speaker") and "$22,000" in b["dialogue"]
        for b in beats
    )

    # 3) ~65-85% of non-native_3d shots have motivated sub-pixel camera motion (not 95% static!)
    non_native = [b for b in beats if not (b.get("intentional_camera_motion") or {}).get("native_3d")]
    moving = [b for b in non_native if b.get("post_camera_motion") != "static"]
    assert 0.55 <= (len(moving) / max(1, len(non_native))) <= 0.90

    # 4) Axial cut-in window punches in cleanly at u >= 0.5
    _, cy_a, ww_a, _ = cam_v2.compute_subpixel_view_window("axial_cut_in", 0.25)
    _, cy_b, ww_b, _ = cam_v2.compute_subpixel_view_window("axial_cut_in", 0.55)
    assert ww_b < ww_a * 0.88
    assert cy_b < cy_a


def test_zero_credit_still_prop_insert_and_flow_mcu_lane_routing(tmp_path: Path) -> None:
    import cv2
    import numpy as np
    from muse_studio.core import flow_film_bridge as ffb

    kf_dir = tmp_path / "KEYFRAMES"
    kf_dir.mkdir(parents=True, exist_ok=True)
    img = np.full((720, 1280, 3), 120, dtype=np.uint8)
    cv2.putText(img, "ORDER OF RELEASE", (240, 360), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (245, 245, 245), 3)
    for sid in ("SHOT_INS", "SHOT_MCU", "SHOT_CU"):
        cv2.imwrite(str(kf_dir / f"{sid}.png"), img)

    bible = _sample_bible()
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_INS",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "characters_present": [],
                "audio_mode": "SILENT_ACTION",
                "dialogue": "",
                "action_summary": "Close insert of the stamped release form on oak timber.",
                "compiled_prompt": "Macro 85mm close-up insert of the stamped release form resting on oak timber.",
                "framing": "Extreme Close-up",
                "shot_craft": "macro_prop_insert",
                "still_prop_insert_v1": True,
                "target_trim_duration_s": 1.6,
                "duration_s": 4,
            },
            {
                "shot_id": "SHOT_MCU",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "characters_present": ["CHAR_MARCUS"],
                "speaker_id": "CHAR_MARCUS",
                "speaker": "Marcus Holt",
                "audio_mode": "NATIVE_DIALOGUE",
                "dialogue": "Read the bottom line.",
                "action_summary": "Marcus points quietly.",
                "compiled_prompt": "Medium close-up of Marcus Holt beside the oak workbench.",
                "framing": "Medium Close-up",
                "duration_s": 6,
            },
            {
                "shot_id": "SHOT_CU",
                "scene_id": "S01",
                "chapter_id": "CH01",
                "location": "LOC_SHOP",
                "characters_present": ["CHAR_MARCUS"],
                "speaker_id": "CHAR_MARCUS",
                "speaker": "Marcus Holt",
                "audio_mode": "NATIVE_DIALOGUE",
                "dialogue": "That seal is mine.",
                "action_summary": "Marcus holds his gaze.",
                "compiled_prompt": "Close-up of Marcus Holt holding steady eye contact.",
                "framing": "Close-up",
                "duration_s": 6,
            },
        ]
    }
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    plan = ffb.prepare_bridge_jobs(tmp_path, lane="hybrid_saver")
    skipped_by_id = {row["shot_id"]: row for row in plan["skipped"]}
    assert "SHOT_INS" in skipped_by_id
    assert skipped_by_id["SHOT_INS"]["reason"] == "STILL_PROP_INSERT_0CR"
    assert Path(skipped_by_id["SHOT_INS"]["video_path"]).is_file()

    by_job = {it.job_id: it for it in plan["items"]}
    assert by_job["SHOT_MCU"].lane == "hybrid_saver"
    assert by_job["SHOT_CU"].lane == "paid_omni"


def test_editorial_v5_tight_speech_trim_silent_bridge_lcut_and_dip_black_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from muse_studio.core import jl_speech as jl_mod
    from muse_studio.core.master_assembler import MasterAssembler

    clip = _make_clip(tmp_path / "dlg_v5.mp4", dur_s=6.0)
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_temporal_motion_and_freeze",
        classmethod(lambda cls, *a, **kw: {
            "total_frames_sampled": 24, "sample_fps": 4, "mean_y_limited": 92.0,
            "burned_text": {"detected": False}, "avg_motion_energy": 1.8, "max_motion_energy": 3.0,
            "max_luma_jump": 3.0, "min_hist_corr": 0.92, "min_early_hist_corr": 0.90,
            "early_transition_cut_s": None, "motion_onset_s": 0.02, "is_frozen": False,
            "partial_freeze_speech": False, "has_flicker": False, "has_internal_cut": False,
            "has_black_out": False, "black_frames_count": 0, "hand_spike_time_s": None,
        }),
    )
    monkeypatch.setattr(
        FilmQCEngine,
        "analyze_spatial_continuity",
        staticmethod(lambda *a, **kw: {"has_internal_cut": False, "span_grid_corr": 0.94, "settled_in_s": None, "settled_out_s": None}),
    )
    monkeypatch.setattr(
        FilmQCEngine,
        "verify_native_dialogue",
        classmethod(lambda cls, *a, **kw: {
            "passed": True, "wer": 0.0, "transcript": "Check this",
            "speech_start_s": 1.00, "speech_end_s": 3.50,
            "words": [{"word": "Check", "start": 1.00, "end": 1.40}, {"word": "this", "start": 3.10, "end": 3.50}],
            "warnings": [],
        }),
    )

    res = FilmQCEngine.evaluate_generated_clip(
        clip,
        {
            "shot_id": "S_DLG",
            "dialogue": "Check this.",
            "audio_mode": "NATIVE_DIALOGUE",
            "shot_role": "dialogue",
            "world_rules": {"editorial_continuity_v5": True},
        },
    )
    tw = res["metrics"]["trim_window"]
    assert tw["trim_in_s"] == 0.86   # 1.00 - 0.14 (tighter than legacy 0.75)
    assert tw["trim_out_s"] == 3.78  # 3.50 + 0.28 (tighter than legacy 4.10)

    # Prop insert silent micro-cut defaults to <= 2.2s under editorial_continuity_v5
    monkeypatch.setattr(
        FilmQCEngine,
        "detect_stray_speech",
        classmethod(lambda cls, *a, **kw: {"checked": True, "lexical_words": [], "confident_words": 0, "words": []}),
    )
    res_ins = FilmQCEngine.evaluate_generated_clip(
        clip,
        {
            "shot_id": "S_INS",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
            "shot_craft": "macro_prop_insert",
            "framing": "Extreme Close-up",
            "shot_role": "insert",
            "world_rules": {"editorial_continuity_v5": True},
        },
    )
    assert res_ins["metrics"]["trim_window"]["trim_out_s"] == 2.2

    # J/L-cut editorial_v5: off-lip pre-lap = 0.38s and silent-bridge post-lap up to 0.85s..1.25s
    laps = jl_mod.laps_for_boundaries(
        [
            {
                "trim_in": 0.50,
                "clip_dur": 2.50,
                "raw_dur": 6.00,
                "words": [{"start": 0.65, "end": 2.85}],
                "shot": {"dialogue": "Watch the clock.", "lip_visibility": "on_camera"},
            },
            {
                "trim_in": 0.0,
                "clip_dur": 1.80,
                "raw_dur": 4.00,
                "words": [],
                "shot": {"dialogue": "", "shot_craft": "macro_prop_insert"},
            },
            {
                "trim_in": 0.60,
                "clip_dur": 3.00,
                "raw_dur": 6.00,
                "words": [{"start": 0.75, "end": 3.30}],
                "shot": {"dialogue": "Time is up.", "lip_visibility": "offscreen_speaker"},
            },
        ],
        editorial_v5=True,
    )
    assert laps[0]["post_lap_max_s"] > 0.60
    assert laps[2]["pre_lap_max_s"] >= 0.35
    assert MasterAssembler.transition_kind("dip_black_fast") == "dip_black_fast"


def test_punchline_silence_drops_and_sub_bass_escalation_contrast(tmp_path: Path) -> None:
    from muse_studio.core.cinema_audio_engine import CinemaAudioEngine, _load_audio_48k_stereo

    sr = 48000
    esc = CinemaAudioEngine._synthesize_score_segment("escalation", sr * 2, sr=sr)
    ten = CinemaAudioEngine._synthesize_score_segment("tension", sr * 2, sr=sr)
    assert float((esc ** 2).mean()) > float((ten ** 2).mean()) * 2.0

    bgm_in = tmp_path / "bgm_raw.wav"
    CinemaAudioEngine.build_dynamic_score_track([(0.0, 8.0, "escalation")], bgm_in, total_duration_s=8.0, sr=sr)
    wins = CinemaAudioEngine.detect_punchline_drop_windows(
        [{"start_s": 3.0, "duration_s": 2.4}],
        [{"dialogue": "You forged my signature.", "is_scene_turn": True, "dramatic_intensity": 4}],
    )
    assert len(wins) == 1
    bgm_out = tmp_path / "bgm_shaped.wav"
    CinemaAudioEngine.apply_punchline_silence_drops(bgm_in, wins, bgm_out, sr=sr)
    raw_pcm = _load_audio_48k_stereo(bgm_in, sr=sr)
    shp_pcm = _load_audio_48k_stereo(bgm_out, sr=sr)
    mid_idx = int(3.4 * sr)
    assert float((shp_pcm[mid_idx : mid_idx + 4000] ** 2).mean()) < float((raw_pcm[mid_idx : mid_idx + 4000] ** 2).mean()) * 0.05











