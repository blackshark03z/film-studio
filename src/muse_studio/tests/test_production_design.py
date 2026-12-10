"""Unit & integration tests for `production_design` + upgraded `cinema_staging_v2` 3D Mise-en-Scene architecture."""
from __future__ import annotations

from pathlib import Path
import numpy as np
from PIL import Image
import pytest

from muse_studio.core import cinema_staging_v2 as cs2
from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import production_design as pd
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from studio_face import readable_insert as ri


def _raw_hospital_bible_and_beats():
    """Minimal raw Content Studio-style StoryIR bible & beats WITHOUT hand-authored overrides (proves general auto-enrichment)."""
    bible = {
        "film_title": "The Tunnel Road Receipt",
        "world_rules": {
            "blocking_v1": True,
            "cinematic_camera_v2": True,
            "cinema_staging_v2": True,
            "sequence_continuity_v1": True,
            "spatial_continuity_v1": True,
            "addressee_v1": True,
            "readable_insert_v1": True,
            "blank_sign_v1": True,
            "insert_still_v1": True,
        },
        "characters": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "role": "Patient — Retired Postal Carrier",
                "anchor_image": "CHAR_WALTER.png",
                "axis_gaze": "looking screen-left",
                "look_verbatim": "78-year-old Black man with silver hair, gold-rimmed glasses, oatmeal cardigan.",
                "wardrobe_by_chapter": {"CH01": "Oatmeal cable-knit cardigan over pale blue shirt"},
            },
            {
                "id": "CHAR_GAVIN",
                "name": "Gavin Mercer",
                "role": "Antagonist — Nephew",
                "anchor_image": "CHAR_GAVIN.png",
                "axis_gaze": "looking screen-right",
                "look_verbatim": "39-year-old Black man with fade haircut, camel wool coat over charcoal turtleneck.",
                "wardrobe_by_chapter": {"CH01": "Camel wool overcoat over charcoal turtleneck"},
            },
            {
                "id": "CHAR_CLAIRE",
                "name": "Claire Vance",
                "role": "Admissions Director",
                "anchor_image": "CHAR_CLAIRE.png",
                "axis_gaze": "looking screen-right",
                "look_verbatim": "44-year-old white woman with blonde bob, burgundy blazer over cream blouse.",
                "wardrobe_by_chapter": {"CH01": "Tailored burgundy blazer over ivory collared blouse"},
            },
            {
                "id": "CHAR_MIRIAM",
                "name": "Miriam Hollis",
                "role": "Charge Nurse — RN",
                "anchor_image": "CHAR_MIRIAM.png",
                "axis_gaze": "looking screen-left",
                "look_verbatim": "46-year-old Black woman with low bun, deep-teal clinical scrubs and stethoscope.",
                "wardrobe_by_chapter": {"CH01": "Deep-teal clinical scrubs with coiled stethoscope"},
            },
            {
                "id": "CHAR_ORTIZ",
                "name": "Dr. Samuel Ortiz",
                "role": "Night Hospitalist — Physician",
                "anchor_image": "CHAR_ORTIZ.png",
                "axis_gaze": "looking screen-right",
                "look_verbatim": "56-year-old Hispanic physician with glasses, open white clinical coat over green shirt.",
                "wardrobe_by_chapter": {"CH01": "Open white clinical coat over forest-green shirt"},
            },
        ],
        "locations": [
            {
                "id": "LOC_ROOM_214",
                "name": "Sycamore Ridge Rehab Room 214",
                "environment_type": "interior",
                "look_verbatim": "Private night-time rehab hospital room with an adjustable hospital bed and high-back armchair by a rain-streaked night window.",
                "lighting_mood": "dim warm amber bedside lamp against dark night rain at 10:50 PM",
                "set_facts": [
                    "Walter sits upright in the high-back rehab armchair with a walker parked within reach.",
                    "The corridor door opens directly onto Wing B fifteen paces from the nurses' station.",
                ],
            },
            {
                "id": "LOC_NURSES_STATION",
                "name": "Wing B Curved Night Nurses' Station",
                "environment_type": "interior",
                "look_verbatim": "Curved maple-and-slate night nursing counter in an interior hospital wing.",
                "lighting_mood": "dimmed night-shift ceiling cove lighting at 11:05 PM",
            },
        ],
        "props_ledger": [
            {
                "id": "PROP_TRANSFER_PACKET",
                "name": "Blue Transfer Packet",
                "kind": "document",
                "look_verbatim": "Open blue clinical transfer packet with yellow signature flags",
                "locations": ["LOC_ROOM_214"],
                "must_show": True,
            },
            {
                "id": "PROP_LEATHER_HOLDER",
                "name": "Tan Leather Postal Cardholder",
                "kind": "object",
                "look_verbatim": "Scuffed tan leather postal cardholder with brass Safe Driver pin",
                "initial_state": "Resting in Walter's hands on his lap",
                "locations": ["LOC_ROOM_214"],
                "must_show": True,
            },
            {
                "id": "PROP_MAR_BINDER",
                "name": "Forest-Green MAR Ring Binder",
                "kind": "binder",
                "look_verbatim": "Hard-sided forest-green Medication Administration Record ring binder",
                "locations": ["LOC_NURSES_STATION"],
                "must_show": True,
            },
        ],
    }

    beats = [
        {
            "beat_id": "B001",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
            "action_summary": "Walter sits upright in the rehab armchair beside the rolling overbed tray while Gavin and Claire stand by the bed.",
            "dialogue": "",
        },
        {
            "beat_id": "B002",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_GAVIN", "CHAR_CLAIRE", "CHAR_WALTER"],
            "speaker": "Gavin Mercer",
            "speaker_id": "CHAR_GAVIN",
            "addressee": "CHAR_WALTER",
            "dialogue": "Sign tonight, Uncle Walt, and the van rolls at seven.",
            "action_summary": "Gavin leans beside the bed toward Walter.",
        },
        {
            "beat_id": "B003",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
            "speaker": "Walter Mercer",
            "speaker_id": "CHAR_WALTER",
            "addressee": "CHAR_GAVIN",
            "dialogue": "I am reading every line before I touch a pen.",
            "action_summary": "Walter rests both hands over his tan leather cardholder on his lap.",
            "prop_holders": {"PROP_LEATHER_HOLDER": "CHAR_WALTER"},
            "is_scene_turn": True,
        },
        {
            "beat_id": "B004",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_MIRIAM", "CHAR_WALTER", "CHAR_GAVIN", "CHAR_CLAIRE"],
            "speaker": "Miriam Hollis",
            "speaker_id": "CHAR_MIRIAM",
            "addressee": "CHAR_GAVIN",
            "dialogue": "Visiting hours ended at nine, Gavin. No midnight signatures here.",
            "action_summary": "Miriam steps in beside Walter's armchair and addresses Gavin.",
        },
        {
            "beat_id": "B005",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_CLAIRE", "CHAR_GAVIN", "CHAR_MIRIAM", "CHAR_WALTER"],
            "speaker": "Claire Vance",
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_MIRIAM",
            "dialogue": "Gavin holds power of attorney on file.",
            "action_summary": "Claire answers firmly beside Gavin.",
        },
        {
            "beat_id": "B006",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_ROOM_214",
            "characters_present": ["CHAR_GAVIN", "CHAR_CLAIRE", "CHAR_MIRIAM", "CHAR_WALTER"],
            "speaker": "Gavin Mercer",
            "speaker_id": "CHAR_GAVIN",
            "addressee": "CHAR_CLAIRE",
            "dialogue": "Claire, we had a seven A.M. transport booked and confirmed.",
            "action_summary": "Gavin turns to Claire beside him.",
        },
        {
            "beat_id": "B007",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_ORTIZ", "CHAR_MIRIAM", "CHAR_CLAIRE"],
            "action_summary": "At the night nurses' station, Dr. Ortiz and Miriam stand behind the counter facing Claire.",
            "dialogue": "",
        },
        {
            "beat_id": "B008",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_CLAIRE", "CHAR_MIRIAM", "CHAR_ORTIZ"],
            "speaker": "Claire Vance",
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_MIRIAM",
            "dialogue": "Doctor, the nephew holds durable healthcare and financial paperwork.",
            "action_summary": "Claire addresses Dr. Ortiz across the counter.",
        },
        {
            "beat_id": "B009",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "time_of_day": "NIGHT",
            "location": "LOC_NURSES_STATION",
            "characters_present": [],
            "framing": "Static Prop Insert",
            "cutaway_type": "prop_insert",
            "dialogue": "",
            "opening_state": "The forest-green Medication Administration Record ring binder lies open flat on the dark slate counter.",
            "action_summary": "Macro insert of the open green MAR binder showing Acetaminophen 500mg only and MoCA 30/30.",
        },
    ]
    return bible, beats


