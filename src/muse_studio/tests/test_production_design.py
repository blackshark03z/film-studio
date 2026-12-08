"""Unit & integration tests for `production_design` + upgraded `cinema_staging_v2` 3D Mise-en-Scene architecture."""
from __future__ import annotations

from pathlib import Path
import numpy as np
from PIL import Image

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
