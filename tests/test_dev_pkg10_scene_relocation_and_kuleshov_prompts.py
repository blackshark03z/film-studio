"""Dev Package #10 tests:
1. Solo Scene 2+ (`sc_num >= 1`) arrival (`_ARRIVAL_ENTER_RE`) triggers `arrival_eyeline_bridge` +
   `enter_side` + threshold `opening_state` instead of static mid-room teleportation, while Scene 0 Shot 1 stays untouched.
2. Cross-scene character relocation (`prev_scene_loc != cur_scene_loc`) stamps `continuity_link_out = bridge_to_...`
   on Scene 1's tail beat, `continuity_link_in = relocated_from_...` on Scene 2's head beat, and `"Newly arrived/gathered"`
   `opening_state`.
3. `continuity_link_out` (`eyeline_to_<prop>` & `bridge_to_<loc>`) is emitted into BOTH Muse (`ScreenplayCompiler`)
   and Flow (`flow_film_bridge.build_flow_cinema_prompt`) video prompts.
4. Multi-scene dialogue coverage rotates non-lip-sync crafts by `(sc_off_lip_count + sc_num) % 3` so
   `elevated_dialogue_geography` (`30-degree elevated high-angle`) is reached in standard 4-beat scenes.
"""
from __future__ import annotations

from muse_studio.core import cinematic_camera_v2 as cam_v2
from muse_studio.core import flow_film_bridge as ffb
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def _sample_bible() -> dict:
    return {
        "title": "Continuity Proof",
        "world_rules": {"cinematic_camera_v2": True, "editorial_continuity_v5": True},
        "characters": [
            {
                "id": "CHAR_BRENDA",
                "name": "Brenda",
                "look_verbatim": "a 48-year-old woman with short silver-streaked dark hair and steady brown eyes",
                "wardrobe_by_chapter": {"CH01": "a navy fleece jacket over a grey thermal shirt"},
                "axis_gaze": "looking screen-right",
            },
            {
                "id": "CHAR_CRAIG",
                "name": "Craig",
                "look_verbatim": "a 52-year-old man with a trimmed salt-and-pepper beard",
                "wardrobe_by_chapter": {"CH01": "a heavy canvas work coat"},
                "axis_gaze": "looking screen-left",
            },
        ],
        "locations": [
            {"id": "LOC_KITCHEN", "name": "Diner Kitchen", "look_verbatim": "stainless prep kitchen under cool fluorescent tubes"},
            {"id": "LOC_FREEZER", "name": "Walk-In Freezer", "look_verbatim": "frost-lined walk-in freezer with steel shelving"},
            {"id": "LOC_OFFICE", "name": "Back Office", "look_verbatim": "cramped back office with a metal desk and filing cabinet"},
        ],
    }