def test_3d_barrier_lock_three_phase_locomotion_lived_in_set_dressing_and_zero_zoom_insert(tmp_path: Path) -> None:
    proj = tmp_path / "proj_v6"
    dirs = KeyframeComposer.ensure_asset_dirs(proj)
    rng = np.random.default_rng(19)

    bible, beats = _raw_hospital_bible_and_beats()
    char_names = {
        "CHAR_WALTER": "Walter",
        "CHAR_GAVIN": "Gavin",
        "CHAR_CLAIRE": "Claire",
        "CHAR_MIRIAM": "Miriam",
        "CHAR_ORTIZ": "Dr. Ortiz",
    }
    for cid in char_names:
        arr = rng.integers(35, 215, size=(360, 640, 3), dtype=np.uint8)
        Image.fromarray(arr, mode="RGB").save(dirs["anchors"] / f"{cid}.png")
    for loc_id in ("LOC_ROOM_214", "LOC_NURSES_STATION"):
        m_arr = rng.integers(30, 190, size=(720, 1280, 3), dtype=np.uint8)
        Image.fromarray(m_arr, mode="RGB").save(dirs["setups"] / f"{loc_id}__master_plate.png")

    cam_v2.plan_cinematic_coverage(beats, apply_duration_plan=True, char_names=char_names, bible=bible)
    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False, anchors_dir=dirs["anchors"])
    shots = manifest["shots"]

    # 1. Zero compiler warnings for BEAT_DURATION_INVALID and zero hard continuity/staging audit findings
    assert not any("BEAT_DURATION_INVALID" in w for w in (manifest.get("warnings") or [])), manifest.get("warnings")
    assert cs2.audit_cinema_staging_v2(shots, bible) == []

    # 2. Lived-in production design auto-enriched both hospital locations (EHR monitors, desk phone, walker, vitals)
    loc_map = {loc["id"]: loc for loc in bible["locations"]}
    station_look = loc_map["LOC_NURSES_STATION"]["look_verbatim"].lower()
    assert "ehr" in station_look and "desk phone" in station_look and "pen cup" in station_look
    room_look = loc_map["LOC_ROOM_214"]["look_verbatim"].lower()
    assert "walker" in room_look and "vitals" in room_look and "overbed tray" in room_look

    # 3. 3D Barrier Lock: both `SHOT_001` (Master) and `SHOT_002` (Bank L Cluster) lock Gavin & Claire IN FRONT OF the near bed rail!
    s1, s2 = shots[0], shots[1]
    assert "in front of the hospital bed's near" in s1["opening_state"].lower()
    assert "never behind the far bed rail" in s1["opening_state"].lower()
    assert "in front of the hospital bed's near" in s2["opening_state"].lower()
    assert s1["blocking"]["barrier_slots"]["CHAR_CLAIRE"]["barrier_relation"] == "in_front_of_near_bed_rail"
    assert s2["blocking"]["barrier_slots"]["CHAR_CLAIRE"]["barrier_relation"] == "in_front_of_near_bed_rail"

    # 4. 3-Phase Causal Entrance -> Floor Crossing -> Arrived Dialogue for Miriam (`B004_ENT` -> `B004_CRS` -> `B004`)
    ent_idx = next(i for i, s in enumerate(shots) if s.get("continuity_role") == "character_entrance")
    crs_idx = next(i for i, s in enumerate(shots) if s.get("continuity_role") == "character_cross")
    b004_idx = next(i for i, s in enumerate(shots) if s.get("beat_id") == "B004")
    assert ent_idx + 1 == crs_idx
    assert crs_idx < b004_idx
    assert "pushes the door open" in shots[ent_idx]["action_summary"].lower()
    assert "walks briskly across the room floor" in shots[crs_idx]["action_summary"].lower()
    assert set(shots[crs_idx]["blocking"]["in_frame"]) == {"CHAR_MIRIAM", "CHAR_WALTER"}
    # Pre-entry door latch cue injected on the beat preceding `B004_ENT`
    assert "door latch clicks" in shots[ent_idx - 1]["action_summary"].lower()

    # 5. Intra-Bank Ally Dialogue (`B006`: "Claire, we had a seven A.M. transport...") stays on `[Gavin, Claire]` bank!
    b006_shot = next(s for s in shots if s.get("beat_id") == "B006")
    assert b006_shot["addressee"] == "CHAR_CLAIRE"
    assert b006_shot["continuity_role"] == "intra_bank_dialogue"
    assert set(b006_shot["blocking"]["in_frame"]) == {"CHAR_GAVIN", "CHAR_CLAIRE"}

    # 6. Addressee-True OTS (`B008`: "Doctor, the nephew holds...") frames over `CHAR_ORTIZ`, NOT `CHAR_MIRIAM`!
    b008_shot = next(s for s in shots if s.get("beat_id") == "B008")
    assert b008_shot["addressee"] == "CHAR_ORTIZ"
    assert b008_shot["ots_shoulder_cid"] == "CHAR_ORTIZ"

    # 7. Keyframe prompts carry anchored occupational hand/prop business (zero `"keep hands empty and out of frame"`!)
    kfs = {it.kf_id: it for it in KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)}
    for kf_it in kfs.values():
        assert "keep hands empty and out of frame" not in kf_it.prompt.lower()
        assert "warm amber and cool slate-blue tones" not in kf_it.prompt.lower()

    # 7b. Co-bank reaction preservation (`B003_RX`), `character_cross` T0 mid-stride start-of-walk, & OTS clog/prop hygiene
    rx_shot = next(s for s in shots if s.get("beat_id") == "B003_RX")
    assert set(rx_shot["blocking"]["in_frame"]) == {"CHAR_GAVIN", "CHAR_CLAIRE"}
    crs_kf = kfs[shots[crs_idx]["keyframe_key"]]
    assert "start of walk across open floor" in crs_kf.prompt.lower()
    assert "not yet settled beside" in shots[crs_idx].get("anchored_prop_context", "").lower()
    ots_kf = kfs[b008_shot["keyframe_key"]]
    assert "clogs" not in ots_kf.prompt.lower()
    assert "dr. ortiz:" not in b008_shot.get("anchored_prop_context", "").lower()

    # 8. Deterministic high-DPI `readable_insert` PNG + verified provenance + ZERO zoom (`static_frame=True` -> `z='1+0.000*...'`)
    rendered_ins = pd.render_verified_readable_inserts(proj, bible, manifest)
    assert len(rendered_ins) == 1
    ins_sid = rendered_ins[0]
    ins_shot = next(s for s in shots if s["shot_id"] == ins_sid)
    ins_sp = ri.spec(ins_shot)
    assert ins_sp is not None
    assert ri.planned_text(ins_shot, ins_shot["target_trim_duration_s"]) == ins_sp["text"]
    assert ri.verified_asset(proj, ins_sid, ins_sp) is not None
    chain_static = ri.ken_burns_chain(1, 0.2, 4.4, static_frame=True)
    assert "zoompan=z='1+0.000*on/" in chain_static
    chain_full = ri.ken_burns_chain(1, 0.0, 5.5, static_frame=True, full_clip=True)
    assert "fade=t=in" not in chain_full and "fade=t=out" not in chain_full

    # 9. Single-beat partial recompile of a mid-scene beat (`B006`) never injects `fade_in`, and Gate 6 catches mid-scene blackouts
    partial_b006 = ScreenplayCompiler.compile_shots(bible, [beats[5]], strict_bible=False, anchors_dir=dirs["anchors"])
    assert partial_b006["shots"][0]["transition_in"] == "cut"
    tampered = [dict(s) for s in shots]
    tampered[2]["transition_in"] = "fade_in"
    tampered_codes = {f["code"] for f in cs2.audit_cinema_staging_v2(tampered, bible)}
    assert "CS2_MID_SCENE_FADE_BLACK_LEAK" in tampered_codes

    # 10. L071: OTS over inner-staff (`CHAR_ORTIZ`) looking OUT at visitor (`CHAR_CLAIRE`) preserves true world zones & camera sightline!
    ots_pr_low = ots_kf.prompt.lower()
    assert "camera positioned inside the concave inner clinical staff workstation well" in ots_pr_low
    assert "no visitor hand-sanitizer beside the foreground staff shoulder" in ots_pr_low
    assert "outer visitor corridor sightline" in ots_pr_low
    # Lateral side-view `master_plate.png` is stripped on asymmetric counter OTS so Ortiz never projects onto the outer visitor rim!
    assert not any(r.name.endswith("__master_plate.png") for r in ots_kf.reference_images)

    # 11. L075: PropCustodyLedger — Nurse Miriam carries her clinical clipboard continuously from `character_entrance` -> `character_cross` -> `B004`!
    assert "clipboard" in shots[ent_idx].get("anchored_prop_context", "").lower()
    assert "clipboard" in shots[crs_idx].get("anchored_prop_context", "").lower()
    assert "clipboard" in shots[b004_idx].get("anchored_prop_context", "").lower()


