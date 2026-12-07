"""End-to-end tests for Spatial, Ensemble & Cut-to-Cut Continuity Engine (`spatial_continuity_v1`).

Covers all 7 production defect classes identified across 480 rendered shots:
1. 180-degree eyeline vs screen-side polarity alignment across multi-scene cast reorderings.
2. Opposite-side interlocutor resolution in `spatial_anchor` (zero `on screen-left angled toward X off-screen left`).
3. Deterministic per-(location, side) architectural zone anchor locking (zero `idx % 4` wall teleportation).
4. Multi-person room co-presence on `Wide`/`Medium Wide` shots + <= 2 consecutive 1-person solo run cap.
5. 3-to-4 person ensemble periodic re-establishing (`ENSEMBLE3_*`) + 3rd-character description in Flow keyframes.
6. Script-Supervisor seated/standing posture tracking & back-propagation across cuts.
7. Canonical physical camera setup cache key reuse + `scene_id` preservation + `cmd_preflight` HARD gate.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

from muse_studio import cli as muse_cli
from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import flow_film_bridge as ffb
from muse_studio.core import live_action_grammar as lag
from muse_studio.core import spatial_continuity as sp
from muse_studio.core.cs_handoff_importer import (
    HANDOFF_SCHEMA_ID,
    compute_dialogue_lock_sha256,
    compute_story_truth_sha256,
    import_fs_handoff_project,
)
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _build_four_person_ensemble_handoff() -> Dict[str, Any]:
    utts = [
        {
            "utt_id": f"U{i:03d}",
            "beat_id": f"B{i:03d}",
            "scene_id": "SC01" if i <= 8 else "SC02",
            "role": "dialogue",
            "speaker_id": spk,
            "speaker_name": spk_nm,
            "addressee": addr,
            "listener_anchor": "Listener holds steady gaze across the bench.",
            "text": line,
            "emotion": "tense",
            "pause_after_ms": 200,
            "track_owner": "video_native",
            "estimated_start_s": 0.5,
            "estimated_end_s": 4.0,
        }
        for i, (spk, spk_nm, addr, line) in enumerate(
            [
                ("CHAR_LILA", "Lila", "CHAR_NAOMI", "Look at the acid etch line along that flange."),
                ("CHAR_NAOMI", "Naomi", "CHAR_LILA", "The root pass cracked right under the mill scale."),
                ("CHAR_CURTIS", "Curtis", "CHAR_NAOMI", "We logged every coupon before the morning shift."),
                ("CHAR_SHARON", "Sharon", "CHAR_CURTIS", "Your stamp is sitting on a cold weld, Curtis."),
                ("CHAR_LILA", "Lila", "CHAR_SHARON", "Hold the bay doors until the inspector arrives."),
                ("CHAR_NAOMI", "Naomi", "CHAR_LILA", "Nobody moves a single beam off this floor."),
                ("CHAR_CURTIS", "Curtis", "CHAR_LILA", "You cannot shut down four rigs on one sample."),
                ("CHAR_LILA", "Lila", "CHAR_CURTIS", "Watch me lock the main breaker right now."),
                # Scene 2: Lila (c_idx=1, global axis_gaze=screen-left) & Naomi (c_idx=2, global axis_gaze=screen-right)
                ("CHAR_LILA", "Lila", "CHAR_NAOMI", "He signed the second manifest behind our backs."),
                ("CHAR_NAOMI", "Naomi", "CHAR_LILA", "Then we pull the carbon copy from the archive."),
                ("CHAR_LILA", "Lila", "CHAR_NAOMI", "Check the timestamp on page three."),
                ("CHAR_NAOMI", "Naomi", "CHAR_LILA", "Eleven forty PM, right after the lights went out."),
            ],
            start=1,
        )
    ]

    beats = []
    for i, u in enumerate(utts, start=1):
        sc_id = u["scene_id"]
        is_sc1 = sc_id == "SC01"
        # Mirror real CS handoff pattern: Beat 1 lists full scene cast, middle beats list ONLY the speaking character!
        if i == 1:
            pres = ["CHAR_LILA", "CHAR_NAOMI", "CHAR_CURTIS", "CHAR_SHARON"]
            act = "Lila stands at the welding workbench beside the steel coupon."
        elif i == 4:
            pres = ["CHAR_SHARON"]
            act = "Seated on the shop stool, Sharon points toward the weld coupon on the workbench."
        elif i <= 8:
            pres = [u["speaker_id"]]
            act = f"{u['speaker_name']} speaks across the welding workbench."
        elif i == 9:
            pres = ["CHAR_LILA", "CHAR_NAOMI"]
            act = "Seated across the office desk, Lila slides the manifest forward."
        else:
            pres = [u["speaker_id"]]
            act = f"{u['speaker_name']} leans over the office desk."

        beats.append(
            {
                "beat_id": u["beat_id"],
                "scene_id": sc_id,
                "chapter_id": "CH01" if is_sc1 else "CH02",
                "story_day": 1,
                "time_of_day": "NIGHT",
                "location_id": "LOC_WELD_BAY" if is_sc1 else "LOC_OFFICE",
                "characters_present": pres,
                "speaker_id": u["speaker_id"],
                "speaker_name": u["speaker_name"],
                "addressee": u["addressee"],
                "listener_anchor": u["listener_anchor"],
                "action_summary": act,
                "pre_action": "",
                "pre_action_s": 0.0,
                "duration_s": 8,
                "target_trim_duration_s": 5.0,
                "estimated_screen_s": 5.0,
                "utterance_ids": [u["utt_id"]],
                "prop_states": {},
                "prop_holders": {},
                "fs_holder_tracking": {},
                "prop_placements": {},
                "is_scene_turn": (i == 8),
                "framing_hint": "Medium Shot",
            }
        )

    payload: Dict[str, Any] = {
        "handoff_schema": HANDOFF_SCHEMA_ID,
        "story_id": "st_spatial_ens",
        "channel_id": "wanglin08ma",
        "rev_no": 1,
        "title": "Acid Etch Continuity Proof",
        "cs_audio_mode": "native_drama",
        "fs_audio_mode": "native_drama",
        "locale_context": {"locale": "en-US"},
        "packaging_directives": {},
        "needs_backfill": False,
        "backfill_reasons": [],
        "ownership_policy": {"dialogue_lock_mode": "strict_hash_lock"},
        "prop_id_map": {},
        "treatment": {"theme": "Structural honesty"},
        "cast": [
            # c_idx=0 (absent from SC01/SC02 on purpose to shift c_idx parity of Lila & Naomi!)
            {
                "id": "CHAR_BOSS",
                "name": "Arthur Vance",
                "age": 58,
                "gender": "male",
                "look_verbatim": "58-year-old man with silver hair wearing a charcoal wool coat.",
                "wardrobe_by_chapter": {"CH01": "Charcoal wool coat.", "CH02": "Charcoal wool coat."},
            },
            {
                "id": "CHAR_LILA",
                "name": "Lila Mercer",
                "age": 34,
                "gender": "female",
                "look_verbatim": "34-year-old woman with dark brown hair wearing a tan canvas welding jacket.",
                "wardrobe_by_chapter": {"CH01": "Tan canvas welding jacket.", "CH02": "Tan canvas welding jacket."},
            },
            {
                "id": "CHAR_NAOMI",
                "name": "Naomi Price",
                "age": 42,
                "gender": "female",
                "look_verbatim": "42-year-old woman with braided black hair wearing a navy shop shirt.",
                "wardrobe_by_chapter": {"CH01": "Navy shop shirt.", "CH02": "Navy shop shirt."},
            },
            {
                "id": "CHAR_CURTIS",
                "name": "Curtis Hale",
                "age": 49,
                "gender": "male",
                "look_verbatim": "49-year-old man with sandy gray hair wearing a green flannel overshirt.",
                "wardrobe_by_chapter": {"CH01": "Green flannel overshirt."},
            },
            {
                "id": "CHAR_SHARON",
                "name": "Sharon Bell",
                "age": 51,
                "gender": "female",
                "look_verbatim": "51-year-old woman with blonde hair wearing a gray utility vest.",
                "wardrobe_by_chapter": {"CH01": "Gray utility vest."},
            },
        ],
        "locations": [
            {
                "id": "LOC_WELD_BAY",
                "name": "INT. MAIN WELDING BAY",
                "look_verbatim": "Industrial steel welding bay with heavy iron workbenches and overhead crane.",
                "lighting_mood": "cool industrial sodium-and-steel night light",
            },
            {
                "id": "LOC_OFFICE",
                "name": "INT. QUALITY ARCHIVE OFFICE",
                "look_verbatim": "Compact glass-walled archive office with oak desk and steel filing cabinets.",
                "lighting_mood": "warm desk lamp against dark window",
            },
        ],
        "props": [],
        "story_calendar": [{"story_day": 1, "scene_ids": ["SC01", "SC02"]}],
        "scene_weather": {},
        "knowledge_facts": [],
        "motifs": [],
        "must_show_evidence": [],
        "utterances": utts,
        "scenes": [
            {"scene_id": "SC01", "chapter_id": "CH01", "heading": "INT. MAIN WELDING BAY - NIGHT", "story_day": 1},
            {"scene_id": "SC02", "chapter_id": "CH02", "heading": "INT. QUALITY ARCHIVE OFFICE - NIGHT", "story_day": 1},
        ],
        "beats": beats,
    }
    payload["dialogue_lock_sha256"] = compute_dialogue_lock_sha256(utts)
    payload["story_truth_sha256"] = compute_story_truth_sha256(payload)
    return payload


def test_ensemble_handoff_eliminates_all_spatial_and_eyeline_defects(tmp_path: Path) -> None:
    payload = _build_four_person_ensemble_handoff()
    proj = tmp_path / "acid_etch_proj"
    res = import_fs_handoff_project(payload, proj)
    manifest = json.loads(Path(res["shots_manifest"]).read_text(encoding="utf-8"))
    bible = json.loads(Path(res["story_bible"]).read_text(encoding="utf-8"))
    shots = manifest["shots"]
    assert len(shots) == 12

    # 1) Zero HARD or WARN spatial continuity defects across the entire 4-person + 2-person multi-scene project
    findings = sp.audit_spatial_continuity(shots, bible)
    assert findings == [], f"Unexpected spatial continuity findings: {findings}"

    # 2) Every shot preserves authored scene_id (`SC01` / `SC02`)
    assert [s["scene_id"] for s in shots[:8]] == ["SC01"] * 8
    assert [s["scene_id"] for s in shots[8:]] == ["SC02"] * 4

    # 3) No Wide / Medium Wide shot in the 4-person scene drops to 1 solo character
    for s in shots[:8]:
        if "wide" in s["framing"].lower():
            assert len(s["blocking"]["in_frame"]) >= 2, f"{s['shot_id']} wide shot dropped co-present cast!"

    # 4) Script-Supervisor posture back-propagation: Sharon is described as 'Seated on the shop stool' in Beat 4,
    #    so she is seeded as 'seated' from Beat 1 of SC01 (zero standing->seated teleportation at Beat 4!)
    assert shots[0]["blocking"]["postures"]["CHAR_SHARON"] == "seated"
    assert shots[3]["blocking"]["postures"]["CHAR_SHARON"] == "seated"
    assert shots[8]["blocking"]["postures"]["CHAR_LILA"] == "seated"

    # 5) 3-person ensemble shot in Flow keyframe prompt explicitly describes the 3rd character + screen sides!
    three_person_shots = [s for s in shots[:8] if len(s["blocking"]["in_frame"]) >= 3]
    assert three_person_shots, "Expected at least one 3-person ensemble geography shot in a 4-person scene"
    s3 = three_person_shots[0]
    kf_prompt = ffb.build_flow_keyframe_prompt(
        s3,
        story_bible=bible,
        has_plate=True,
        kept_char_ids=s3["blocking"]["in_frame"][:2],
    )
    assert "positioned on screen-" in kf_prompt
    assert "Additional co-present cast in frame:" in kf_prompt

    # 6) Multi-character Flow video prompt locks screen-left/screen-right marks & seated/standing posture
    two_shot = next(s for s in shots if len(s["blocking"]["in_frame"]) >= 2 and not s.get("ots_shoulder_cid"))
    vid_prompt = ffb.build_flow_cinema_prompt(two_shot, story_bible=bible, duration_s=8)
    assert "Multi-character spatial lock:" in vid_prompt


def test_deterministic_zone_anchor_stops_wall_teleportation_and_reuses_setup_key() -> None:
    anchors = ("solid matte workshop wall", "structural steel post", "painted industrial partition", "vertical door jamb")
    a_left_1 = sp.deterministic_zone_anchor("LOC_WELD_BAY", "left", anchors)
    a_left_2 = sp.deterministic_zone_anchor("LOC_WELD_BAY", "left", anchors)
    a_right = sp.deterministic_zone_anchor("LOC_WELD_BAY", "right", anchors)
    assert a_left_1 == a_left_2
    assert a_left_1 != a_right

    # Equivalent single setups (`tight_single_clean_wall_anchor` vs `shot_reverse_shot_counter`) share physical slot & key
    sides = {"CHAR_A": "left", "CHAR_B": "right"}
    slot1 = sp.physical_camera_setup_slot(
        framing="Medium Shot",
        shot_craft="tight_single_clean_wall_anchor",
        in_frame=["CHAR_B"],
        visual_primary_cid="CHAR_B",
        ots_shoulder_cid="",
        screen_sides=sides,
    )
    slot2 = sp.physical_camera_setup_slot(
        framing="Medium Shot",
        shot_craft="shot_reverse_shot_counter",
        in_frame=["CHAR_B"],
        visual_primary_cid="CHAR_B",
        ots_shoulder_cid="",
        screen_sides=sides,
    )
    assert slot1 == slot2 == "MS_SINGLE_CHAR_B_RIGHT"
    k1 = sp.compute_canonical_setup_key(
        scene_id="SC01",
        location="LOC_WELD_BAY",
        time_of_day="NIGHT",
        canonical_slot=slot1,
        in_frame=["CHAR_B"],
        visual_primary_cid="CHAR_B",
        lip_visibility="on_camera",
        postures={"CHAR_B": "standing"},
    )
    k2 = sp.compute_canonical_setup_key(
        scene_id="SC01",
        location="LOC_WELD_BAY",
        time_of_day="NIGHT",
        canonical_slot=slot2,
        in_frame=["CHAR_B"],
        visual_primary_cid="CHAR_B",
        lip_visibility="on_camera",
        postures={"CHAR_B": "standing"},
    )
    assert k1 == k2


def test_live_action_vertical_power_ots_binds_ots_shoulder_cid() -> None:
    bible = {"world_rules": {"live_action_grammar_v1": True}}
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "SC01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_DEAN", "CHAR_STUDENT"],
            "speaker_id": "CHAR_DEAN",
            "addressee": "CHAR_STUDENT",
            "dramatic_intensity": 4.5,
            "dialogue": "Sign the withdrawal form right now.",
            "action_summary": "The Dean looms over the seated student across the desk.",
        }
    ]
    lag.apply_live_action_cinematography_pass(beats, bible, char_names={"CHAR_DEAN": "Dean", "CHAR_STUDENT": "Leo"})
    assert beats[0]["shot_craft"] == "asymmetric_vertical_power_ots"
    assert beats[0]["framing"] == "Over-the-Shoulder"
    assert beats[0]["ots_shoulder_cid"] == "CHAR_STUDENT"
    assert beats[0]["blocking"]["in_frame"] == ["CHAR_DEAN", "CHAR_STUDENT"]


def test_preflight_blocks_hard_spatial_continuity_contradictions(tmp_path: Path, capsys: Any) -> None:
    pdir = tmp_path / "bad_spatial_proj"
    (pdir / "assets" / "anchors").mkdir(parents=True)
    # Valid 160x90 uncompressed PNG anchor
    import cv2
    import numpy as np

    img = np.full((90, 160, 3), 120, dtype=np.uint8)
    for fn in ("CHAR_A.png", "CHAR_B.png"):
        cv2.imwrite(str(pdir / "assets" / "anchors" / fn), img, [cv2.IMWRITE_PNG_COMPRESSION, 0])
    kf_dir = pdir / "assets" / "keyframes"
    kf_dir.mkdir(parents=True)
    kf_p = kf_dir / "KF01.png"
    cv2.imwrite(str(kf_p), img, [cv2.IMWRITE_PNG_COMPRESSION, 0])

    bible = {
        "film_title": "Bad Spatial Test",
        "world_rules": {"spatial_continuity_v1": True},
        "face_gate": {"strict": False},
        "characters": [
            {"id": "CHAR_A", "name": "Alice", "look_verbatim": "30-year-old woman in blue coat", "anchor_image": "CHAR_A.png"},
            {"id": "CHAR_B", "name": "Bob", "look_verbatim": "35-year-old man in gray shirt", "anchor_image": "CHAR_B.png"},
        ],
        "locations": [{"id": "LOC_ROOM", "name": "Room", "look_verbatim": "Plain office room"}],
    }
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_001",
                "order": 1,
                "beat_id": "B01",
                "scene_id": "SC01",
                "chapter_id": "CH01",
                "location": "LOC_ROOM",
                "characters_present": ["CHAR_A", "CHAR_B"],
                "primary_character_id": "CHAR_B",
                "framing": "Medium Wide Shot",
                "camera_angle": "35mm angle",
                "gaze": "looking screen-right",  # BUG: CHAR_B is on screen-right looking screen-right!
                "first_frame_path": str(kf_p),
                "blocking": {
                    "present": ["CHAR_A", "CHAR_B"],
                    "in_frame": ["CHAR_B"],  # BUG: Solo Medium Wide Shot in a 2-person room!
                    "marks": {"CHAR_A": {"side": "left", "depth": "front"}, "CHAR_B": {"side": "right", "depth": "front"}},
                },
                "compiled_prompt": (
                    "Image 1 is the exact first frame of the shot, Medium Wide Shot. "
                    "Locked-off static tripod shot of exactly 6 seconds, in exactly 16:9 aspect ratio. "
                    "Hands stay naturally out of frame. No on-screen text, subtitles, watermarks."
                ),
            }
        ]
    }
    (pdir / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (pdir / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    rc = muse_cli.cmd_preflight(argparse.Namespace(project_dir=str(pdir), no_srt_gate=True, strict_face=False, no_strict_face=True))
    out = json.loads((pdir / "preflight_report.json").read_text(encoding="utf-8"))
    assert rc == 1
    err_blob = " ".join(str(e.get("error") or "") for e in out["errors"])
    assert "SPATIAL_EYELINE_POLARITY_CONFLICT" in err_blob
    assert "SPATIAL_SOLO_WIDE_IN_GROUP_SCENE" in err_blob


def test_pilot_lessons_three_person_env_pan_and_twoshot_inframe_anchor() -> None:
    """Regression from 3-min live Muse pilot:
    1) `env_pan_to_subject_reveal` in a 3-person scene keeps all 3 cast in `in_frame` (no teleport hard-cut).
    2) A 2-person `Two-Shot` in a 3-person scene uses `Z-depth spatial staging` between the 2 in-frame actors
       rather than ordering actor 1 to look at the off-frame 3rd bystander.
    """
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Walter sits quietly across from Gavin.",
        },
        {
            "beat_id": "B02",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "location": "LOC_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_CLAIRE", "CHAR_ORTIZ"],
            "audio_mode": "SILENT_ACTION",
            "dialogue": "",
            "action_summary": "Dr. Samuel Ortiz reviews the green binder at the counter while Claire and Miriam stand nearby.",
        },
        {
            "beat_id": "B03",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "location": "LOC_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_CLAIRE",
            "speaker": "Claire Vance",
            "addressee": "CHAR_MIRIAM",
            "audio_mode": "NATIVE_DIALOGUE",
            "dialogue": "Permanent Charge Nurse clears Monday, Miriam.",
            "action_summary": "They face a tense standoff across the counter.",
        },
    ]
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_CLAIRE": "Claire",
        "CHAR_ORTIZ": "Dr. Ortiz",
    }
    cam_v2.plan_cinematic_coverage(beats, char_names=char_names)

    # S02 opener (sc_num=1 -> env_pan_to_subject_reveal) keeps all 3 cast in frame
    assert beats[1]["shot_craft"] == "env_pan_to_subject_reveal"
    assert set(beats[1]["blocking"]["in_frame"]) == {"CHAR_MIRIAM", "CHAR_CLAIRE", "CHAR_ORTIZ"}

    # B03 profile_two_shot_standoff has 2 in_frame + 1 off_frame -> Z-depth spatial staging, NOT "angled toward Dr. Ortiz off-screen"
    assert beats[2]["shot_craft"] == "profile_two_shot_standoff"
    sa = beats[2]["blocking"]["spatial_anchor"]
    assert sa.startswith("Z-depth spatial staging:")
    assert "Off-frame cast stays out of frame: Dr. Ortiz" in sa
    assert "keeps eyeline angled toward Dr. Ortiz" not in sa