def test_solo_scene2_threshold_arrival_and_cross_scene_relocation_links():
    bible = _sample_bible()
    beats = [
        # Scene 1 (sc_num == 0): Brenda in Kitchen -> silent closing beat before moving
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_KITCHEN",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda checks the prep ledger beside the stainless counter.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_KITCHEN",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda pauses and looks toward the rear corridor.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
        # Scene 2 (sc_num == 1): Solo arrival verb on Beat 0 -> arrival_eyeline_bridge!
        {
            "beat_id": "B03",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "location": "LOC_FREEZER",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda walks into the frost-lined walk-in freezer.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
        # Scene 3 (sc_num == 2): Cross-scene relocation WITHOUT explicit 'enters' verb -> Newly arrived opening_state!
        {
            "beat_id": "B04",
            "scene_id": "S03",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda reviews the invoice binder beside the metal desk.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
        {
            "beat_id": "B05",
            "scene_id": "S03",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_BRENDA"],
            "action_summary": "Brenda holds still as the radiator hums.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
    ]

    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_BRENDA": "Brenda", "CHAR_CRAIG": "Craig"}, bible=bible)

    # Scene 1 closing beat carries bridge_to_loc_freezer; Scene 2 Beat 0 is arrival_eyeline_bridge with enter_side!
    assert beats[1].get("continuity_link_out") == "bridge_to_loc_freezer"
    assert beats[2]["shot_craft"] == "arrival_eyeline_bridge"
    assert beats[2].get("continuity_link_in") == "relocated_from_loc_kitchen"
    assert "CHAR_BRENDA" in (beats[2]["blocking"].get("enter_side") or {})
    assert "steps across the entry threshold" in beats[2]["opening_state"]

    # Scene 3 Beat 0 (relocated without 'walks into') gets Newly arrived opening_state instead of static teleport
    assert beats[3].get("continuity_link_in") == "relocated_from_loc_freezer"
    assert "Newly arrived in the space" in beats[3]["opening_state"]


def test_kuleshov_lead_out_and_scene_bridge_emitted_in_muse_and_flow_prompts():
    bible = _sample_bible()
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_BRENDA", "CHAR_CRAIG"],
            "speaker_id": "CHAR_BRENDA",
            "speaker": "Brenda",
            "addressee": "CHAR_CRAIG",
            "dialogue": "Look closely at the stamped date on that ledger.",
            "action_summary": "Brenda gestures calmly toward the desk.",
            "audio_mode": "NATIVE_DIALOGUE",
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": [],
            "framing": "Static Prop Insert",
            "action_summary": "Close detail of the ledger resting flat on the metal desk.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
        {
            "beat_id": "B03",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_BRENDA", "CHAR_CRAIG"],
            "action_summary": "Craig stares across the office in silence.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
        {
            "beat_id": "B04",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "location": "LOC_KITCHEN",
            "characters_present": ["CHAR_CRAIG"],
            "action_summary": "Craig stands beside the prep counter.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
        },
    ]

    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_BRENDA": "Brenda", "CHAR_CRAIG": "Craig"}, bible=bible)
    assert str(beats[0].get("continuity_link_out") or "").startswith("eyeline_to_")
    assert beats[2].get("continuity_link_out") == "bridge_to_loc_kitchen"

    compiled = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    shots = compiled["shots"]
    assert "Edit lead-out: near the end of the shot, eyes shift naturally toward the" in shots[0]["compiled_prompt"]
    assert "Scene bridge tail:" in shots[2]["compiled_prompt"]

    flow_p0 = ffb.build_flow_cinema_prompt(shots[0], beat=beats[0], story_bible=bible)
    flow_p2 = ffb.build_flow_cinema_prompt(shots[2], beat=beats[2], story_bible=bible)
    assert "Edit lead-out: near the end of the shot, eyes shift naturally toward the" in flow_p0
    assert "Scene bridge tail:" in flow_p2


def test_multi_scene_dialogue_rotates_all_three_off_lip_crafts_including_elevated():
    bible = _sample_bible()
    beats = []
    idx = 1
    for s_idx, loc in enumerate(("LOC_KITCHEN", "LOC_OFFICE", "LOC_FREEZER"), start=1):
        for turn in range(5):
            spk = "CHAR_BRENDA" if turn % 2 == 0 else "CHAR_CRAIG"
            addr = "CHAR_CRAIG" if spk == "CHAR_BRENDA" else "CHAR_BRENDA"
            beats.append(
                {
                    "beat_id": f"B{idx:02d}",
                    "scene_id": f"S0{s_idx}",
                    "chapter_id": "CH01",
                    "location": loc,
                    "characters_present": ["CHAR_BRENDA", "CHAR_CRAIG"],
                    "speaker_id": spk,
                    "speaker": "Brenda" if spk == "CHAR_BRENDA" else "Craig",
                    "addressee": addr,
                    "dialogue": "We need to check the shipment manifest before dawn.",
                    "action_summary": "They speak across the room.",
                    "audio_mode": "NATIVE_DIALOGUE",
                }
            )
            idx += 1

    cam_v2.plan_cinematic_coverage(beats, char_names={"CHAR_BRENDA": "Brenda", "CHAR_CRAIG": "Craig"}, bible=bible)
    off_crafts = {b["shot_craft"] for b in beats if b.get("lip_visibility") != "on_camera"}
    assert "ots_listener_reaction" in off_crafts
    assert "offscreen_speaker_reaction" in off_crafts
    assert "elevated_dialogue_geography" in off_crafts