def test_gate3b_unattended_fixture_detector_and_flow_v2_effective_request_preflight(tmp_path: Path) -> None:
    import cv2
    from muse_studio.core.film_qc_engine import FilmQCEngine
    from muse_studio.core import flow_film_bridge as ffb

    # A. Gate 3B (`L073`): Synthetic static room clip with actor on left (`x=15..30%`) + self-opening upper-right cabinet (`x=72..88%, y=8..42%`) at t >= 1.5s
    W, H, FPS = 384, 216, 24
    bad_mp4 = tmp_path / "cabinet_opens.mp4"
    clean_mp4 = tmp_path / "cabinet_stays_closed.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")

    for out_p, open_cabinet in ((bad_mp4, True), (clean_mp4, False)):
        vw = cv2.VideoWriter(str(out_p), fourcc, FPS, (W, H))
        base = np.full((H, W, 3), (62, 68, 74), dtype=np.uint8)
        # Closed dark cabinet on upper right (col_4)
        base[18:95, 260:318] = (34, 38, 42)
        for f_i in range(FPS * 4):
            fr = base.copy()
            # Actor subtle speaking motion on left (`x=65..115`, `col_1`)
            mouth_shift = (f_i % 5) * 4
            fr[55:195, 65:115] = (110 + mouth_shift, 95, 88)
            if open_cabinet and f_i >= int(1.5 * FPS):
                # Self-opening cabinet door reveals bright interior shelves while lower floor stays stationary!
                fr[18:95, 260:318] = (186, 194, 202)
            vw.write(fr)
        vw.release()

    shot_spec = {
        "shot_id": "SHOT_029_TEST",
        "continuity_role": "bank_single",
        "framing": "Medium Close-up",
        "allow_camera_motion": False,
        "lock_static_camera": True,
        "blocking": {"in_frame": ["CHAR_MIRIAM"], "marks": {"CHAR_MIRIAM": {"side": "left"}}},
    }
    fboxes = [{"x_norm": 0.20, "y_norm": 0.30, "w_norm": 0.08, "h_norm": 0.14}]
    res_bad = FilmQCEngine.analyze_unattended_background_motion(bad_mp4, shot_spec, face_boxes=fboxes)
    res_clean = FilmQCEngine.analyze_unattended_background_motion(clean_mp4, shot_spec, face_boxes=fboxes)
    assert res_bad["triggered"] is True and "col_4" in res_bad["confirmed"]
    assert res_clean["triggered"] is False

    # B. Flow v2 (`L076`): Model-aware duration bounds, plain hair color matching, shared-surname safety, & timed speech capacity preflight
    with pytest.raises(ValueError, match="4..8s only"):
        ffb.snap_duration_for_bridge(10, model="veo-3.1-lite")
    assert ffb.snap_duration_for_bridge(5, lane="hybrid_saver", has_dialogue=False, model="veo-3.1-lite") == 6

    bible_flow = {
        "narrator_voice_profile": "a composed 40-year-old female clinical narrator",
        "characters": [
            {
                "id": "CHAR_WALTER",
                "name": "Walter Mercer",
                "age": 60,
                "gender": "male",
                "role": "retired carrier",
                "look_verbatim": "A 60-year-old man with brown hair wearing a heather-tan cardigan sweater over a blue oxford shirt and dark trousers",
            },
            {
                "id": "CHAR_GAVIN",
                "name": "Gavin Mercer",
                "age": 60,
                "gender": "male",
                "role": "nephew executive",
                "look_verbatim": "A 60-year-old man with brown hair wearing a camel wool overcoat over a charcoal turtleneck sweater and tailored slacks",
            },
        ],
    }
    id_to_vis, _ = ffb._build_char_visual_map(bible_flow)
    assert "with brown hair" in id_to_vis["CHAR_WALTER"]
    assert id_to_vis["CHAR_WALTER"].lower() != id_to_vis["CHAR_GAVIN"].lower()

    over_shot = {
        "shot_id": "SHOT_FLOW_OVER",
        "audio_mode": "NATIVE_DIALOGUE",
        "speaker_id": "CHAR_GAVIN",
        "addressee": "CHAR_WALTER",
        "pre_action_s": 1.0,
        "dialogue": "Uncle Walter you really need to sign every single page of this transfer agreement tonight before seven tomorrow morning.",
        "blocking": {"in_frame": ["CHAR_GAVIN", "CHAR_WALTER"]},
    }
    eff_prompt = ffb.build_flow_cinema_prompt(over_shot, story_bible=bible_flow, duration_s=6)
    flow_findings = ffb.validate_flow_effective_request(
        over_shot, model="veo-3.1-lite", duration_s=6, effective_prompt=eff_prompt, story_bible=bible_flow
    )
    assert any(f["code"] == "FLOW_SPEECH_DURATION_OVERFLOW" for f in flow_findings)

    vo_shot = {
        "shot_id": "SHOT_FLOW_VO",
        "audio_mode": "NATIVE_OFFSCREEN_VO",
        "voiceover_text": "Six A.M. came quiet.",
        "blocking": {"in_frame": ["CHAR_WALTER"]},
    }
    vo_prompt = ffb.build_flow_cinema_prompt(vo_shot, story_bible=bible_flow, duration_s=4)
    assert "composed 40-year-old female clinical narrator" in vo_prompt


