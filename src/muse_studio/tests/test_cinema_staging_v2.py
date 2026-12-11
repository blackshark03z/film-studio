"""Unit & integration tests for `cinema_staging_v2` (zero-zoom, prop-at-rest, K2 3-plane ensemble, OTS hair/night locks, Shot/Reverse-Shot)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from muse_studio.core import cinema_staging_v2 as cs2
from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import spatial_continuity as sp
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _sample_bible() -> Dict[str, Any]:
    return {
        "project_title": "K2 Hospital Drama Test",
        "world_rules": {
            "visual_style": "cinematic photorealistic 35mm film",
            "cinematic_camera_v2": True,
            "spatial_continuity_v1": True,
            "live_action_grammar_v1": True,
            "genre_directing_v1": True,
            "editorial_continuity_v5": True,
            "camera_stabilize_v1": True,
            "blocking_v1": True,
            "causal_state_v1": True,
            "cinema_staging_v2": True,
        },
        "characters": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "anchor_image": "CHAR_WALTER.png",
                "look_verbatim": "78-year-old dignified Black American man with close-cropped white hair, gold-rimmed glasses, oatmeal cardigan.",
                "wardrobe_by_chapter": {"CH01": "Heather-oatmeal buttoned cardigan over light-blue shirt, charcoal trousers"},
            },
            {
                "id": "CHAR_GAVIN",
                "name": "Gavin Mercer",
                "anchor_image": "CHAR_GAVIN.png",
                "look_verbatim": "41-year-old trim Black American man with sharp faded haircut and goatee, camel wool topcoat.",
                "wardrobe_by_chapter": {"CH01": "Camel wool topcoat over black merino turtleneck, charcoal slacks"},
            },
            {
                "id": "CHAR_MIRIAM",
                "name": "Miriam Hollis",
                "anchor_image": "CHAR_MIRIAM.png",
                "look_verbatim": "49-year-old Black American woman with neat salt-and-pepper twists gathered into a low scrub bun, deep-navy nursing scrubs.",
                "wardrobe_by_chapter": {"CH01": "Deep-navy V-neck nursing scrubs over heather-gray underscrub, white sneakers"},
            },
            {
                "id": "CHAR_CLAIRE",
                "name": "Claire Vance",
                "anchor_image": "CHAR_CLAIRE.png",
                "look_verbatim": "38-year-old white American woman with shoulder-length blonde bob, burgundy tailored blazer.",
                "wardrobe_by_chapter": {"CH01": "Burgundy tailored blazer over ivory blouse, black pencil skirt"},
            },
        ],
        "locations": [
            {
                "id": "LOC_ROOM_214",
                "name": "Sycamore Ridge Rehab Room 214 — Night",
                "look_verbatim": "Post-acute rehab room with warm oak headboard, hospital bed, padded high-back rehab armchair beside overbed rolling tray, rain-washed window.",
                "lighting_mood": "warm amber bedside lamp at 10:45 PM night",
                "set_facts": [
                    "Hospital bed stands along screen-left wall",
                    "Padded high-back rehab armchair sits on screen-right beside window",
                ],
            }
        ],
        "props_ledger": [
            {
                "id": "PROP_PACKET",
                "name": "Blue Transfer Packet",
                "visual_description": "Blue three-page transfer packet with yellow signature flags",
                "state_tracking": {
                    "B001": "Laid open on the rolling tray",
                    "B004": "Closed by Miriam and handed back under Gavin's arm",
                },
            }
        ],
    }


def _sample_beats() -> List[Dict[str, Any]]:
    marks = {
        "CHAR_GAVIN": {"side": "left", "depth": "front"},
        "CHAR_MIRIAM": {"side": "left", "depth": "mid"},
        "CHAR_CLAIRE": {"side": "right", "depth": "front"},
        "CHAR_WALTER": {"side": "right", "depth": "mid"},
    }
    cast = ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_MIRIAM", "CHAR_CLAIRE"]
    return [
        {
            "beat_id": "B001",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "scene_cast": cast,
            "action_summary": "At 10:45 PM, amber bedside light falls across Walter Mercer upright in his rehab armchair while Gavin Mercer leans over the rolling tray beside a blue transfer packet.",
            "dialogue": "",
            "blocking": {"marks": marks},
            "dramatic_intensity": 3,
        },
        {
            "beat_id": "B002",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_GAVIN", "CHAR_WALTER"],
            "scene_cast": cast,
            "speaker": "Gavin Mercer",
            "speaker_id": "CHAR_GAVIN",
            "addressee": "CHAR_WALTER",
            "dialogue": "Sign tonight, Uncle Walt, and the van moves you at seven.",
            "action_summary": "Gavin taps beside the blue packet.",
            "blocking": {"marks": marks},
            "dramatic_intensity": 4,
        },
        {
            "beat_id": "B003",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "scene_cast": cast,
            "speaker": "Walter Mercer",
            "speaker_id": "CHAR_WALTER",
            "addressee": "CHAR_GAVIN",
            "dialogue": "My head is clear, Gavin. My house isn't for sale.",
            "action_summary": "Walter holds a scuffed tan leather cardholder against his cardigan.",
            "is_scene_turn": True,
            "blocking": {"marks": marks},
            "dramatic_intensity": 5,
        },
        {
            "beat_id": "B004",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_MIRIAM", "CHAR_CLAIRE"],
            "scene_cast": cast,
            "speaker": "Miriam Hollis",
            "speaker_id": "CHAR_MIRIAM",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "Visiting hours ended at nine. No midnight signatures here.",
            "action_summary": "Miriam steps forward, rolling the tray half a foot back toward the wall. Miriam closes the blue packet on the rolling tray and extends it toward Gavin.",
            "blocking": {"marks": marks},
            "dramatic_intensity": 4,
        },
        {
            "beat_id": "B005",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_CLAIRE", "CHAR_MIRIAM"],
            "scene_cast": cast,
            "speaker": "Claire Vance",
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_MIRIAM",
            "dialogue": "I approved late family paperwork, Miriam. Bed 214 clears at seven.",
            "action_summary": "Claire faces Miriam sharply.",
            "blocking": {"marks": marks},
            "dramatic_intensity": 4,
        },
    ]


def test_compound_while_clause_keeps_walter_seated() -> None:
    txt = "At 10:45 PM, amber bedside light falls across Walter Mercer upright in his rehab armchair while Gavin Mercer leans over the rolling tray."
    w_pos, _ = sp.infer_character_posture_step(txt, "Walter", sp.POSTURE_STANDING)
    g_pos, _ = sp.infer_character_posture_step(txt, "Gavin", sp.POSTURE_STANDING)
    assert w_pos == sp.POSTURE_SEATED
    assert g_pos == sp.POSTURE_LEANING


def test_cinema_staging_v2_eliminates_zoom_locks_props_and_inserts_reverse_reactions(tmp_path: Path) -> None:
    bible = _sample_bible()
    beats = _sample_beats()
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_CLAIRE": "Claire",
    }
    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    shots = manifest["shots"]

    # 1. Zero zoom-in (both native & post) and zero spatial continuity defects
    assert cs2.audit_cinema_staging_v2(shots, bible) == []
    assert sp.audit_spatial_continuity(beats, bible) == []
    for sh in shots:
        assert sh["camera_motion"] == "static"
        assert sh["post_camera_motion"] == "static"
        assert sh.get("subpixel_move") == "static"
        assert sh.get("lock_static_camera") is True
        assert not sh.get("allow_post_zoom")
        assert "dolly push-in" not in sh["compiled_prompt"].lower()
        assert "rolling the tray" not in sh["compiled_prompt"].lower()
        assert "at the start held by" not in sh["compiled_prompt"].lower()

    # 2. Scene opener anchored with 3 characters including seated Walter (never empty room)
    assert len(shots[0]["blocking"]["in_frame"]) == 3
    assert "CHAR_WALTER" in shots[0]["blocking"]["in_frame"]
    assert shots[0]["blocking"]["postures"]["CHAR_WALTER"] == "seated"

    # 3. Crisp 1.8s reverse reaction cut inserted after high-stakes dialogue
    rx_shots = [s for s in shots if s.get("continuity_role") == "reverse_reaction_cut"]
    assert len(rx_shots) >= 1
    assert rx_shots[0]["target_trim_duration_s"] == 1.8

    # 4. Night location plate lock & OTS foreground back-of-head hair/garment lock
    plates = KeyframeComposer.plan_missing_location_plates(bible, tmp_path / "assets/setups", manifest=manifest)
    assert len(plates) == 1
    assert "pitch-dark rain-washed night glass" in plates[0].prompt
    assert "strictly NO daylight" in plates[0].prompt

    miriam_ots_sig = cs2.extract_ots_back_signature(bible["characters"][2], "Deep-navy V-neck nursing scrubs")
    assert "salt-and-pepper twists" in miriam_ots_sig.lower()
    assert "deep-navy v-neck nursing scrubs" in miriam_ots_sig.lower()


def test_seated_character_never_resolves_standing_full_body_turnaround(tmp_path: Path) -> None:
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    fb = anchors / "CHAR_WALTER__full_body.png"
    tq = anchors / "CHAR_WALTER__three_quarter.png"
    fb.write_bytes(b"x" * 20000)
    tq.write_bytes(b"y" * 20000)
    c_info = {
        "id": "CHAR_WALTER",
        "anchor_image": "CHAR_WALTER.png",
        "turnaround_images": {"full_body": str(fb), "three_quarter": str(tq)},
    }
    standing_ref = KeyframeComposer._resolve_character_ref(c_info, "Wide Shot", anchors, cinema_v2=True, posture="standing")
    seated_ref = KeyframeComposer._resolve_character_ref(c_info, "Wide Shot", anchors, cinema_v2=True, posture="seated")
    assert standing_ref == fb
    assert seated_ref == tq


def test_still_continuity_time_lock_ignores_incidental_morning_noun_and_preserves_cs2_canonical_cards() -> None:
    from muse_studio.core import still_continuity as sc

    bible, beats = _sample_bible(), _sample_beats()
    for b in beats:
        b["time_of_day"] = "NIGHT"
    beats[1]["action_summary"] = "Claire gestures toward the morning bed-board schedule mounted behind the counter."
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_CLAIRE": "Claire",
    }
    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)

    locks = sc.time_locks(manifest, bible)
    for sh in manifest["shots"]:
        assert sh.get("time_of_day") == "night"
        assert locks[sh["shot_id"]]["time_of_day"] == "night"
        c = sc.card(sh, bible, locks.get(sh["shot_id"]))
        assert "props" not in c

    # Even without explicit shot time_of_day, an established night scene does not flip on "morning bed-board schedule"
    inferred_shots = [
        {"shot_id": "S1", "order": 1, "scene_id": "S02", "location": "LOC_NS", "action_summary": "Under recessed night lighting at the station."},
        {"shot_id": "S2", "order": 2, "scene_id": "S02", "location": "LOC_NS", "action_summary": "Claire points to the morning bed-board schedule."},
    ]
    inferred_locks = sc.time_locks({"shots": inferred_shots}, {})
    assert inferred_locks["S1"]["time_of_day"] == "night"
    assert inferred_locks["S2"]["time_of_day"] == "night"


def test_ots_reaction_strips_front_face_leak_and_off_frame_cast_and_setting_title() -> None:
    bible, beats = _sample_bible(), _sample_beats()
    beats[1]["action_summary"] = (
        "Gavin nudges the open blue transfer packet closer to Walter's elbow. "
        "Claire stands near the foot of the bed with her burgundy blazer buttoned."
    )
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_CLAIRE": "Claire",
    }
    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)

    for sh in manifest["shots"]:
        cp = sh["compiled_prompt"]
        # Facility title never appears in parentheses where Veo bakes it onto hospital walls
        assert "Setting (Sycamore Ridge" not in cp
        # Off-frame Claire's burgundy blazer never leaks into Gavin/Walter 2-person OTS prompt
        if sh.get("beat_id") == "B002":
            assert "burgundy blazer" not in cp.lower()
            assert "claire stands" not in cp.lower()
        # Silent OTS reaction cut on Gavin over Walter's back shoulder never leaks Walter's glasses/mustache face
        if sh.get("continuity_role") == "reverse_reaction_cut" and sh.get("primary_character_id") == "CHAR_GAVIN":
            assert "gold-rimmed" not in cp.lower()
            assert "foreground back shoulder" in cp.lower()


def test_static_prop_insert_caps_editorial_trim_before_veo_tail_drift_and_preserves_dr_honorific() -> None:
    bible, beats = _sample_bible(), _sample_beats()
    beats.append(
        {
            "beat_id": "B006",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "characters_present": [],
            "scene_cast": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_MIRIAM", "CHAR_CLAIRE"],
            "framing": "Static Prop Insert",
            "cutaway_type": "prop_insert",
            "action_summary": "Open green MAR clinical binder resting untouched on the desk.",
            "dialogue": "",
            "target_trim_duration_s": 5.5,
            "duration_s": 6,
        }
    )
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_CLAIRE": "Claire",
    }
    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    ins_beat = [b for b in beats if b.get("beat_id") == "B006"][0]
    assert ins_beat["target_trim_duration_s"] <= cs2.MAX_STATIC_PROP_INSERT_TRIM_S

    # Ensure honorific "Dr." never splits mid-sentence when sanitizing in-frame video motion
    cleaned = cs2.sanitize_video_action_for_in_frame(
        "Dr. Ortiz holds steady eye contact behind the counter while Claire walks out into the corridor.",
        in_frame=["CHAR_ORTIZ"],
        all_scene_cast=["CHAR_ORTIZ", "CHAR_CLAIRE"],
        bible_char_map={
            "CHAR_ORTIZ": {"name": "Dr. Samuel Ortiz"},
            "CHAR_CLAIRE": {"name": "Claire Vance"},
        },
        char_names={"CHAR_ORTIZ": "Dr. Ortiz", "CHAR_CLAIRE": "Claire"},
        primary_cid="CHAR_ORTIZ",
        postures={"CHAR_ORTIZ": "standing"},
    )
    assert "Dr. Ortiz holds steady eye contact behind the counter" in cleaned
    assert "Claire" not in cleaned


def test_gate_9b_blocks_same_bank_partner_vanish_jumpcut_and_allows_tight_cu():
    """Cutting on the same bank/plate from a 2-shot [Walter, Miriam] to a solo [Walter] at near-identical lens
    (< 1.75x) leaves Miriam's empty mark visible and makes her vanish; stepping to a tight >=85mm CU (>= 1.75x)
    or retaining Miriam as a foreground edge anchor passes cleanly."""
    bible = _sample_bible()
    sh_two = {
        "shot_id": "SHOT_007_CH01",
        "scene_id": "S01",
        "chapter_id": "CH01",
        "location": "LOC_ROOM_214",
        "lens_mm": 50,
        "framing": "Medium Two-Shot",
        "continuity_role": "same_bank_cluster",
        "blocking": {"plate": "side_right", "in_frame": ["CHAR_WALTER", "CHAR_MIRIAM"]},
        "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM"],
        "compiled_prompt": "50mm two-shot on Walter and Miriam.",
    }
    sh_solo_50_bad = {
        "shot_id": "SHOT_008_CH01",
        "scene_id": "S01",
        "chapter_id": "CH01",
        "location": "LOC_ROOM_214",
        "lens_mm": 50,
        "framing": "Medium Shot",
        "continuity_role": "dialogue_single",
        "blocking": {"plate": "side_right", "in_frame": ["CHAR_WALTER"]},
        "characters_present": ["CHAR_WALTER"],
        "compiled_prompt": "50mm medium shot on Walter alone.",
    }
    f_bad = cs2.audit_cinema_staging_v2([sh_two, sh_solo_50_bad], bible)
    assert any(x["code"] == "CS2_SAME_BANK_VANISH_JUMPCUT" for x in f_bad), f_bad

    # Tight 90mm Close-Up (ratio 1.80 >= 1.75) cropping out partner's empty mark -> PASS
    sh_solo_90_ok = {**sh_solo_50_bad, "lens_mm": 90, "framing": "Close-Up"}
    f_ok_cu = cs2.audit_cinema_staging_v2([sh_two, sh_solo_90_ok], bible)
    assert not any(x["code"] == "CS2_SAME_BANK_VANISH_JUMPCUT" for x in f_ok_cu), f_ok_cu

    # Retaining partner as foreground edge co-presence anchor -> PASS
    sh_solo_edge_ok = {
        **sh_solo_50_bad,
        "blocking": {"plate": "side_right", "in_frame": ["CHAR_WALTER"], "edge": ["CHAR_MIRIAM"]},
    }
    f_ok_edge = cs2.audit_cinema_staging_v2([sh_two, sh_solo_edge_ok], bible)
    assert not any(x["code"] == "CS2_SAME_BANK_VANISH_JUMPCUT" for x in f_ok_edge), f_ok_edge



