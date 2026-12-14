"""Tests for World Physics, Framing-Wardrobe, Narrative Causality & Continuity Forensics (`continuity_forensics_v1`).

Verifies every systemic fix introduced from the `night_platform_2m_pilot` forensic post-mortem (`LESSONS_LEDGER_20261212.md`):
1. `WORLD_WEATHER_ENCLOSURE_CONTRADICTION`: blocks shelter-piercing rain under `covered_canopy` and indoor rain leaks in `indoor_sealed`.
2. `WORLD_SET_ENCLOSURE_DROPPED`: blocks `lens<=55mm` shots discarding wide layout without visible roof/wall cues.
3. `FRAMING_OFFFRAME_LOWER_BODY_TOKEN`: blocks boots/shoes/trousers in medium/close-up keyframe prompts (prevents extra-limb & wide-pullback mutations).
4. `PROP_NEGATION_CONTRADICTION`: blocks blanket surface-erasure phrases while active props exist on that surface.
5. `VISIBLE_ZONE_MISSING_CHARACTER`: blocks wide/master shots exposing an empty bench/zone while a character is marked present there.
6. `NARRATIVE_LOCATION_TELEPORT` & `NARRATIVE_CAST_TELEPORT_ACROSS_SCENES`: blocks unbridged cross-location hard cuts and off-frame cast teleportation.
7. `NARRATIVE_UNMOTIVATED_ENTRANCE` & `NARRATIVE_UNMOTIVATED_EXIT`: blocks frozen doorway spawns for brand-new characters and silent vanishing exits.
8. `continuity_forensics`: shadow-lifted anatomy cards, neutral A|B cut-pairs, canopy rain streak detector, same-location upper-band set drift detector, and SHA-256-bound fail-closed Cold-Audience Continuity Gate (including CLI `continuity-audit`).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from muse_studio import cli as muse_cli
from muse_studio.core import continuity_forensics as cf
from muse_studio.core import model_first_contracts as mfc


def test_camera_forensics_uses_compiled_bytes_and_never_falls_back(tmp_path):
    sid = "SHOT_001"
    authored = {"shot_id": sid, "first_frame_rel": "assets/setups/KF_SHOT_001.png",
                "characters_present": ["actor"]}
    (tmp_path / "authored_shots.json").write_text(json.dumps({"shots": [authored]}))
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {mfc.camera.FLAG: True}}))
    stale = tmp_path / authored["first_frame_rel"]
    stale.parent.mkdir(parents=True)
    pixels = np.full((180, 320, 3), 140, np.uint8)
    cv2.imwrite(str(stale), pixels)
    assert cf.build_continuity_forensics_pack(tmp_path)["anatomy_cards_count"] == 0
    prompt = "16:9. Medium. A bench."
    suffix = mfc.camera.frame_suffix("room", "V", prompt, [])
    target = stale.with_stem(stale.stem + suffix)
    row = dict(authored, first_frame_path=str(target), camera_direction={"opening": "Medium."},
               authored_keyframe_prompt=prompt, location="room", view_id="V")
    manifest = tmp_path / "shots_manifest.json"
    manifest.write_text(json.dumps({"shots": [row]}))
    assert cf.build_continuity_forensics_pack(tmp_path)["anatomy_cards_count"] == 0
    cv2.imwrite(str(target), pixels + 15)
    pkt = cf.build_continuity_forensics_pack(tmp_path)
    assert pkt["anatomy_cards_count"] == 1
    assert pkt["reviewed_files"]["kf:" + sid] == cf._sha256_file(target)
    checks = {k: {"verdict": "PASS", "evidence": "fixture"} for k in cf.REQUIRED_COLD_CHECKS}
    cf.record_cold_audience_verdict(tmp_path, stage="keyframes", verdict_doc={"reviewer": "test", "checks": checks})
    assert cf.check_cold_audience_gate(tmp_path, stage="keyframes")["ok"]
    cv2.imwrite(str(target), pixels)
    assert not cf.check_cold_audience_gate(tmp_path, stage="keyframes")["ok"]
    row["authored_keyframe_prompt"] += " Changed."
    manifest.write_text(json.dumps({"shots": [row]}))
    assert cf.build_continuity_forensics_pack(tmp_path)["anatomy_cards_count"] == 0


def test_master_endpoint_sampling_follows_locked_trims_and_binds_media(tmp_path, monkeypatch):
    folder = tmp_path / "MASTER_OUTPUT"
    folder.mkdir()
    video = folder / "final_master_1080p.mp4"
    video.write_bytes(b"mock video")
    shots = [{"shot_id": sid, "target_trim_duration_s": 3} for sid in ("A", "B")]
    positions = []

    class Capture:
        def isOpened(self):
            return True

        def get(self, prop):
            return 24 if prop == cv2.CAP_PROP_FPS else 144

        def set(self, prop, value):
            positions.append(value)

        def read(self):
            return True, np.zeros((2, 2, 3), dtype=np.uint8)

        def release(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", lambda path: Capture())
    fallback, _ = cf._extract_master_shot_endpoints(tmp_path, shots)
    assert fallback["B"][2:] == (3.0, 6.0)
    positions.clear()
    rows = [
        dict(shot_id=sid, start_s=a, end_s=b, duration_s=b - a, trim_in_s=1,
             trim_out_s=1 + b - a, speed_factor=1, clip_sha256=sid.lower() * 64)
        for sid, a, b in [("A", 0, 2), ("B", 2, 6)]
    ]
    lock = dict(sha256=cf._sha256_file(video), duration_s=6, shot_timeline=rows)
    (folder / "master_lock.json").write_text(json.dumps(lock), encoding="utf-8")
    endpoints, drift = cf._extract_master_shot_endpoints(tmp_path, shots)
    assert drift == 0 and endpoints["B"][2:] == (2.0, 6.0)
    assert positions == [7, 41, 56, 136]
    with pytest.raises(ValueError, match="order"):
        cf._extract_master_shot_endpoints(tmp_path, shots[::-1])
    video.write_bytes(b"new master")
    with pytest.raises(ValueError, match="does not match"):
        cf._extract_master_shot_endpoints(tmp_path, shots)


def _base_bible() -> dict:
    return {
        "story_id": "forensics_regression_test",
        "film_title": "Station Continuity Test",
        "world_rules": {"model_first_contracts_v1": True},
        "characters": [
            {"id": "CHAR_ARTHUR", "name": "Arthur", "anchor_image": "CHAR_ARTHUR.png", "look_verbatim": "Older man in charcoal overcoat."},
            {"id": "CHAR_ELENA", "name": "Elena", "anchor_image": "CHAR_ELENA.png", "look_verbatim": "Woman in olive trench coat."},
            {"id": "CHAR_MARCUS", "name": "Marcus", "anchor_image": "CHAR_MARCUS.png", "look_verbatim": "Man in navy overcoat."},
        ],
        "locations": [
            {"id": "LOC_PLATFORM", "name": "Covered Platform", "look_verbatim": "Covered concrete train platform under steel canopy."},
            {"id": "LOC_PAVILION", "name": "Waiting Pavilion", "look_verbatim": "Enclosed dark walnut and glass waiting room."},
        ],
    }


def _base_scene_packages() -> list[dict]:
    return [
        {
            "scene_id": "SC01",
            "location_id": "LOC_PLATFORM",
            "dramatic_objective": "Arthur awaits Elena under dry platform canopy.",
            "resistance_conflict": "Rain outside canopy delays train.",
            "audience_focus": "Leather ledger resting on oak bench.",
            "physical_world": {
                "enclosure": "covered_canopy",
                "weather_state": "rain_outside_only",
                "required_architecture_anchors": ["steel canopy", "canopy column", "canopy roof"],
                "connected_locations": {"LOC_PAVILION": "West-end glass pavilion entrance door"},
            },
            "geography": {
                "zones": ["WEST_BENCH_CANOPY", "EAST_STAIR_GATE"],
                "doors": ["STAIR_GATE", "PAVILION_DOOR"],
                "camera_islands": ["NORTH_MASTER"],
            },
            "lighting_motivation": {"key_source": "Warm canopy sodium lamps", "weather": "rain strictly outside canopy drip-line"},
            "approved_views": {
                "VIEW_PLAT_MASTER": {
                    "island": "NORTH_MASTER",
                    "axis_side": "master",
                    "plate_ref": "assets/setups/LOC_PLATFORM__master.png",
                    "plate_prompt": "16:9 dry sheltered platform under riveted steel canopy with dry oak bench on left; rain strictly outside the canopy drip-line.",
                    "visible_zones": ["WEST_BENCH_CANOPY", "EAST_STAIR_GATE"],
                },
            },
        },
        {
            "scene_id": "SC02",
            "location_id": "LOC_PAVILION",
            "dramatic_objective": "Elena negotiates indoors before Marcus arrives.",
            "resistance_conflict": "Arthur refuses settlement.",
            "audience_focus": "Closed leather ledger on the walnut bench.",
            "physical_world": {
                "enclosure": "indoor_sealed",
                "weather_state": "rain_outside_only",
            },
            "geography": {
                "zones": ["PAV_BENCH_LEFT", "PAV_DOOR_RIGHT"],
                "doors": ["VESTIBULE_DOOR"],
                "camera_islands": ["PAV_NORTH"],
            },
            "lighting_motivation": {"key_source": "Amber interior pendant globes", "weather": "rain outside exterior glass windows"},
            "approved_views": {
                "VIEW_PAV_MASTER": {
                    "island": "PAV_NORTH",
                    "axis_side": "master",
                    "plate_ref": "assets/setups/LOC_PAVILION__master.png",
                    "plate_prompt": "16:9 dry interior dark walnut waiting pavilion with walnut bench left and closed oak door right; rain strictly outside exterior glass windows.",
                    "visible_zones": ["PAV_BENCH_LEFT", "PAV_DOOR_RIGHT"],
                },
            },
        },
    ]


def _make_shot(sid: str, sc: str, loc: str, view: str, *, lens: int = 50, framing: str = "Medium Shot", **extra) -> dict:
    base = {
        "shot_id": sid,
        "beat_id": f"B_{sid}",
        "scene_id": sc,
        "location": loc,
        "view_id": view,
        "duration_s": 5.0,
        "target_trim_duration_s": 4.0,
        "state_pre": {"characters": {}},
        "state_post": {"characters": {}},
        "performance_card": {
            "objective": "Hold calm presence",
            "physical_action": "Arthur sits calmly under the dry steel canopy.",
        },
        "camera_contract": {"framing": framing, "lens_mm": lens, "motion_primitive": "locked_static"},
        "editorial_sound": {"music_cue": "silent"},
        "prompt_authored": {
            "keyframe_prompt": "16:9 50mm Medium Shot under dry steel canopy roof: Arthur in charcoal wool overcoat seated on oak bench holding ledger, rain strictly outside the canopy drip-line.",
            "video_prompt": "Locked static 50mm tripod shot under dry steel canopy. Arthur sits calmly while rain falls outside the canopy drip-line.",
        },
    }
    base.update(extra)
    return base


def test_weather_enclosure_and_dropped_canopy_gates() -> None:
    bible = _base_bible()
    sps = _base_scene_packages()
    # 1. Shelter-piercing rain under covered_canopy
    bad_rain = _make_shot(
        "SHOT_001", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER",
        prompt_authored={
            "keyframe_prompt": "16:9 rain-swept night platform with wet slatted oak bench and raindrops on shoulders.",
            "video_prompt": "Static shot as rain falls onto Arthur's coat under the canopy.",
        },
    )
    # 2. Dropped roof/canopy on 50mm shot discarding wide plate layout
    dropped_roof = _make_shot(
        "SHOT_002", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=50,
        prompt_authored={
            "keyframe_prompt": "16:9 50mm Medium Shot (use attached plate ONLY for warm amber lighting and canopy palette; DO NOT reproduce the wide platform layout). Solo Arthur seated on bench, shallow-DOF night bokeh behind.",
            "video_prompt": "Locked static 50mm shot. Arthur sits calmly dry under the canopy.",
        },
    )
    # 3. Indoor rain leak in indoor_sealed SC02
    indoor_rain = _make_shot(
        "SHOT_003", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=65, framing="Macro Object Insert",
        scene_transition={"kind": "time_ellipsis_dissolve", "time_gap_note": "Moments later inside pavilion"},
        editorial_sound={"transition_in": "dissolve", "music_cue": "silent"},
        prompt_authored={
            "keyframe_prompt": "16:9 65mm macro object insert of closed leather ledger on walnut slats with rain-glass bokeh behind.",
            "video_prompt": "Locked static 65mm macro insert of ledger on dry interior walnut bench.",
        },
    )
    res = mfc.validate_authored_contracts([bad_rain, dropped_roof, indoor_rain], bible, scene_packages=sps)
    codes = {(f["shot_id"], f["code"]) for f in res["findings"] if f["severity"] == "HARD"}
    assert ("SHOT_001", "WORLD_WEATHER_ENCLOSURE_CONTRADICTION") in codes
    assert ("SHOT_002", "WORLD_SET_ENCLOSURE_DROPPED") in codes
    assert ("SHOT_003", "WORLD_WEATHER_ENCLOSURE_CONTRADICTION") in codes


def test_offframe_lower_body_token_and_prop_negation_gates() -> None:
    bible = _base_bible()
    sps = _base_scene_packages()
    # Reproduces KF_SHOT_007 3-leg trigger ("work boots" inside 50mm Medium Shot)
    bad_boots = _make_shot(
        "SHOT_007", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=50, framing="Medium Shot",
        prompt_authored={
            "keyframe_prompt": "16:9 50mm Medium Shot under dry steel canopy: Arthur in charcoal overcoat, dark-brown gloves, worn brown leather work boots seated on oak bench.",
            "video_prompt": "Locked static 50mm shot under dry steel canopy.",
        },
    )
    # Negated prohibition must NOT trigger false positive
    clean_negated = _make_shot(
        "SHOT_008", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=65, framing="Medium Close-Up",
        prompt_authored={
            "keyframe_prompt": "16:9 65mm chest-up MCU under dry steel canopy: Elena in olive trench coat, NO boots and NO trousers in frame.",
            "video_prompt": "Locked static 65mm MCU under dry steel canopy.",
        },
    )
    # Reproduces KF_SHOT_011 erasing the ledger via blanket "ZERO objects on the bench"
    bad_prop_wipe = _make_shot(
        "SHOT_011", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=50, framing="Medium Shot",
        scene_transition={"kind": "time_ellipsis_dissolve", "time_gap_note": "Cut to interior"},
        editorial_sound={"transition_in": "dissolve", "music_cue": "silent"},
        state_pre={"characters": {}, "world_props": {"LEDGER": {"zone": "PAV_BENCH_LEFT", "present": True}}},
        prompt_authored={
            "keyframe_prompt": "16:9 50mm Medium Shot inside dry interior pavilion: Arthur on smooth bare polished walnut bench surface with ZERO objects on the bench.",
            "video_prompt": "Locked static 50mm indoor shot.",
        },
    )
    res = mfc.validate_authored_contracts([bad_boots, clean_negated, bad_prop_wipe], bible, scene_packages=sps)
    codes = {(f["shot_id"], f["code"]) for f in res["findings"] if f["severity"] == "HARD"}
    assert ("SHOT_007", "FRAMING_OFFFRAME_LOWER_BODY_TOKEN") in codes
    assert ("SHOT_008", "FRAMING_OFFFRAME_LOWER_BODY_TOKEN") not in codes
    assert ("SHOT_011", "PROP_NEGATION_CONTRADICTION") in codes


def test_visible_zone_occupancy_cross_scene_teleport_and_entrance_causality() -> None:
    bible = _base_bible()
    sps = _base_scene_packages()
    # 1. Empty bench paradox: Arthur present in WEST_BENCH_CANOPY while visible_in_frame=False on 35mm wide master
    s1 = _make_shot(
        "SHOT_001", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=35, framing="Wide Shot",
        state_pre={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": False, "zone": "WEST_BENCH_CANOPY", "posture": "seated", "screen_side": "left"}}},
        state_post={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": False, "zone": "WEST_BENCH_CANOPY", "posture": "seated", "screen_side": "left"}}},
    )
    # 2. Cross-location hard-cut teleport SC01 -> SC02 with zero scene_transition + off-frame Arthur teleporting indoors
    s2 = _make_shot(
        "SHOT_009", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=35, framing="Wide Establishing Two-Shot",
        state_pre={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        state_post={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        prompt_authored={
            "keyframe_prompt": "16:9 35mm dry interior waiting pavilion two-shot: Arthur seated left on walnut bench, Elena standing right.",
            "video_prompt": "Locked static 35mm dry interior shot.",
        },
    )
    # 3. Brand-new character Marcus spawning frozen motionless in doorway using paper-only transitions.entering
    s3 = _make_shot(
        "SHOT_011", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=50, framing="Medium Shot",
        transitions={"entering": ["CHAR_MARCUS"]},
        state_pre={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": False, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
            "CHAR_MARCUS": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        state_post={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": False, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
            "CHAR_MARCUS": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        performance_card={"objective": "Intimidate", "physical_action": "Marcus stands motionless inside the doorway watching Arthur."},
        prompt_authored={
            "keyframe_prompt": "16:9 50mm dry interior pavilion two-shot: Arthur left, Marcus standing quietly in doorway right.",
            "video_prompt": "Locked static 50mm dry interior shot. Marcus stands completely motionless watching silently.",
        },
    )
    res = mfc.validate_authored_contracts([s1, s2, s3], bible, scene_packages=sps)
    codes = {(f["shot_id"], f["code"]) for f in res["findings"] if f["severity"] == "HARD"}
    assert ("SHOT_001", "VISIBLE_ZONE_MISSING_CHARACTER") in codes
    assert ("SHOT_009", "NARRATIVE_LOCATION_TELEPORT") in codes
    assert ("SHOT_009", "NARRATIVE_CAST_TELEPORT_ACROSS_SCENES") in codes
    assert ("SHOT_011", "NARRATIVE_UNMOTIVATED_ENTRANCE") in codes

    # Now verify a cleanly motivated door-crossing transition + active on-camera entrance PASSES!
    clean_s1 = _make_shot(
        "SHOT_001", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=35, framing="Wide Shot",
        state_pre={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "right"},
        }},
        state_post={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "right"},
        }},
        performance_card={"objective": "Move indoors", "physical_action": "Elena gestures toward the glass pavilion door as Arthur stands and walks toward the entrance."},
        prompt_authored={
            "keyframe_prompt": "16:9 35mm dry sheltered platform under riveted steel canopy: Arthur left, Elena right, rain strictly outside the canopy drip-line.",
            "video_prompt": "Locked static 35mm shot under dry steel canopy. Arthur stands and walks toward the west pavilion door with Elena while rain falls outside the canopy drip-line.",
        },
    )
    clean_s2 = _make_shot(
        "SHOT_002", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=35, framing="Wide Two-Shot",
        scene_transition={"kind": "door_crossing_match", "spatial_connector": "West pavilion vestibule door"},
        state_pre={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "PAV_BENCH_LEFT", "posture": "standing", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        state_post={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        performance_card={"objective": "Enter dry room", "physical_action": "Elena pushes open the oak vestibule door and steps through inside behind Arthur."},
        prompt_authored={
            "keyframe_prompt": "16:9 35mm dry interior waiting pavilion: Arthur stepping inside left, Elena pushing open oak vestibule door right.",
            "video_prompt": "Locked static 35mm indoor shot. Elena pushes open the door and enters inside behind Arthur.",
        },
    )
    clean_s3 = _make_shot(
        "SHOT_003", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=65, framing="Medium Close-Up",
        transitions={"entering": ["CHAR_MARCUS"], "entrance_mode": "on_camera_arrival"},
        camera_contract={"framing": "Medium Close-Up", "lens_mm": 65, "motion_primitive": "locked_static", "visible_zones": ["PAV_DOOR_RIGHT"]},
        state_pre={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": False, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": False, "zone": "PAV_BENCH_LEFT", "posture": "standing", "screen_side": "left"},
            "CHAR_MARCUS": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        state_post={"characters": {
            "CHAR_ARTHUR": {"present": True, "visible_in_frame": False, "zone": "PAV_BENCH_LEFT", "posture": "seated", "screen_side": "left"},
            "CHAR_ELENA": {"present": True, "visible_in_frame": False, "zone": "PAV_BENCH_LEFT", "posture": "standing", "screen_side": "left"},
            "CHAR_MARCUS": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT", "posture": "standing", "screen_side": "right"},
        }},
        performance_card={"objective": "Ambush Arthur", "physical_action": "Marcus pushes open the glass vestibule door and steps inside looking screen-left."},
        prompt_authored={
            "keyframe_prompt": "16:9 65mm dry interior waiting pavilion MCU: Marcus in navy overcoat pushing open the oak vestibule door on right.",
            "video_prompt": "Locked static 65mm indoor shot. Marcus pushes open the oak vestibule door and steps through into the dry room.",
        },
    )
    clean_s3["transitions"]["zone_change_PreCut"] = ["CHAR_ELENA"]
    res_ok = mfc.validate_authored_contracts([clean_s1, clean_s2, clean_s3], bible, scene_packages=sps)
    assert res_ok["ok"], f"Expected clean transitions to pass, got: {res_ok['findings']}"


def test_continuity_forensics_detectors_and_cold_audience_gate(tmp_path: Path) -> None:
    # 1. Canopy rain streak detector: clean canopy vs vertical architectural roof ribs vs diagonal/fragmented rain streaks
    clean_canopy = np.full((360, 640, 3), (38, 34, 30), dtype=np.uint8)
    clean_canopy[150:, :] = (70, 82, 95)
    ribbed_canopy = clean_canopy.copy()
    for x in range(80, 560, 28):
        cv2.line(ribbed_canopy, (x, 0), (x, 150), (165, 170, 175), 1)  # tall continuous architectural steel ribs
    rainy_canopy = clean_canopy.copy()
    for x in range(90, 560, 14):
        cv2.line(rainy_canopy, (x, 22), (x + 12, 62), (210, 220, 230), 1)
        cv2.line(rainy_canopy, (x + 4, 80), (x + 16, 120), (200, 210, 225), 1)
    assert cf.detect_rain_under_canopy(clean_canopy)["flagged"] is False
    assert cf.detect_rain_under_canopy(ribbed_canopy)["flagged"] is False
    assert cf.detect_rain_under_canopy(rainy_canopy)["flagged"] is True

    # 2. Same-location upper-band set drift: dark steel canopy vs green open-air park foliage
    forest_park = clean_canopy.copy()
    forest_park[0:140, :] = (40, 125, 45)
    assert cf.measure_same_location_set_drift(clean_canopy, clean_canopy)["flagged"] is False
    assert cf.measure_same_location_set_drift(clean_canopy, forest_park)["flagged"] is True

    # 3. Missing media & HARD automated alerts must fail closed even if reviewer submits PASS!
    pdir = tmp_path / "proj_cf"
    setups = pdir / "assets" / "setups"
    setups.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(setups / "LOC_PLATFORM__master.png"), rainy_canopy)
    bible = _base_bible()
    sps = _base_scene_packages()
    shots = [
        _make_shot(
            "SHOT_001", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=35, framing="Wide Shot",
            state_pre={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY"}}},
        ),
        _make_shot(
            "SHOT_002", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=50, framing="Medium Shot",
            state_pre={"characters": {
                "CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY"},
                "CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY"},
            }},
        ),
    ]
    (pdir / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (pdir / "scene_packages.json").write_text(json.dumps({"scenes": sps}), encoding="utf-8")
    (pdir / "authored_shots.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")

    # Missing keyframes -> AUTO_MISSING_FORENSIC_MEDIA (HARD) blocks PASS!
    pkt_empty = cf.build_continuity_forensics_pack(pdir, stage="keyframes")
    assert pkt_empty["anatomy_cards_count"] == 0
    assert any(a["code"] == "AUTO_MISSING_FORENSIC_MEDIA" for a in pkt_empty["automated_alerts"])
    good_checks = {k: {"verdict": "PASS", "evidence": f"Verified {k} cleanly."} for k in cf.REQUIRED_COLD_CHECKS}
    ver_missing = cf.record_cold_audience_verdict(pdir, stage="keyframes", verdict_doc={"reviewer": "agent:cold", "self_review": False, "checks": good_checks})
    assert ver_missing["overall_verdict"] == "FAIL"
    assert cf.check_cold_audience_gate(pdir, stage="keyframes")["ok"] is False

    # Now write both keyframes (with forest_park drift on SHOT_002) -> detects rain plate + backdrop drift + Shot 2 new cast!
    cv2.imwrite(str(setups / "KF_SHOT_001.png"), clean_canopy)
    cv2.imwrite(str(setups / "KF_SHOT_002.png"), forest_park)
    pkt = cf.build_continuity_forensics_pack(pdir, stage="keyframes")
    assert pkt["anatomy_cards_count"] == 2
    assert pkt["cut_pairs_count"] == 1
    alert_codes = {a["code"] for a in pkt["automated_alerts"]}
    assert "AUTO_CANOPY_RAIN_STREAKS_DETECTED" in alert_codes
    assert "AUTO_SAME_LOCATION_BACKDROP_DRIFT" in alert_codes
    assert "AUTO_NEW_CAST_APPEARANCE" in alert_codes  # Shot 2 (idx=1) new cast Elena caught!

    # Unresolved HARD alerts block PASS even when all 6 subjective checks say PASS
    ver_hard = cf.record_cold_audience_verdict(pdir, stage="keyframes", verdict_doc={"reviewer": "agent:cold", "self_review": False, "checks": good_checks})
    assert ver_hard["overall_verdict"] == "FAIL"
    assert cf.check_cold_audience_gate(pdir, stage="keyframes")["reason"] == "UNRESOLVED_HARD_AUTOMATED_ALERTS"

    # Fix plate & KF_SHOT_002 -> rebuild clears stale alerts -> self-review still rejected, independent PASS succeeds!
    cv2.imwrite(str(setups / "LOC_PLATFORM__master.png"), clean_canopy)
    cv2.imwrite(str(setups / "KF_SHOT_002.png"), clean_canopy)
    pkt_clean = cf.build_continuity_forensics_pack(pdir, stage="keyframes")
    assert not any(a.get("severity") == "HARD" for a in pkt_clean["automated_alerts"])

    with pytest.raises(ValueError, match="COLD_VERDICT_SELF_REVIEW_FORBIDDEN"):
        cf.record_cold_audience_verdict(pdir, stage="keyframes", verdict_doc={"reviewer": "me", "self_review": True, "checks": good_checks})

    # Missing verdict file via CLI returns exit code 1 cleanly without unhandled traceback
    assert muse_cli.main(["continuity-audit", str(pdir), "record", "--stage", "keyframes", "--verdict", str(tmp_path / "missing.json")]) == 1

    v_file = tmp_path / "verdict_pass.json"
    v_file.write_text(json.dumps({"reviewer": "agent:cold-viewer", "self_review": False, "checks": good_checks}), encoding="utf-8")
    assert muse_cli.main(["continuity-audit", str(pdir), "record", "--stage", "keyframes", "--verdict", str(v_file)]) == 0
    assert muse_cli.main(["continuity-audit", str(pdir), "check", "--stage", "keyframes"]) == 0

    # Mutate a keyframe and rebuild -> old verdict becomes STALE_PACK_SHA256!
    cv2.imwrite(str(setups / "KF_SHOT_002.png"), ribbed_canopy)
    cf.build_continuity_forensics_pack(pdir, stage="keyframes")
    stale = cf.check_cold_audience_gate(pdir, stage="keyframes")
    assert stale["ok"] is False
    assert stale["reason"] == "STALE_PACK_SHA256"
    assert muse_cli.main(["continuity-audit", str(pdir), "check", "--stage", "keyframes"]) == 1


def test_techlead_edge_cases_dissolve_scene_boundary_macro_prop_removal_and_35mm_cu() -> None:
    bible = _base_bible()
    sps = _base_scene_packages()
    # 1. Valid time_ellipsis_dissolve to a different character in a new location must NOT false-positive NARRATIVE_CAST_TELEPORT_ACROSS_SCENES
    s1 = _make_shot(
        "S1", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=35, framing="Wide Shot",
        state_pre={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY"}}},
        state_post={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY"}}},
    )
    s2_dissolve = _make_shot(
        "S2", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=35, framing="Wide Shot",
        scene_transition={"kind": "time_ellipsis_dissolve", "time_gap_note": "Next morning inside pavilion"},
        editorial_sound={"transition_in": "dissolve", "music_cue": "silent"},
        state_pre={"characters": {"CHAR_MARCUS": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT"}}},
        state_post={"characters": {"CHAR_MARCUS": {"present": True, "visible_in_frame": True, "zone": "PAV_DOOR_RIGHT"}}},
        prompt_authored={
            "keyframe_prompt": "16:9 35mm dry interior waiting pavilion: Marcus standing by door right.",
            "video_prompt": "Locked static 35mm dry interior shot.",
        },
    )
    res_dis = mfc.validate_authored_contracts([s1, s2_dissolve], bible, scene_packages=sps)
    assert res_dis["ok"], f"Valid dissolve cut should pass, got: {res_dis['findings']}"

    # 2. First shot of new scene_id using frozen transitions.entering MUST still fail NARRATIVE_UNMOTIVATED_ENTRANCE!
    s2_frozen = copy.deepcopy(s2_dissolve)
    s2_frozen["transitions"] = {"entering": ["CHAR_MARCUS"], "entrance_mode": "frozen"}
    s2_frozen["performance_card"] = {"objective": "Lurk", "physical_action": "Marcus stands frozen motionless in doorway."}
    s2_frozen["prompt_authored"]["video_prompt"] = "Locked static 35mm shot. Marcus stands completely motionless."
    res_frz = mfc.validate_authored_contracts([s1, s2_frozen], bible, scene_packages=sps)
    assert any(f["code"] == "NARRATIVE_UNMOTIVATED_ENTRANCE" for f in res_frz["findings"])

    # 3. 35mm Close-Up with boots fails FRAMING_OFFFRAME_LOWER_BODY_TOKEN; 35mm Macro Insert does NOT false-positive VISIBLE_ZONE_MISSING_CHARACTER;
    #    world_props present=False clears PROP_NEGATION_CONTRADICTION!
    s_35_cu = _make_shot(
        "S_CU35", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=35, framing="Close-Up",
        prompt_authored={
            "keyframe_prompt": "16:9 35mm Close-Up under dry steel canopy: Arthur in charcoal coat and work boots.",
            "video_prompt": "Locked static 35mm close-up.",
        },
    )
    s_macro = _make_shot(
        "S_MAC", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=35, framing="Macro Object Insert",
        state_pre={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": False, "zone": "WEST_BENCH_CANOPY"}}},
        state_post={"characters": {"CHAR_ARTHUR": {"present": True, "visible_in_frame": False, "zone": "WEST_BENCH_CANOPY"}}},
        prompt_authored={
            "keyframe_prompt": "16:9 35mm Macro Object Insert of closed ledger resting on dry oak bench slats under canopy.",
            "video_prompt": "Locked static 35mm macro insert.",
        },
    )
    s_prop_removed = _make_shot(
        "S_PROP_RM", "SC02", "LOC_PAVILION", "VIEW_PAV_MASTER", lens=50, framing="Medium Shot",
        scene_transition={"kind": "time_ellipsis_dissolve", "time_gap_note": "After ledger removed"},
        editorial_sound={"transition_in": "dissolve", "music_cue": "silent"},
        state_pre={"characters": {}, "world_props": {"LEDGER": {"zone": "PAV_BENCH_LEFT", "present": False}}},
        prompt_authored={
            "keyframe_prompt": "16:9 50mm dry interior pavilion: nothing on the bench after Arthur took his book.",
            "video_prompt": "Locked static 50mm dry interior shot.",
        },
    )
    res_edge = mfc.validate_authored_contracts([s_35_cu, s_macro, s_prop_removed], bible, scene_packages=sps)
    edge_codes = {(f["shot_id"], f["code"]) for f in res_edge["findings"] if f["severity"] == "HARD"}
    assert ("S_CU35", "FRAMING_OFFFRAME_LOWER_BODY_TOKEN") in edge_codes
    assert ("S_MAC", "VISIBLE_ZONE_MISSING_CHARACTER") not in edge_codes
    assert ("S_PROP_RM", "PROP_NEGATION_CONTRADICTION") not in edge_codes


def test_cervical_torsion_wardrobe_fastener_flip_waist_tokens_and_axial_solo_jumpcut(tmp_path: Path) -> None:
    """Regression suite for harbor_ledger_1m_pilot Owner post-mortem (L-20261212-08..10):
    1. ANATOMY_HEAD_TORSO_TORSION_RISK: blocks lateral head-only turns / short-sided singles lacking 3/4 torso-shoulder yaw.
    2. WARDROBE_FASTENER_STATE_CONTRADICTION: blocks buttoned_closed <-> unbuttoned_open flips across continuous cuts.
    3. FRAMING_OFFFRAME_LOWER_BODY_TOKEN: blocks waist-level button/belt/handle tokens in >=65mm chest-up crops.
    4. STATE_AXIAL_JUMPCUT_SAME_SUBJECT: blocks <1.75x consecutive solo cuts even across scene_id split when conditioning on KF_<prev>.
    5. 4-quadrant 1280x776 Forensic Card + 'cervical_head_torso_alignment' mandatory Cold-Audience check.
    """
    bible = _base_bible()
    sps = _base_scene_packages()

    # Shot A (65mm chest-up short-sided — exact SHOT_007 "chest-up ... SCREEN-LEFT gaze" phrasing trap!):
    # Elena in BUTTONED CLOSED trench coat, head turned screen-left with NO torso yaw ("chest-up" must NOT count as torso yaw!)
    s_torsion_closed = _make_shot(
        "SHOT_A", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=65, framing="Short-Sided Medium Close-Up",
        camera_contract={"framing": "Short-Sided Medium Close-Up", "lens_mm": 65, "motion_primitive": "locked_static", "look_room": "short_sided_tension"},
        state_pre={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "left"}}},
        state_post={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "left"}}},
        prompt_authored={
            "keyframe_prompt": "16:9 tight 65mm chest-up short-sided MCU matching Elena's exact SCREEN-LEFT gaze under dry steel canopy: Elena in olive trench coat buttoned closed with two dark buttons on left placket, face, nose, chin, and eyes turned firmly 3/4 screen-left.",
            "video_prompt": "Locked static 65mm MCU under dry steel canopy.",
        },
    )
    # Shot B (55mm across arbitrary SC01b split, referencing KF_SHOT_A.png at 65->55mm = 1.18x < 1.75x, and flipping coat to WORN OPEN!)
    sps_ext = copy.deepcopy(sps)
    sps_ext.append({**copy.deepcopy(sps[0]), "scene_id": "SC01B"})
    s_flip_axial = _make_shot(
        "SHOT_B", "SC01B", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=55, framing="Medium Shot",
        state_pre={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "left"}}},
        state_post={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "left"}}},
        prompt_authored={
            "keyframe_refs": ["assets/setups/KF_SHOT_A.png"],
            "keyframe_prompt": "16:9 55mm Medium Shot under dry steel canopy: Elena with torso and shoulders angled 3/4 screen-left, olive trench coat worn unbuttoned and open, looking screen-left.",
            "video_prompt": "Locked static 55mm shot under dry steel canopy.",
        },
    )
    res_bad = mfc.validate_authored_contracts([s_torsion_closed, s_flip_axial], bible, scene_packages=sps_ext)
    bad_codes = {(f["shot_id"], f["code"]) for f in res_bad["findings"] if f["severity"] == "HARD"}
    assert ("SHOT_A", "ANATOMY_HEAD_TORSO_TORSION_RISK") in bad_codes
    assert ("SHOT_A", "FRAMING_OFFFRAME_LOWER_BODY_TOKEN") in bad_codes  # "buttons on left placket" in 65mm chest-up!
    assert ("SHOT_B", "WARDROBE_FASTENER_STATE_CONTRADICTION") in bad_codes
    assert ("SHOT_B", "STATE_AXIAL_JUMPCUT_SAME_SUBJECT") in bad_codes

    # Clean version: 3/4 angled torso & shoulders, no waist-button token in 90mm CU, uniform buttoned coat, >=1.8x lens step (90mm -> 50mm)
    s_clean_1 = _make_shot(
        "SHOT_C1", "SC01", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=90, framing="Tight Close-Up",
        state_pre={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "right"}}},
        state_post={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "right"}}},
        prompt_authored={
            "keyframe_prompt": "16:9 90mm Tight Close-Up under dry steel canopy: Elena with torso and shoulders angled 3/4 screen-left (near right shoulder foreground, far left shoulder foreshortened), olive trench coat buttoned closed in a neat V-collar, looking calmly screen-left.",
            "video_prompt": "Locked static 90mm close-up under dry steel canopy.",
        },
    )
    s_clean_2 = _make_shot(
        "SHOT_C2", "SC01B", "LOC_PLATFORM", "VIEW_PLAT_MASTER", lens=50, framing="Medium Shot",
        state_pre={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "right"}}},
        state_post={"characters": {"CHAR_ELENA": {"present": True, "visible_in_frame": True, "zone": "WEST_BENCH_CANOPY", "posture": "standing", "screen_side": "right"}}},
        prompt_authored={
            "keyframe_prompt": "16:9 50mm Medium Shot under dry steel canopy: Elena with upper body and shoulders turned 3/4 screen-left toward the bench, olive trench coat buttoned closed cleanly, looking screen-left.",
            "video_prompt": "Locked static 50mm medium shot under dry steel canopy.",
        },
    )
    res_clean = mfc.validate_authored_contracts([s_clean_1, s_clean_2], bible, scene_packages=sps_ext)
    assert res_clean["ok"], f"Clean 3/4 torso-aligned shots should pass, got: {res_clean['findings']}"

    # Verify 4-quadrant 1280x776 Forensic Card dimensions and mandatory 'cervical_head_torso_alignment' Cold-Audience check
    assert "cervical_head_torso_alignment" in cf.REQUIRED_COLD_CHECKS
    card_p = tmp_path / "card_4q.jpg"
    cf._save_anatomy_inspection_card(np.full((720, 1280, 3), 60, dtype=np.uint8), card_p, "SHOT_C1")
    card_im = cv2.imread(str(card_p))
    assert card_im is not None and card_im.shape[1] == 1280 and card_im.shape[0] == 776