def test_cross_film_generic_no_pilot_leaks_and_tod_adaptation() -> None:
    """Regression (`L087`, `L079`, `L080`, `L081`): male nurse in Pediatric Room 402 has zero pilot leaks (`Walter`, `Room 214`, `Wing B`, `six-A.M.`, `her`)."""
    kenji = {
        "id": "CHAR_KENJI",
        "name": "Kenji Sato",
        "gender": "male",
        "role": "pediatric charge nurse",
        "look_verbatim": "34-year-old Japanese American male nurse in teal scrubs with silver badge reel.",
    }
    peds_room = {
        "id": "LOC_PEDS_402",
        "name": "Pediatric Room 402",
        "look_verbatim": "Bright pediatric patient room with hospital bed and armchair.",
    }
    carried = pd.infer_role_default_carried_prop(kenji, pd.ARCHETYPE_PATIENT_ROOM)
    assert "his left forearm" in carried and "her " not in carried

    act_room = pd.synthesize_role_aftermath_action("CHAR_KENJI", kenji, peds_room, "scene_aftermath_wide", ["CHAR_KENJI"])
    act_station = pd.synthesize_role_aftermath_action(
        "CHAR_KENJI", kenji, {"id": "LOC_ST", "name": "Nurses' Station"}, "scene_aftermath_wide", ["CHAR_KENJI"]
    )
    combined = f"{act_room} {act_station}".lower()
    for banned in ("walter", "room 214", "wing b", "six-a.m.", " her "):
        assert banned not in combined, f"Pilot leak {banned!r} found in: {combined}"

    # L079: DAWN and DAY adaptation strips night-shift tokens
    dawn_txt = pd.adapt_prose_to_time_of_day("Under dimmed night-shift cove lighting at night with rain-streaked night glass", "DAWN")
    day_txt = pd.adapt_prose_to_time_of_day("Dim night-time room with dark pines at night", "DAY")
    assert "night" not in dawn_txt.lower() and "early-dawn" in dawn_txt.lower()
    assert "night" not in day_txt.lower() and "sunlit" in day_txt.lower()

    # L080 / L081: Strip `Full-frame insert showing...` and classify distinct document themes
    norm_log = pd.normalize_diegetic_insert_text("Full-frame insert showing TAG #214-A torn seal and log entry 22:20 OPENED: C. VANCE.")
    assert "full-frame" not in norm_log.lower()
    assert "TAG #214-A (TAMPER SEAL TORN) | LOG ENTRY: 22:20 OPENED: C. VANCE" == norm_log
    assert pd._classify_insert_document_theme(norm_log, {})["kind"] == "property_log"
    assert pd._classify_insert_document_theme("$18,500 | EMT SCHOLARSHIP", {})["kind"] == "cashier_check"
    assert pd._classify_insert_document_theme("USPS OAKLAND ROUTE 19 | TUNNEL RD", {})["kind"] == "incident_carbon"
    # L092: Clock timestamps (`14:10`, `10:14 AM`, `22:18`) must NEVER split into label/value pairs on `:`
    import re as _re_ins

    for ts_seg in ("PRINTED TUE 14:10 — MAIL & UTILITY HOLD", "ISSUED FRI NOV 28 10:14 AM", "NOV 14, 2014 — 22:18"):
        assert len(_re_ins.split(r"(?<!\d):\s+", ts_seg, maxsplit=1)) == 1
    assert _re_ins.split(r"(?<!\d):\s+", "LOG ENTRY: 22:20 OPENED: C. VANCE", maxsplit=1) == [
        "LOG ENTRY",
        "22:20 OPENED: C. VANCE",
    ]


