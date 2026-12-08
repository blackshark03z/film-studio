"""Unit & integration tests for 2-Bank Floorplan, Presence Lifecycle, Bank-Scoped Plates, and Sequence Continuity Gate."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from muse_studio.core import cinema_staging_v2 as cs2
from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import scene_row_review as srr
from muse_studio.core import sequence_continuity as seq
from muse_studio.core.film_qc_engine import FilmQCEngine
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _four_person_hospital_bible() -> Dict[str, Any]:
    return {
        "project_title": "Four-Person Sequence Continuity Test",
        "world_rules": {
            "visual_style": "cinematic photorealistic 35mm film",
            "cinematic_camera_v2": True,
            "spatial_continuity_v1": True,
            "live_action_grammar_v1": True,
            "editorial_continuity_v5": True,
            "camera_stabilize_v1": True,
            "blocking_v1": True,
            "scene_axis_v1": True,
            "pair_side_v1": True,
            "causal_state_v1": True,
            "cinema_staging_v2": True,
            "sequence_continuity_v1": True,
        },
        "characters": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "anchor_image": "CHAR_WALTER.png",
                "axis_gaze": "looking screen-left",
                "look_verbatim": "78-year-old Black American man with close-cropped white hair, gold-rimmed glasses, oatmeal cardigan.",
                "wardrobe_by_chapter": {"CH01": "Heather-oatmeal buttoned cardigan over light-blue shirt"},
            },
            {
                "id": "CHAR_GAVIN",
                "name": "Gavin Mercer",
                "anchor_image": "CHAR_GAVIN.png",
                "axis_gaze": "looking screen-right",
                "look_verbatim": "41-year-old Black American man with faded haircut and goatee, camel wool topcoat.",
                "wardrobe_by_chapter": {"CH01": "Camel wool topcoat over black merino turtleneck"},
            },
            {
                "id": "CHAR_CLAIRE",
                "name": "Claire Vance",
                "anchor_image": "CHAR_CLAIRE.png",
                "axis_gaze": "looking screen-right",
                "look_verbatim": "38-year-old white American woman with blonde bob, burgundy tailored blazer.",
                "wardrobe_by_chapter": {"CH01": "Burgundy tailored blazer over ivory blouse"},
            },
            {
                "id": "CHAR_MIRIAM",
                "name": "Miriam Hollis",
                "anchor_image": "CHAR_MIRIAM.png",
                "axis_gaze": "looking screen-left",
                "look_verbatim": "49-year-old Black American woman with salt-and-pepper twists in a low bun, navy nursing scrubs.",
                "wardrobe_by_chapter": {"CH01": "Deep-navy V-neck nursing scrubs"},
            },
        ],
        "locations": [
            {
                "id": "LOC_ROOM_214",
                "name": "Rehab Room 214 — Night",
                "look_verbatim": "Post-acute rehab room with oak headboard, padded high-back armchair beside rolling tray, dark rainy window.",
                "lighting_mood": "warm amber bedside lamp at 10:45 PM night",
                "set_facts": [
                    "Corridor doorway and oak headboard stand on screen-left",
                    "Padded high-back rehab armchair sits on screen-right beside window",
                ],
            }
        ],
        "props_ledger": [],
    }


def _four_person_lifecycle_beats() -> List[Dict[str, Any]]:
    return [
        {
            "beat_id": "B001",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE", "CHAR_MIRIAM"],
            "action_summary": (
                "At 10:45 PM, amber bedside light falls across Walter Mercer upright in his rehab armchair while "
                "Gavin Mercer leans over the rolling tray beside a blue transfer packet. Miriam Hollis steps cleanly "
                "through the doorway past Claire Vance."
            ),
            "dialogue": "",
        },
        {
            "beat_id": "B002",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_GAVIN", "CHAR_WALTER", "CHAR_CLAIRE"],
            "speaker": "Gavin Mercer",
            "speaker_id": "CHAR_GAVIN",
            "addressee": "CHAR_WALTER",
            "dialogue": "Sign tonight, Uncle Walt, and the van moves you at seven.",
            "action_summary": "Gavin taps beside the blue packet.",
        },
        {
            "beat_id": "B003",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN"],
            "speaker": "Walter Mercer",
            "speaker_id": "CHAR_WALTER",
            "addressee": "CHAR_GAVIN",
            "dialogue": "My head is clear, Gavin. My house isn't for sale.",
            "action_summary": "Walter sits upright in his rehab armchair and meets Gavin's stare.",
            "is_scene_turn": True,
        },
        {
            "beat_id": "B004",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_MIRIAM", "CHAR_GAVIN", "CHAR_WALTER", "CHAR_CLAIRE"],
            "speaker": "Miriam Hollis",
            "speaker_id": "CHAR_MIRIAM",
            "addressee": "CHAR_GAVIN",
            "dialogue": "Visiting hours ended at nine, Gavin. No midnight signatures here.",
            "action_summary": "Miriam stands beside Walter's armchair.",
        },
        {
            "beat_id": "B005",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_CLAIRE", "CHAR_MIRIAM", "CHAR_GAVIN"],
            "speaker": "Claire Vance",
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_MIRIAM",
            "dialogue": "I approved late family paperwork, Miriam. Bed 214 clears at seven.",
            "action_summary": "Claire faces Miriam across the room.",
        },
        {
            "beat_id": "B006",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_MIRIAM", "CHAR_CLAIRE", "CHAR_WALTER"],
            "speaker": "Miriam Hollis",
            "speaker_id": "CHAR_MIRIAM",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "Mr. Mercer just refused. Resident rights hold until morning rounds.",
            "action_summary": "Miriam answers evenly beside Walter's armchair.",
        },
        {
            "beat_id": "B010",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_GAVIN", "CHAR_CLAIRE", "CHAR_MIRIAM"],
            "speaker": "Gavin Mercer",
            "speaker_id": "CHAR_GAVIN",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "Claire, we had a seven A.M. transport booked.",
            "action_summary": "Gavin buttons his camel topcoat at the threshold and pauses beside Claire.",
        },
        {
            "beat_id": "B011",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_CLAIRE", "CHAR_MIRIAM"],
            "speaker": "Claire Vance",
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_MIRIAM",
            "dialogue": "Step out to the station when you finish vitals.",
            "action_summary": "Claire lingers one beat inside the doorway before stepping into the corridor.",
        },
        {
            "beat_id": "B012",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_MIRIAM", "CHAR_WALTER"],
            "audio_mode": "NATIVE_OFFSCREEN_VO",
            "offscreen_narrator": True,
            "speaker": "OFFSCREEN_NARRATOR",
            "speaker_id": "NARRATOR",
            "dialogue": "On Wing B, most pressure arrived after visiting hours.",
            "voiceover_text": "On Wing B, most pressure arrived after visiting hours.",
            "action_summary": "Alone in the warm amber glow of Room 214, Miriam stands quietly beside Walter's armchair.",
        },
    ]


def test_four_person_scene_compiles_with_motivated_entrance_exit_2bank_plates_and_zero_continuity_defects(tmp_path: Path) -> None:
    import numpy as np
    from PIL import Image

    proj = tmp_path / "proj"
    dirs = KeyframeComposer.ensure_asset_dirs(proj)
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_CLAIRE": "Claire",
        "CHAR_MIRIAM": "Miriam",
    }
    rng = np.random.default_rng(42)
    for cid in char_names:
        arr = rng.integers(40, 210, size=(360, 640, 3), dtype=np.uint8)
        Image.fromarray(arr, mode="RGB").save(dirs["anchors"] / f"{cid}.png")
    master_arr = rng.integers(35, 195, size=(720, 1280, 3), dtype=np.uint8)
    Image.fromarray(master_arr, mode="RGB").save(dirs["setups"] / "LOC_ROOM_214__master_plate.png")

    bible = _four_person_hospital_bible()
    beats = _four_person_lifecycle_beats()

    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    shots = manifest["shots"]

    # 1. Zero sequence continuity, cinema_staging_v2, and preflight QC violations
    assert seq.audit_sequence_continuity(shots, bible) == []
    assert cs2.audit_cinema_staging_v2(shots, bible) == []
    ok_pf, pf_findings = FilmQCEngine.validate_manifest_preflight(manifest, bible)
    assert ok_pf, f"Unexpected preflight findings: {pf_findings}"

    # 2. Opening shot frames exactly the 3 initial room occupants (`Walter`, `Gavin`, `Claire`);
    #    `Miriam` enters via a dedicated `character_entrance` shot BEFORE her first spoken beat `B004`!
    assert "CHAR_MIRIAM" not in shots[0]["blocking"]["in_frame"]
    assert set(shots[0]["blocking"]["in_frame"]) == {"CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"}
    ent_shots = [s for s in shots if s.get("continuity_role") == "character_entrance"]
    assert len(ent_shots) == 1
    assert ent_shots[0]["blocking"]["in_frame"] == ["CHAR_MIRIAM"]
    ent_idx = shots.index(ent_shots[0])
    b004_idx = next(i for i, s in enumerate(shots) if s.get("beat_id") == "B004")
    assert ent_idx < b004_idx

    # 3. During the 4-person room confrontation (`B004..B011`), NO shot uses the full-room `master` plate,
    #    and Claire's B005 shot frames the `[Gavin, Claire]` bank on `side_left` (never exposing Walter's empty armchair)!
    b005_shot = next(s for s in shots if s.get("beat_id") == "B005")
    assert set(b005_shot["blocking"]["in_frame"]) == {"CHAR_GAVIN", "CHAR_CLAIRE"}
    assert b005_shot["blocking"]["same_bank_cluster"] is True
    assert b005_shot["blocking"]["plate"] == "side_left"

    b004_shot = next(s for s in shots if s.get("beat_id") == "B004")
    assert set(b004_shot["blocking"]["in_frame"]) == {"CHAR_MIRIAM", "CHAR_WALTER"}
    assert b004_shot["blocking"]["same_bank_cluster"] is True
    assert b004_shot["blocking"]["plate"] == "side_right"

    # 4. Departing characters (`Claire` and `Gavin`) get an explicit `character_exit` shot BEFORE `B012` ("Alone in Room 214...")
    ext_shots = [s for s in shots if s.get("continuity_role") == "character_exit"]
    assert len(ext_shots) == 1
    assert set(ext_shots[0]["blocking"]["exits"]) == {"CHAR_CLAIRE", "CHAR_GAVIN"}
    ext_idx = shots.index(ext_shots[0])
    b012_idx = next(i for i, s in enumerate(shots) if s.get("beat_id") == "B012")
    assert ext_idx < b012_idx

    # 5. KeyframeComposer renders `same_bank_cluster` with side-by-side same-eyeline composition and bank-zone lock,
    #    while `character_entrance` / `character_exit` isolate the doorway/corridor threshold with zero room furniture plate!
    planned_kfs = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    kf_by_key = {item.kf_id: item for item in planned_kfs}
    b005_kf = kf_by_key[b005_shot["keyframe_key"]]
    assert "Same-bank two-person cinema composition" in b005_kf.prompt
    assert "do NOT face each other" in b005_kf.prompt
    assert "Bank-zone spatial lock:" in b005_kf.prompt
    assert any("__side_left_" in Path(r).name for r in b005_kf.reference_images)

    ent_kf = kf_by_key[ent_shots[0]["keyframe_key"]]
    ext_kf = kf_by_key[ext_shots[0]["keyframe_key"]]
    for th_kf in (ent_kf, ext_kf):
        assert not any("plate.png" in Path(r).name for r in th_kf.reference_images)
        assert "rehab armchair" not in th_kf.prompt.lower()
        assert "foreground back shoulder" not in th_kf.prompt.lower()
    assert "three-quarter rear-side departure profile" in ext_kf.prompt.lower()
    assert "open three-quarter facial clarity" not in ext_kf.prompt.lower()
    assert "zero lanyards, straps, or id badges" in ext_kf.prompt.lower()

    # 6. Video prompts on single-bank & exit shots NEVER leak physical descriptions of off-frame characters
    assert "78-year-old" not in b005_shot["compiled_prompt"].lower()
    assert "78-year-old" not in ext_shots[0]["compiled_prompt"].lower()
    assert "off-frame cast stays out of frame:" not in b005_shot["compiled_prompt"].lower()


def test_sequence_continuity_gate_catches_foreground_swap_unmotivated_teleport_and_empty_master_plate() -> None:
    bible = _four_person_hospital_bible()
    bad_shots = [
        {
            "shot_id": "SHOT_001",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "framing": "Wide Shot",
            "canonical_setup_slot": "MASTER3",
            "primary_character_id": "CHAR_WALTER",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
            "blocking": {
                "tier": "wide",
                "plate": "master",
                "present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
                "in_frame": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
                "marks": {
                    "CHAR_GAVIN": {"side": "left"},
                    "CHAR_CLAIRE": {"side": "right"},
                    "CHAR_WALTER": {"side": "right"},
                },
                "screen_positions": {
                    "CHAR_GAVIN": "screen-left",
                    "CHAR_CLAIRE": "screen-right",
                    "CHAR_WALTER": "screen-right",
                },
            },
        },
        # Defect 1 & 2: Miriam appears unmotivated (`SEQ_UNMOTIVATED_ENTRANCE`) AND empty `master` plate is used while Walter is off-frame!
        {
            "shot_id": "SHOT_002",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "framing": "Over-the-Shoulder",
            "canonical_setup_slot": "OTS_CLAIRE_OVER_GAVIN",
            "primary_character_id": "CHAR_CLAIRE",
            "ots_shoulder_cid": "CHAR_GAVIN",
            "characters_present": ["CHAR_CLAIRE", "CHAR_GAVIN"],
            "extra_refs": ["D:/proj/assets/anchors/CHAR_GAVIN.png"],
            "blocking": {
                "tier": "ots",
                "plate": "master",
                "present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
                "in_frame": ["CHAR_CLAIRE", "CHAR_GAVIN"],
                "ots_shoulder_cid": "CHAR_GAVIN",
                "marks": {"CHAR_GAVIN": {"side": "left"}, "CHAR_CLAIRE": {"side": "right"}},
                "screen_positions": {"CHAR_GAVIN": "screen-left", "CHAR_CLAIRE": "screen-right"},
            },
        },
        # Defect 3: Foreground-swap jump cut! Claire stays right, Gavin on left swaps directly into unentered Miriam on left!
        {
            "shot_id": "SHOT_003",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "framing": "Over-the-Shoulder",
            "canonical_setup_slot": "OTS_CLAIRE_OVER_MIRIAM",
            "primary_character_id": "CHAR_CLAIRE",
            "ots_shoulder_cid": "CHAR_MIRIAM",
            "characters_present": ["CHAR_CLAIRE", "CHAR_MIRIAM"],
            "blocking": {
                "tier": "ots",
                "plate": "side_right",
                "present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE", "CHAR_MIRIAM"],
                "in_frame": ["CHAR_CLAIRE", "CHAR_MIRIAM"],
                "ots_shoulder_cid": "CHAR_MIRIAM",
                "marks": {"CHAR_MIRIAM": {"side": "left"}, "CHAR_CLAIRE": {"side": "right"}},
                "screen_positions": {"CHAR_MIRIAM": "screen-left", "CHAR_CLAIRE": "screen-right"},
            },
        },
        # Defect 4: Unmotivated disappearance into "Alone in Room 214..." with no exit shot for Claire & Gavin!
        {
            "shot_id": "SHOT_004",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_ROOM_214",
            "framing": "Wide Shot",
            "canonical_setup_slot": "TWO_MIRIAM_WALTER",
            "primary_character_id": "CHAR_MIRIAM",
            "characters_present": ["CHAR_MIRIAM", "CHAR_WALTER"],
            "action_summary": "Alone in Room 214, Miriam stands quietly beside Walter.",
            "blocking": {
                "tier": "wide",
                "plate": "side_right",
                "present": ["CHAR_MIRIAM", "CHAR_WALTER"],
                "in_frame": ["CHAR_MIRIAM", "CHAR_WALTER"],
                "marks": {"CHAR_MIRIAM": {"side": "right"}, "CHAR_WALTER": {"side": "right"}},
            },
        },
    ]

    findings = seq.audit_sequence_continuity(bad_shots, bible)
    codes = {f["code"] for f in findings}
    assert "SEQ_EMPTY_MASTER_PLATE_BEHIND_OCCUPIED_ROOM" in codes
    assert "SEQ_OTS_FRONTAL_REF_OR_LOOK_LEAK" in codes
    assert "SEQ_UNMOTIVATED_ENTRANCE" in codes
    assert "SEQ_FOREGROUND_SWAP_JUMPCUT" in codes
    assert "SEQ_UNMOTIVATED_DISAPPEARANCE" in codes

    # Also verify scene_row_review.pair_facts exposes transition_issues on SHOT_002 -> SHOT_003
    pf = srr.pair_facts(bad_shots[1], bad_shots[2])
    assert any("SEQ_FOREGROUND_SWAP_JUMPCUT" in x for x in pf.get("transition_issues", []))


def test_master_anchored_crops_doorway_side_85mm_bokeh_and_open_plan_station_locks(tmp_path: Path) -> None:
    import json
    import numpy as np
    from PIL import Image
    from muse_studio.core import lane_plan

    proj = tmp_path / "proj_v5"
    dirs = KeyframeComposer.ensure_asset_dirs(proj)
    rng = np.random.default_rng(7)

    bible = _four_person_hospital_bible()
    bible["world_rules"]["blank_sign_v1"] = True
    bible["characters"].append(
        {
            "id": "CHAR_ORTIZ",
            "name": "Dr. Samuel Ortiz",
            "anchor_image": "CHAR_ORTIZ.png",
            "axis_gaze": "looking screen-right",
            "look_verbatim": "56-year-old Hispanic physician with glasses, open white clinical coat over green shirt, black stethoscope.",
            "wardrobe_by_chapter": {"CH01": "Open white clinical coat over forest-green shirt"},
        }
    )
    bible["locations"][0]["bank_zone_locks"] = {
        "left": "standing together on the left side of the hospital bed between the left doorway curtain and oak headboard",
        "right": "positioned on the right side of the room beside the padded green armchair and rainy window",
    }
    bible["locations"][0]["bank_setting_overrides"] = {
        "left": (
            "Left half of a quiet hospital room at night showing ONLY the screen-left doorway privacy curtain, "
            "cream wall with mounted call-bell console, warm oak headboard, and left white pillow edge of the hospital bed "
            "(strictly NO armchair and NO rainy window anywhere in frame)"
        ),
        "right": "Right half of a quiet hospital room at night showing the padded green rehab armchair beside the rainy window",
    }
    for c_obj_fw in bible["characters"]:
        if c_obj_fw["id"] == "CHAR_MIRIAM":
            c_obj_fw["wardrobe_by_chapter"] = {"CH01": "Teal clinical scrubs over gray long-sleeve tee, and dark navy supportive nursing clogs"}
    bible["locations"].append(
        {
            "id": "LOC_NURSES_STATION",
            "name": "Wing B Curved Night Nurses' Station",
            "environment_type": "interior",
            "look_verbatim": (
                "Curved maple-and-slate nursing counter under soft recessed night lighting, green Medication Administration "
                "Record binders, round wall clock, glass-doored Resident Property Cabinet B along the rear alcove wall."
            ),
            "lighting_mood": "soft recessed night-shift lighting at 11:05 PM",
            "set_facts": [
                "Forest-green binder chart rack and curved rear alcove stand on screen-left",
                "Right counter wing with dual brass desk lamps and tall rainy night windows stands on screen-right",
            ],
            "bank_zone_locks": {
                "left": "standing BEHIND the inner staff workspace side of the curved counter in front of the green binder rack",
                "right": "standing OUTSIDE on the front visitor corridor side of the right counter wing",
            },
            "bank_setting_overrides": {
                "left": (
                    "Left inner staff wing of a curved maple-and-slate night nursing counter with forest-green chart binders "
                    "on a three-tier rack and smooth gray-wood curved rear alcove (strictly NO wall clock and NO glass cabinet in this left half)"
                ),
                "right": "Right outer visitor wing of a curved maple-and-slate night nursing counter with dual brass desk lamps",
            },
        }
    )

    for c_obj in bible["characters"]:
        arr = rng.integers(35, 215, size=(360, 640, 3), dtype=np.uint8)
        Image.fromarray(arr, mode="RGB").save(dirs["anchors"] / c_obj["anchor_image"])
    for loc_id in ("LOC_ROOM_214", "LOC_NURSES_STATION"):
        m_arr = rng.integers(30, 190, size=(720, 1280, 3), dtype=np.uint8)
        Image.fromarray(m_arr, mode="RGB").save(dirs["setups"] / f"{loc_id}__master_plate.png")

    beats = _four_person_lifecycle_beats() + [
        {
            "beat_id": "B013",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "action_summary": "At the curved night nurses' station, Miriam and Dr. Ortiz face Claire across the counter.",
            "dialogue": "",
        },
        {
            "beat_id": "B014",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_CLAIRE", "CHAR_MIRIAM", "CHAR_ORTIZ"],
            "speaker": "Claire Vance",
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_ORTIZ",
            "dialogue": "Bed 214 is scheduled for morning discharge, Doctor.",
            "action_summary": "Claire addresses Dr. Ortiz across the counter.",
        },
        {
            "beat_id": "B015",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": [],
            "framing": "Static Prop Insert",
            "dialogue": "",
            "opening_state": "A hard-sided forest-green clinical binder lies open flat on the dark slate countertop under warm desk light.",
            "action_summary": "Static prop insert of the open forest-green clinical binder resting flat on the slate counter.",
        },
        {
            "beat_id": "B016",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_ORTIZ", "CHAR_MIRIAM", "CHAR_CLAIRE"],
            "speaker": "Dr. Samuel Ortiz",
            "speaker_id": "CHAR_ORTIZ",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "Not without a daytime bedside capacity check.",
            "action_summary": "Dr. Ortiz answers beside Miriam behind the counter.",
            "is_scene_turn": True,
        },
        {
            "beat_id": "B018",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_ORTIZ", "CHAR_MIRIAM", "CHAR_CLAIRE"],
            "speaker": "Dr. Samuel Ortiz",
            "speaker_id": "CHAR_ORTIZ",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "I am placing a clinical hold until seven.",
            "action_summary": "Dr. Ortiz logs the hold before walking toward the corridor.",
            "scene_events": [{"type": "exit", "character_id": "CHAR_ORTIZ"}],
        },
        {
            "beat_id": "B021",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_CLAIRE"],
            "speaker": "Miriam Hollis",
            "speaker_id": "CHAR_MIRIAM",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "The hold stands in the chart, Claire.",
            "action_summary": "Miriam faces Claire across the counter.",
            "scene_events": [{"type": "exit", "character_id": "CHAR_CLAIRE"}],
        },
        {
            "beat_id": "B023",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM"],
            "audio_mode": "HYBRID_VO",
            "offscreen_narrator": True,
            "speaker": "OFFSCREEN_NARRATOR",
            "speaker_id": "NARRATOR",
            "dialogue": "A quiet discrepancy lingered in the packet.",
            "voiceover_text": "A quiet discrepancy lingered in the packet.",
            "action_summary": "Alone at the station, Miriam stands behind the counter.",
        },
        {
            "beat_id": "B024",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM"],
            "dialogue": "",
            "action_summary": "Miriam remains quiet behind the left counter wing.",
        },
    ]

    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_CLAIRE": "Claire",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_ORTIZ": "Dr. Ortiz",
    }
    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    shots = manifest["shots"]
    (proj / "story_bible.json").write_text(json.dumps(bible, indent=2), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # 1. Miriam's entrance in Room 214 aligns to the room's screen-left doorway (`looking screen-right`)
    s01_ent = next(s for s in shots if s.get("scene_id") == "S01" and s.get("continuity_role") == "character_entrance")
    assert s01_ent["blocking"]["door_side"] == "left"
    assert s01_ent["gaze"] == "looking screen-right"

    # 2. Any 1-person punch-in on a 2-ally bank (e.g. Claire B011 parting line or Ortiz B018 after B016_RX) uses 85mm tight_closeup bokeh (`plate == "detail"`), never a waist-up 1-person room single!
    b011_shot = next(s for s in shots if s.get("beat_id") == "B011")
    assert b011_shot["continuity_role"] == "tight_closeup"
    assert b011_shot["framing"] == "Close-up"
    assert b011_shot["lens_mm"] == 85
    assert b011_shot["blocking"]["plate"] == "detail"

    # 3. Open-plan station exits (`S02`) set `open_plan_corridor = True` and forbid wooden bedroom doors & exterior rainy windows
    s02_exits = [s for s in shots if s.get("scene_id") == "S02" and s.get("continuity_role") == "character_exit"]
    assert len(s02_exits) >= 1
    for ex_s in s02_exits:
        assert ex_s["blocking"]["open_plan_corridor"] is True
        assert "windowless interior" in ex_s["compiled_prompt"].lower()
        assert "rain-washed" not in ex_s["compiled_prompt"].lower()

    # 4. Before Master KFs exist on disk, child bank stills use `0.50` non-overlapping bank plates (`_b50_`)!
    lane_plan.plan(proj, ("scenes",), allow_staging=True)
    s01_master_sid = shots[0]["shot_id"]
    assert s01_ent["blocking"]["enter_side"] == {"CHAR_MIRIAM": "left"}

    kfs_wave1a = {it.kf_id: it for it in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)}
    b002_shot = next(s for s in shots if s.get("beat_id") == "B002")
    assert any("__side_left_b50_" in Path(r).name for r in kfs_wave1a[b002_shot["keyframe_key"]].reference_images)

    # 5. Once `KF_<s01_master>` and `KF_<s02_master>` exist on disk, re-planning promotes eligible child stills to
    #    `0.50` populated Master-Anchored Bank Crops (`S01__master_anchor_left_b50_...`), while post-departure `B021`
    #    (where Ortiz left Bank L) falls back to empty `LOC_NURSES_STATION__side_left_b50_` + counter-side zone locks!
    s02_master_sid = next(s["shot_id"] for s in shots if s.get("scene_id") == "S02" and s.get("continuity_role") == "scene_establish")
    for m_sid_p in (s01_master_sid, s02_master_sid):
        pop_arr = rng.integers(45, 225, size=(720, 1280, 3), dtype=np.uint8)
        Image.fromarray(pop_arr, mode="RGB").save(dirs["setups"] / f"KF_{m_sid_p}.png")

    kfs_wave1b = {it.kf_id: it for it in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)}
    # Master's own prompt/refs NEVER self-condition on `KF_<master>.png` (preserving digest stability!)
    s01_master_key = shots[0]["keyframe_key"]
    assert kfs_wave1b[s01_master_key].prompt == kfs_wave1a[s01_master_key].prompt
    assert [Path(r).name for r in kfs_wave1b[s01_master_key].reference_images] == [
        Path(r).name for r in kfs_wave1a[s01_master_key].reference_images
    ]

    # Child `B002` (`[Gavin, Claire]` on S01 Bank L) now attaches `S01__master_anchor_left_b50_...`!
    b002_kf_1b = kfs_wave1b[b002_shot["keyframe_key"]]
    assert any("S01__master_anchor_left_b50_" in Path(r).name for r in b002_kf_1b.reference_images)
    assert "Master-shot spatial & wardrobe lock:" in b002_kf_1b.prompt

    # Post-departure `B021` (`Miriam` OTS over `Claire` after `Ortiz` exited Bank L) does NOT attach `S02__master_anchor_left`
    # (which had Ortiz!), falling back to empty `_b50_` bank plate + both counter-side `bank_zone_locks`!
    b021_shot = next(s for s in shots if s.get("beat_id") == "B021")
    b021_kf = kfs_wave1b[b021_shot["keyframe_key"]]
    assert not any("S02__master_anchor_left" in Path(r).name for r in b021_kf.reference_images)
    assert any("LOC_NURSES_STATION__side_left_b50_" in Path(r).name for r in b021_kf.reference_images)
    assert "standing BEHIND the inner staff workspace side" in b021_kf.prompt
    assert "standing OUTSIDE on the front visitor corridor side" in b021_kf.prompt

    # 6. `bank_setting_overrides` suppress opposite-bank armchairs/clocks on `side_left` child stills while leaving wide Masters untouched!
    assert "armchair" in kfs_wave1a[s01_master_key].prompt.lower()
    assert "strictly no armchair" in b002_kf_1b.prompt.lower()
    assert "padded high-back" not in b002_kf_1b.prompt.lower()
    b023_shot = next(s for s in shots if s.get("beat_id") == "B023")
    b023_kf = kfs_wave1b[b023_shot["keyframe_key"]]
    assert "strictly no wall clock" in b023_kf.prompt.lower()
    assert "nursing clogs" not in b023_kf.prompt.lower()
    assert "nursing clogs" in kfs_wave1a[shots[next(i for i, s in enumerate(shots) if s["shot_id"] == s02_master_sid)]["keyframe_key"]].prompt.lower()

    # 7. Threshold entrance still (`s01_ent`) suppresses `rain-washed night glass` tod_lock; Static Prop Insert (`B015`) routes through `authored_insert`!
    s01_ent_kf = kfs_wave1b[s01_ent["keyframe_key"]]
    assert "rain-washed night glass" not in s01_ent_kf.prompt.lower()
    assert "indoor night corridor lighting lock:" in s01_ent_kf.prompt.lower()
    b015_shot = next(s for s in shots if s.get("beat_id") == "B015")
    b015_kf = kfs_wave1b[b015_shot["keyframe_key"]]
    assert "extreme close-up insert:" in b015_kf.prompt.lower()
    assert "an empty scene:" not in b015_kf.prompt.lower()
    assert "forest-green clinical binder" in b015_kf.prompt.lower()
    assert "rain-washed" not in b015_kf.prompt.lower()

    # 8. Video `compiled_prompt` also honors `bank_setting_overrides`, `Nighttime exposure lock`, macro prop insert isolation, and closed-mouth `HYBRID_VO`!
    assert "strictly no armchair" in b002_shot["compiled_prompt"].lower()
    assert "nighttime exposure lock:" in b002_shot["compiled_prompt"].lower()
    assert "zero camera zoom-out" in b015_shot["compiled_prompt"].lower()
    assert "glass-doored" not in b015_shot["compiled_prompt"].lower()
    assert "any mouth movement" not in b023_shot["compiled_prompt"].lower()
    assert "zero mouth opening" in b023_shot["compiled_prompt"].lower()

    # `Resident Property Cabinet B` title-case label is scrubbed from prompts under `blank_sign_v1`
    b023_shot = next(s for s in shots if s.get("beat_id") == "B023")
    b023_kf = kfs_wave1b[b023_shot["keyframe_key"]]
    assert "Resident Property Cabinet B" not in b023_kf.prompt
    assert "Resident Property Cabinet B" not in b023_shot["compiled_prompt"]

    # Tight 85mm CU attaches zero room plate
    b011_kf = kfs_wave1b[b011_shot["keyframe_key"]]
    assert not any("plate.png" in Path(r).name for r in b011_kf.reference_images)