def test_gate_3b_defensive_bg_trim_not_clobbered_by_auto_settle(tmp_path: Path) -> None:
    """Regression (`L085`): `defensive_trim_out_s` from Gate 3B/3D must survive `AUTO_SETTLE_TRIM` on silent shots."""
    import cv2
    import numpy as np
    from muse_studio.core.film_qc_engine import FilmQCEngine

    mp4 = tmp_path / "cabinet_late.mp4"
    fps = 24
    vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (640, 360))
    rng = np.random.default_rng(123)
    base = np.full((360, 640, 3), (56, 62, 68), dtype=np.uint8)
    # Subtle natural actor breathing motion on left (`x=80..220`) throughout `[0..5s]` so clip is not flagged frozen
    for fi in range(5 * fps):
        frm = base.copy()
        shift_y = int(2 * np.sin(fi * 0.25))
        cv2.rectangle(frm, (90, 110 + shift_y), (210, 340), (110, 95, 85), -1)
        # Self-opening bright cabinet door in upper-right (`x=440..560, y=30..160`, lower floor stationary!) from `3.1s..5.0s`
        if fi >= int(3.1 * fps):
            cv2.rectangle(frm, (445, 32), (558, 158), (215, 220, 225), -1)
        frm = np.clip(frm.astype(np.int16) + rng.integers(-2, 3, size=frm.shape), 0, 255).astype(np.uint8)
        vw.write(frm)
    vw.release()

    shot_spec = {
        "shot_id": "SHOT_CAB_TEST",
        "audio_mode": "SILENT_ACTION",
        "continuity_role": "bank_single",
        "lock_static_camera": True,
        "duration_s": 5.0,
        "target_trim_duration_s": 3.5,
        "needed_duration_s": 3.5,
        "characters_present": ["CHAR_NURSE"],
        "blocking": {"in_frame": ["CHAR_NURSE"], "bank_side": "left", "marks": {"CHAR_NURSE": {"side": "left"}}},
    }
    res = FilmQCEngine.evaluate_generated_clip(mp4, shot_spec, min_duration_s=2.0)
    tw = res["metrics"]["trim_window"]
    assert tw["defensive_trim_out_s"] is not None and tw["defensive_trim_out_s"] <= 3.10
    assert tw["trim_out_s"] <= tw["defensive_trim_out_s"]


def test_long_ensemble_slot_name_kf_override_never_collides_on_pbump() -> None:
    """Regression (`L091`): `>= 44`-char 5-actor `slot_name` must hash full `raw_slug` so `_P1` never collides/infinite-loops."""
    base_slot = "MASTER5_CHAR_MIRIAM_CHAR_ORTIZ_CHAR_WALTER_CHAR_CLAIRE_CHAR_GAVIN"
    k0 = cs2._build_canonical_kf_override(
        loc_id="LOC_CONF_ROOM",
        scene_id="S12",
        slot_name=base_slot,
        in_frame=["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_WALTER", "CHAR_CLAIRE", "CHAR_GAVIN"],
        postures={"CHAR_WALTER": "seated"},
        bible_char_map={},
        chapter_id="CH05",
        plate="master",
    )
    k1 = cs2._build_canonical_kf_override(
        loc_id="LOC_CONF_ROOM",
        scene_id="S12",
        slot_name=f"{base_slot}_P1",
        in_frame=["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_WALTER", "CHAR_CLAIRE", "CHAR_GAVIN"],
        postures={"CHAR_WALTER": "seated"},
        bible_char_map={},
        chapter_id="CH05",
        plate="master",
    )
    assert k0 != k1


def test_offscreen_speaker_listener_shot_never_mixes_speaker_face_into_listener_keyframe(tmp_path: Path) -> None:
    """Regression (`L094`): when `speaker_id` is off-frame and `in_frame` holds a listener, `primary_character_id` and keyframe prompt must match the visible listener."""
    bible, _ = _raw_hospital_bible_and_beats()
    proj = tmp_path / "l094_proj"
    dirs = KeyframeComposer.ensure_asset_dirs(proj)
    beat = {
        "beat_id": "B068",
        "scene_id": "S06",
        "chapter_id": "CH03",
        "time_of_day": "NIGHT",
        "location": "LOC_NURSES_STATION",
        "speaker": "Miriam Hollis",
        "speaker_id": "CHAR_MIRIAM",
        "addressee": "CHAR_WALTER",
        "dialogue": "Rest inside first, Mr. Mercer. I'll be right back.",
        "action_summary": "Walter listens calmly beside the counter.",
        "framing": "Close-up",
        "lens_mm": 85,
        "continuity_role": "tight_closeup",
        "primary_character_id": "CHAR_WALTER",
        "characters_present": ["CHAR_WALTER"],
        "lip_visibility": "offscreen_speaker",
        "camera_motion": "static",
        "post_camera_motion": "static",
        "subpixel_move": "static",
        "lock_static_camera": True,
        "blocking": {"in_frame": ["CHAR_WALTER"], "tier": "tight", "plate": "detail", "postures": {"CHAR_WALTER": "standing"}},
    }
    manifest = ScreenplayCompiler.compile_shots(bible, [beat], strict_bible=False, anchors_dir=dirs["anchors"])
    sh = manifest["shots"][0]
    assert sh["primary_character_id"] == "CHAR_WALTER"
    kfs = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    assert len(kfs) == 1
    assert "49-year-old" not in kfs[0].prompt
    assert "nursing scrubs" not in kfs[0].prompt.lower()


def test_nurses_station_asymmetric_1_staff_vs_3_visitors_never_places_visitors_inside_counter() -> None:
    """Regression (`L095`/`L096`): 1 nurse + 3 visitors/patients at `LOC_NURSES_STATION` partitions 1-vs-3 (never 2-vs-2), and leading prop-insert beats do not fabricate hallway entrances."""
    from muse_studio.core import sequence_continuity as seq

    bible, _ = _raw_hospital_bible_and_beats()
    char_map = {c["id"]: c for c in bible["characters"]}
    beats_s06 = [
        {
            "beat_id": "B059",
            "scene_id": "S06",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM"],
            "action_summary": "Walter walks past the nurses' station beside Miriam.",
        },
        {
            "beat_id": "B067",
            "scene_id": "S06",
            "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_CLAIRE", "CHAR_GAVIN", "CHAR_MIRIAM", "CHAR_WALTER"],
            "speaker_id": "CHAR_CLAIRE",
            "addressee": "CHAR_MIRIAM",
            "dialogue": "Miriam—step into the conference room right now.",
            "action_summary": "Claire steps up outside the counter ahead of Gavin.",
        },
    ]
    fp = seq.partition_scene_banks(beats_s06, bible, [{}, {}], scene_key="S06")
    assert fp.bank_left == ["CHAR_MIRIAM"]
    assert set(fp.bank_right) == {"CHAR_WALTER", "CHAR_CLAIRE", "CHAR_GAVIN"}

    # L095: Leading insert beat with `characters_present=[]` must not treat Beat 1 room occupant as a deferred entrance
    beats_s10 = [
        {"beat_id": "B106", "scene_id": "S10", "location": "LOC_ROOM_214", "characters_present": [], "action_summary": "Macro carbon log."},
        {"beat_id": "B107", "scene_id": "S10", "location": "LOC_ROOM_214", "characters_present": ["CHAR_MIRIAM", "CHAR_WALTER"], "speaker_id": "CHAR_MIRIAM", "dialogue": "You were the mail truck.", "action_summary": "Miriam stares at the carbon."},
    ]
    arr = seq.detect_deferred_opening_arrivals(beats_s10, ["CHAR_MIRIAM", "CHAR_WALTER"], char_map, None)
    assert arr == {}


def test_l118_opening_state_off_frame_actor_gate_catches_phantom_actor_leak() -> None:
    """Regression (`L118`): `audit_cinema_staging_v2` must reject stale `opening_state` describing an off-frame actor entering or in foreground."""
    bible, _ = _raw_hospital_bible_and_beats()
    shot_bad = {
        "shot_id": "SHOT_093_TEST",
        "scene_id": "S07",
        "location": "LOC_CONF_ROOM",
        "framing": "Wide Shot",
        "camera_motion": "static",
        "post_camera_motion": "static",
        "subpixel_move": "static",
        "primary_character_id": "CHAR_MIRIAM",
        "blocking": {"in_frame": ["CHAR_MIRIAM", "CHAR_CLAIRE"]},
        "opening_state": "Gavin is seen from behind in soft focus while Claire faces forward mid-exchange.",
    }
    findings = cs2.audit_cinema_staging_v2([shot_bad], bible)
    codes = [f["code"] for f in findings]
    assert "CS2_OPENING_STATE_OFF_FRAME_ACTOR" in codes

    shot_ok = {
        **shot_bad,
        "opening_state": "Visible in frame ONLY: Miriam Hollis (standing), Claire Vance (standing) holding grounded positions matching Image 1.",
    }
    findings_ok = cs2.audit_cinema_staging_v2([shot_ok], bible)
    assert "CS2_OPENING_STATE_OFF_FRAME_ACTOR" not in [f["code"] for f in findings_ok]


def test_l119_l120_l121_counter_lock_unified_bank_slot_patient_ots_and_single_armchair() -> None:
    """Regressions (`L119`/`L119b`/`L120`/`L121`):
    - Nursing station bank overrides lock continuous curved counter on `left` and screen-left counter + windowless corridor wall on `right`.
    - Co-bank intra-bank exchanges stay anchored to `BANK_<SIDE>_CLUSTER_*` instead of fracturing into unanchored `INTRA_BANK_50MM_*`.
    - Patient room OTS sightlines prevent rotated bed headboards behind the window.
    - `audit_cinema_staging_v2` catches duplicate armchair seating (`CS2_SINGLE_ARMCHAIR_DUPLICATE_SEATING`).
    """
    from muse_studio.core import production_design as pd

    ns_spec = pd._ARCHETYPE_SPECS[pd.ARCHETYPE_NURSES_STATION]
    left_ov = ns_spec["bank_setting_overrides"]["left"].lower()
    right_ov = ns_spec["bank_setting_overrides"]["right"].lower()
    assert "no mid-frame truncated counter stub" in left_ov
    assert "from screen-left" in right_ov
    assert "windowless interior hospital corridor" in right_ov
    assert "no short truncated counter stub on screen-right" in right_ov

    # L119b + GPT Sol 6.1 Finding #3: Intra-bank dialogue stays inside the BANK_LEFT_CLUSTER_* family
    # while keeping a distinct keyframe identity from the 35mm same_bank_cluster shot so both compositions plan.
    b_intra: Dict[str, Any] = {}
    blk_intra: Dict[str, Any] = {}
    _, slot = cs2._stage_bank_cluster_shot(
        b_intra,
        blk_intra,
        bank_cids=["CHAR_MIRIAM", "CHAR_ORTIZ"],
        bank_side="left",
        primary_cid="CHAR_ORTIZ",
        postures={"CHAR_MIRIAM": "standing", "CHAR_ORTIZ": "standing"},
        char_names={"CHAR_MIRIAM": "Miriam", "CHAR_ORTIZ": "Dr. Ortiz"},
        lip_visibility="on_camera",
        intra_bank_partner="CHAR_MIRIAM",
        tier_variant=1,
    )
    assert slot.startswith("BANK_LEFT_CLUSTER_CHAR_MIRIAM_CHAR_ORTIZ")
    assert slot != "BANK_LEFT_CLUSTER_CHAR_MIRIAM_CHAR_ORTIZ"
    assert b_intra["continuity_role"] == "intra_bank_dialogue"

    # L120: Patient room OTS sightlines lock bed headboard on far-left wall
    pr_spec = pd._ARCHETYPE_SPECS[pd.ARCHETYPE_PATIENT_ROOM]
    ots_sl = pr_spec.get("ots_sightlines") or {}
    rev = (ots_sl.get("armchair_window_zone->near_bedside_lane") or {}).get("z3_backdrop", "").lower()
    assert "anchored strictly along the far-left wall" in rev
    assert "no hospital bed headboard or pillow rotated onto the right wall" in rev

    # L121: Duplicate armchair seating in patient room triggers HARD gate (including "high-back padded rehab armchair")
    bible, _ = _raw_hospital_bible_and_beats()
    shot_dup_chair = {
        "shot_id": "SHOT_132_TEST",
        "scene_id": "S10",
        "location": "LOC_ROOM_214",
        "framing": "Wide Shot",
        "camera_motion": "static",
        "post_camera_motion": "static",
        "subpixel_move": "static",
        "primary_character_id": "CHAR_WALTER",
        "blocking": {"in_frame": ["CHAR_WALTER", "CHAR_MIRIAM"]},
        "opening_state": (
            "Walter seated upright in the high-back padded rehab armchair on screen-right; "
            "Miriam seated upright in the high-back padded rehab armchair beside him."
        ),
    }
    codes_dup = [f["code"] for f in cs2.audit_cinema_staging_v2([shot_dup_chair], bible)]
    assert "CS2_SINGLE_ARMCHAIR_DUPLICATE_SEATING" in codes_dup


def test_gpt_sol_review_preflight_cs2_wiring_shared_surname_single_armchair_and_intra_bank_kf(tmp_path: Path) -> None:
    """Regressions for GPT Sol 6.1 review findings #1, #3, #4, #5:
    1. Production `FilmQCEngine.validate_manifest_preflight()` executes `audit_cinema_staging_v2()` (catching
       off-frame actor leaks and duplicate armchairs) without double-running sequence continuity.
    3. A 6-beat nursing-station sequence containing both 35mm `same_bank_cluster` and 50mm `intra_bank_dialogue`
       gives them distinct canonical keys so `KeyframeComposer` plans BOTH distinct compositions.
    4. Two seated right-bank characters in a patient room allocate ONLY ONE rehab armchair in `build_scene_3d_slots()`,
       carry that distinction into `KeyframeComposer`, and `audit_cinema_staging_v2` catches structured slot duplicates.
    5. Shared surnames (`Walter Mercer` visible, `Gavin Mercer` off-frame) NEVER trigger false-positive
       `CS2_OPENING_STATE_OFF_FRAME_ACTOR` or scrub valid blocking text.
    """
    from muse_studio.core import keyframe_composer as kc_mod
    from muse_studio.core import production_design as pd
    from muse_studio.core.film_qc_engine import FilmQCEngine
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    bible, _ = _raw_hospital_bible_and_beats()
    # Ensure Walter & Gavin share surname "Mercer"
    for c in bible["characters"]:
        if c["id"] == "CHAR_WALTER":
            c["name"] = "Walter Mercer"
        elif c["id"] == "CHAR_GAVIN":
            c["name"] = "Gavin Mercer"

    # Finding #5: Shared surname ("Walter Mercer" in-frame, "Gavin Mercer" off-frame) must NOT false-positive
    shot_shared_surname_ok = {
        "shot_id": "SHOT_001",
        "order": 1,
        "chapter_id": "CH01",
        "scene_id": "S01",
        "location": "LOC_ROOM_214",
        "framing": "Medium Shot",
        "compiled_prompt": "16:9 widescreen static medium shot of Walter Mercer beside the bedside table, five distinct fingers each.",
        "camera_motion": "static",
        "post_camera_motion": "static",
        "subpixel_move": "static",
        "primary_character_id": "CHAR_WALTER",
        "characters_present": ["CHAR_WALTER"],
        "blocking": {"in_frame": ["CHAR_WALTER"]},
        "opening_state": "Walter Mercer stands beside the bedside table facing screen-left, mouth closed.",
    }
    ok_ss, find_ss = FilmQCEngine.validate_manifest_preflight({"shots": [shot_shared_surname_ok]}, bible=bible)
    assert ok_ss is True, f"Shared surname falsely failed preflight: {find_ss}"
    assert cs2._find_off_frame_actor_in_opening_state(
        shot_shared_surname_ok["opening_state"],
        ["CHAR_WALTER"],
        ["CHAR_WALTER", "CHAR_GAVIN"],
        {c["id"]: c for c in bible["characters"]},
        None,
    ) is None

    # Finding #1: Production preflight catches CS2_OPENING_STATE_OFF_FRAME_ACTOR & CS2_SINGLE_ARMCHAIR_DUPLICATE_SEATING
    shot_off_frame = {
        **shot_shared_surname_ok,
        "opening_state": "Gavin Mercer stands in the foreground while Walter Mercer faces screen-left.",
    }
    ok_off, find_off = FilmQCEngine.validate_manifest_preflight({"shots": [shot_off_frame]}, bible=bible)
    assert ok_off is False
    assert any("CS2_OPENING_STATE_OFF_FRAME_ACTOR" in f["error"] for f in find_off), find_off

    shot_dup_slots = {
        **shot_shared_surname_ok,
        "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM"],
        "blocking": {
            "in_frame": ["CHAR_WALTER", "CHAR_MIRIAM"],
            "barrier_slots": {
                "CHAR_WALTER": {"side": "right", "barrier_id": "room_axis", "barrier_relation": "seated_armchair"},
                "CHAR_MIRIAM": {"side": "right", "barrier_id": "room_axis", "barrier_relation": "seated_armchair"},
            },
        },
        "opening_state": "Walter and Miriam sit side by side on screen-right.",
    }
    ok_arm, find_arm = FilmQCEngine.validate_manifest_preflight({"shots": [shot_dup_slots]}, bible=bible)
    assert ok_arm is False
    assert any("CS2_SINGLE_ARMCHAIR_DUPLICATE_SEATING" in f["error"] for f in find_arm), find_arm

    # Finding #4: build_scene_3d_slots allocates only ONE armchair when two right-bank actors are seated
    loc_room = next(l for l in bible["locations"] if l["id"] == "LOC_ROOM_214")
    char_map = {c["id"]: c for c in bible["characters"]}
    slots_2seated = pd.build_scene_3d_slots(
        loc_room,
        bank_left=["CHAR_GAVIN"],
        bank_right=["CHAR_WALTER", "CHAR_MIRIAM"],
        postures={"CHAR_GAVIN": "standing", "CHAR_WALTER": "seated", "CHAR_MIRIAM": "seated"},
        char_map=char_map,
        props_ledger=[],
    )
    assert slots_2seated["CHAR_WALTER"].barrier_relation == "seated_armchair"
    assert slots_2seated["CHAR_MIRIAM"].barrier_relation != "seated_armchair"
    assert "visitor chair" in slots_2seated["CHAR_MIRIAM"].landmark_phrase.lower()

    # KeyframeComposer must also respect single-armchair non-duplication for 2 seated right-bank actors
    import copy as _copy
    import re as _re

    proj_arm = tmp_path / "proj_arm"
    proj_arm.mkdir(parents=True, exist_ok=True)
    man_2seated = {
        "shots": [
            {
                "shot_id": "SHOT_ARM_01",
                "scene_id": "S10",
                "chapter_id": "CH01",
                "location": "LOC_ROOM_214",
                "framing": "Medium Two-Shot",
                "continuity_role": "same_bank_cluster",
                "keyframe_key": "LOC_ROOM_214__S10__BANK_RIGHT_CLUSTER_WALTER_MIRIAM",
                "primary_character_id": "CHAR_WALTER",
                "characters_present": ["CHAR_WALTER", "CHAR_MIRIAM"],
                "blocking": {
                    "plate": "side_right",
                    "bank_side": "right",
                    "same_bank_cluster": True,
                    "in_frame": ["CHAR_WALTER", "CHAR_MIRIAM"],
                    "postures": {"CHAR_WALTER": "seated", "CHAR_MIRIAM": "seated"},
                    "barrier_slots": {
                        cid_s: {
                            "side": sl_s.side,
                            "barrier_id": sl_s.barrier_id,
                            "barrier_relation": sl_s.barrier_relation,
                            "landmark_phrase": sl_s.landmark_phrase,
                        }
                        for cid_s, sl_s in slots_2seated.items()
                        if cid_s in ("CHAR_WALTER", "CHAR_MIRIAM")
                    },
                },
            }
        ]
    }
    planned_arm = kc_mod.KeyframeComposer.plan_missing_scene_keyframes(bible, man_2seated, proj_arm)
    assert len(planned_arm) == 1
    arm_prompt_low = planned_arm[0].prompt.lower()
    assert len(_re.findall(r"\bin\s+(?:the|an?)\s+(?:[\w-]+\s+){0,5}armchair\b", arm_prompt_low)) == 1, arm_prompt_low
    assert "visitor chair" in arm_prompt_low, arm_prompt_low

    # Finding #3: 6-beat nursing-station sequence with same_bank_cluster + intra_bank_dialogue plans BOTH keyframes
    ns_bible = _copy.deepcopy(bible)
    ns_bible["locations"].append(
        {
            "id": "LOC_NURSES_STATION",
            "name": "Third-Floor Nurses' Station",
            "look_verbatim": "Curved dark-slate hospital nurses' station counter with clinical EHR monitors.",
            "set_facts": ["Curved dark-slate nursing counter runs along screen-left.", "Corridor floor on screen-right."],
        }
    )
    ns_beats = [
        {
            "beat_id": "B001", "scene_id": "S11", "chapter_id": "CH01", "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_CLAIRE", "addressee": "CHAR_MIRIAM",
            "dialogue": "Did you log the midnight transport order?",
            "action_summary": "Claire stands outside the counter facing Miriam and Dr. Ortiz.",
        },
        {
            "beat_id": "B002", "scene_id": "S11", "chapter_id": "CH01", "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_MIRIAM", "addressee": "CHAR_CLAIRE",
            "dialogue": "No order was entered before shift change.",
            "action_summary": "Miriam answers Claire from behind the nursing counter beside Dr. Ortiz.",
        },
        {
            "beat_id": "B003", "scene_id": "S11", "chapter_id": "CH01", "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_CLAIRE", "addressee": "CHAR_ORTIZ",
            "dialogue": "Check the timestamp on the pharmacy sheet.",
            "action_summary": "Claire challenges Dr. Ortiz across the counter.",
        },
        {
            "beat_id": "B004", "scene_id": "S11", "chapter_id": "CH01", "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_ORTIZ", "addressee": "CHAR_MIRIAM",
            "dialogue": "Miriam, pull the night binder from shelf two.",
            "action_summary": "Dr. Ortiz turns to co-bank ally Miriam beside her behind the counter.",
        },
        {
            "beat_id": "B005", "scene_id": "S11", "chapter_id": "CH01", "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_CLAIRE", "addressee": "CHAR_MIRIAM",
            "dialogue": "Show me the original signature page.",
            "action_summary": "Claire waits across the counter.",
        },
        {
            "beat_id": "B006", "scene_id": "S11", "chapter_id": "CH01", "location": "LOC_NURSES_STATION",
            "characters_present": ["CHAR_MIRIAM", "CHAR_ORTIZ", "CHAR_CLAIRE"],
            "speaker_id": "CHAR_MIRIAM", "addressee": "CHAR_ORTIZ",
            "dialogue": "Doctor, page fourteen is already missing.",
            "action_summary": "Miriam speaks directly to Dr. Ortiz beside her behind the counter.",
        },
    ]
    char_names_ns = {c["id"]: c["name"] for c in ns_bible["characters"]}
    cs2.apply_cinema_staging_v2_pass(ns_beats, ns_bible, char_names=char_names_ns)
    man_ns = ScreenplayCompiler.compile_shots(ns_bible, ns_beats, strict_bible=False, anchors_dir=tmp_path / "anchors")
    sb_shots = [s for s in man_ns["shots"] if s.get("continuity_role") == "same_bank_cluster"]
    ib_shots = [s for s in man_ns["shots"] if s.get("continuity_role") == "intra_bank_dialogue"]
    assert sb_shots and ib_shots, [(s.get("beat_id"), s.get("continuity_role")) for s in man_ns["shots"]]
    sb_keys = {s["keyframe_key"] for s in sb_shots}
    ib_keys = {s["keyframe_key"] for s in ib_shots}
    assert sb_keys.isdisjoint(ib_keys), f"same_bank_cluster and intra_bank_dialogue collided on keyframe_key: {sb_keys & ib_keys}"

    proj_ns = tmp_path / "proj_ns"
    proj_ns.mkdir(parents=True, exist_ok=True)
    planned = kc_mod.KeyframeComposer.plan_missing_scene_keyframes(ns_bible, man_ns, proj_ns)
    planned_by_id = {it.kf_id: it for it in planned}
    assert any(k in planned_by_id for k in sb_keys)
    assert any(k in planned_by_id for k in ib_keys)
    ib_item = next(planned_by_id[k] for k in ib_keys if k in planned_by_id)
    assert "AT EACH OTHER" in ib_item.prompt

    # Parent 35mm same_bank_cluster conditioning MUST work even when NO scene-master image exists yet
    rng_ns = np.random.default_rng(7)
    proj_ns2 = tmp_path / "proj_ns_parent_cond"
    dirs2 = kc_mod.KeyframeComposer.ensure_asset_dirs(proj_ns2)
    sb_first = sb_shots[0]
    parent_kf_p = dirs2["keyframes"] / f"{sb_first['keyframe_key']}.png"
    Image.fromarray(rng_ns.integers(20, 220, (360, 640, 3), dtype=np.uint8)).save(parent_kf_p)
    # Create a side plate too so we prove parent_kf_p wins over the generic side plate
    side_plate_p = dirs2["setups"] / "LOC_NURSES_STATION__side_left.png"
    Image.fromarray(rng_ns.integers(10, 200, (360, 640, 3), dtype=np.uint8)).save(side_plate_p)
    planned2 = kc_mod.KeyframeComposer.plan_missing_scene_keyframes(ns_bible, man_ns, proj_ns2)
    ib_item2 = next(it for it in planned2 if it.kf_id in ib_keys)
    assert parent_kf_p in ib_item2.reference_images, f"Expected parent 35mm bank still in refs, got {ib_item2.reference_images}"







